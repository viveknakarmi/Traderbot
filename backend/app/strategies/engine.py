from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional
import math

import numpy as np
import pandas as pd


@dataclass
class StrategySignal:
    strategy_name: str
    symbol: str
    side: str  # LONG | SHORT
    entry_price: float
    stop_loss: float
    take_profit: float
    proposed_rr: float
    signal_strength: float  # 0.0 to 1.0 deterministic indicator score (NOT a win probability)
    thesis: str
    indicators: dict[str, Any] = field(default_factory=dict)


DEFAULT_STRATEGY_PARAMS: dict[str, dict[str, Any]] = {
    "trend_following": {
        "fast_ema": 12,
        "slow_ema": 26,
        "breakout_window": 20,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
        "atr_tp_mult": 4.0,
        "min_atr_pct": 0.002,
        "max_atr_pct": 0.08,
    },
    "mean_reversion": {
        "rsi_period": 14,
        "rsi_oversold": 30.0,
        "rsi_overbought": 70.0,
        "bb_window": 20,
        "bb_std": 2.0,
        "atr_period": 14,
        "atr_stop_mult": 1.5,
        "max_trend_slope_pct": 0.015,
    },
    "momentum_breakout": {
        "breakout_window": 20,
        "volume_window": 20,
        "min_volume_ratio": 1.3,
        "atr_period": 14,
        "atr_stop_mult": 1.8,
        "atr_tp_mult": 3.6,
        "momentum_bars": 5,
    },
    "funding_market_structure": {
        "funding_extreme_threshold": 0.0003,  # 0.03% per 8h/1h funding extreme
        "imbalance_threshold": 0.20,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
        "atr_tp_mult": 3.5,
    },
    "trend_pullback": {
        "fast_ema": 20,
        "slow_ema": 50,
        "rsi_period": 14,
        "atr_period": 14,
        "min_trend_gap_pct": 0.003,
        "pullback_atr_tolerance": 0.6,
        "atr_stop_mult": 1.5,
        "atr_tp_mult": 3.0,
    },
    "volatility_squeeze": {
        "bb_window": 20,
        "bb_std": 2.0,
        "kc_atr_mult": 1.5,
        "atr_period": 14,
        "squeeze_lookback": 6,
        "min_squeeze_bars": 3,
        "volume_window": 20,
        "min_volume_ratio": 1.2,
        "atr_stop_mult": 1.6,
        "atr_tp_mult": 3.5,
    },
}

# New research strategies default to False so the owner can backtest them first
# and explicitly enable them in Settings -> Strategies when ready.
DEFAULT_STRATEGY_ENABLED: dict[str, bool] = {
    "trend_following": True,
    "mean_reversion": True,
    "momentum_breakout": True,
    "funding_market_structure": True,
    "trend_pullback": False,
    "volatility_squeeze": False,
}


def candles_to_df(candles: list[dict]) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame()
    df = pd.DataFrame(candles)
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    return df


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["high"]
    low = df["low"]
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.rolling(window=period, min_periods=period).mean()


def compute_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _safe_float(val: Any) -> Optional[float]:
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


