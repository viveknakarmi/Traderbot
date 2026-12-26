from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Optional

from app.core.config import Settings, get_settings


# Conservative static correlation groups so correlated bets cannot silently stack risk
CORRELATION_GROUPS: dict[str, str] = {
    "BTC": "CRYPTO_MAJOR",
    "ETH": "CRYPTO_MAJOR",
    "SOL": "CRYPTO_MAJOR",
    "HYPE": "CRYPTO_ALT",
    "XRP": "CRYPTO_ALT",
    "SUI": "CRYPTO_ALT",
    "AVAX": "CRYPTO_ALT",
    "LINK": "CRYPTO_ALT",
    "DOGE": "CRYPTO_ALT",
    "ARB": "CRYPTO_ALT",
    "NVDA": "US_TECH_EQUITY",
    "AAPL": "US_TECH_EQUITY",
    "TSLA": "US_TECH_EQUITY",
    "MSFT": "US_TECH_EQUITY",
    "AMD": "US_TECH_EQUITY",
    "AMZN": "US_TECH_EQUITY",
    "META": "US_TECH_EQUITY",
    "GOOGL": "US_TECH_EQUITY",
    "GOOG": "US_TECH_EQUITY",
    "PLTR": "US_TECH_EQUITY",
    "NFLX": "US_TECH_EQUITY",
    "TSM": "US_TECH_EQUITY",
    "ORCL": "US_TECH_EQUITY",
    "INTC": "US_TECH_EQUITY",
    "XYZ100": "US_TECH_EQUITY",
    "SPY": "US_TECH_EQUITY",
    "QQQ": "US_TECH_EQUITY",
    "COIN": "CRYPTO_EQUITY",
    "MSTR": "CRYPTO_EQUITY",
    "HOOD": "CRYPTO_EQUITY",
    "PAXG": "GOLD",
    "XAU": "GOLD",
    "GOLD": "GOLD",
    "XAUT": "GOLD",
    "GLD": "GOLD",
    "SILVER": "GOLD",
    "CL": "COMMODITIES",
    "NATGAS": "COMMODITIES",
    "COPPER": "COMMODITIES",
    "URANIUM": "COMMODITIES",
}


def get_correlation_group(symbol: str) -> str:
    """Resolve correlation group for both primary ('BTC') and HIP-3 ('xyz:NVDA') symbols."""
    upper = symbol.upper().strip()
    base = upper.split(":", 1)[1].strip() if ":" in upper else upper
    return CORRELATION_GROUPS.get(base, base)


@dataclass
class PositionSizingResult:
    approved: bool
    reason: str
    risk_amount_usd: float = 0.0
    stop_distance: float = 0.0
    stop_distance_pct: float = 0.0
    quantity: float = 0.0
    notional_usd: float = 0.0
    margin_required_usd: float = 0.0
    effective_leverage: float = 0.0
    estimated_fee_usd: float = 0.0
    estimated_slippage_usd: float = 0.0
    max_loss_usd: float = 0.0
    liquidation_price: Optional[float] = None
    liquidation_distance_pct: Optional[float] = None


@dataclass
class RiskCheckResult:
    approved: bool
    reasons: list[str] = field(default_factory=list)
    breach_type: Optional[str] = None
    requires_lockout: bool = False
    metrics: dict[str, Any] = field(default_factory=dict)


def round_to_decimals(value: float, decimals: int) -> float:
    factor = 10.0 ** decimals
    return math.floor(value * factor) / factor


def estimate_liquidation_price(entry_price: float, side: str, leverage: float, maintenance_margin_rate: float = 0.005) -> float:
    """
    Conservative isolated-margin liquidation estimate.
    Never returns negative prices.
    """
    if leverage <= 0 or entry_price <= 0:
        return 0.0
    inv_lev = 1.0 / max(leverage, 0.01)
    if side.upper() == "LONG":
        liq = entry_price * (1.0 - inv_lev + maintenance_margin_rate)
        return max(0.0, round(liq, 6))
    else:
        liq = entry_price * (1.0 + inv_lev - maintenance_margin_rate)
        return max(0.0, round(liq, 6))


