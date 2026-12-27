from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timezone
import threading
import time
from typing import Any, Optional

from app.agents.discovery import AIDiscoveryEngine
from app.agents.pipeline import MultiAgentTradingPipeline
from app.agents.scribe import ScribeAgent
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.session import SessionLocal, get_sqlite_lock_metrics
from app.services.market_data import MarketDataService
from app.services.paper_trading import STREAM_A, STREAM_B, PaperTradingEngine

logger = get_logger(__name__)

# Shared process-wide mutex preventing overlapping control pipeline cycles
# between AutoPilotWorker and manual POST /api/pipeline/run.
pipeline_run_lock = threading.Lock()


def _percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


class AutoPilotWorker:
    """
    Decoupled background scheduler for hands-free PAPER/TESTNET operation.
    - Runs 60s Hyperliquid snapshot sync + MTM on a dedicated 1-worker thread executor (`hl_sync`).
    - Runs 900s candle sync + 9-agent pipeline on a separate 1-worker thread executor (`ctrl_pipeline`),
      guarded by `pipeline_run_lock` so slow LLM debates never stall snapshot syncs.
    - Measures event-loop lag, sync intervals, sync durations, and SQLite lock/commit metrics.
    - Respects Kill Switch and Risk Lockouts at all times.
    - Defaults to OFF on startup until explicitly enabled by the owner.
    """

    def __init__(self):
        self.enabled: bool = False
        self.sync_running: bool = False
        self.pipeline_running: bool = False
        self.sync_interval_seconds: int = 60
        self.pipeline_interval_seconds: int = 900  # 15 minutes
        self.last_sync_at: Optional[str] = None
        self.last_pipeline_at: Optional[str] = None
        self.last_error: Optional[str] = None
        self.cycles_completed: int = 0
        self._last_sync_mono: float = 0.0
        self._last_pipeline_mono: float = 0.0
        self._last_prune_mono: float = 0.0
        self._last_sync_completed_mono: Optional[float] = None
        self._sync_intervals_s: deque[float] = deque(maxlen=200)
        self._sync_durations_ms: deque[float] = deque(maxlen=200)
        self._event_loop_lag_ms: deque[float] = deque(maxlen=500)
        self._sync_executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hl_sync")
        self._pipeline_executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ctrl_pipeline")
        self._sync_task: Optional[asyncio.Task[None]] = None
        self._pipeline_task: Optional[asyncio.Task[None]] = None
        self._lag_probe_task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None

    @property
    def running_now(self) -> bool:
        return self.sync_running or self.pipeline_running

    def start(self) -> None:
        if self._stop_event is None or self._stop_event.is_set():
            self._stop_event = asyncio.Event()
        if self._sync_task is None or self._sync_task.done():
            self._sync_task = asyncio.create_task(self._sync_loop(), name="autopilot_sync_worker")
        if self._pipeline_task is None or self._pipeline_task.done():
            self._pipeline_task = asyncio.create_task(self._pipeline_loop(), name="autopilot_pipeline_worker")
        if self._lag_probe_task is None or self._lag_probe_task.done():
            self._lag_probe_task = asyncio.create_task(self._event_loop_lag_probe(), name="autopilot_loop_lag_probe")

    async def stop(self) -> None:
        self.enabled = False
        if self._stop_event is not None:
            self._stop_event.set()
        for task in (self._sync_task, self._pipeline_task, self._lag_probe_task):
            if task and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    def configure(
        self,
        *,
        enabled: bool,
        sync_interval_seconds: Optional[int] = None,
        pipeline_interval_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        if sync_interval_seconds is not None:
            self.sync_interval_seconds = max(15, min(3600, int(sync_interval_seconds)))
        if pipeline_interval_seconds is not None:
            self.pipeline_interval_seconds = max(60, min(14400, int(pipeline_interval_seconds)))
        was_enabled = self.enabled
        self.enabled = enabled
        if enabled and not was_enabled:
            # Trigger an immediate first sync & pipeline pass when turned ON
            self._last_sync_mono = 0.0
            self._last_pipeline_mono = 0.0
            self.last_error = None
        return self.status()

    def telemetry(self) -> dict[str, Any]:
        intervals = list(self._sync_intervals_s)
        durations = list(self._sync_durations_ms)
        lags = list(self._event_loop_lag_ms)
        gt_120 = sum(1 for x in intervals if x > 120.0)
        return {
            "sync_intervals_s": {
                "samples": len(intervals),
                "p50": _percentile(intervals, 50),
                "p90": _percentile(intervals, 90),
                "p95": _percentile(intervals, 95),
                "p99": _percentile(intervals, 99),
                "max": round(max(intervals), 3) if intervals else 0.0,
                "gt_120s_count": gt_120,
                "gt_120s_pct": round((gt_120 / len(intervals)) * 100.0, 2) if intervals else 0.0,
            },
            "sync_durations_ms": {
                "samples": len(durations),
                "p50": _percentile(durations, 50),
                "p95": _percentile(durations, 95),
                "max": round(max(durations), 3) if durations else 0.0,
            },
            "event_loop_lag_ms": {
                "samples": len(lags),
                "p50": _percentile(lags, 50),
                "p95": _percentile(lags, 95),
                "max": round(max(lags), 3) if lags else 0.0,
            },
            "sqlite": get_sqlite_lock_metrics(),
        }

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "running_now": self.running_now,
            "sync_running": self.sync_running,
            "pipeline_running": self.pipeline_running,
            "sync_interval_seconds": self.sync_interval_seconds,
            "pipeline_interval_seconds": self.pipeline_interval_seconds,
            "last_sync_at": self.last_sync_at,
            "last_pipeline_at": self.last_pipeline_at,
            "cycles_completed": self.cycles_completed,
            "last_error": self.last_error,
            "telemetry": self.telemetry(),
        }

    def _run_sync_and_mtm(self) -> None:
        t_start = time.monotonic()
        settings = get_settings()
        with SessionLocal() as db:
            paper = PaperTradingEngine(db, settings, stream=STREAM_A)
            ctrl, _ = paper.ensure_initialized()
            if ctrl.kill_switch_active:
                return
            mds = MarketDataService(db, settings)
            mds.sync_instruments_and_snapshots()
            for stream_name in (STREAM_A, STREAM_B):
                stream_paper = paper if stream_name == STREAM_A else PaperTradingEngine(db, settings, stream=stream_name)
                open_pos = stream_paper.get_open_positions("PAPER")
                if open_pos:
                    prices: dict[str, float] = {}
                    funding_rates: dict[str, float] = {}
                    for p in open_pos:
                        snap = mds.get_latest_snapshot(p.symbol)
                        if snap:
                            prices[p.symbol] = snap["mid_price"]
                            if snap.get("funding_rate") is not None:
                                funding_rates[p.symbol] = float(snap["funding_rate"])
                    if prices:
                        stream_paper.mark_to_market(prices, funding_rates=funding_rates)
            # Periodic snapshot retention pruning (at most once every 6 hours)
            now_mono = time.monotonic()
            if (now_mono - self._last_prune_mono) >= 21600.0:
                mds.prune_old_snapshots()
                self._last_prune_mono = now_mono
            done_mono = time.monotonic()
            self._sync_durations_ms.append(round((done_mono - t_start) * 1000.0, 3))
            if self._last_sync_completed_mono is not None:
                self._sync_intervals_s.append(round(done_mono - self._last_sync_completed_mono, 3))
            self._last_sync_completed_mono = done_mono
            self.last_sync_at = datetime.now(timezone.utc).isoformat()

    def _run_pipeline_pass(self) -> None:
        if not pipeline_run_lock.acquire(blocking=False):
            logger.info("autopilot_pipeline_skipped_already_running")
            return
        try:
            settings = get_settings()
            with SessionLocal() as db:
                paper = PaperTradingEngine(db, settings)
                ctrl, _ = paper.ensure_initialized()
                if ctrl.kill_switch_active or ctrl.drawdown_lockout or ctrl.daily_loss_lockout or ctrl.weekly_loss_lockout:
                    return
                mds = MarketDataService(db, settings)
                tracked_syms = [
                    inst.symbol
                    for cls in ("CRYPTO", "GOLD", "EQUITY_PERP")
                    for inst in mds.get_instruments_by_class(cls)
                ] or ["BTC", "ETH", "SOL", "PAXG"]
                for sym in tracked_syms:
                    try:
                        mds.sync_candles(sym, interval="1h", lookback_bars=200)
                    except Exception as exc:
                        logger.warning("autopilot_candle_sync_error", symbol=sym, error=str(exc))
                pipeline = MultiAgentTradingPipeline(db, settings)
                res = pipeline.run_cycle(interval="1h")
                self.cycles_completed += 1
                self.last_pipeline_at = datetime.now(timezone.utc).isoformat()
                ScribeAgent(db).record_event(
                    event_type="AUTOPILOT_CYCLE",
                    actor="BOSS",
                    summary=f"Auto-Pilot cycle #{self.cycles_completed}: {res.get('proposals_total', 0)} proposals, {res.get('executed', 0)} executed.",
                    payload={"cycle": self.cycles_completed, "status": res.get("status")},
                )
                # Phase 2: Optional isolated Stream B (AI discovery) — OFF by default
                if settings.enable_stream_b_ai_discovery and ctrl.trading_mode.upper() == "PAPER":
                    try:
                        b_res = AIDiscoveryEngine(db, settings).run_stream_b_cycle(interval="1h")
                        logger.info("stream_b_cycle_completed", result=b_res)
                    except Exception as b_exc:
                        logger.warning("stream_b_cycle_error", error=str(b_exc))
        finally:
            pipeline_run_lock.release()

    async def _event_loop_lag_probe(self) -> None:
        assert self._stop_event is not None
        probe_interval = 1.0
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=probe_interval)
            if self._stop_event.is_set():
                break
            lag_ms = max(0.0, ((time.monotonic() - t0) - probe_interval) * 1000.0)
            self._event_loop_lag_ms.append(round(lag_ms, 3))

    async def _sync_loop(self) -> None:
        assert self._stop_event is not None
        loop = asyncio.get_running_loop()
        while not self._stop_event.is_set():
            try:
                if self.enabled and (time.monotonic() - self._last_sync_mono) >= self.sync_interval_seconds:
                    self.sync_running = True
                    self._last_sync_mono = time.monotonic()
                    try:
                        await loop.run_in_executor(self._sync_executor, self._run_sync_and_mtm)
                        self.last_error = None
                    except Exception as exc:
                        self.last_error = str(exc)
                        logger.warning("autopilot_sync_error", error=str(exc))
                    finally:
                        self.sync_running = False
            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("autopilot_sync_loop_error", error=str(exc))

            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)

    async def _pipeline_loop(self) -> None:
        assert self._stop_event is not None
        loop = asyncio.get_running_loop()
        while not self._stop_event.is_set():
            try:
                if self.enabled and (time.monotonic() - self._last_pipeline_mono) >= self.pipeline_interval_seconds:
                    self.pipeline_running = True
                    self._last_pipeline_mono = time.monotonic()
                    try:
                        await loop.run_in_executor(self._pipeline_executor, self._run_pipeline_pass)
                        self.last_error = None
                    except Exception as exc:
                        self.last_error = str(exc)
                        logger.warning("autopilot_pipeline_error", error=str(exc))
                    finally:
                        self.pipeline_running = False
            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("autopilot_pipeline_loop_error", error=str(exc))

            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)


autopilot_worker = AutoPilotWorker()