class QuantitativeStrategyEngine:
    """
    Deterministic quantitative research strategy engine.
    These are research hypotheses, not proven profitable strategies.
    Parameters are strictly code/owner controlled — LLMs cannot silently modify them.
    """

    def evaluate_trend_following(
        self,
        symbol: str,
        df: pd.DataFrame,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySignal]:
        cfg = {**DEFAULT_STRATEGY_PARAMS["trend_following"], **(params or {})}
        min_bars = max(int(cfg["slow_ema"]), int(cfg["breakout_window"]), int(cfg["atr_period"])) + 5
        if len(df) < min_bars:
            return None

        close = df["close"]
        ema_fast = close.ewm(span=int(cfg["fast_ema"]), adjust=False).mean()
        ema_slow = close.ewm(span=int(cfg["slow_ema"]), adjust=False).mean()
        atr = compute_atr(df, int(cfg["atr_period"]))

        last_close = _safe_float(close.iloc[-1])
        last_fast = _safe_float(ema_fast.iloc[-1])
        last_slow = _safe_float(ema_slow.iloc[-1])
        prev_fast = _safe_float(ema_fast.iloc[-2])
        last_atr = _safe_float(atr.iloc[-1])
        if (
            last_close is None
            or last_fast is None
            or last_slow is None
            or prev_fast is None
            or last_atr is None
            or last_close <= 0
            or last_fast <= 0
            or last_slow <= 0
            or prev_fast <= 0
            or last_atr <= 0
        ):
            return None

        atr_pct = last_atr / last_close
        if atr_pct < cfg["min_atr_pct"] or atr_pct > cfg["max_atr_pct"]:
            return None

        win = int(cfg["breakout_window"])
        prior_high = float(df["high"].iloc[-win - 1 : -1].max())
        prior_low = float(df["low"].iloc[-win - 1 : -1].min())
        momentum_pct = (last_close - float(close.iloc[-6])) / float(close.iloc[-6])
        trend_gap_pct = (last_fast - last_slow) / last_slow

        side: Optional[str] = None
        if last_fast > last_slow and last_fast > prev_fast and last_close >= prior_high * 0.998 and momentum_pct > 0:
            side = "LONG"
        elif last_fast < last_slow and last_fast < prev_fast and last_close <= prior_low * 1.002 and momentum_pct < 0:
            side = "SHORT"

        if side is None:
            return None

        stop_dist = last_atr * float(cfg["atr_stop_mult"])
        tp_dist = last_atr * float(cfg["atr_tp_mult"])
        stop_loss = last_close - stop_dist if side == "LONG" else last_close + stop_dist
        take_profit = last_close + tp_dist if side == "LONG" else last_close - tp_dist
        if stop_loss <= 0 or take_profit <= 0:
            return None

        rr = tp_dist / stop_dist
        strength = min(0.85, max(0.35, 0.45 + abs(trend_gap_pct) * 15.0 + abs(momentum_pct) * 5.0))
        return StrategySignal(
            strategy_name="trend_following",
            symbol=symbol,
            side=side,
            entry_price=round(last_close, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(rr, 3),
            signal_strength=round(strength, 4),
            thesis=(
                f"Trend following {side} setup on {symbol}: fast EMA ({last_fast:.4f}) vs slow EMA ({last_slow:.4f}), "
                f"5-bar momentum {momentum_pct*100:.2f}%, ATR {atr_pct*100:.2f}%."
            ),
            indicators={
                "ema_fast": round(last_fast, 6),
                "ema_slow": round(last_slow, 6),
                "atr": round(last_atr, 6),
                "atr_pct": round(atr_pct, 6),
                "momentum_pct": round(momentum_pct, 6),
                "prior_high": round(prior_high, 6),
                "prior_low": round(prior_low, 6),
            },
        )

    def evaluate_mean_reversion(
        self,
        symbol: str,
        df: pd.DataFrame,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySignal]:
        cfg = {**DEFAULT_STRATEGY_PARAMS["mean_reversion"], **(params or {})}
        min_bars = max(int(cfg["bb_window"]), int(cfg["rsi_period"]), int(cfg["atr_period"])) + 10
        if len(df) < min_bars:
            return None

        close = df["close"]
        rsi = compute_rsi(close, int(cfg["rsi_period"]))
        ma = close.rolling(window=int(cfg["bb_window"])).mean()
        std = close.rolling(window=int(cfg["bb_window"])).std()
        atr = compute_atr(df, int(cfg["atr_period"]))

        last_close = _safe_float(close.iloc[-1])
        last_rsi = _safe_float(rsi.iloc[-1])
        last_ma = _safe_float(ma.iloc[-1])
        last_std = _safe_float(std.iloc[-1])
        last_atr = _safe_float(atr.iloc[-1])
        if (
            last_close is None
            or last_rsi is None
            or last_ma is None
            or last_std is None
            or last_atr is None
            or last_std <= 0
            or last_atr <= 0
        ):
            return None

        # Trend regime filter: avoid fading strong runaway trends
        ma_prev = _safe_float(ma.iloc[-6])
        if ma_prev is None or ma_prev <= 0:
            return None
        trend_slope_pct = abs((last_ma - ma_prev) / ma_prev)
        if trend_slope_pct > float(cfg["max_trend_slope_pct"]):
            return None

        upper_band = last_ma + float(cfg["bb_std"]) * last_std
        lower_band = last_ma - float(cfg["bb_std"]) * last_std
        z_score = (last_close - last_ma) / last_std

        side: Optional[str] = None
        if last_rsi <= float(cfg["rsi_oversold"]) and last_close <= lower_band:
            side = "LONG"
        elif last_rsi >= float(cfg["rsi_overbought"]) and last_close >= upper_band:
            side = "SHORT"

        if side is None:
            return None

        stop_dist = last_atr * float(cfg["atr_stop_mult"])
        stop_loss = last_close - stop_dist if side == "LONG" else last_close + stop_dist
        # Target mean reversion back toward Bollinger mid-band (ensure >= 1.5 R:R)
        tp_dist = max(abs(last_ma - last_close), stop_dist * 1.6)
        take_profit = last_close + tp_dist if side == "LONG" else last_close - tp_dist
        if stop_loss <= 0 or take_profit <= 0:
            return None

        rr = tp_dist / stop_dist
        strength = min(0.80, max(0.35, 0.40 + abs(z_score) * 0.12))
        return StrategySignal(
            strategy_name="mean_reversion",
            symbol=symbol,
            side=side,
            entry_price=round(last_close, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(rr, 3),
            signal_strength=round(strength, 4),
            thesis=(
                f"Mean reversion {side} setup on {symbol}: RSI={last_rsi:.1f}, z-score={z_score:.2f}, "
                f"price outside {cfg['bb_std']}σ band in range-bound regime."
            ),
            indicators={
                "rsi": round(last_rsi, 2),
                "z_score": round(z_score, 4),
                "bb_mid": round(last_ma, 6),
                "bb_upper": round(upper_band, 6),
                "bb_lower": round(lower_band, 6),
                "trend_slope_pct": round(trend_slope_pct, 6),
                "atr": round(last_atr, 6),
            },
        )

    def evaluate_momentum_breakout(
        self,
        symbol: str,
        df: pd.DataFrame,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySignal]:
        cfg = {**DEFAULT_STRATEGY_PARAMS["momentum_breakout"], **(params or {})}
        min_bars = max(int(cfg["breakout_window"]), int(cfg["volume_window"]), int(cfg["atr_period"])) + 5
        if len(df) < min_bars:
            return None

        win = int(cfg["breakout_window"])
        vol_win = int(cfg["volume_window"])
        atr = compute_atr(df, int(cfg["atr_period"]))

        last_close = _safe_float(df["close"].iloc[-1])
        last_vol = _safe_float(df["volume"].iloc[-1])
        avg_vol = _safe_float(df["volume"].iloc[-vol_win - 1 : -1].mean())
        last_atr = _safe_float(atr.iloc[-1])
        if (
            last_close is None
            or last_vol is None
            or avg_vol is None
            or last_atr is None
            or avg_vol <= 0
            or last_atr <= 0
        ):
            return None

        vol_ratio = last_vol / avg_vol
        if vol_ratio < float(cfg["min_volume_ratio"]):
            return None

        prior_high = float(df["high"].iloc[-win - 1 : -1].max())
        prior_low = float(df["low"].iloc[-win - 1 : -1].min())
        mom_bars = int(cfg["momentum_bars"])
        recent_rets = df["close"].pct_change().iloc[-mom_bars:]
        pos_bars = int((recent_rets > 0).sum())
        neg_bars = int((recent_rets < 0).sum())

        side: Optional[str] = None
        if last_close > prior_high and pos_bars >= max(3, mom_bars - 1):
            side = "LONG"
        elif last_close < prior_low and neg_bars >= max(3, mom_bars - 1):
            side = "SHORT"

        if side is None:
            return None

        stop_dist = last_atr * float(cfg["atr_stop_mult"])
        tp_dist = last_atr * float(cfg["atr_tp_mult"])
        stop_loss = last_close - stop_dist if side == "LONG" else last_close + stop_dist
        take_profit = last_close + tp_dist if side == "LONG" else last_close - tp_dist
        if stop_loss <= 0 or take_profit <= 0:
            return None

        rr = tp_dist / stop_dist
        strength = min(0.85, max(0.40, 0.45 + min(0.3, (vol_ratio - 1.0) * 0.15)))
        return StrategySignal(
            strategy_name="momentum_breakout",
            symbol=symbol,
            side=side,
            entry_price=round(last_close, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(rr, 3),
            signal_strength=round(strength, 4),
            thesis=(
                f"Momentum breakout {side} on {symbol}: broke {win}-bar range with volume {vol_ratio:.2f}x average "
                f"and {pos_bars if side == 'LONG' else neg_bars}/{mom_bars} directional bars."
            ),
            indicators={
                "vol_ratio": round(vol_ratio, 3),
                "prior_high": round(prior_high, 6),
                "prior_low": round(prior_low, 6),
                "atr": round(last_atr, 6),
                "pos_bars": pos_bars,
                "neg_bars": neg_bars,
            },
        )

    def evaluate_funding_market_structure(
        self,
        symbol: str,
        df: pd.DataFrame,
        snapshot: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySignal]:
        cfg = {**DEFAULT_STRATEGY_PARAMS["funding_market_structure"], **(params or {})}
        if not snapshot or len(df) < int(cfg["atr_period"]) + 5:
            return None

        funding = _safe_float(snapshot.get("funding_rate"))
        imbalance = _safe_float(snapshot.get("orderbook_imbalance"))
        mid = _safe_float(snapshot.get("mid_price"))
        atr = compute_atr(df, int(cfg["atr_period"]))
        last_atr = _safe_float(atr.iloc[-1])

        if funding is None or mid is None or mid <= 0 or last_atr is None or last_atr <= 0:
            return None

        imbalance = imbalance if imbalance is not None else 0.0
        threshold = float(cfg["funding_extreme_threshold"])
        imb_thresh = float(cfg["imbalance_threshold"])

        # Contrarian funding extreme confirmed by orderbook imbalance
        side: Optional[str] = None
        if funding >= threshold and imbalance <= -imb_thresh:
            side = "SHORT"
        elif funding <= -threshold and imbalance >= imb_thresh:
            side = "LONG"

        if side is None:
            return None

        stop_dist = last_atr * float(cfg["atr_stop_mult"])
        tp_dist = last_atr * float(cfg["atr_tp_mult"])
        stop_loss = mid - stop_dist if side == "LONG" else mid + stop_dist
        take_profit = mid + tp_dist if side == "LONG" else mid - tp_dist
        if stop_loss <= 0 or take_profit <= 0:
            return None

        rr = tp_dist / stop_dist
        strength = min(0.80, max(0.35, 0.45 + abs(imbalance) * 0.4))
        return StrategySignal(
            strategy_name="funding_market_structure",
            symbol=symbol,
            side=side,
            entry_price=round(mid, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(rr, 3),
            signal_strength=round(strength, 4),
            thesis=(
                f"Funding & market structure {side} setup on {symbol}: extreme funding ({funding*100:.4f}%) "
                f"with confirming orderbook imbalance ({imbalance:+.2f})."
            ),
            indicators={
                "funding_rate": funding,
                "orderbook_imbalance": imbalance,
                "open_interest": snapshot.get("open_interest"),
                "atr": round(last_atr, 6),
            },
        )

    def evaluate_all(
        self,
        symbol: str,
        candles: list[dict],
        snapshot: Optional[dict[str, Any]] = None,
        enabled_strategies: Optional[dict[str, dict[str, Any]]] = None,
    ) -> list[StrategySignal]:
        df = candles_to_df(candles)
        if df.empty:
            return []

        active_map = enabled_strategies or {k: v for k, v in DEFAULT_STRATEGY_PARAMS.items()}
        signals: list[StrategySignal] = []

        if "trend_following" in active_map:
            sig = self.evaluate_trend_following(symbol, df, active_map["trend_following"])
            if sig:
                signals.append(sig)
        if "mean_reversion" in active_map:
            sig = self.evaluate_mean_reversion(symbol, df, active_map["mean_reversion"])
            if sig:
                signals.append(sig)
        if "momentum_breakout" in active_map:
            sig = self.evaluate_momentum_breakout(symbol, df, active_map["momentum_breakout"])
            if sig:
                signals.append(sig)
        if "funding_market_structure" in active_map:
            sig = self.evaluate_funding_market_structure(symbol, df, snapshot, active_map["funding_market_structure"])
            if sig:
                signals.append(sig)
        if "trend_pullback" in active_map:
            sig = self.evaluate_trend_pullback(symbol, df, active_map["trend_pullback"])
            if sig:
                signals.append(sig)
        if "volatility_squeeze" in active_map:
            sig = self.evaluate_volatility_squeeze(symbol, df, active_map["volatility_squeeze"])
            if sig:
                signals.append(sig)

        return signals

    def evaluate_trend_pullback(
        self,
        symbol: str,
        df: pd.DataFrame,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySignal]:
        cfg = {**DEFAULT_STRATEGY_PARAMS["trend_pullback"], **(params or {})}
        min_bars = max(int(cfg["slow_ema"]), int(cfg["rsi_period"]), int(cfg["atr_period"])) + 5
        if len(df) < min_bars:
            return None

        close = df["close"]
        open_s = df["open"]
        low_s = df["low"]
        high_s = df["high"]

        ema_fast = close.ewm(span=int(cfg["fast_ema"]), adjust=False).mean()
        ema_slow = close.ewm(span=int(cfg["slow_ema"]), adjust=False).mean()
        rsi = compute_rsi(close, int(cfg["rsi_period"]))
        atr = compute_atr(df, int(cfg["atr_period"]))

        last_open = _safe_float(open_s.iloc[-1])
        last_close = _safe_float(close.iloc[-1])
        last_low = _safe_float(low_s.iloc[-1])
        last_high = _safe_float(high_s.iloc[-1])
        last_fast = _safe_float(ema_fast.iloc[-1])
        last_slow = _safe_float(ema_slow.iloc[-1])
        prev_slow = _safe_float(ema_slow.iloc[-4])
        last_rsi = _safe_float(rsi.iloc[-1])
        last_atr = _safe_float(atr.iloc[-1])

        if (
            last_open is None
            or last_close is None
            or last_low is None
            or last_high is None
            or last_fast is None
            or last_slow is None
            or prev_slow is None
            or last_rsi is None
            or last_atr is None
            or last_close <= 0
            or last_slow <= 0
            or last_atr <= 0
        ):
            return None

        trend_gap_pct = (last_fast - last_slow) / last_slow
        min_gap = float(cfg["min_trend_gap_pct"])
        tol = last_atr * float(cfg["pullback_atr_tolerance"])

        side: Optional[str] = None
        if (
            trend_gap_pct >= min_gap
            and last_slow > prev_slow
            and last_low <= last_fast + tol
            and last_close >= last_fast
            and last_close > last_open
            and 38.0 <= last_rsi <= 58.0
        ):
            side = "LONG"
        elif (
            trend_gap_pct <= -min_gap
            and last_slow < prev_slow
            and last_high >= last_fast - tol
            and last_close <= last_fast
            and last_close < last_open
            and 42.0 <= last_rsi <= 62.0
        ):
            side = "SHORT"

        if side is None:
            return None

        stop_dist = last_atr * float(cfg["atr_stop_mult"])
        tp_dist = last_atr * float(cfg["atr_tp_mult"])
        stop_loss = last_close - stop_dist if side == "LONG" else last_close + stop_dist
        take_profit = last_close + tp_dist if side == "LONG" else last_close - tp_dist
        if stop_loss <= 0 or take_profit <= 0:
            return None

        rr = tp_dist / stop_dist
        strength = min(0.85, max(0.40, 0.48 + abs(trend_gap_pct) * 12.0))
        return StrategySignal(
            strategy_name="trend_pullback",
            symbol=symbol,
            side=side,
            entry_price=round(last_close, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(rr, 3),
            signal_strength=round(strength, 4),
            thesis=(
                f"Trend pullback {side} on {symbol}: price pulled back to EMA{int(cfg['fast_ema'])} "
                f"within established EMA{int(cfg['slow_ema'])} trend (gap {trend_gap_pct*100:.2f}%, RSI {last_rsi:.1f})."
            ),
            indicators={
                "ema_fast": round(last_fast, 6),
                "ema_slow": round(last_slow, 6),
                "trend_gap_pct": round(trend_gap_pct, 6),
                "rsi": round(last_rsi, 2),
                "atr": round(last_atr, 6),
            },
        )

    def evaluate_volatility_squeeze(
        self,
        symbol: str,
        df: pd.DataFrame,
        params: Optional[dict[str, Any]] = None,
    ) -> Optional[StrategySignal]:
        cfg = {**DEFAULT_STRATEGY_PARAMS["volatility_squeeze"], **(params or {})}
        bb_win = int(cfg["bb_window"])
        vol_win = int(cfg["volume_window"])
        lookback = int(cfg["squeeze_lookback"])
        min_bars = max(bb_win, vol_win, int(cfg["atr_period"])) + lookback + 5
        if len(df) < min_bars:
            return None

        close = df["close"]
        volume = df["volume"]
        ma = close.rolling(window=bb_win).mean()
        std = close.rolling(window=bb_win).std()
        atr = compute_atr(df, int(cfg["atr_period"]))

        bb_std = float(cfg["bb_std"])
        kc_mult = float(cfg["kc_atr_mult"])
        bb_upper = ma + bb_std * std
        bb_lower = ma - bb_std * std
        kc_upper = ma + kc_mult * atr
        kc_lower = ma - kc_mult * atr

        squeezed = (bb_upper < kc_upper) & (bb_lower > kc_lower)
        recent_squeeze_bars = int(squeezed.iloc[-lookback - 1 : -1].sum())
        if recent_squeeze_bars < int(cfg["min_squeeze_bars"]):
            return None

        last_close = _safe_float(close.iloc[-1])
        last_bb_upper = _safe_float(bb_upper.iloc[-1])
        last_bb_lower = _safe_float(bb_lower.iloc[-1])
        last_ma = _safe_float(ma.iloc[-1])
        last_atr = _safe_float(atr.iloc[-1])
        last_vol = _safe_float(volume.iloc[-1])
        avg_vol = _safe_float(volume.iloc[-vol_win - 1 : -1].mean())

        if (
            last_close is None
            or last_bb_upper is None
            or last_bb_lower is None
            or last_ma is None
            or last_atr is None
            or last_vol is None
            or avg_vol is None
            or last_close <= 0
            or last_atr <= 0
            or avg_vol <= 0
        ):
            return None

        vol_ratio = last_vol / avg_vol
        if vol_ratio < float(cfg["min_volume_ratio"]):
            return None

        side: Optional[str] = None
        if last_close > last_bb_upper:
            side = "LONG"
        elif last_close < last_bb_lower:
            side = "SHORT"

        if side is None:
            return None

        stop_dist = last_atr * float(cfg["atr_stop_mult"])
        tp_dist = last_atr * float(cfg["atr_tp_mult"])
        stop_loss = last_close - stop_dist if side == "LONG" else last_close + stop_dist
        take_profit = last_close + tp_dist if side == "LONG" else last_close - tp_dist
        if stop_loss <= 0 or take_profit <= 0:
            return None

        rr = tp_dist / stop_dist
        strength = min(0.85, max(0.42, 0.46 + min(0.25, (vol_ratio - 1.0) * 0.15) + 0.02 * recent_squeeze_bars))
        return StrategySignal(
            strategy_name="volatility_squeeze",
            symbol=symbol,
            side=side,
            entry_price=round(last_close, 6),
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            proposed_rr=round(rr, 3),
            signal_strength=round(strength, 4),
            thesis=(
                f"Volatility squeeze breakout {side} on {symbol}: {recent_squeeze_bars}/{lookback} compressed bars "
                f"followed by BB breakout with {vol_ratio:.2f}x volume."
            ),
            indicators={
                "squeeze_bars": recent_squeeze_bars,
                "vol_ratio": round(vol_ratio, 3),
                "bb_upper": round(last_bb_upper, 6),
                "bb_lower": round(last_bb_lower, 6),
                "bb_mid": round(last_ma, 6),
                "atr": round(last_atr, 6),
            },
        )
