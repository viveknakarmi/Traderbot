"""
Out-of-band Shadow Pipeline Evaluator, LLMQuotaTracker, SL-first Counterfactual Resolver,
and statistical power summary helper.

CRITICAL ARCHITECTURAL ISOLATION:
- Runs exclusively on a dedicated 1-worker ThreadPoolExecutor (`shadow_eval`).
- NEVER imports app.execution or invokes execute_paper_ticket / close_position.
- Writes ONLY to shadow_decisions, counterfactual_outcomes, and agent_run_logs
  tagged SHADOW_JUDGE / SHADOW_BOSS.
- NEVER mutates trade_proposals.state, orders, positions, or account_states.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import math
import threading
import time
from typing import Any, Optional

import numpy as np
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.agents.boss_v2 import evaluate_portfolio_boss_v2
from app.agents.judge_v2 import build_symmetric_evidence_packet, run_judge_v12
from app.agents.llm_client import LLMClient, has_active_rate_limit_cooldown
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.db.session import SessionLocal, commit_with_metrics
from app.models.domain import AgentRunLog, Candle, CounterfactualOutcome, ShadowDecision
from app.services.intelligence import MarketIntelligenceService

logger = get_logger(__name__)

_shadow_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="shadow_eval")


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class LLMQuotaTracker:
    """
    Restart-safe UTC-day quota tracker protecting Control's reserved daily LLM budget.
    Enforces all 4 Shadow LLM gates:
      1. shadow_cycle_calls < shadow_max_llm_calls_per_cycle (default 10)
      2. shadow_daily_calls < shadow_max_llm_calls_per_day (default 150)
      3. (total_budget - total_today) > max(0, control_reserve - control_today)
      4. Zero active Gemini 429 cooldowns
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self._lock = threading.Lock()
        self._day_str: str = ""
        self._control_calls_today: int = 0
        self._shadow_calls_today: int = 0
        self._seeded: bool = False

    def _ensure_day_seeded(self, db: Optional[Session] = None) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._seeded and self._day_str == today:
            return
        self._day_str = today
        self._control_calls_today = 0
        self._shadow_calls_today = 0
        if db is not None:
            day_start = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            rows = db.execute(
                select(AgentRunLog.agent_name, AgentRunLog.model_used).where(
                    AgentRunLog.created_at >= day_start
                )
            ).all()
            for agent_name, model_used in rows:
                if str(model_used or "").startswith("deterministic:"):
                    continue
                if str(agent_name or "").startswith("SHADOW_"):
                    self._shadow_calls_today += 1
                else:
                    self._control_calls_today += 1
        self._seeded = True

    def can_shadow_call(
        self,
        cycle_calls_so_far: int,
        db: Optional[Session] = None,
        *,
        check_cooldown: bool = True,
    ) -> tuple[bool, str]:
        with self._lock:
            self._ensure_day_seeded(db)
            if cycle_calls_so_far >= int(self.settings.shadow_max_llm_calls_per_cycle):
                return False, "SKIPPED_CYCLE_CAP"
            if self._shadow_calls_today >= int(self.settings.shadow_max_llm_calls_per_day):
                return False, "SKIPPED_DAILY_CAP"
            total_today = self._control_calls_today + self._shadow_calls_today
            remaining_total = int(self.settings.llm_daily_total_budget) - total_today
            control_reserve_left = max(
                0, int(self.settings.llm_control_reserved_calls_per_day) - self._control_calls_today
            )
            if remaining_total <= control_reserve_left:
                return False, "SKIPPED_CONTROL_RESERVE"
            if check_cooldown and has_active_rate_limit_cooldown():
                return False, "SKIPPED_429_COOLDOWN"
            return True, "OK"

    def record_shadow_call(self, db: Optional[Session] = None) -> None:
        with self._lock:
            self._ensure_day_seeded(db)
            self._shadow_calls_today += 1

    def record_control_call(self, db: Optional[Session] = None) -> None:
        with self._lock:
            self._ensure_day_seeded(db)
            self._control_calls_today += 1

    def snapshot(self, db: Optional[Session] = None) -> dict[str, int | str]:
        with self._lock:
            self._ensure_day_seeded(db)
            return {
                "utc_day": self._day_str,
                "control_calls_today": self._control_calls_today,
                "shadow_calls_today": self._shadow_calls_today,
                "daily_total_budget": self.settings.llm_daily_total_budget,
                "control_reserved": self.settings.llm_control_reserved_calls_per_day,
                "shadow_daily_cap": self.settings.shadow_max_llm_calls_per_day,
                "shadow_cycle_cap": self.settings.shadow_max_llm_calls_per_cycle,
            }


