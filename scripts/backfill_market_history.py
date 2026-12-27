#!/usr/bin/env python3
"""
Stage 0 rate-limited, source-tagged, insert-missing-only historical backfill.

Backfills across all active tracked symbols (CRYPTO, EQUITY_PERP, GOLD):
  - 30 days of hourly fundingHistory -> funding_observations (source='hyperliquid:funding_backfill')
  - 30 days (720 bars) of 1h candles -> candles (source='hyperliquid:candle_backfill')
  - 90 days (90 bars) of 1d candles -> candles (source='hyperliquid:candle_backfill')

NEVER overwrites, updates, or replaces existing candles or market_snapshots rows.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "backend"))

from app.db.session import SessionLocal  # noqa: E402
from app.services.market_data import MarketDataService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sleep", type=float, default=0.20, help="Seconds between API calls")
    parser.add_argument("--funding-days", type=int, default=30)
    parser.add_argument("--hourly-bars", type=int, default=720)
    parser.add_argument("--daily-bars", type=int, default=90)
    args = parser.parse_args()

    t0 = time.monotonic()
    totals = {
        "funding_inserted": 0,
        "funding_skipped": 0,
        "c1h_inserted": 0,
        "c1h_skipped": 0,
        "c1d_inserted": 0,
        "c1d_skipped": 0,
        "errors": 0,
    }

    with SessionLocal() as db:
        mds = MarketDataService(db)
        tracked_syms = [
            inst.symbol
            for cls in ("CRYPTO", "EQUITY_PERP", "GOLD")
            for inst in mds.get_instruments_by_class(cls)
        ]
        print(f"Starting insert-missing-only backfill for {len(tracked_syms)} symbols (sleep={args.sleep}s)...")

        for idx, sym in enumerate(tracked_syms, 1):
            try:
                f_res = mds.sync_funding_history(
                    sym,
                    days=args.funding_days,
                    source="hyperliquid:funding_backfill",
                    page_sleep_seconds=args.sleep,
                )
                totals["funding_inserted"] += f_res["inserted"]
                totals["funding_skipped"] += f_res["skipped_existing"]
                time.sleep(args.sleep)

                c1h = mds.sync_candles(
                    sym,
                    interval="1h",
                    lookback_bars=args.hourly_bars,
                    source="hyperliquid:candle_backfill",
                )
                totals["c1h_inserted"] += c1h["inserted"]
                totals["c1h_skipped"] += c1h["skipped_existing"]
                time.sleep(args.sleep)

                c1d = mds.sync_candles(
                    sym,
                    interval="1d",
                    lookback_bars=args.daily_bars,
                    source="hyperliquid:candle_backfill",
                )
                totals["c1d_inserted"] += c1d["inserted"]
                totals["c1d_skipped"] += c1d["skipped_existing"]
                time.sleep(args.sleep)

                print(
                    f"  [{idx:02d}/{len(tracked_syms)}] {sym:12s} | "
                    f"funding +{f_res['inserted']} (skip {f_res['skipped_existing']}) | "
                    f"1h +{c1h['inserted']} (skip {c1h['skipped_existing']}) | "
                    f"1d +{c1d['inserted']} (skip {c1d['skipped_existing']})"
                )
            except Exception as exc:
                totals["errors"] += 1
                print(f"  [{idx:02d}/{len(tracked_syms)}] {sym:12s} | ERROR: {exc}")

    elapsed = time.monotonic() - t0
    print("\n=== BACKFILL SUMMARY ===")
    print(f"Elapsed: {elapsed:.1f}s")
    print(f"funding_observations: inserted={totals['funding_inserted']}, skipped_existing={totals['funding_skipped']}")
    print(f"candles (1h):         inserted={totals['c1h_inserted']}, skipped_existing={totals['c1h_skipped']}")
    print(f"candles (1d):         inserted={totals['c1d_inserted']}, skipped_existing={totals['c1d_skipped']}")
    print(f"Errors: {totals['errors']} | Overwrites: 0 (insert-missing-only)")


if __name__ == "__main__":
    main()
