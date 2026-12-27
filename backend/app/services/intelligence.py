"""
Deterministic MarketIntelligenceService for Phase 1 Shadow Mode.

Computes structured per-symbol intelligence, native vs resampled timeframes,
funding z-scores (>= 168h minimum), live-accumulated OI changes, orderbook
liquidity status (NO_BOOK handling for xyz:URANIUM), independent asset-class
regimes, separate volatility regimes, and NYSE session classification.

NEVER fabricates values: missing or under-history metrics return explicit
status values (UNAVAILABLE, INSUFFICIENT_HISTORY, STALE, NO_BOOK) with value=None.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import time
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.models.domain import Candle, FundingObservation, MarketSnapshot
from app.risk.engine import get_correlation_group
from app.services.market_data import MarketDataService
from app.services.nyse_calendar import classify_us_equity_session
from app.strategies.engine import candles_to_df, compute_atr, compute_rsi


def _metric(
    value: Optional[float],
    status: str,
    timeframe_label: str,
    observed_at: Optional[str] = None,
    observations: int = 0,
    note: Optional[str] = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "value": round(float(value), 6) if (value is not None and math.isfinite(float(value))) else None,
        "status": status,
        "timeframe_label": timeframe_label,
        "observed_at": observed_at,
        "observations": int(observations),
    }
    if note:
        out["note"] = note
    return out


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def resample_4h_from_1h_strict(candles_1h: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Deterministically resample UTC-aligned 4h candles from 1h_native bars.
    Incomplete 4h buckets (fewer than 4 distinct 1h_native bars) are strictly dropped.
    """
    buckets: dict[datetime, list[dict[str, Any]]] = {}
    for c in candles_1h:
        raw_t = c["open_time"]
        dt = _as_utc(datetime.fromisoformat(raw_t)) if isinstance(raw_t, str) else _as_utc(raw_t)
        bucket_hour = (dt.hour // 4) * 4
        b_start = dt.replace(hour=bucket_hour, minute=0, second=0, microsecond=0)
        buckets.setdefault(b_start, []).append(c)

    out: list[dict[str, Any]] = []
    for b_start in sorted(buckets):
        group = buckets[b_start]
        # Require all 4 distinct hourly bars (0, 1, 2, 3 offset)
        hours_present = set()
        for c in group:
            raw_t = c["open_time"]
            dt = _as_utc(datetime.fromisoformat(raw_t)) if isinstance(raw_t, str) else _as_utc(raw_t)
            hours_present.add(dt.hour - b_start.hour)
        if len(hours_present) != 4:
            continue
        group_sorted = sorted(group, key=lambda x: str(x["open_time"]))
        out.append(
            {
                "open_time": b_start.isoformat(),
                "close_time": (b_start + timedelta(hours=4) - timedelta(milliseconds=1)).isoformat(),
                "open": float(group_sorted[0]["open"]),
                "high": max(float(x["high"]) for x in group_sorted),
                "low": min(float(x["low"]) for x in group_sorted),
                "close": float(group_sorted[-1]["close"]),
                "volume": sum(float(x["volume"]) for x in group_sorted),
                "timeframe_label": "4h_resampled_from_1h",
            }
        )
    return out


def classify_volatility_regime(
    current_vol: Optional[float],
    baseline_vols: list[float],
    min_baseline_obs: int = 30,
) -> dict[str, Any]:
    """
    Classify realized volatility independently into LOW, NORMAL, ELEVATED, EXTREME,
    or INSUFFICIENT_HISTORY using percentile P and median ratio R_sigma.
    """
    clean = [float(v) for v in baseline_vols if v is not None and math.isfinite(float(v)) and float(v) > 0]
    if current_vol is None or not math.isfinite(current_vol) or current_vol <= 0 or len(clean) < min_baseline_obs:
        return {
            "regime": "INSUFFICIENT_HISTORY",
            "percentile": None,
            "ratio_to_median": None,
            "current_vol": round(float(current_vol), 6) if (current_vol is not None and math.isfinite(current_vol)) else None,
            "baseline_observations": len(clean),
        }

    arr = np.array(clean, dtype=float)
    pct = float((arr <= current_vol).mean() * 100.0)
    median_vol = float(np.median(arr))
    ratio = (current_vol / median_vol) if median_vol > 0 else 1.0

    if pct >= 95.0 or ratio >= 2.00:
        regime = "EXTREME"
    elif pct >= 75.0 or ratio >= 1.35:
        regime = "ELEVATED"
    elif pct < 20.0 and ratio < 0.75:
        regime = "LOW"
    else:
        regime = "NORMAL"

    return {
        "regime": regime,
        "percentile": round(pct, 2),
        "ratio_to_median": round(ratio, 3),
        "current_vol": round(float(current_vol), 6),
        "baseline_observations": len(clean),
    }


def compute_funding_zscore_from_series(
    current_rate: Optional[float],
    hourly_rates: list[float],
    min_hours: int = 168,
) -> dict[str, Any]:
    """Compute 14d rolling funding z-score requiring >= 168 distinct hourly buckets and std > 1e-10."""
    clean = [float(r) for r in hourly_rates if r is not None and math.isfinite(float(r))]
    if current_rate is None or not math.isfinite(current_rate):
        return _metric(None, "UNAVAILABLE", "1h_funding_14d_baseline", observations=len(clean))
    if len(clean) < min_hours:
        return _metric(
            None,
            "INSUFFICIENT_HISTORY",
            "1h_funding_14d_baseline",
            observations=len(clean),
            note=f"Need >= {min_hours} distinct hourly buckets (have {len(clean)}).",
        )
    window = np.array(clean[-336:], dtype=float)
    std = float(np.std(window, ddof=1)) if len(window) > 1 else 0.0
    if std <= 1e-10:
        return _metric(
            None,
            "INSUFFICIENT_HISTORY",
            "1h_funding_14d_baseline",
            observations=len(window),
            note="Funding variance near zero (std <= 1e-10).",
        )
    mean = float(np.mean(window))
    z = (float(current_rate) - mean) / std
    return _metric(z, "OK", "1h_funding_14d_baseline", observations=len(window))


class MarketIntelligenceService:
    """Builds the structured, non-fabricated Market Intelligence Digest from persisted DB data."""

    def __init__(self, db: Session, settings: Optional[Settings] = None):
        self.db = db
        self.settings = settings or get_settings()
        self.market_data = MarketDataService(db, self.settings)

    def _get_funding_hourly_series(self, symbol: str, as_of: datetime) -> list[float]:
        since = as_of - timedelta(days=15)
        rows = (
            self.db.execute(
                select(FundingObservation.observed_at, FundingObservation.funding_rate)
                .where(
                    FundingObservation.symbol == symbol,
                    FundingObservation.observed_at >= since,
                    FundingObservation.observed_at <= as_of,
                )
                .order_by(FundingObservation.observed_at.asc())
            )
            .all()
        )
        hourly: dict[datetime, float] = {}
        for obs_at, rate in rows:
            dt = _as_utc(obs_at)
            bucket = dt.replace(minute=0, second=0, microsecond=0)
            hourly[bucket] = float(rate)

        # Supplement with live market_snapshots where funding_observations doesn't have the hour yet
        snap_rows = (
            self.db.execute(
                select(MarketSnapshot.observed_at, MarketSnapshot.funding_rate)
                .where(
                    MarketSnapshot.symbol == symbol,
                    MarketSnapshot.observed_at >= since,
                    MarketSnapshot.observed_at <= as_of,
                    MarketSnapshot.funding_rate.is_not(None),
                )
                .order_by(MarketSnapshot.observed_at.asc())
            )
            .all()
        )
        for snap_obs_at, snap_rate in snap_rows:
            if snap_rate is None:
                continue
            dt = _as_utc(snap_obs_at)
            bucket = dt.replace(minute=0, second=0, microsecond=0)
            if bucket not in hourly:
                hourly[bucket] = float(snap_rate)

        return [hourly[k] for k in sorted(hourly)]

    def _get_oi_change(self, symbol: str, current_oi: Optional[float], as_of: datetime, hours_ago: int) -> dict[str, Any]:
        tf_label = f"oi_change_{hours_ago}h_live_snapshots"
        if current_oi is None or not math.isfinite(current_oi) or current_oi <= 0:
            return _metric(None, "UNAVAILABLE", tf_label)
        target = as_of - timedelta(hours=hours_ago)
        lo = target - timedelta(minutes=20)
        hi = target + timedelta(minutes=20)
        ref_row = (
            self.db.execute(
                select(MarketSnapshot.observed_at, MarketSnapshot.open_interest)
                .where(
                    MarketSnapshot.symbol == symbol,
                    MarketSnapshot.observed_at >= lo,
                    MarketSnapshot.observed_at <= hi,
                    MarketSnapshot.open_interest.is_not(None),
                )
                .order_by(desc(MarketSnapshot.observed_at))
                .limit(1)
            )
            .first()
        )
        if ref_row is None or ref_row[1] is None or float(ref_row[1]) <= 0:
            return _metric(
                None,
                "INSUFFICIENT_HISTORY",
                tf_label,
                note=f"No live snapshot inside {hours_ago}h +/- 20m window.",
            )
        ref_oi = float(ref_row[1])
        pct = ((float(current_oi) - ref_oi) / ref_oi) * 100.0
        return _metric(pct, "OK", tf_label, observed_at=_as_utc(ref_row[0]).isoformat(), observations=2)

    def _get_candles_before(self, symbol: str, interval: str, limit: int, as_of: datetime) -> list[dict[str, Any]]:
        rows = list(
            self.db.execute(
                select(Candle)
                .where(Candle.symbol == symbol, Candle.interval == interval, Candle.open_time <= as_of)
                .order_by(desc(Candle.open_time))
                .limit(limit)
            )
            .scalars()
            .all()
        )
        rows.reverse()
        return [
            {
                "open_time": _as_utc(r.open_time).isoformat(),
                "close_time": _as_utc(r.close_time).isoformat(),
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "volume": r.volume,
                "trade_count": r.trade_count,
            }
            for r in rows
        ]

    def _compute_symbol_intel(self, symbol: str, asset_class: str, as_of: datetime, session_info: dict[str, Any]) -> dict[str, Any]:
        snap = self.market_data.get_latest_snapshot(symbol)
        snap_obs = snap.get("observed_at") if snap else None
        is_stale = True if snap is None else bool(snap["is_stale"])
        price_status = "STALE" if (snap and is_stale) else ("OK" if snap else "UNAVAILABLE")

        last_price = snap.get("mid_price") if snap else None
        mark_price = snap.get("mark_price") if snap else None
        oracle_price = snap.get("oracle_price") if snap else None
        spread_bps = snap.get("spread_bps") if snap else None
        bid = snap.get("bid_price") if snap else None
        ask = snap.get("ask_price") if snap else None
        imbalance = snap.get("orderbook_imbalance") if snap else None
        funding_rate = snap.get("funding_rate") if snap else None
        current_oi = snap.get("open_interest") if snap else None

        # Liquidity status (handles xyz:URANIUM empty orderbook cleanly)
        if snap is None or (bid is None and ask is None and spread_bps is None):
            liquidity_status = "NO_BOOK"
            spread_metric = _metric(None, "NO_BOOK", "l2_book", observed_at=snap_obs, note="No active bid/ask orderbook.")
            imb_metric = _metric(None, "NO_BOOK", "l2_book", observed_at=snap_obs, note="No active bid/ask orderbook.")
        else:
            liquidity_status = "ACTIVE"
            spread_metric = _metric(spread_bps, price_status, "l2_book", observed_at=snap_obs)
            imb_metric = _metric(imbalance, price_status, "l2_book", observed_at=snap_obs)

        # Basis bps
        if mark_price is not None and oracle_price is not None and float(oracle_price) > 0:
            basis_val = ((float(mark_price) - float(oracle_price)) / float(oracle_price)) * 10000.0
            basis_metric = _metric(basis_val, price_status, "mark_vs_oracle", observed_at=snap_obs)
        else:
            basis_metric = _metric(None, "UNAVAILABLE", "mark_vs_oracle", observed_at=snap_obs)

        # 1h_native candles & indicators
        c1h = self._get_candles_before(symbol, "1h", limit=720, as_of=as_of)
        c1d = self._get_candles_before(symbol, "1d", limit=120, as_of=as_of)
        last_1h_ts = c1h[-1]["open_time"] if c1h else None
        df1h = candles_to_df(c1h) if c1h else pd.DataFrame()

        if len(df1h) >= 26:
            ema12 = float(df1h["close"].ewm(span=12, adjust=False).mean().iloc[-1])
            ema26 = float(df1h["close"].ewm(span=26, adjust=False).mean().iloc[-1])
            ema12_m = _metric(ema12, "OK", "1h_native", last_1h_ts, len(df1h))
            ema26_m = _metric(ema26, "OK", "1h_native", last_1h_ts, len(df1h))
        else:
            ema12_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
            ema26_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))

        if len(df1h) >= 15:
            rsi_val = float(compute_rsi(df1h["close"], 14).iloc[-1])
            atr_val_raw = compute_atr(df1h, 14).iloc[-1]
            atr_val = float(atr_val_raw) if pd.notna(atr_val_raw) else None
            rsi_m = _metric(rsi_val, "OK", "1h_native", last_1h_ts, len(df1h))
            atr_m = _metric(atr_val, "OK" if atr_val is not None else "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
        else:
            rsi_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
            atr_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))

        if len(df1h) >= 2:
            c_now, c_prev = float(df1h["close"].iloc[-1]), float(df1h["close"].iloc[-2])
            ret_1h_m = _metric(((c_now - c_prev) / c_prev * 100.0) if c_prev > 0 else None, "OK", "1h_native", last_1h_ts, len(df1h))
        else:
            ret_1h_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))

        if len(df1h) >= 25:
            c_now, c_24 = float(df1h["close"].iloc[-1]), float(df1h["close"].iloc[-25])
            ret_24h_m = _metric(((c_now - c_24) / c_24 * 100.0) if c_24 > 0 else None, "OK", "24h_from_1h_native", last_1h_ts, len(df1h))
        else:
            ret_24h_m = _metric(None, "INSUFFICIENT_HISTORY", "24h_from_1h_native", last_1h_ts, len(df1h))

        # 1h Bollinger Bands, trend slope, rel volume, prior 20h range
        if len(df1h) >= 26:
            ma20 = df1h["close"].rolling(20).mean()
            sd20 = df1h["close"].rolling(20).std()
            last_ma, last_sd, prev_ma = float(ma20.iloc[-1]), float(sd20.iloc[-1]), float(ma20.iloc[-6])
            bb_ok = pd.notna(last_ma) and pd.notna(last_sd) and last_sd > 0 and prev_ma > 0
            bb_m = _metric(last_ma if bb_ok else None, "OK" if bb_ok else "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
            slope_m = _metric(((last_ma - prev_ma) / prev_ma * 100.0) if bb_ok else None, "OK" if bb_ok else "INSUFFICIENT_HISTORY", "6h_slope_from_1h_native", last_1h_ts, len(df1h))
        else:
            bb_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
            slope_m = _metric(None, "INSUFFICIENT_HISTORY", "6h_slope_from_1h_native", last_1h_ts, len(df1h))

        if len(df1h) >= 21:
            vol_avg = float(df1h["volume"].iloc[-21:-1].mean())
            vol_last = float(df1h["volume"].iloc[-1])
            rel_vol_m = _metric((vol_last / vol_avg) if vol_avg > 0 else None, "OK" if vol_avg > 0 else "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
            prior_high = float(df1h["high"].iloc[-21:-1].max())
            prior_low = float(df1h["low"].iloc[-21:-1].min())
            range_m = _metric(prior_high - prior_low, "OK", "20h_range_from_1h_native", last_1h_ts, len(df1h))
        else:
            rel_vol_m = _metric(None, "INSUFFICIENT_HISTORY", "1h_native", last_1h_ts, len(df1h))
            range_m = _metric(None, "INSUFFICIENT_HISTORY", "20h_range_from_1h_native", last_1h_ts, len(df1h))

        # 4h_resampled_from_1h (strictly drops incomplete 4h buckets)
        c4h = resample_4h_from_1h_strict(c1h)
        if len(c4h) >= 26:
            df4h = candles_to_df(c4h)
            e12_4h = float(df4h["close"].ewm(span=12, adjust=False).mean().iloc[-1])
            e26_4h = float(df4h["close"].ewm(span=26, adjust=False).mean().iloc[-1])
            gap_4h = ((e12_4h - e26_4h) / e26_4h * 100.0) if e26_4h > 0 else 0.0
            struct_4h = _metric(gap_4h, "OK", "4h_resampled_from_1h", c4h[-1]["open_time"], len(c4h))
        else:
            struct_4h = _metric(None, "INSUFFICIENT_HISTORY", "4h_resampled_from_1h", c4h[-1]["open_time"] if c4h else None, len(c4h))

        # Realized volatility (24h from 1h_native vs 30–90d baseline from 1d_native or 1h_native)
        current_rv24: Optional[float] = None
        if len(df1h) >= 25:
            closes = df1h["close"].astype(float).values
            if np.all(closes[-25:] > 0):
                log_r = np.diff(np.log(closes[-25:]))
                current_rv24 = float(np.std(log_r, ddof=1) * math.sqrt(8760.0))
        rv24_m = _metric(
            current_rv24,
            "OK" if current_rv24 is not None else "INSUFFICIENT_HISTORY",
            "24h_from_1h_native",
            last_1h_ts,
            len(df1h),
        )

        baseline_vols: list[float] = []
        if len(c1d) >= 31:
            df1d = candles_to_df(c1d)
            closes_1d = df1d["close"].astype(float).values
            if np.all(closes_1d > 0):
                lr_1d = np.diff(np.log(closes_1d))
                for idx in range(5, len(lr_1d) + 1):
                    v = float(np.std(lr_1d[idx - 5 : idx], ddof=1) * math.sqrt(365.0))
                    if math.isfinite(v) and v > 0:
                        baseline_vols.append(v)
        elif len(df1h) >= 504:
            closes_1h = df1h["close"].astype(float).values
            if np.all(closes_1h > 0):
                lr_1h = np.diff(np.log(closes_1h))
                for idx in range(24, len(lr_1h) + 1, 6):
                    v = float(np.std(lr_1h[idx - 24 : idx], ddof=1) * math.sqrt(8760.0))
                    if math.isfinite(v) and v > 0:
                        baseline_vols.append(v)
        vol_regime = classify_volatility_regime(current_rv24, baseline_vols, min_baseline_obs=30)

        # Funding & z-score (>= 168h minimum)
        funding_series = self._get_funding_hourly_series(symbol, as_of)
        funding_m = _metric(
            funding_rate,
            "OK" if (funding_rate is not None and not is_stale) else ("STALE" if funding_rate is not None else "UNAVAILABLE"),
            "1h_native",
            snap_obs,
            1 if funding_rate is not None else 0,
        )
        funding_z_m = compute_funding_zscore_from_series(funding_rate, funding_series, min_hours=168)

        # Live-accumulated OI changes
        oi_1h = self._get_oi_change(symbol, current_oi, as_of, 1)
        oi_4h = self._get_oi_change(symbol, current_oi, as_of, 4)
        oi_24h = self._get_oi_change(symbol, current_oi, as_of, 24)

        return {
            "symbol": symbol,
            "asset_class": asset_class,
            "correlation_group": get_correlation_group(symbol),
            "liquidity_status": liquidity_status,
            "us_equity_session": session_info if asset_class == "EQUITY_PERP" else None,
            "candle_counts": {"1h_native": len(c1h), "1d_native": len(c1d), "4h_resampled_from_1h": len(c4h)},
            "metrics": {
                "last_price": _metric(last_price, price_status, "snapshot_live", snap_obs, 1 if snap else 0),
                "mark_price": _metric(mark_price, price_status if mark_price is not None else "UNAVAILABLE", "snapshot_live", snap_obs, 1 if mark_price is not None else 0),
                "oracle_price": _metric(oracle_price, price_status if oracle_price is not None else "UNAVAILABLE", "snapshot_live", snap_obs, 1 if oracle_price is not None else 0),
                "basis_bps": basis_metric,
                "spread_bps": spread_metric,
                "orderbook_imbalance": imb_metric,
                "ema_12_1h_native": ema12_m,
                "ema_26_1h_native": ema26_m,
                "rsi_14_1h_native": rsi_m,
                "atr_14_1h_native": atr_m,
                "bb_20_2sigma_1h_native": bb_m,
                "trend_slope_6h": slope_m,
                "rel_volume_20h_1h_native": rel_vol_m,
                "prior_20h_range": range_m,
                "return_1h_native_pct": ret_1h_m,
                "return_24h_from_1h_native_pct": ret_24h_m,
                "structure_4h_resampled_from_1h": struct_4h,
                "realized_vol_24h_from_1h_native": rv24_m,
                "funding_rate_hourly": funding_m,
                "funding_zscore_14d": funding_z_m,
                "oi_change_1h_pct": oi_1h,
                "oi_change_4h_pct": oi_4h,
                "oi_change_24h_pct": oi_24h,
            },
            "volatility_regime_30d": vol_regime,
            "is_stale": is_stale,
            "age_seconds": snap.get("age_seconds") if snap else None,
        }

    def _classify_asset_class_regimes(
        self,
        symbols_intel: dict[str, dict[str, Any]],
        session_info: dict[str, Any],
    ) -> dict[str, Any]:
        def _breadth(items: list[dict[str, Any]]) -> tuple[int, int, Optional[float]]:
            rets = [
                float(x["metrics"]["return_24h_from_1h_native_pct"]["value"])
                for x in items
                if x["metrics"]["return_24h_from_1h_native_pct"]["status"] == "OK"
                and x["metrics"]["return_24h_from_1h_native_pct"]["value"] is not None
            ]
            if not rets:
                return 0, 0, None
            pos = sum(1 for r in rets if r > 0)
            return pos, len(rets), round(pos / len(rets) * 100.0, 1)

        # 1. Crypto regime (BTC + ETH alignment + breadth)
        crypto_items = [v for v in symbols_intel.values() if v["asset_class"] == "CRYPTO"]
        btc = symbols_intel.get("BTC")
        eth = symbols_intel.get("ETH")
        c_pos, c_tot, c_pct = _breadth(crypto_items)
        if not btc or not eth or btc["metrics"]["structure_4h_resampled_from_1h"]["status"] != "OK" or eth["metrics"]["structure_4h_resampled_from_1h"]["status"] != "OK":
            crypto_regime = "INSUFFICIENT_HISTORY"
        else:
            b_gap = float(btc["metrics"]["structure_4h_resampled_from_1h"]["value"])
            e_gap = float(eth["metrics"]["structure_4h_resampled_from_1h"]["value"])
            if b_gap > 0.25 and e_gap > 0.25 and (c_pct or 0) >= 60.0:
                crypto_regime = "TRENDING_UP"
            elif b_gap < -0.25 and e_gap < -0.25 and (c_pct or 0) <= 40.0:
                crypto_regime = "TRENDING_DOWN"
            elif (b_gap > 0.5 and e_gap < -0.5) or (b_gap < -0.5 and e_gap > 0.5):
                crypto_regime = "DISLOCATED"
            else:
                crypto_regime = "RANGE_BOUND"

        # 2. Equities regime (xyz:XYZ100 + breadth + NYSE session)
        eq_items = [v for v in symbols_intel.values() if v["asset_class"] == "EQUITY_PERP"]
        e_pos, e_tot, e_pct = _breadth(eq_items)
        xyz100 = symbols_intel.get("xyz:XYZ100")
        if not session_info["is_regular_open"]:
            eq_regime = "SESSION_CLOSED_DRIFT"
        elif not xyz100 or xyz100["metrics"]["structure_4h_resampled_from_1h"]["status"] != "OK":
            eq_regime = "INSUFFICIENT_HISTORY"
        else:
            idx_gap = float(xyz100["metrics"]["structure_4h_resampled_from_1h"]["value"])
            if idx_gap > 0.20 and (e_pct or 0) >= 60.0:
                eq_regime = "TRENDING_UP"
            elif idx_gap < -0.20 and (e_pct or 0) <= 40.0:
                eq_regime = "TRENDING_DOWN"
            else:
                eq_regime = "RANGE_BOUND"

        # 3. Commodities regime (excluding NO_BOOK instruments such as xyz:URANIUM)
        comm_items = [
            v for v in symbols_intel.values() if v["asset_class"] == "GOLD" and v["liquidity_status"] == "ACTIVE"
        ]
        m_pos, m_tot, m_pct = _breadth(comm_items)
        metals_syms = [s for s in ("PAXG", "xyz:GOLD", "xyz:SILVER") if s in symbols_intel and symbols_intel[s]["liquidity_status"] == "ACTIVE"]
        energy_syms = [s for s in ("xyz:CL", "xyz:COPPER", "xyz:NATGAS") if s in symbols_intel and symbols_intel[s]["liquidity_status"] == "ACTIVE"]
        if m_tot < 2:
            comm_regime = "INSUFFICIENT_HISTORY"
        else:
            metals_avg = float(np.mean([
                float(symbols_intel[s]["metrics"]["return_24h_from_1h_native_pct"]["value"])
                for s in metals_syms
                if symbols_intel[s]["metrics"]["return_24h_from_1h_native_pct"]["value"] is not None
            ])) if metals_syms else 0.0
            energy_avg = float(np.mean([
                float(symbols_intel[s]["metrics"]["return_24h_from_1h_native_pct"]["value"])
                for s in energy_syms
                if symbols_intel[s]["metrics"]["return_24h_from_1h_native_pct"]["value"] is not None
            ])) if energy_syms else 0.0
            if (metals_avg > 0.5 and energy_avg < -0.5) or (metals_avg < -0.5 and energy_avg > 0.5):
                comm_regime = "DIVERGENT"
            elif (m_pct or 0) >= 65.0:
                comm_regime = "TRENDING_UP"
            elif (m_pct or 0) <= 35.0:
                comm_regime = "TRENDING_DOWN"
            else:
                comm_regime = "RANGE_BOUND"

        # 4. Separate aggregate volatility regime
        vol_rank = {"LOW": 0, "NORMAL": 1, "ELEVATED": 2, "EXTREME": 3}
        known_vols = [
            v["volatility_regime_30d"]["regime"]
            for v in symbols_intel.values()
            if v["liquidity_status"] == "ACTIVE" and v["volatility_regime_30d"]["regime"] in vol_rank
        ]
        if not known_vols:
            agg_vol = "INSUFFICIENT_HISTORY"
        else:
            # Conservative: use upper-quartile volatility regime across active universe
            ordered = sorted(known_vols, key=lambda r: vol_rank[r])
            agg_vol = ordered[int(0.75 * (len(ordered) - 1))]

        return {
            "crypto": {"regime": crypto_regime, "breadth_positive": c_pos, "breadth_total": c_tot, "breadth_pct": c_pct},
            "equities": {
                "regime": eq_regime,
                "breadth_positive": e_pos,
                "breadth_total": e_tot,
                "breadth_pct": e_pct,
                "us_equity_session": session_info,
            },
            "commodities": {"regime": comm_regime, "breadth_positive": m_pos, "breadth_total": m_tot, "breadth_pct": m_pct},
            "volatility": {"regime": agg_vol, "active_symbols_classified": len(known_vols)},
        }

    def build_digest(self, as_of: Optional[datetime] = None) -> dict[str, Any]:
        t0 = time.monotonic()
        now_utc = _as_utc(as_of) if as_of is not None else datetime.now(timezone.utc)
        session_info = classify_us_equity_session(now_utc)

        symbols_intel: dict[str, dict[str, Any]] = {}
        for cls in ("CRYPTO", "EQUITY_PERP", "GOLD"):
            for inst in self.market_data.get_instruments_by_class(cls):
                symbols_intel[inst.symbol] = self._compute_symbol_intel(inst.symbol, cls, now_utc, session_info)

        regimes = self._classify_asset_class_regimes(symbols_intel, session_info)
        build_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            "generated_at": now_utc.isoformat(),
            "build_ms": build_ms,
            "us_equity_session": session_info,
            "regimes": regimes,
            "symbols_count": len(symbols_intel),
            "symbols": symbols_intel,
        }
