from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.db.session import Base, build_engine, get_sqlite_lock_metrics, reset_sqlite_lock_metrics
from app.models.domain import Candle, FundingObservation
from app.services.autopilot import AutoPilotWorker, pipeline_run_lock
from app.services.market_data import MarketDataService


def test_sqlite_wal_and_busy_timeout_on_file_db(tmp_path: Path):
    db_file = tmp_path / "wal_check.db"
    eng = build_engine(f"sqlite:///{db_file}")
    try:
        with eng.connect() as conn:
            journal = str(conn.execute(text("PRAGMA journal_mode;")).scalar_one()).lower()
            busy_timeout = int(conn.execute(text("PRAGMA busy_timeout;")).scalar_one())
            sync_mode = int(conn.execute(text("PRAGMA synchronous;")).scalar_one())
            assert journal == "wal"
            assert busy_timeout == 15000
            assert sync_mode == 1  # NORMAL
    finally:
        eng.dispose()


class _FakeInsertOnlyClient:
    def __init__(self, candle_rows: list[dict[str, Any]], funding_rows: list[dict[str, Any]]):
        self._candles = candle_rows
        self._funding = funding_rows

    def fetch_candles(self, symbol: str, interval: str = "1h", lookback_bars: int = 200) -> list[dict[str, Any]]:
        return list(self._candles)

    def fetch_funding_history(
        self, symbol: str, start_time_ms: int, end_time_ms: int | None = None
    ) -> list[dict[str, Any]]:
        return list(self._funding)


def test_sync_candles_and_funding_insert_missing_only(tmp_path: Path):
    db_file = tmp_path / "insert_only.db"
    eng = build_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=eng)

    t1 = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    t2 = t1 + timedelta(hours=1)

    try:
        with Session() as db:
            db.add(
                Candle(
                    symbol="BTC",
                    interval="1h",
                    open_time=t1,
                    close_time=t1 + timedelta(hours=1) - timedelta(milliseconds=1),
                    open=100.0,
                    high=105.0,
                    low=99.0,
                    close=102.0,
                    volume=10.0,
                    trade_count=5,
                    source="hyperliquid:live_sync",
                )
            )
            db.add(
                FundingObservation(
                    symbol="BTC",
                    funding_rate=0.0001,
                    premium=0.0002,
                    source="hyperliquid:live_sync",
                    observed_at=t1,
                )
            )
            db.commit()

            # Mock client returns conflicting values for t1 and new values for t2
            fake_client = _FakeInsertOnlyClient(
                candle_rows=[
                    {
                        "open_time": t1,
                        "close_time": t1 + timedelta(hours=1) - timedelta(milliseconds=1),
                        "open": 999.0,
                        "high": 999.0,
                        "low": 999.0,
                        "close": 999.0,
                        "volume": 999.0,
                        "trade_count": 999,
                    },
                    {
                        "open_time": t2,
                        "close_time": t2 + timedelta(hours=1) - timedelta(milliseconds=1),
                        "open": 102.0,
                        "high": 108.0,
                        "low": 101.0,
                        "close": 107.0,
                        "volume": 20.0,
                        "trade_count": 12,
                    },
                ],
                funding_rows=[
                    {"time_ms": int(t1.timestamp() * 1000), "observed_at": t1, "funding_rate": 0.9999, "premium": 0.9999},
                    {"time_ms": int(t2.timestamp() * 1000), "observed_at": t2, "funding_rate": 0.0003, "premium": 0.0004},
                ],
            )
            settings = Settings()
            mds = MarketDataService(db, settings, client=fake_client)  # type: ignore[arg-type]

            c_res = mds.sync_candles("BTC", interval="1h", lookback_bars=10, source="hyperliquid:candle_backfill")
            assert c_res["inserted"] == 1
            assert c_res["skipped_existing"] == 1

            f_res = mds.sync_funding_history("BTC", days=1, source="hyperliquid:funding_backfill", page_sleep_seconds=0.0)
            assert f_res["inserted"] == 1
            assert f_res["skipped_existing"] == 1

            # Verify t1 rows were NOT overwritten
            c1 = db.execute(
                select(Candle).where(Candle.symbol == "BTC", Candle.interval == "1h", Candle.open_time == t1)
            ).scalar_one()
            assert c1.open == 100.0
            assert c1.close == 102.0
            assert c1.source == "hyperliquid:live_sync"

            c2 = db.execute(
                select(Candle).where(Candle.symbol == "BTC", Candle.interval == "1h", Candle.open_time == t2)
            ).scalar_one()
            assert c2.close == 107.0
            assert c2.source == "hyperliquid:candle_backfill"

            f1 = db.execute(
                select(FundingObservation).where(FundingObservation.symbol == "BTC", FundingObservation.observed_at == t1)
            ).scalar_one()
            assert f1.funding_rate == 0.0001
            assert f1.source == "hyperliquid:live_sync"

            f2 = db.execute(
                select(FundingObservation).where(FundingObservation.symbol == "BTC", FundingObservation.observed_at == t2)
            ).scalar_one()
            assert f2.funding_rate == 0.0003
            assert f2.source == "hyperliquid:funding_backfill"
    finally:
        eng.dispose()