quota_tracker = LLMQuotaTracker()


def enqueue_counterfactual(
    db: Session,
    *,
    proposal_uid: Optional[str],
    signal_uid: Optional[str],
    source_gate: str,
    rejection_code: Optional[str],
    symbol: str,
    asset_class: str,
    side: str,
    strategy_name: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    evaluated_from: datetime,
    horizons: tuple[int, ...] = (24, 48),
) -> int:
    """Create PENDING counterfactual rows (insert-missing-only) for 24h and 48h horizons."""
    added = 0
    for h in horizons:
        exists = db.execute(
            select(CounterfactualOutcome.id).where(
                CounterfactualOutcome.proposal_uid == proposal_uid,
                CounterfactualOutcome.source_gate == source_gate,
                CounterfactualOutcome.horizon_hours == h,
            )
        ).scalar_one_or_none()
        if exists is not None:
            continue
        db.add(
            CounterfactualOutcome(
                proposal_uid=proposal_uid,
                signal_uid=signal_uid,
                source_gate=source_gate,
                rejection_code=rejection_code,
                symbol=symbol,
                asset_class=asset_class,
                side=side.upper(),
                strategy_name=strategy_name,
                entry_price=float(entry_price),
                stop_loss=float(stop_loss),
                take_profit=float(take_profit),
                horizon_hours=int(h),
                evaluated_from=_as_utc(evaluated_from),
                status="PENDING",
            )
        )
        added += 1
    return added


def resolve_single_counterfactual_from_candles(
    side: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    candles: list[dict[str, Any]],
    *,
    round_trip_cost_pct: float = 0.0012,
) -> dict[str, Any]:
    """
    Evaluate hypothetical outcome across subsequent closed 1h_native candles.
    CONSERVATIVE SL-FIRST RULE: if both SL and TP fall inside the same candle
    and intra-bar ordering is unknown, ALWAYS count SL first (ambiguous_intrabar=True).
    """
    side_u = side.upper()
    stop_dist = abs(entry_price - stop_loss)
    if stop_dist <= 0 or not candles:
        return {"status": "INSUFFICIENT_CANDLES"}

    cost_r = (entry_price * round_trip_cost_pct) / stop_dist
    mfe_r = 0.0
    mae_r = 0.0
    hit: Optional[str] = None
    ambiguous = False
    exit_px = float(candles[-1]["close"])
    eval_to = candles[-1]["open_time"]

    for c in candles:
        hi = float(c["high"])
        lo = float(c["low"])
        if side_u == "LONG":
            fav = (hi - entry_price) / stop_dist
            adv = (lo - entry_price) / stop_dist
            hit_sl = lo <= stop_loss
            hit_tp = hi >= take_profit
        else:
            fav = (entry_price - lo) / stop_dist
            adv = (entry_price - hi) / stop_dist
            hit_sl = hi >= stop_loss
            hit_tp = lo <= take_profit

        mfe_r = max(mfe_r, fav)
        mae_r = min(mae_r, adv)

        if hit_sl and hit_tp:
            # Conservative ambiguity rule: SL ALWAYS wins when intra-bar order is unknown
            hit = "SL"
            ambiguous = True
            exit_px = stop_loss
            eval_to = c["open_time"]
            break
        if hit_sl:
            hit = "SL"
            exit_px = stop_loss
            eval_to = c["open_time"]
            break
        if hit_tp:
            hit = "TP"
            exit_px = take_profit
            eval_to = c["open_time"]
            break

    if hit is None:
        hit = "HORIZON_EXPIRY"

    gross_r = ((exit_px - entry_price) / stop_dist) if side_u == "LONG" else ((entry_price - exit_px) / stop_dist)
    net_r = gross_r - cost_r

    return {
        "status": "RESOLVED",
        "first_barrier_hit": hit,
        "ambiguous_intrabar": ambiguous,
        "hypothetical_r_net": round(net_r, 4),
        "mfe_r": round(mfe_r, 4),
        "mae_r": round(mae_r, 4),
        "evaluated_to": eval_to,
        "bars_evaluated": len(candles),
    }


