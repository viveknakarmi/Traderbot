from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Any, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.agents.scribe import ScribeAgent
from app.core.config import Settings, get_settings
from app.models.domain import (
    AccountState,
    OrderRecord,
    PositionRecord,
    RiskEvent,
    SystemControl,
)
from app.risk.engine import estimate_liquidation_price


STREAM_A = "stream_a_rules"
STREAM_B = "stream_b_ai"


class PaperTradingEngine:
    """
    Simulated paper trading engine driven by real Hyperliquid market prices.
    NEVER sends real orders to any exchange.
    """

    def __init__(self, db: Session, settings: Optional[Settings] = None, stream: str = STREAM_A):
        self.db = db
        self.settings = settings or get_settings()
        self.scribe = ScribeAgent(db)
        self.stream = stream

    def _initial_equity(self) -> float:
        if self.stream == STREAM_B:
            return float(self.settings.stream_b_initial_equity)
        return float(self.settings.paper_initial_equity)

    def ensure_initialized(self) -> tuple[SystemControl, AccountState]:
        ctrl = self.db.execute(select(SystemControl).where(SystemControl.id == 1)).scalar_one_or_none()
        if ctrl is None:
            ctrl = SystemControl(
                id=1,
                trading_mode="PAPER",
                kill_switch_active=False,
                drawdown_lockout=False,
                daily_loss_lockout=False,
                weekly_loss_lockout=False,
                live_trading_enabled=False,
            )
            self.db.add(ctrl)
            self.db.commit()
            self.db.refresh(ctrl)

        latest_acct = (
            self.db.execute(
                select(AccountState)
                .where(AccountState.mode == "PAPER", AccountState.research_stream == self.stream)
                .order_by(desc(AccountState.recorded_at))
                .limit(1)
            )
            .scalars()
            .first()
        )
        if latest_acct is None:
            init_eq = self._initial_equity()
            latest_acct = AccountState(
                mode="PAPER",
                research_stream=self.stream,
                equity=init_eq,
                available_balance=init_eq,
                margin_used=0.0,
                realised_pnl=0.0,
                unrealised_pnl=0.0,
                peak_equity=init_eq,
                drawdown_pct=0.0,
                daily_pnl_pct=0.0,
                weekly_pnl_pct=0.0,
                open_positions_count=0,
                total_open_risk_pct=0.0,
            )
            self.db.add(latest_acct)
            self.db.commit()
            self.db.refresh(latest_acct)
        return ctrl, latest_acct

    def get_open_positions(self, mode: str = "PAPER") -> list[PositionRecord]:
        return list(
            self.db.execute(
                select(PositionRecord)
                .where(
                    PositionRecord.mode == mode,
                    PositionRecord.status == "OPEN",
                    PositionRecord.research_stream == self.stream,
                )
                .order_by(PositionRecord.opened_at.asc())
            )
            .scalars()
            .all()
        )

    def execute_paper_ticket(self, ticket: dict[str, Any], market_price: float) -> dict[str, Any]:
        """Simulate fill of a validated BANKER trade ticket in PAPER mode."""
        _, acct = self.ensure_initialized()

        symbol = ticket["symbol"]
        side = ticket["side"].upper()
        order_type = ticket.get("order_type", "LIMIT").upper()
        ticket_entry = float(ticket["entry_price"])
        planned_entry = float(ticket.get("planned_entry_price") or ticket_entry)
        quantity = float(ticket["quantity"])
        stop_loss = float(ticket["stop_loss"])
        take_profit = float(ticket["take_profit"])
        leverage = float(ticket["effective_leverage"])
        planned_risk_usd = float(ticket.get("planned_risk_usd") or ticket["risk_amount_usd"])
        proposal_uid = ticket.get("proposal_uid")
        strategy_name = ticket.get("strategy_name", "")

        slippage_bps = self.settings.paper_default_slippage_bps if order_type == "MARKET" else self.settings.paper_default_slippage_bps * 0.35
        fee_bps = self.settings.paper_default_taker_fee_bps if order_type == "MARKET" else self.settings.paper_default_maker_fee_bps

        slip_mult = 1.0 + (slippage_bps / 10000.0) if side == "LONG" else 1.0 - (slippage_bps / 10000.0)
        fill_price = round(market_price * slip_mult, 6)

        # Priority 3: Fill-price & stop-loss integrity validation (never silently execute invalid/drifted fills)
        if fill_price <= 0 or ticket_entry <= 0:
            raise ValueError("Paper execution rejected: non-positive fill or ticket entry price.")

        drift_pct = abs(fill_price - ticket_entry) / ticket_entry * 100.0
        if drift_pct > self.settings.max_slippage_pct + 1e-6:
            raise ValueError(
                f"Paper execution rejected: fill price {fill_price} drifted {drift_pct:.3f}% from ticket entry "
                f"{ticket_entry} (max allowed {self.settings.max_slippage_pct:.2f}%)."
            )

        if (side == "LONG" and not (stop_loss < fill_price < take_profit)) or (
            side == "SHORT" and not (take_profit < fill_price < stop_loss)
        ):
            raise ValueError(
                f"Paper execution rejected: fill price {fill_price} violates {side} SL ({stop_loss}) / TP ({take_profit}) hierarchy."
            )

        actual_stop_dist = abs(fill_price - stop_loss)
        actual_stop_dist_pct = (actual_stop_dist / fill_price) * 100.0
        if actual_stop_dist_pct < 0.05:
            raise ValueError(
                f"Paper execution rejected: actual stop distance after fill ({actual_stop_dist_pct:.4f}%) is below 0.05% minimum."
            )

        actual_risk_usd = actual_stop_dist * quantity
        hard_cap_usd = acct.equity * (self.settings.risk_per_trade_pct / 100.0) * 1.05
        # Never allow fill drift to inflate actual risk beyond BANKER's planned risk (+10% tolerance)
        # or beyond the hard risk_per_trade_pct cap when planned risk was within policy.
        if planned_risk_usd > 0 and actual_risk_usd > planned_risk_usd * 1.10:
            raise ValueError(
                f"Paper execution rejected: actual fill risk (${actual_risk_usd:.4f}) exceeds planned risk "
                f"(${planned_risk_usd:.4f}) by >10%."
            )
        if planned_risk_usd <= hard_cap_usd and actual_risk_usd > hard_cap_usd:
            raise ValueError(
                f"Paper execution rejected: actual fill risk (${actual_risk_usd:.4f}) exceeds hard cap "
                f"(${hard_cap_usd:.4f})."
            )

        actual_slippage_bps = ((fill_price - planned_entry) / planned_entry * 10000.0) * (1.0 if side == "LONG" else -1.0)
        notional = fill_price * quantity
        margin_usd = notional / max(leverage, 1.0)
        fee_usd = notional * (fee_bps / 10000.0)
        liq_price = estimate_liquidation_price(fill_price, side, leverage)
        now_utc = datetime.now(timezone.utc)

        order = OrderRecord(
            proposal_uid=proposal_uid,
            mode="PAPER",
            research_stream=self.stream,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity,
            price=ticket_entry,
            stop_loss=stop_loss,
            take_profit=take_profit,
            status="FILLED",
            exchange_order_id=f"paper_{int(now_utc.timestamp() * 1000)}",
            filled_quantity=quantity,
            avg_fill_price=fill_price,
            fee_usd=round(fee_usd, 6),
            slippage_bps=round(actual_slippage_bps, 3),
        )
        self.db.add(order)

        pos = PositionRecord(
            proposal_uid=proposal_uid,
            mode="PAPER",
            research_stream=self.stream,
            symbol=symbol,
            side=side,
            strategy_name=strategy_name,
            quantity=quantity,
            planned_entry_price=planned_entry,
            entry_price=fill_price,
            current_price=fill_price,
            notional_usd=round(notional, 4),
            margin_usd=round(margin_usd, 4),
            leverage=round(leverage, 3),
            stop_loss=stop_loss,
            take_profit=take_profit,
            liquidation_price=liq_price,
            planned_risk_usd=round(planned_risk_usd, 4),
            risk_usd=round(actual_risk_usd, 4),
            actual_stop_distance_pct=round(actual_stop_dist_pct, 4),
            entry_slippage_bps=round(actual_slippage_bps, 3),
            last_funding_at=now_utc,
            unrealised_pnl=0.0,
            realised_pnl=round(-fee_usd, 6),
            fees_paid=round(fee_usd, 6),
            status="OPEN",
        )
        self.db.add(pos)
        self.db.commit()
        self.db.refresh(order)
        self.db.refresh(pos)

        self.scribe.record_event(
            event_type="PAPER_ORDER_FILLED",
            actor="SNIPER",
            proposal_uid=proposal_uid,
            symbol=symbol,
            summary=f"Paper {side} {quantity} {symbol} @ {fill_price} (SL={stop_loss}, TP={take_profit}, fee=${fee_usd:.4f}).",
            payload={
                "order_uid": order.order_uid,
                "position_uid": pos.position_uid,
                "fill_price": fill_price,
                "notional_usd": round(notional, 4),
                "margin_usd": round(margin_usd, 4),
                "leverage": leverage,
                "fee_usd": round(fee_usd, 6),
            },
        )
        self.mark_to_market({symbol: market_price})
        return {
            "order_uid": order.order_uid,
            "position_uid": pos.position_uid,
            "mode": "PAPER",
            "status": "FILLED",
            "fill_price": fill_price,
            "quantity": quantity,
            "fee_usd": round(fee_usd, 6),
            "slippage_bps": round(slippage_bps, 3),
        }

    def mark_to_market(
        self,
        prices: dict[str, float],
        funding_rates: Optional[dict[str, float]] = None,
        now_override: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """
        Update all open paper positions with live market prices, track MFE/MAE observability,
        accrue hourly Hyperliquid perpetual funding when rates are available, trigger SL/TP,
        and enforce drawdown lockouts.
        """
        ctrl, prev_acct = self.ensure_initialized()
        open_positions = self.get_open_positions("PAPER")
        closed_now: list[dict[str, Any]] = []
        now_utc = now_override or datetime.now(timezone.utc)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        for pos in open_positions:
            px = prices.get(pos.symbol)
            if px is None or px <= 0:
                continue
            pos.current_price = px
            direction = 1.0 if pos.side == "LONG" else -1.0
            unr_pnl = round((px - pos.entry_price) * pos.quantity * direction, 4)
            pos.unrealised_pnl = unr_pnl

            # Priority 6: MFE / MAE observability (data collection only; zero exit-logic changes)
            excursion_pct = ((px - pos.entry_price) / pos.entry_price) * 100.0 * direction if pos.entry_price > 0 else 0.0
            risk_denom = pos.risk_usd if (pos.risk_usd and pos.risk_usd > 0) else 0.0
            excursion_r = (unr_pnl / risk_denom) if risk_denom > 0 else 0.0

            if (unr_pnl > (pos.mfe_usd or 0.0) or pos.mfe_at is None) and unr_pnl >= (pos.mfe_usd or 0.0):
                pos.mfe_usd = round(unr_pnl, 4)
                pos.mfe_pct = round(excursion_pct, 4)
                pos.mfe_r = round(excursion_r, 4)
                pos.mfe_at = now_utc
            if (unr_pnl < (pos.mae_usd or 0.0) or pos.mae_at is None) and unr_pnl <= (pos.mae_usd or 0.0):
                pos.mae_usd = round(unr_pnl, 4)
                pos.mae_pct = round(excursion_pct, 4)
                pos.mae_r = round(excursion_r, 4)
                pos.mae_at = now_utc

            # Priority 7: Paper perpetual funding accrual (Hyperliquid settles hourly; rate > 0 => LONG pays SHORT)
            if funding_rates and pos.symbol in funding_rates:
                rate = funding_rates[pos.symbol]
                if rate is not None and math.isfinite(rate):
                    ref_ts = pos.last_funding_at or pos.opened_at
                    if ref_ts.tzinfo is None:
                        ref_ts = ref_ts.replace(tzinfo=timezone.utc)
                    elapsed_hours = (now_utc - ref_ts).total_seconds() / 3600.0
                    if elapsed_hours >= 1.0:
                        whole_hours = min(24, int(elapsed_hours))
                        # Positive funding_delta = cost paid; negative = funding credit received
                        funding_delta = round((px * pos.quantity) * rate * whole_hours * direction, 6)
                        pos.funding_paid = round((pos.funding_paid or 0.0) + funding_delta, 6)
                        pos.realised_pnl = round((pos.realised_pnl or 0.0) - funding_delta, 6)
                        pos.last_funding_at = ref_ts + timedelta(hours=whole_hours)
                        self.scribe.record_event(
                            event_type="PAPER_FUNDING_ACCRUED",
                            actor="PAPER_ENGINE",
                            proposal_uid=pos.proposal_uid,
                            symbol=pos.symbol,
                            summary=(
                                f"Accrued {whole_hours}h funding on {pos.side} {pos.symbol} "
                                f"(rate={rate * 100:.4f}%/h): {'paid' if funding_delta >= 0 else 'received'} "
                                f"${abs(funding_delta):.6f}."
                            ),
                            payload={
                                "position_uid": pos.position_uid,
                                "hours": whole_hours,
                                "funding_rate_hourly": rate,
                                "funding_delta_usd": funding_delta,
                                "cumulative_funding_paid": pos.funding_paid,
                            },
                            commit=False,
                        )

            # Check Stop-Loss / Take-Profit triggers
            hit_sl = (pos.side == "LONG" and px <= pos.stop_loss) or (pos.side == "SHORT" and px >= pos.stop_loss)
            hit_tp = (pos.side == "LONG" and px >= pos.take_profit) or (pos.side == "SHORT" and px <= pos.take_profit)

            if hit_sl or hit_tp:
                reason = "STOP_LOSS" if hit_sl else "TAKE_PROFIT"
                exit_px = pos.stop_loss if hit_sl else pos.take_profit
                closed_now.append(self.close_position(pos.position_uid, exit_price=exit_px, reason=reason, commit=False))

        self.db.commit()
        acct = self._recompute_account_state(ctrl, prev_acct)
        return {
            "equity": acct.equity,
            "available_balance": acct.available_balance,
            "unrealised_pnl": acct.unrealised_pnl,
            "realised_pnl": acct.realised_pnl,
            "drawdown_pct": acct.drawdown_pct,
            "closed_positions": closed_now,
        }

    def close_position(
        self,
        position_uid: str,
        exit_price: float,
        reason: str = "MANUAL_CLOSE",
        commit: bool = True,
    ) -> dict[str, Any]:
        pos = self.db.execute(
            select(PositionRecord).where(PositionRecord.position_uid == position_uid)
        ).scalar_one_or_none()
        if pos is None or pos.status != "OPEN":
            raise ValueError(f"Open position '{position_uid}' not found.")

        direction = 1.0 if pos.side == "LONG" else -1.0
        exit_notional = exit_price * pos.quantity
        exit_fee = exit_notional * (self.settings.paper_default_taker_fee_bps / 10000.0)
        gross_pnl = (exit_price - pos.entry_price) * pos.quantity * direction
        net_realised = gross_pnl - pos.fees_paid - exit_fee - pos.funding_paid

        pos.current_price = exit_price
        pos.unrealised_pnl = 0.0
        pos.fees_paid = round(pos.fees_paid + exit_fee, 6)
        pos.realised_pnl = round(net_realised, 6)
        pos.status = "CLOSED"
        pos.close_reason = reason
        pos.closed_at = datetime.now(timezone.utc)

        self.scribe.record_event(
            event_type="POSITION_CLOSED",
            actor="SNIPER",
            proposal_uid=pos.proposal_uid,
            symbol=pos.symbol,
            summary=f"Closed {pos.side} {pos.symbol} @ {exit_price} ({reason}) | Net PnL: ${net_realised:.4f}",
            payload={
                "position_uid": pos.position_uid,
                "exit_price": exit_price,
                "reason": reason,
                "gross_pnl": round(gross_pnl, 4),
                "net_realised_pnl": round(net_realised, 4),
                "total_fees": pos.fees_paid,
            },
            commit=False,
        )
        if commit:
            self.db.commit()
            ctrl, prev_acct = self.ensure_initialized()
            self._recompute_account_state(ctrl, prev_acct)

        return {
            "position_uid": pos.position_uid,
            "symbol": pos.symbol,
            "exit_price": exit_price,
            "reason": reason,
            "net_realised_pnl": round(net_realised, 4),
        }

    def _recompute_account_state(self, ctrl: SystemControl, prev_acct: AccountState) -> AccountState:
        all_positions = list(
            self.db.execute(select(PositionRecord).where(
                    PositionRecord.mode == "PAPER", PositionRecord.research_stream == self.stream
                )
            )
            .scalars()
            .all()
        )
        open_pos = [p for p in all_positions if p.status == "OPEN"]
        closed_pos = [p for p in all_positions if p.status == "CLOSED"]

        init_eq = self._initial_equity()
        realised_closed = sum(p.realised_pnl for p in closed_pos)
        open_fees = sum(p.fees_paid for p in open_pos)
        open_funding = sum(p.funding_paid for p in open_pos)
        unrealised = sum(p.unrealised_pnl for p in open_pos)
        margin_used = sum(p.margin_usd for p in open_pos)
        total_open_risk_usd = sum(p.risk_usd for p in open_pos)

        equity = init_eq + realised_closed - open_fees - open_funding + unrealised
        available_balance = max(0.0, equity - margin_used)
        peak_equity = max(prev_acct.peak_equity, equity, init_eq)
        drawdown_pct = ((peak_equity - equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0

        now = datetime.now(timezone.utc)
        day_ago = now - timedelta(days=1)
        week_ago = now - timedelta(days=7)

        day_ref = (
            self.db.execute(
                select(AccountState)
                .where(
                    AccountState.mode == "PAPER",
                    AccountState.research_stream == self.stream,
                    AccountState.recorded_at <= day_ago,
                )
                .order_by(desc(AccountState.recorded_at))
                .limit(1)
            )
            .scalars()
            .first()
        )
        week_ref = (
            self.db.execute(
                select(AccountState)
                .where(
                    AccountState.mode == "PAPER",
                    AccountState.research_stream == self.stream,
                    AccountState.recorded_at <= week_ago,
                )
                .order_by(desc(AccountState.recorded_at))
                .limit(1)
            )
            .scalars()
            .first()
        )
        day_base = day_ref.equity if day_ref else init_eq
        week_base = week_ref.equity if week_ref else init_eq
        daily_pnl_pct = ((equity - day_base) / day_base * 100.0) if day_base > 0 else 0.0
        weekly_pnl_pct = ((equity - week_base) / week_base * 100.0) if week_base > 0 else 0.0
        total_open_risk_pct = (total_open_risk_usd / equity * 100.0) if equity > 0 else 0.0

        # Deterministic lockout triggers on breach (global SystemControl flags belong to Stream A only;
        # Stream B enforces its own limits from its isolated ledger so neither stream can lock the other).
        is_control_stream = self.stream == STREAM_A
        if is_control_stream and drawdown_pct >= self.settings.max_drawdown_pct and not ctrl.drawdown_lockout:
            ctrl.drawdown_lockout = True
            self.db.add(
                RiskEvent(
                    event_type="MAX_DRAWDOWN_BREACH",
                    severity="CRITICAL",
                    metric_name="drawdown_pct",
                    metric_value=round(drawdown_pct, 4),
                    threshold_value=self.settings.max_drawdown_pct,
                    action_taken="DRAWDOWN_LOCKOUT_ACTIVATED",
                    requires_owner_reset=True,
                    details_json={"equity": round(equity, 2), "peak_equity": round(peak_equity, 2)},
                )
            )
            self.scribe.record_event(
                event_type="RISK_BREACH",
                actor="RISK_ENGINE",
                severity="CRITICAL",
                summary=f"Drawdown lockout triggered: {drawdown_pct:.2f}% >= {self.settings.max_drawdown_pct:.2f}%.",
                commit=False,
            )
        if is_control_stream and daily_pnl_pct <= -self.settings.max_daily_loss_pct and not ctrl.daily_loss_lockout:
            ctrl.daily_loss_lockout = True
            self.db.add(
                RiskEvent(
                    event_type="DAILY_LOSS_BREACH",
                    severity="CRITICAL",
                    metric_name="daily_pnl_pct",
                    metric_value=round(daily_pnl_pct, 4),
                    threshold_value=-self.settings.max_daily_loss_pct,
                    action_taken="DAILY_LOSS_LOCKOUT_ACTIVATED",
                    requires_owner_reset=True,
                )
            )
        if is_control_stream and weekly_pnl_pct <= -self.settings.max_weekly_loss_pct and not ctrl.weekly_loss_lockout:
            ctrl.weekly_loss_lockout = True
            self.db.add(
                RiskEvent(
                    event_type="WEEKLY_LOSS_BREACH",
                    severity="CRITICAL",
                    metric_name="weekly_pnl_pct",
                    metric_value=round(weekly_pnl_pct, 4),
                    threshold_value=-self.settings.max_weekly_loss_pct,
                    action_taken="WEEKLY_LOSS_LOCKOUT_ACTIVATED",
                    requires_owner_reset=True,
                )
            )

        new_state = AccountState(
            mode="PAPER",
            research_stream=self.stream,
            equity=round(equity, 4),
            available_balance=round(available_balance, 4),
            margin_used=round(margin_used, 4),
            realised_pnl=round(realised_closed - open_fees - open_funding, 4),
            unrealised_pnl=round(unrealised, 4),
            peak_equity=round(peak_equity, 4),
            drawdown_pct=round(drawdown_pct, 4),
            daily_pnl_pct=round(daily_pnl_pct, 4),
            weekly_pnl_pct=round(weekly_pnl_pct, 4),
            open_positions_count=len(open_pos),
            total_open_risk_pct=round(total_open_risk_pct, 4),
        )
        self.db.add(new_state)
        self.db.commit()
        self.db.refresh(new_state)
        return new_state

    def get_live_eligibility_status(self) -> dict[str, Any]:
        ctrl, _ = self.ensure_initialized()
        obs_start = ctrl.observation_started_at
        if obs_start.tzinfo is None:
            obs_start = obs_start.replace(tzinfo=timezone.utc)
        obs_days = (datetime.now(timezone.utc) - obs_start).total_seconds() / 86400.0
        closed_paper_trades = (
            self.db.execute(
                select(PositionRecord).where(
                    PositionRecord.mode == "PAPER",
                    PositionRecord.status == "CLOSED",
                    PositionRecord.research_stream == STREAM_A,
                )
            )
            .scalars()
            .all()
        )
        trade_count = len(closed_paper_trades)
        meets_days = obs_days >= self.settings.paper_min_observation_days
        meets_trades = trade_count >= self.settings.paper_min_trade_sample
        return {
            "observation_days_elapsed": round(obs_days, 2),
            "required_observation_days": self.settings.paper_min_observation_days,
            "paper_trades_completed": trade_count,
            "required_paper_trades": self.settings.paper_min_trade_sample,
            "eligible_for_live_review": meets_days and meets_trades,
            "note": "A profitable paper period does NOT prove a profitable live strategy.",
        }
