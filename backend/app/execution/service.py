from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.scribe import ScribeAgent
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.models.domain import OrderRecord, SystemControl
from app.services.paper_trading import PaperTradingEngine

logger = get_logger(__name__)


class ExecutionSecurityError(PermissionError):
    """Raised when an execution attempt violates trading mode, ticket integrity, or live safety gates."""


class IsolatedExecutionService:
    """
    Agent 8: SNIPER — Isolated Execution Engine.
    - The ONLY component permitted to access HYPERLIQUID_API_WALLET_PRIVATE_KEY.
    - Never creates its own trade ideas; strictly requires a validated BANKER trade ticket.
    - Independently re-validates all order parameters before submission.
    - Defaults to PAPER mode. LIVE execution is hard-blocked unless explicitly unlocked by owner.
    """

    def __init__(self, db: Session, settings: Optional[Settings] = None):
        self.db = db
        self.settings = settings or get_settings()
        self.paper_engine = PaperTradingEngine(db, self.settings)
        self.scribe = ScribeAgent(db)

    def health_check(self) -> dict[str, Any]:
        ctrl, _ = self.paper_engine.ensure_initialized()
        mode = ctrl.trading_mode
        has_creds = bool(
            self.settings.hyperliquid_account_address
            and self.settings.hyperliquid_api_wallet_private_key.get_secret_value()
        )
        healthy = not ctrl.kill_switch_active
        if mode in ("TESTNET", "LIVE") and not has_creds:
            healthy = False
        return {
            "healthy": healthy,
            "trading_mode": mode,
            "kill_switch_active": ctrl.kill_switch_active,
            "credentials_configured": has_creds,
            "live_trading_enabled": bool(ctrl.live_trading_enabled and self.settings.enable_live_trading),
        }

    def validate_ticket_independently(self, ticket: dict[str, Any]) -> None:
        required_fields = (
            "proposal_uid",
            "symbol",
            "side",
            "order_type",
            "entry_price",
            "stop_loss",
            "take_profit",
            "quantity",
            "effective_leverage",
            "risk_amount_usd",
            "banker_approved",
        )
        for field in required_fields:
            if field not in ticket or ticket[field] is None:
                raise ExecutionSecurityError(f"SNIPER rejected ticket: missing required field '{field}'.")
        if not ticket.get("banker_approved"):
            raise ExecutionSecurityError("SNIPER rejected ticket: not approved by BANKER.")

        side = str(ticket["side"]).upper()
        entry = float(ticket["entry_price"])
        sl = float(ticket["stop_loss"])
        tp = float(ticket["take_profit"])
        qty = float(ticket["quantity"])
        lev = float(ticket["effective_leverage"])

        if qty <= 0 or entry <= 0 or sl <= 0 or tp <= 0:
            raise ExecutionSecurityError("SNIPER rejected ticket: non-positive price or quantity.")
        if side == "LONG" and not (sl < entry < tp):
            raise ExecutionSecurityError("SNIPER rejected ticket: invalid LONG SL/entry/TP ordering.")
        if side == "SHORT" and not (tp < entry < sl):
            raise ExecutionSecurityError("SNIPER rejected ticket: invalid SHORT TP/entry/SL ordering.")
        if lev > self.settings.max_leverage + 1e-6:
            raise ExecutionSecurityError(
                f"SNIPER rejected ticket: leverage {lev}x exceeds hard limit {self.settings.max_leverage}x."
            )

    def _verify_live_gates(self, ctrl: SystemControl) -> None:
        if not self.settings.enable_live_trading:
            raise ExecutionSecurityError("LIVE execution blocked: ENABLE_LIVE_TRADING is false.")
        if not ctrl.live_trading_enabled:
            raise ExecutionSecurityError("LIVE execution blocked: owner has not activated live mode in SystemControl.")
        if self.settings.live_trading_owner_confirmation != "I_UNDERSTAND_LIVE_RISK":
            raise ExecutionSecurityError(
                "LIVE execution blocked: LIVE_TRADING_OWNER_CONFIRMATION is not explicitly confirmed."
            )
        eligibility = self.paper_engine.get_live_eligibility_status()
        if not eligibility["eligible_for_live_review"]:
            raise ExecutionSecurityError(
                f"LIVE execution blocked: paper observation/sample requirements not met "
                f"({eligibility['observation_days_elapsed']}/{eligibility['required_observation_days']} days, "
                f"{eligibility['paper_trades_completed']}/{eligibility['required_paper_trades']} trades)."
            )

    def execute_ticket(self, ticket: dict[str, Any], live_market_price: float) -> dict[str, Any]:
        ctrl, _ = self.paper_engine.ensure_initialized()
        if ctrl.kill_switch_active:
            raise ExecutionSecurityError("SNIPER blocked: Emergency kill switch is ACTIVE.")
        if ctrl.drawdown_lockout or ctrl.daily_loss_lockout or ctrl.weekly_loss_lockout:
            raise ExecutionSecurityError("SNIPER blocked: Risk lockout is active and requires owner intervention.")

        self.validate_ticket_independently(ticket)
        mode = ctrl.trading_mode.upper()

        if mode == "PAPER":
            return self.paper_engine.execute_paper_ticket(ticket, market_price=live_market_price)

        if mode == "LIVE":
            self._verify_live_gates(ctrl)
            return self._submit_hyperliquid_order(ticket, is_testnet=False)

        if mode == "TESTNET":
            return self._submit_hyperliquid_order(ticket, is_testnet=True)

        raise ExecutionSecurityError(f"Unsupported trading mode: {mode}")

    def _get_hyperliquid_exchange(self, is_testnet: bool):
        """
        Lazily initialize Hyperliquid SDK Exchange with isolated API wallet key.
        Private key never leaves this method.
        """
        private_key = self.settings.hyperliquid_api_wallet_private_key.get_secret_value()
        account_address = self.settings.hyperliquid_account_address
        if not private_key or not account_address:
            raise ExecutionSecurityError(
                "Hyperliquid API wallet private key and account address must be configured for Testnet/Live execution."
            )
        from eth_account import Account
        from hyperliquid.exchange import Exchange
        from hyperliquid.utils import constants

        wallet = Account.from_key(private_key)
        base_url = constants.TESTNET_API_URL if is_testnet else constants.MAINNET_API_URL
        return Exchange(wallet=wallet, base_url=base_url, account_address=account_address)

    def _submit_hyperliquid_order(self, ticket: dict[str, Any], is_testnet: bool) -> dict[str, Any]:
        mode = "TESTNET" if is_testnet else "LIVE"
        symbol = ticket["symbol"]
        side = ticket["side"].upper()
        is_buy = side == "LONG"
        qty = float(ticket["quantity"])
        entry_px = float(ticket["entry_price"])
        sl_px = float(ticket["stop_loss"])
        tp_px = float(ticket["take_profit"])
        order_type = str(ticket.get("order_type", "LIMIT")).upper()

        exchange = self._get_hyperliquid_exchange(is_testnet=is_testnet)
        try:
            # Set conservative isolated leverage explicitly
            target_lev = max(1, int(round(float(ticket["effective_leverage"]))))
            exchange.update_leverage(target_lev, symbol, is_cross=False)

            if order_type == "MARKET":
                res = exchange.market_open(symbol, is_buy, qty, slippage=self.settings.max_slippage_pct / 100.0)
            else:
                res = exchange.order(symbol, is_buy, qty, entry_px, {"limit": {"tif": "Gtc"}})

            # Attach reduce-only stop-loss and take-profit trigger orders
            sl_res = exchange.order(
                symbol,
                not is_buy,
                qty,
                sl_px,
                {"trigger": {"triggerPx": sl_px, "isMarket": True, "tpsl": "sl"}},
                reduce_only=True,
            )
            tp_res = exchange.order(
                symbol,
                not is_buy,
                qty,
                tp_px,
                {"trigger": {"triggerPx": tp_px, "isMarket": True, "tpsl": "tp"}},
                reduce_only=True,
            )

            order = OrderRecord(
                proposal_uid=ticket.get("proposal_uid"),
                mode=mode,
                symbol=symbol,
                side=side,
                order_type=order_type,
                quantity=qty,
                price=entry_px,
                stop_loss=sl_px,
                take_profit=tp_px,
                status="OPEN",
                exchange_order_id=str(res.get("response", {}).get("data", {}).get("statuses", [{}])[0]),
            )
            self.db.add(order)
            self.db.commit()
            self.db.refresh(order)

            self.scribe.record_event(
                event_type=f"{mode}_ORDER_SUBMITTED",
                actor="SNIPER",
                proposal_uid=ticket.get("proposal_uid"),
                symbol=symbol,
                summary=f"Submitted {mode} {order_type} {side} {qty} {symbol} @ {entry_px} with SL={sl_px}, TP={tp_px}.",
                payload={"order_uid": order.order_uid, "entry_response": res, "sl_response": sl_res, "tp_response": tp_res},
            )
            return {
                "order_uid": order.order_uid,
                "mode": mode,
                "status": "OPEN",
                "exchange_response": res,
            }
        except Exception as exc:
            self.scribe.record_event(
                event_type=f"{mode}_ORDER_FAILED",
                actor="SNIPER",
                severity="CRITICAL",
                proposal_uid=ticket.get("proposal_uid"),
                symbol=symbol,
                summary=f"{mode} order submission failed for {symbol}: {exc}",
            )
            raise

    def cancel_exchange_order(self, symbol: str, oid: int, is_testnet: bool = True) -> dict[str, Any]:
        exchange = self._get_hyperliquid_exchange(is_testnet=is_testnet)
        res = exchange.cancel(symbol, oid)
        self.scribe.record_event(
            event_type="ORDER_CANCELLED",
            actor="SNIPER",
            symbol=symbol,
            summary=f"Cancelled exchange order {oid} on {symbol} (testnet={is_testnet}).",
            payload={"response": res},
        )
        return {"cancelled": True, "response": res}

    def reconcile_positions(self, is_testnet: bool = True) -> dict[str, Any]:
        """Reconcile exchange positions & open orders against local records."""
        account_address = self.settings.hyperliquid_account_address
        if not account_address:
            return {"reconciled": False, "reason": "HYPERLIQUID_ACCOUNT_ADDRESS not configured."}
        from hyperliquid.info import Info
        from hyperliquid.utils import constants

        base_url = constants.TESTNET_API_URL if is_testnet else constants.MAINNET_API_URL
        info = Info(base_url=base_url, skip_ws=True)
        user_state = info.user_state(account_address)
        open_orders = info.open_orders(account_address)
        exchange_positions = [
            p["position"]
            for p in user_state.get("assetPositions", [])
            if float(p.get("position", {}).get("szi", 0)) != 0
        ]
        self.scribe.record_event(
            event_type="POSITION_RECONCILIATION",
            actor="SNIPER",
            summary=f"Reconciled {len(exchange_positions)} exchange positions and {len(open_orders)} open orders.",
            payload={"testnet": is_testnet, "exchange_positions_count": len(exchange_positions), "open_orders_count": len(open_orders)},
        )
        return {
            "reconciled": True,
            "testnet": is_testnet,
            "exchange_positions": exchange_positions,
            "open_orders": open_orders,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