def resolve_pending_counterfactuals(db: Session, settings: Optional[Settings] = None, limit: int = 100) -> int:
    """Resolve PENDING counterfactual_outcomes whose horizon window has elapsed with closed 1h_native bars."""
    cfg = settings or get_settings()
    rt_cost = ((cfg.paper_default_taker_fee_bps * 2.0) + cfg.paper_default_slippage_bps) / 10000.0
    now = datetime.now(timezone.utc)
    pending = (
        db.execute(
            select(CounterfactualOutcome)
            .where(CounterfactualOutcome.status == "PENDING")
            .order_by(CounterfactualOutcome.created_at.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    resolved_count = 0
    for row in pending:
        start_dt = _as_utc(row.evaluated_from)
        end_dt = start_dt + timedelta(hours=int(row.horizon_hours))
        if now < end_dt:
            continue
        candle_rows = (
            db.execute(
                select(Candle)
                .where(
                    Candle.symbol == row.symbol,
                    Candle.interval == "1h",
                    Candle.open_time > start_dt,
                    Candle.open_time <= end_dt,
                )
                .order_by(Candle.open_time.asc())
            )
            .scalars()
            .all()
        )
        if not candle_rows:
            continue
        c_list = [
            {
                "open_time": _as_utc(c.open_time).isoformat(),
                "high": c.high,
                "low": c.low,
                "close": c.close,
            }
            for c in candle_rows
        ]
        res = resolve_single_counterfactual_from_candles(
            row.side,
            row.entry_price,
            row.stop_loss,
            row.take_profit,
            c_list,
            round_trip_cost_pct=rt_cost,
        )
        if res["status"] == "RESOLVED":
            row.status = "RESOLVED"
            row.first_barrier_hit = res["first_barrier_hit"]
            row.ambiguous_intrabar = bool(res["ambiguous_intrabar"])
            row.hypothetical_r_net = res["hypothetical_r_net"]
            row.mfe_r = res["mfe_r"]
            row.mae_r = res["mae_r"]
            row.evaluated_to = datetime.fromisoformat(res["evaluated_to"])
            row.resolved_at = now
            row.details_json = {"bars_evaluated": res["bars_evaluated"], "round_trip_cost_pct": rt_cost}
            resolved_count += 1
    if resolved_count > 0:
        commit_with_metrics(db)
    return resolved_count


def compute_evaluation_power_summary(
    r_multiples: list[float],
    *,
    avg_cluster_size: float = 2.0,
    intra_cluster_corr: float = 0.5,
) -> dict[str, Any]:
    """
    Compute raw N, overlap-adjusted N_eff, and status label.
    Treats N=100 as REVIEW_CHECKPOINT (not proof); ~465 independent trades needed
    for 80% power on +0.15R edge at sigma_R=1.30R (one-sided alpha=0.05).
    """
    n_raw = len(r_multiples)
    deff = 1.0 + max(0.0, avg_cluster_size - 1.0) * max(0.0, min(1.0, intra_cluster_corr))
    n_eff = n_raw / deff if deff > 0 else float(n_raw)
    if n_raw == 0:
        return {
            "n_raw": 0,
            "n_eff": 0.0,
            "mean_r": None,
            "ci95_low_r": None,
            "ci95_high_r": None,
            "status": "PRELIMINARY",
            "required_n_indep_for_80pct_power": 465,
        }
    arr = np.array(r_multiples, dtype=float)
    mean_r = float(np.mean(arr))
    std_r = float(np.std(arr, ddof=1)) if n_raw > 1 else 0.0
    half_w = 1.96 * (std_r / math.sqrt(max(1.0, n_eff))) if n_raw > 1 else 0.0
    if n_eff >= 465.0:
        status = "ADEQUATE_POWER"
    elif n_raw >= 100:
        status = "REVIEW_CHECKPOINT"
    else:
        status = "PRELIMINARY"
    return {
        "n_raw": n_raw,
        "n_eff": round(n_eff, 1),
        "mean_r": round(mean_r, 4),
        "ci95_low_r": round(mean_r - half_w, 4),
        "ci95_high_r": round(mean_r + half_w, 4),
        "status": status,
        "required_n_indep_for_80pct_power": 465,
    }


class ShadowPipelineEvaluator:
    """Evaluates a frozen post-cycle candidate snapshot entirely out-of-band."""

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self.llm = LLMClient(self.settings)

    def evaluate_cycle(
        self,
        *,
        cycle_uid: str,
        pre_exec_portfolio_snapshot: dict[str, Any],
        cycle_candidates: list[dict[str, Any]],
        rejected_control_proposals: Optional[list[dict[str, Any]]] = None,
        use_llm: bool = True,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        with SessionLocal() as db:
            intel_digest = MarketIntelligenceService(db, self.settings).build_digest()
            now_utc = datetime.now(timezone.utc)
            cycle_llm_calls = 0

            def _quota_check(_role: str) -> tuple[bool, str]:
                return quota_tracker.can_shadow_call(cycle_llm_calls, db=db)

            def _record_call(_role: str, _model: str, _ms: float) -> None:
                nonlocal cycle_llm_calls
                cycle_llm_calls += 1
                quota_tracker.record_shadow_call(db=db)

            # Enqueue counterfactuals for control rejections (GUARD / JUDGE / CONFLICT_RESOLVER)
            for rej in rejected_control_proposals or []:
                enqueue_counterfactual(
                    db,
                    proposal_uid=rej.get("proposal_uid"),
                    signal_uid=rej.get("signal_uid"),
                    source_gate=str(rej.get("rejected_by") or "GUARD"),
                    rejection_code=rej.get("rejection_code"),
                    symbol=str(rej["symbol"]),
                    asset_class=str(rej["asset_class"]),
                    side=str(rej["side"]),
                    strategy_name=str(rej["strategy_name"]),
                    entry_price=float(rej["entry_price"]),
                    stop_loss=float(rej["stop_loss"]),
                    take_profit=float(rej["take_profit"]),
                    evaluated_from=now_utc,
                )

            # Run Shadow JUDGE v1.2 on intrinsically eligible candidates (bounded by cycle/daily quota)
            judge_verdicts: dict[str, str] = {}
            symbols_intel = intel_digest.get("symbols") or {}
            for cand in cycle_candidates:
                prop = cand["proposal"]
                p_uid = str(prop.get("proposal_uid", ""))
                sym = str(prop.get("symbol", ""))
                guard = cand.get("guard_report") or {}
                pkt = build_symmetric_evidence_packet(
                    prop,
                    guard,
                    symbols_intel.get(sym),
                    intel_digest.get("regimes"),
                    self.settings,
                )
                j_out = run_judge_v12(
                    pkt,
                    self.llm,
                    quota_check=_quota_check,
                    record_call=_record_call,
                    use_llm=use_llm,
                )
                judge_verdicts[p_uid] = j_out["verdict"]
                math_ctx = pkt.get("math_context") or {}
                db.add(
                    ShadowDecision(
                        cycle_uid=cycle_uid,
                        component="SHADOW_JUDGE_V12",
                        proposal_uid=p_uid,
                        signal_uid=prop.get("signal_uid"),
                        symbol=sym,
                        strategy_name=prop.get("strategy_name"),
                        verdict=j_out["verdict"],
                        rejection_code=(None if j_out["verdict"] == "PASS" else f"SHADOW_JUDGE_{j_out['verdict']}"),
                        quota_status=j_out["quota_status"],
                        fallback_used=bool(j_out["fallback_used"]),
                        rr_net=math_ctx.get("rr_net"),
                        cost_drag=math_ctx.get("cost_drag"),
                        breakeven_win_prob=math_ctx.get("breakeven_win_prob"),
                        payload_json=j_out,
                    )
                )

            # Run Shadow BOSS v2.0 collectively across ALL pre-slot candidates
            boss_out = evaluate_portfolio_boss_v2(
                cycle_candidates,
                pre_exec_portfolio_snapshot,
                intel_digest,
                self.settings,
                judge_verdicts=judge_verdicts,
                llm_client=self.llm,
                quota_check=_quota_check,
                record_call=_record_call,
                now_utc=now_utc,
                use_llm=use_llm,
            )

            db.add(
                ShadowDecision(
                    cycle_uid=cycle_uid,
                    component="SHADOW_BOSS_V20",
                    verdict=boss_out["verdict"],
                    quota_status=boss_out["quota_status"],
                    fallback_used=bool(boss_out["fallback_used"]),
                    payload_json=boss_out,
                )
            )

            # Enqueue counterfactuals for Shadow BOSS rejections (including REJECTED_EXTENDED_HOURS & HIGH_COST_DRAG)
            cand_by_uid = {str(c["proposal"].get("proposal_uid")): c["proposal"] for c in cycle_candidates}
            for rej in boss_out["rejected"]:
                p_orig = cand_by_uid.get(str(rej.get("proposal_uid")))
                if not p_orig:
                    continue
                enqueue_counterfactual(
                    db,
                    proposal_uid=p_orig.get("proposal_uid"),
                    signal_uid=p_orig.get("signal_uid"),
                    source_gate="SHADOW_BOSS",
                    rejection_code=rej.get("rejection_code"),
                    symbol=str(p_orig["symbol"]),
                    asset_class=str(p_orig["asset_class"]),
                    side=str(p_orig["side"]),
                    strategy_name=str(p_orig["strategy_name"]),
                    entry_price=float(p_orig["entry_price"]),
                    stop_loss=float(p_orig["stop_loss"]),
                    take_profit=float(p_orig["take_profit"]),
                    evaluated_from=now_utc,
                )

            # Log summary into agent_run_logs tagged SHADOW_BOSS (keeps Control logs isolated)
            db.add(
                AgentRunLog(
                    agent_name="SHADOW_BOSS",
                    task_type="shadow_portfolio_evaluation",
                    status="SUCCESS",
                    model_used="deterministic:boss_v2.0" if boss_out["fallback_used"] else "gemini:boss_v2.0",
                    prompt_version="boss_v2.0",
                    input_summary=f"Shadow cycle {cycle_uid}: {len(cycle_candidates)} pre-slot candidates",
                    output_json={
                        "verdict": boss_out["verdict"],
                        "selected_count": len(boss_out["selected"]),
                        "rejected_count": len(boss_out["rejected"]),
                        "cycle_llm_calls": cycle_llm_calls,
                        "quota": quota_tracker.snapshot(db),
                    },
                    latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
            )
            commit_with_metrics(db)

            # Resolve any matured 24h/48h counterfactual outcomes
            resolved_cf = resolve_pending_counterfactuals(db, self.settings, limit=50)

            return {
                "cycle_uid": cycle_uid,
                "boss_verdict": boss_out["verdict"],
                "selected": len(boss_out["selected"]),
                "rejected": len(boss_out["rejected"]),
                "cycle_llm_calls": cycle_llm_calls,
                "counterfactuals_resolved": resolved_cf,
                "latency_ms": round((time.monotonic() - t0) * 1000.0, 2),
            }


def schedule_shadow_evaluation(
    *,
    cycle_uid: str,
    pre_exec_portfolio_snapshot: dict[str, Any],
    cycle_candidates: list[dict[str, Any]],
    rejected_control_proposals: list[dict[str, Any]],
    settings: Optional[Settings] = None,
) -> None:
    """Non-blocking submission to dedicated `shadow_eval` 1-worker thread pool."""
    cfg = settings or get_settings()
    if not cfg.enable_phase1_shadow_mode:
        return
    if not cycle_candidates and not rejected_control_proposals:
        return

    def _run() -> None:
        try:
            evaluator = ShadowPipelineEvaluator(cfg)
            evaluator.evaluate_cycle(
                cycle_uid=cycle_uid,
                pre_exec_portfolio_snapshot=pre_exec_portfolio_snapshot,
                cycle_candidates=cycle_candidates,
                rejected_control_proposals=rejected_control_proposals,
                use_llm=True,
            )
        except Exception as exc:
            logger.warning("shadow_evaluation_failed", cycle_uid=cycle_uid, error=str(exc))

    _shadow_executor.submit(_run)


def list_recent_shadow_decisions(db: Session, limit: int = 100) -> list[ShadowDecision]:
    return list(
        db.execute(select(ShadowDecision).order_by(desc(ShadowDecision.evaluated_at)).limit(limit))
        .scalars()
        .all()
    )
