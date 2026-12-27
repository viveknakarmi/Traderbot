from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np
import pandas as pd

from app.core.config import Settings, get_settings
from app.risk.engine import DeterministicRiskEngine
from app.strategies.engine import DEFAULT_STRATEGY_PARAMS, QuantitativeStrategyEngine, candles_to_df


def _compute_metrics(
    trades: list[dict[str, Any]],
    equity_curve: list[dict[str, Any]],
    initial_equity: float,
    bars_in_market: int,
    total_bars: int,
) -> dict[str, Any]:
    final_equity = equity_curve[-1]["equity"] if equity_curve else initial_equity
    net_profit = final_equity - initial_equity
    return_pct = (net_profit / initial_equity * 100.0) if initial_equity > 0 else 0.0

    # Max drawdown
    peak = initial_equity
    max_dd = 0.0
    for pt in equity_curve:
        eq = pt["equity"]
        if eq > peak:
            peak = eq
        dd = ((peak - eq) / peak * 100.0) if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    # Bar returns for Sharpe & Sortino
    equities = [pt["equity"] for pt in equity_curve]
    if len(equities) > 2:
        rets = np.diff(equities) / np.maximum(equities[:-1], 1e-9)
        mean_ret = float(np.mean(rets))
        std_ret = float(np.std(rets, ddof=1))
        downside = rets[rets < 0]
        down_std = float(np.std(downside, ddof=1)) if len(downside) > 1 else 0.0
        ann_factor = math.sqrt(252.0 * 24.0)  # hourly annualization baseline
        sharpe = (mean_ret / std_ret * ann_factor) if std_ret > 1e-12 else 0.0
        sortino = (mean_ret / down_std * ann_factor) if down_std > 1e-12 else 0.0
    else:
        sharpe = 0.0
        sortino = 0.0

    wins = [t["net_pnl"] for t in trades if t["net_pnl"] > 0]
    losses = [t["net_pnl"] for t in trades if t["net_pnl"] <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    expectancy = (sum(t["net_pnl"] for t in trades) / len(trades)) if trades else 0.0
    avg_exposure_pct = (
        float(np.mean([t["exposure_pct"] for t in trades])) if trades else 0.0
    )
    time_in_market_pct = (bars_in_market / total_bars * 100.0) if total_bars > 0 else 0.0
    total_fees = sum(t["fees_usd"] for t in trades)
    total_funding = sum(t["funding_usd"] for t in trades)

    return {
        "initial_equity": round(initial_equity, 2),
        "final_equity": round(final_equity, 2),
        "net_profit_usd": round(net_profit, 4),
        "return_pct": round(return_pct, 3),
        "max_drawdown_pct": round(max_dd, 3),
        "sharpe_ratio": round(sharpe, 3),
        "sortino_ratio": round(sortino, 3),
        "profit_factor": round(profit_factor, 3),
        "win_rate_pct": round(win_rate, 2),
        "avg_win_usd": round(avg_win, 4),
        "avg_loss_usd": round(avg_loss, 4),
        "expectancy_usd": round(expectancy, 4),
        "num_trades": len(trades),
        "avg_exposure_pct": round(avg_exposure_pct, 2),
        "time_in_market_pct": round(time_in_market_pct, 2),
        "total_fees_usd": round(total_fees, 4),
        "total_funding_usd": round(total_funding, 4),
    }


class HistoricalBacktester:
    """
    Realistic chronological backtesting engine:
    - Zero look-ahead bias (signals on bar i execute on bar i+1 open)
    - Fees, slippage, and funding rate drag included
    - Risk-based position sizing via DeterministicRiskEngine
    - Chronological Train (50%) / Validation (25%) / Out-of-Sample Test (25%) split
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self.strategy_engine = QuantitativeStrategyEngine()
        self.risk_engine = DeterministicRiskEngine(self.settings)

    def _simulate_slice(
        self,
        df: pd.DataFrame,
        symbol: str,
        strategy_name: str,
        initial_equity: float,
        params: Optional[dict[str, Any]],
        fee_bps: float,
        slippage_bps: float,
        funding_rate_per_bar: float,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        equity = initial_equity
        position: Optional[dict[str, Any]] = None
        trades: list[dict[str, Any]] = []
        equity_curve: list[dict[str, Any]] = []
        bars_in_market = 0
        warmup = 35

        if len(df) <= warmup + 2:
            return _compute_metrics([], [], initial_equity, 0, len(df)), [], []

        for i in range(warmup, len(df) - 1):
            bar = df.iloc[i]
            ts = str(bar.get("open_time", i))

            # 1. Manage open position on current bar
            if position is not None:
                bars_in_market += 1
                direction = 1.0 if position["side"] == "LONG" else -1.0
                # Accrue funding
                bar_funding = position["notional"] * funding_rate_per_bar * direction
                position["funding_usd"] += bar_funding
                equity -= bar_funding

                # Conservative SL/TP check (if both touched in same bar, SL wins)
                hit_sl = (
                    (position["side"] == "LONG" and bar["low"] <= position["stop_loss"])
                    or (position["side"] == "SHORT" and bar["high"] >= position["stop_loss"])
                )
                hit_tp = (
                    (position["side"] == "LONG" and bar["high"] >= position["take_profit"])
                    or (position["side"] == "SHORT" and bar["low"] <= position["take_profit"])
                )

                if hit_sl or hit_tp:
                    raw_exit = position["stop_loss"] if hit_sl else position["take_profit"]
                    reason = "STOP_LOSS" if hit_sl else "TAKE_PROFIT"
                    slip_mult = (1.0 - slippage_bps / 10000.0) if position["side"] == "LONG" else (1.0 + slippage_bps / 10000.0)
                    exit_px = raw_exit * slip_mult
                    exit_fee = (exit_px * position["qty"]) * (fee_bps / 10000.0)
                    gross_pnl = (exit_px - position["entry_price"]) * position["qty"] * direction
                    total_fees = position["entry_fee"] + exit_fee
                    net_pnl = gross_pnl - total_fees - position["funding_usd"]
                    equity += gross_pnl - exit_fee

                    trades.append(
                        {
                            "symbol": symbol,
                            "side": position["side"],
                            "entry_time": position["entry_time"],
                            "exit_time": ts,
                            "entry_price": round(position["entry_price"], 6),
                            "exit_price": round(exit_px, 6),
                            "qty": position["qty"],
                            "reason": reason,
                            "gross_pnl": round(gross_pnl, 4),
                            "fees_usd": round(total_fees, 4),
                            "funding_usd": round(position["funding_usd"], 4),
                            "net_pnl": round(net_pnl, 4),
                            "exposure_pct": round(position["exposure_pct"], 2),
                        }
                    )
                    position = None

            # 2. Evaluate signal strictly on closed history up to bar i (NO look-ahead)
            if position is None and equity > 0:
                hist_slice = df.iloc[: i + 1]
                sig = None
                if strategy_name == "trend_following":
                    sig = self.strategy_engine.evaluate_trend_following(symbol, hist_slice, params)
                elif strategy_name == "mean_reversion":
                    sig = self.strategy_engine.evaluate_mean_reversion(symbol, hist_slice, params)
                elif strategy_name == "momentum_breakout":
                    sig = self.strategy_engine.evaluate_momentum_breakout(symbol, hist_slice, params)
                elif strategy_name == "trend_pullback":
                    sig = self.strategy_engine.evaluate_trend_pullback(symbol, hist_slice, params)
                elif strategy_name == "volatility_squeeze":
                    sig = self.strategy_engine.evaluate_volatility_squeeze(symbol, hist_slice, params)

                if sig is not None:
                    # Execute on NEXT bar open (i+1) to prevent look-ahead bias
                    next_bar = df.iloc[i + 1]
                    next_open = float(next_bar["open"])
                    slip_mult = (1.0 + slippage_bps / 10000.0) if sig.side == "LONG" else (1.0 - slippage_bps / 10000.0)
                    fill_px = next_open * slip_mult

                    # Shift SL/TP relative to actual next-open fill preserving stop/reward distances
                    stop_dist = abs(sig.entry_price - sig.stop_loss)
                    tp_dist = abs(sig.take_profit - sig.entry_price)
                    sl = fill_px - stop_dist if sig.side == "LONG" else fill_px + stop_dist
                    tp = fill_px + tp_dist if sig.side == "LONG" else fill_px - tp_dist

                    sizing = self.risk_engine.calculate_position_size(
                        account_equity=equity,
                        available_balance=equity,
                        entry_price=fill_px,
                        stop_loss=sl,
                        side=sig.side,
                        taker_fee_bps=fee_bps,
                        slippage_bps=slippage_bps,
                    )
                    if sizing.approved and sizing.quantity > 0:
                        entry_fee = sizing.notional_usd * (fee_bps / 10000.0)
                        equity -= entry_fee
                        position = {
                            "side": sig.side,
                            "entry_time": str(next_bar.get("open_time", i + 1)),
                            "entry_price": fill_px,
                            "stop_loss": sl,
                            "take_profit": tp,
                            "qty": sizing.quantity,
                            "notional": sizing.notional_usd,
                            "entry_fee": entry_fee,
                            "funding_usd": 0.0,
                            "exposure_pct": (sizing.notional_usd / equity * 100.0) if equity > 0 else 0.0,
                        }

            # Mark-to-market equity point
            mtm_eq = equity
            if position is not None:
                direction = 1.0 if position["side"] == "LONG" else -1.0
                mtm_eq += (float(bar["close"]) - position["entry_price"]) * position["qty"] * direction
            equity_curve.append({"timestamp": ts, "equity": round(mtm_eq, 4)})

        metrics = _compute_metrics(trades, equity_curve, initial_equity, bars_in_market, max(1, len(df) - warmup))
        return metrics, trades, equity_curve

    def run_backtest(
        self,
        *,
        symbol: str,
        strategy_name: str,
        candles: list[dict],
        initial_equity: float = 10000.0,
        params: Optional[dict[str, Any]] = None,
        fee_bps: Optional[float] = None,
        slippage_bps: Optional[float] = None,
        funding_rate_per_bar: float = 0.0000125,  # ~0.01% per 8h
    ) -> dict[str, Any]:
        df = candles_to_df(candles)
        if len(df) < 120:
            raise ValueError(f"At least 120 historical candles required for train/val/test backtest (got {len(df)}).")

        eff_fee = fee_bps if fee_bps is not None else self.settings.paper_default_taker_fee_bps
        eff_slip = slippage_bps if slippage_bps is not None else self.settings.paper_default_slippage_bps
        used_params = {**DEFAULT_STRATEGY_PARAMS.get(strategy_name, {}), **(params or {})}

        # Chronological split: 50% train, 25% validation, 25% out-of-sample test
        n = len(df)
        train_end = int(n * 0.50)
        val_end = int(n * 0.75)

        train_df = df.iloc[:train_end].reset_index(drop=True)
        val_df = df.iloc[train_end:val_end].reset_index(drop=True)
        test_df = df.iloc[val_end:].reset_index(drop=True)

        train_metrics, _, _ = self._simulate_slice(
            train_df, symbol, strategy_name, initial_equity, used_params, eff_fee, eff_slip, funding_rate_per_bar
        )
        val_metrics, _, _ = self._simulate_slice(
            val_df, symbol, strategy_name, initial_equity, used_params, eff_fee, eff_slip, funding_rate_per_bar
        )
        test_metrics, test_trades, test_curve = self._simulate_slice(
            test_df, symbol, strategy_name, initial_equity, used_params, eff_fee, eff_slip, funding_rate_per_bar
        )

        return {
            "symbol": symbol,
            "strategy_name": strategy_name,
            "initial_equity": initial_equity,
            "params": used_params,
            "split_bars": {"train": len(train_df), "validation": len(val_df), "out_of_sample_test": len(test_df)},
            "train_metrics": train_metrics,
            "validation_metrics": val_metrics,
            "out_of_sample_test_metrics": test_metrics,
            "out_of_sample_trades": test_trades,
            "out_of_sample_equity_curve": test_curve,
            "methodology_note": (
                "Chronological 50/25/25 train/validation/test split with next-bar open execution, "
                "slippage, fees, and funding drag. Zero look-ahead bias."
            ),
        }