def test_decoupled_autopilot_sync_runs_while_pipeline_blocks():
    reset_sqlite_lock_metrics()
    worker = AutoPilotWorker()
    worker.sync_interval_seconds = 0.05  # type: ignore[assignment]
    worker.pipeline_interval_seconds = 0.05  # type: ignore[assignment]

    sync_ticks: list[float] = []
    pipeline_started = threading.Event()
    release_pipeline = threading.Event()
    pipeline_done = threading.Event()

    def fake_sync() -> None:
        sync_ticks.append(time.monotonic())
        done = time.monotonic()
        if worker._last_sync_completed_mono is not None:
            worker._sync_intervals_s.append(round(done - worker._last_sync_completed_mono, 3))
        worker._last_sync_completed_mono = done
        worker.last_sync_at = datetime.now(timezone.utc).isoformat()

    def fake_pipeline() -> None:
        pipeline_started.set()
        release_pipeline.wait(timeout=5.0)
        worker.cycles_completed += 1
        pipeline_done.set()

    worker._run_sync_and_mtm = fake_sync  # type: ignore[method-assign]
    worker._run_pipeline_pass = fake_pipeline  # type: ignore[method-assign]

    async def run() -> None:
        worker.enabled = True
        worker.start()
        # Wait for pipeline to start blocking, then verify sync keeps ticking independently
        for _ in range(50):
            if pipeline_started.is_set():
                break
            await asyncio.sleep(0.02)
        assert pipeline_started.is_set()
        # Execute sync on dedicated _sync_executor while _pipeline_executor thread remains blocked
        loop = asyncio.get_running_loop()
        t0 = time.monotonic()
        await loop.run_in_executor(worker._sync_executor, worker._run_sync_and_mtm)
        await loop.run_in_executor(worker._sync_executor, worker._run_sync_and_mtm)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert elapsed_ms < 500.0
        assert len(sync_ticks) >= 2
        release_pipeline.set()
        assert await asyncio.to_thread(pipeline_done.wait, 2.0)
        await worker.stop()

    asyncio.run(run())
    assert get_sqlite_lock_metrics()["sqlite_busy_count"] == 0
    assert worker.cycles_completed == 1
    st = worker.status()
    assert "sync_running" in st and "pipeline_running" in st and "telemetry" in st


def test_pipeline_run_lock_prevents_overlap():
    assert pipeline_run_lock.acquire(blocking=False)
    try:
        assert not pipeline_run_lock.acquire(blocking=False)
    finally:
        pipeline_run_lock.release()
    assert pipeline_run_lock.acquire(blocking=False)
    pipeline_run_lock.release()
