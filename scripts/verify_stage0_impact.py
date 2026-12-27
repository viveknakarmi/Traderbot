#!/usr/bin/env python3
"""
Stage 0 impact verification script (read-only).

Captures a pinned baseline snapshot of indicators, signals across all 6 strategies,
bar depths, and checksums of existing candles/snapshots BEFORE backfill, then
compares AFTER backfill at the exact same pinned timestamps.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from typing import Any, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "backend"))

from sqlalchemy import desc, func, select  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.models.domain import Candle, FundingObservation, MarketSnapshot  # noqa: E402
from app.services.market_data import MarketDataService  # noqa: E402
from app.strategies.engine import (  # noqa: E402
    DEFAULT_STRATEGY_PARAMS,
    QuantitativeStrategyEngine,
    candles_to_df,
    compute_atr,
    compute_rsi,
)


def _candles_up_to(
    db: Any,
    symbol: str,
    interval: str,
    limit: int,
    as_of_iso: Optional[str] = None,
) -> list[dict[str, Any]]:
    stmt = select(Candle).where(Candle.symbol == symbol, Candle.interval == interval)
    if as_of_iso:
        as_of_dt = datetime.fromisoformat(as_of_iso)
        stmt = stmt.where(Candle.open_time <= as_of_dt)
    rows = list(db.execute(stmt.order_by(desc(Candle.open_time)).limit(limit)).scalars().all())
    rows.reverse()
    return [
        {
            "open_time": r.open_time.isoformat(),
            "close_time": r.close_time.isoformat(),
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": r.close,
            "volume": r.volume,
            "trade_count": r.trade_count,
        }
        for r in rows
    ]


def _compute_indicators(candles: list[dict[str, Any]]) -> dict[str, Optional[float]]:
    if not candles:
        return {}
    df = candles_to_df(candles)
    if df.empty:
        return {}
    close = df["close"]
    out: dict[str, Optional[float]] = {}
    if len(df) >= 26:
        out["ema_12"] = round(float(close.ewm(span=12, adjust=False).mean().iloc[-1]), 8)
        out["ema_26"] = round(float(close.ewm(span=26, adjust=False).mean().iloc[-1]), 8)
    if len(df) >= 15:
        out["rsi_14"] = round(float(compute_rsi(close, 14).iloc[-1]), 6)
        atr_val = compute_atr(df, 14).iloc[-1]
        out["atr_14"] = round(float(atr_val), 8) if atr_val == atr_val else None
    if len(df) >= 20:
        ma = close.rolling(20).mean().iloc[-1]
        sd = close.rolling(20).std().iloc[-1]
        last_c = float(close.iloc[-1])
        if ma == ma and sd == sd and sd > 0:
            out["bb_mid"] = round(float(ma), 8)
            out["bb_upper"] = round(float(ma + 2.0 * sd), 8)
            out["bb_lower"] = round(float(ma - 2.0 * sd), 8)
            out["z_score"] = round(float((last_c - ma) / sd), 6)
    return out


def _candle_slice_hash(candles: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for c in candles:
        row_str = f"{c['open_time']}|{c['open']}|{c['high']}|{c['low']}|{c['close']}|{c['volume']}\n"
        h.update(row_str.encode("utf-8"))
    return h.hexdigest()[:16]


def _capture_snapshot(pinned_map: Optional[dict[str, Optional[str]]] = None) -> dict[str, Any]:
    engine = QuantitativeStrategyEngine()
    with SessionLocal() as db:
        mds = MarketDataService(db)
        tracked_syms = [
            inst.symbol
            for cls in ("CRYPTO", "EQUITY_PERP", "GOLD")
            for inst in mds.get_instruments_by_class(cls)
        ]

        max_snap_id = int(db.execute(select(func.coalesce(func.max(MarketSnapshot.id), 0))).scalar_one())
        total_snaps = int(db.execute(select(func.count(MarketSnapshot.id))).scalar_one())

        per_symbol: dict[str, Any] = {}
        for sym in tracked_syms:
            total_1h = int(
                db.execute(
                    select(func.count(Candle.id)).where(Candle.symbol == sym, Candle.interval == "1h")
                ).scalar_one()
            )
            total_1d = int(
                db.execute(
                    select(func.count(Candle.id)).where(Candle.symbol == sym, Candle.interval == "1d")
                ).scalar_one()
            )
            total_fund = int(
                db.execute(
                    select(func.count(FundingObservation.id)).where(FundingObservation.symbol == sym)
                ).scalar_one()
            )

            pinned_as_of = pinned_map.get(sym) if pinned_map is not None else None
            candles_150 = _candles_up_to(db, sym, "1h", limit=150, as_of_iso=pinned_as_of)
            if pinned_map is None:
                pinned_as_of = candles_150[-1]["open_time"] if candles_150 else None

            snap = mds.get_latest_snapshot(sym)
            indicators = _compute_indicators(candles_150)

            signals: list[dict[str, Any]] = []
            if snap and candles_150:
                sigs = engine.evaluate_all(
                    symbol=sym,
                    candles=candles_150,
                    snapshot=snap,
                    enabled_strategies=DEFAULT_STRATEGY_PARAMS,
                )
                for s in sigs:
                    signals.append(
                        {
                            "strategy_name": s.strategy_name,
                            "side": s.side,
                            "entry_price": s.entry_price,
                            "stop_loss": s.stop_loss,
                            "take_profit": s.take_profit,
                            "proposed_rr": s.proposed_rr,
                            "signal_strength": s.signal_strength,
                        }
                    )

            per_symbol[sym] = {
                "pinned_as_of": pinned_as_of,
                "candles_1h_total": total_1h,
                "candles_1d_total": total_1d,
                "funding_obs_total": total_fund,
                "backtest_1h_depth_capped_600": min(600, total_1h),
                "latest_150_hash": _candle_slice_hash(candles_150),
                "indicators": indicators,
                "signals": signals,
            }

        return {
            "total_market_snapshots": total_snaps,
            "max_market_snapshot_id": max_snap_id,
            "symbols": per_symbol,
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["snapshot", "compare"], required=True)
    parser.add_argument("--out", type=str, help="Output JSON path for snapshot mode")
    parser.add_argument("--baseline", type=str, help="Baseline JSON path for compare mode")
    args = parser.parse_args()

    if args.mode == "snapshot":
        if not args.out:
            raise SystemExit("--out is required for snapshot mode")
        data = _capture_snapshot()
        Path(args.out).write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"Captured Stage 0 pre-backfill snapshot for {len(data['symbols'])} symbols -> {args.out}")
        print(f"  market_snapshots: {data['total_market_snapshots']} (max_id={data['max_market_snapshot_id']})")
        return

    if not args.baseline:
        raise SystemExit("--baseline is required for compare mode")
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    pinned_map = {sym: info["pinned_as_of"] for sym, info in baseline["symbols"].items()}
    after = _capture_snapshot(pinned_map=pinned_map)

    indicator_diffs: list[str] = []
    signal_diffs: list[str] = []
    hash_diffs: list[str] = []
    depth_changes: list[str] = []

    for sym in sorted(baseline["symbols"]):
        b = baseline["symbols"][sym]
        a = after["symbols"][sym]
        if b["latest_150_hash"] != a["latest_150_hash"]:
            hash_diffs.append(f"{sym}: hash {b['latest_150_hash']} -> {a['latest_150_hash']}")
        if b["indicators"] != a["indicators"]:
            indicator_diffs.append(f"{sym}: {b['indicators']} -> {a['indicators']}")
        if b["signals"] != a["signals"]:
            signal_diffs.append(f"{sym}: {b['signals']} -> {a['signals']}")
        if (
            b["candles_1h_total"] != a["candles_1h_total"]
            or b["candles_1d_total"] != a["candles_1d_total"]
            or b["funding_obs_total"] != a["funding_obs_total"]
        ):
            depth_changes.append(
                f"{sym}: 1h {b['candles_1h_total']}->{a['candles_1h_total']} "
                f"(bt={b['backtest_1h_depth_capped_600']}->{a['backtest_1h_depth_capped_600']}), "
                f"1d {b['candles_1d_total']}->{a['candles_1d_total']}, "
                f"funding {b['funding_obs_total']}->{a['funding_obs_total']}"
            )

    print("=== STAGE 0 PINNED BACKFILL IMPACT REPORT ===")
    print(f"Symbols compared: {len(baseline['symbols'])}")
    print(f"market_snapshots: {baseline['total_market_snapshots']} -> {after['total_market_snapshots']} (delta={after['total_market_snapshots'] - baseline['total_market_snapshots']})")
    print(f"Existing latest-150 1h candle hash changes: {len(hash_diffs)}")
    print(f"Indicator diffs at pinned as_of_open_time: {len(indicator_diffs)}")
    print(f"Signal diffs across all 6 strategies at pinned as_of_open_time: {len(signal_diffs)}")
    for d in hash_diffs:
        print("  [HASH DIFF]", d)
    for d in indicator_diffs:
        print("  [INDICATOR DIFF]", d)
    for d in signal_diffs:
        print("  [SIGNAL DIFF]", d)

    print(f"\nDepth changes ({len(depth_changes)} symbols expanded):")
    for line in depth_changes:
        print(" ", line)

    if hash_diffs or indicator_diffs or signal_diffs:
        sys.exit(2)


if __name__ == "__main__":
    main()