class DeterministicRiskEngine:
    """
    Hard, deterministic risk management and position sizing engine.
    Implemented purely in code — AI agents CANNOT override or weaken these rules.
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()

    def calculate_position_size(
        self,
        account_equity: float,
        available_balance: float,
        entry_price: float,
        stop_loss: float,
        side: str,
        sz_decimals: int = 4,
        min_order_size: float = 0.001,
        instrument_max_leverage: float = 2.0,
        risk_pct_override: Optional[float] = None,
        taker_fee_bps: Optional[float] = None,
        slippage_bps: Optional[float] = None,
    ) -> PositionSizingResult:
        """
        Risk-based position sizing:
          Risk Amount = Account Equity * Risk Percentage
          Raw Size = Risk Amount / Stop Distance
        Then adjusted for precision, fees, slippage, instrument/system max leverage,
        max exposure per instrument, and available margin.
        Never uses entire account balance * leverage.
        """
        side_u = side.upper()
        if account_equity <= 0 or available_balance <= 0:
            return PositionSizingResult(approved=False, reason="Account equity or available balance is non-positive.")
        if entry_price <= 0 or stop_loss <= 0:
            return PositionSizingResult(approved=False, reason="Entry price and stop-loss must be strictly positive.")
        if side_u not in ("LONG", "SHORT"):
            return PositionSizingResult(approved=False, reason=f"Invalid side '{side}'. Must be LONG or SHORT.")

        # Validate stop-loss placement
        if side_u == "LONG" and stop_loss >= entry_price:
            return PositionSizingResult(approved=False, reason="LONG stop-loss must be strictly below entry price.")
        if side_u == "SHORT" and stop_loss <= entry_price:
            return PositionSizingResult(approved=False, reason="SHORT stop-loss must be strictly above entry price.")

        # Risk percentage cannot exceed configured hard limit
        risk_pct = self.settings.risk_per_trade_pct
        if risk_pct_override is not None:
            risk_pct = min(risk_pct_override, self.settings.risk_per_trade_pct)
        if risk_pct <= 0:
            return PositionSizingResult(approved=False, reason="Risk per trade percentage must be positive.")

        stop_distance = abs(entry_price - stop_loss)
        stop_distance_pct = (stop_distance / entry_price) * 100.0
        if stop_distance_pct < 0.05:
            return PositionSizingResult(
                approved=False,
                reason=f"Stop distance ({stop_distance_pct:.4f}%) is too tight (< 0.05%) and vulnerable to noise.",
            )

        fee_bps = taker_fee_bps if taker_fee_bps is not None else self.settings.paper_default_taker_fee_bps
        slip_bps = slippage_bps if slippage_bps is not None else self.settings.paper_default_slippage_bps
        # Account for round-trip fees + slippage in effective stop distance so total loss <= risk_amount
        cost_rate_round_trip = (2.0 * fee_bps + slip_bps) / 10000.0
        effective_stop_distance = stop_distance + (entry_price * cost_rate_round_trip)

        risk_amount_usd = account_equity * (risk_pct / 100.0)
        raw_qty = risk_amount_usd / effective_stop_distance

        # Cap by max exposure per instrument (% of equity)
        max_notional_by_exposure = account_equity * (self.settings.max_exposure_per_instrument_pct / 100.0)
        # Cap by max system leverage & instrument leverage
        allowed_leverage = min(self.settings.max_leverage, max(1.0, instrument_max_leverage))
        # Never use entire account balance as margin (cap margin to 80% of available balance)
        max_margin_allowed = available_balance * 0.80
        max_notional_by_margin = max_margin_allowed * allowed_leverage

        capped_notional = min(raw_qty * entry_price, max_notional_by_exposure, max_notional_by_margin)
        capped_qty = capped_notional / entry_price
        qty = round_to_decimals(capped_qty, sz_decimals)

        if qty < min_order_size or qty <= 0:
            return PositionSizingResult(
                approved=False,
                reason=f"Calculated quantity ({qty}) is below instrument minimum order size ({min_order_size}).",
            )

        notional_usd = qty * entry_price
        # Margin allocated conservatively (never automatically applying high leverage)
        # Use 1x margin when available balance comfortably covers notional; otherwise up to allowed_leverage
        if notional_usd <= max_margin_allowed:
            effective_leverage = 1.0
            margin_required_usd = notional_usd
        else:
            effective_leverage = notional_usd / max_margin_allowed
            if effective_leverage > allowed_leverage + 1e-9:
                return PositionSizingResult(
                    approved=False,
                    reason=f"Required leverage ({effective_leverage:.2f}x) exceeds max allowed ({allowed_leverage:.2f}x).",
                )
            margin_required_usd = notional_usd / effective_leverage

        if margin_required_usd >= available_balance:
            return PositionSizingResult(
                approved=False,
                reason="Calculated margin would consume entire available balance (prohibited).",
            )

        estimated_fee_usd = notional_usd * (2.0 * fee_bps / 10000.0)
        estimated_slippage_usd = notional_usd * (slip_bps / 10000.0)
        max_loss_usd = (qty * stop_distance) + estimated_fee_usd + estimated_slippage_usd

        liq_price = estimate_liquidation_price(entry_price, side_u, effective_leverage)
        liq_dist_pct = abs(entry_price - liq_price) / entry_price * 100.0 if liq_price > 0 else 100.0
        if effective_leverage > 1.0 and liq_dist_pct < self.settings.min_liquidation_distance_pct:
            return PositionSizingResult(
                approved=False,
                reason=(
                    f"Liquidation distance ({liq_dist_pct:.2f}%) is below minimum safety threshold "
                    f"({self.settings.min_liquidation_distance_pct:.2f}%)."
                ),
            )

        return PositionSizingResult(
            approved=True,
            reason="Position size validated within deterministic risk limits.",
            risk_amount_usd=round(risk_amount_usd, 4),
            stop_distance=round(stop_distance, 6),
            stop_distance_pct=round(stop_distance_pct, 4),
            quantity=qty,
            notional_usd=round(notional_usd, 4),
            margin_required_usd=round(margin_required_usd, 4),
            effective_leverage=round(effective_leverage, 3),
            estimated_fee_usd=round(estimated_fee_usd, 4),
            estimated_slippage_usd=round(estimated_slippage_usd, 4),
            max_loss_usd=round(max_loss_usd, 4),
            liquidation_price=liq_price,
            liquidation_distance_pct=round(liq_dist_pct, 2),
        )

    def validate_portfolio_risk(
        self,
        *,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        account_equity: float,
        available_balance: float,
        daily_pnl_pct: float,
        weekly_pnl_pct: float,
        drawdown_pct: float,
        open_positions: list[dict[str, Any]],
        kill_switch_active: bool,
        drawdown_lockout: bool,
        daily_loss_lockout: bool,
        weekly_loss_lockout: bool,
        market_data_is_stale: bool,
        execution_healthy: bool,
        proposed_risk_usd: float,
        expected_value_usd: float,
        spread_bps: Optional[float] = None,
    ) -> RiskCheckResult:
        """
        Final deterministic portfolio risk gate.
        Any failure terminates the proposal.
        """
        reasons: list[str] = []
        breach_type: Optional[str] = None
        requires_lockout = False

        if kill_switch_active:
            reasons.append("Emergency kill switch is ACTIVE.")
            breach_type = "KILL_SWITCH"
        if not execution_healthy:
            reasons.append("Execution engine is unhealthy.")
            breach_type = breach_type or "EXECUTION_UNHEALTHY"
        if market_data_is_stale:
            reasons.append("Market data is STALE; trading on stale data is prohibited.")
            breach_type = breach_type or "STALE_DATA"
        if drawdown_lockout or drawdown_pct >= self.settings.max_drawdown_pct:
            reasons.append(
                f"Drawdown lockout active ({drawdown_pct:.2f}% >= {self.settings.max_drawdown_pct:.2f}%)."
            )
            breach_type = "MAX_DRAWDOWN_BREACH"
            requires_lockout = True
        if daily_loss_lockout or daily_pnl_pct <= -self.settings.max_daily_loss_pct:
            reasons.append(
                f"Daily loss limit breached ({daily_pnl_pct:.2f}% <= -{self.settings.max_daily_loss_pct:.2f}%)."
            )
            breach_type = breach_type or "DAILY_LOSS_BREACH"
            requires_lockout = True
        if weekly_loss_lockout or weekly_pnl_pct <= -self.settings.max_weekly_loss_pct:
            reasons.append(
                f"Weekly loss limit breached ({weekly_pnl_pct:.2f}% <= -{self.settings.max_weekly_loss_pct:.2f}%)."
            )
            breach_type = breach_type or "WEEKLY_LOSS_BREACH"
            requires_lockout = True

        # Check stop-loss / take-profit sanity
        side_u = side.upper()
        if side_u == "LONG" and not (stop_loss < entry_price < take_profit):
            reasons.append("Invalid LONG price hierarchy (must satisfy stop_loss < entry_price < take_profit).")
        elif side_u == "SHORT" and not (take_profit < entry_price < stop_loss):
            reasons.append("Invalid SHORT price hierarchy (must satisfy take_profit < entry_price < stop_loss).")

        # Expected value must be strictly positive after costs
        if expected_value_usd <= 0:
            reasons.append(f"Expected value after estimated costs is non-positive (${expected_value_usd:.4f}).")

        # Slippage / spread protection
        if spread_bps is not None and (spread_bps / 100.0) > self.settings.max_slippage_pct:
            reasons.append(
                f"Market spread ({spread_bps:.2f} bps) exceeds max slippage protection "
                f"({self.settings.max_slippage_pct * 100:.1f} bps)."
            )

        # Max concurrent positions
        if len(open_positions) >= self.settings.max_concurrent_positions:
            reasons.append(
                f"Maximum concurrent positions reached ({len(open_positions)}/{self.settings.max_concurrent_positions})."
            )

        # Duplicate position check (same symbol)
        for pos in open_positions:
            if str(pos.get("symbol", "")).upper() == symbol.upper():
                reasons.append(f"Equivalent position already exists for {symbol}.")
                break

        # Correlation group limit
        target_group = get_correlation_group(symbol)
        same_group_count = sum(
            1
            for pos in open_positions
            if get_correlation_group(str(pos.get("symbol", ""))) == target_group
        )
        if same_group_count >= self.settings.max_correlated_positions:
            reasons.append(
                f"Correlation limit reached for group '{target_group}' "
                f"({same_group_count}/{self.settings.max_correlated_positions})."
            )

        # Total open risk limit
        existing_risk_usd = sum(float(pos.get("risk_usd", 0.0)) for pos in open_positions)
        total_open_risk_pct = (
            ((existing_risk_usd + proposed_risk_usd) / account_equity) * 100.0
            if account_equity > 0
            else 100.0
        )
        if total_open_risk_pct > self.settings.max_total_open_risk_pct + 1e-6:
            reasons.append(
                f"Total open risk ({total_open_risk_pct:.3f}%) would exceed cap "
                f"({self.settings.max_total_open_risk_pct:.2f}%)."
            )

        return RiskCheckResult(
            approved=len(reasons) == 0,
            reasons=reasons,
            breach_type=breach_type,
            requires_lockout=requires_lockout,
            metrics={
                "open_positions": len(open_positions),
                "existing_risk_usd": round(existing_risk_usd, 4),
                "proposed_risk_usd": round(proposed_risk_usd, 4),
                "projected_total_open_risk_pct": round(total_open_risk_pct, 4),
                "correlation_group": target_group,
                "same_group_count": same_group_count,
                "drawdown_pct": round(drawdown_pct, 4),
                "daily_pnl_pct": round(daily_pnl_pct, 4),
                "weekly_pnl_pct": round(weekly_pnl_pct, 4),
            },
        )
