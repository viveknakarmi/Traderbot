from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timezone
import time
from typing import Any, Optional

from app.agents.pipeline import MultiAgentTradingPipeline
from app.agents.scribe import ScribeAgent
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.services.market_data import MarketDataService
from app.services.paper_trading import PaperTradingEngine

logger = get_logger(__name__)


class AutoPilotWorker:
    """
    Toggleable background scheduler for hands-free PAPER/TESTNET operation.
    - Syncs live Hyperliquid snapshots & marks open paper positions to market every `sync_interval_seconds`.
    - Syncs 1h candles & runs the 9-agent pipeline every `pipeline_interval_seconds`.
    - Respects Kill Switch and Risk Lockouts at all times.
    - Defaults to OFF on startup until explicitly enabled by the owner.
    """

    def __init__(self):
        self.enabled: bool = False
        self.running_now: bool = False
        self.sync_interval_seconds: int = 60
        self.pipeline_interval_seconds: int = 900  # 15 minutes
        self.last_sync_at: Optional[str] = None
        self.last_pipeline_at: Optional[str] = None
        self.last_error: Optional[str] = None
        self.cycles_completed: int = 0
        self._last_sync_mono: float = 0.0
        self._last_pipeline_mono: float = 0.0
        self._last_prune_mono: float = 0.0
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event = asyncio.Event()
            self._task = asyncio.create_task(self._loop(), name="autopilot_worker")

    async def stop(self) -> None:
        self.enabled = False
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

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

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "running_now": self.running_now,
            "sync_interval_seconds": self.sync_interval_seconds,
            "pipeline_interval_seconds": self.pipeline_interval_seconds,
            "last_sync_at": self.last_sync_at,
            "last_pipeline_at": self.last_pipeline_at,
            "cycles_completed": self.cycles_completed,
            "last_error": self.last_error,
        }

    def _run_sync_and_mtm(self) -> None:
        settings = get_settings()
        with SessionLocal() as db:
            paper = PaperTradingEngine(db, settings)
            ctrl, _ = paper.ensure_initialized()
            if ctrl.kill_switch_active:
                return
            mds = MarketDataService(db, settings)
            mds.sync_instruments_and_snapshots()
            open_pos = paper.get_open_positions("PAPER")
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
                    paper.mark_to_market(prices, funding_rates=funding_rates)
            # Periodic snapshot retention pruning (at most once every 6 hours)
            now_mono = time.monotonic()
            if (now_mono - self._last_prune_mono) >= 21600.0:
                mds.prune_old_snapshots()
                self._last_prune_mono = now_mono
            self.last_sync_at = datetime.now(timezone.utc).isoformat()

    def _run_pipeline_pass(self) -> None:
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

    async def _loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                if self.enabled:
                    now = time.monotonic()
                    need_sync = (now - self._last_sync_mono) >= self.sync_interval_seconds
                    need_pipeline = (now - self._last_pipeline_mono) >= self.pipeline_interval_seconds

                    if need_sync or need_pipeline:
                        self.running_now = True
                        try:
                            if need_sync:
                                await asyncio.to_thread(self._run_sync_and_mtm)
                                self._last_sync_mono = time.monotonic()
                            if need_pipeline:
                                await asyncio.to_thread(self._run_pipeline_pass)
                                self._last_pipeline_mono = time.monotonic()
                            self.last_error = None
                        except Exception as exc:
                            self.last_error = str(exc)
                            logger.warning("autopilot_cycle_error", error=str(exc))
                        finally:
                            self.running_now = False
            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("autopilot_loop_error", error=str(exc))

            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)


autopilot_worker = AutoPilotWorker()
