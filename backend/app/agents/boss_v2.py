"""
BOSS v2.0 Portfolio Allocator (Shadow Mode).

- Evaluates ALL non-conflicting cycle candidates collectively against
  `pre_exec_portfolio_snapshot` BEFORE sequential slot-limit filtering.
- Mandatory NO_TRADE / REJECT when any Critical Field is stale, missing,
  NO_BOOK (xyz:URANIUM), INSUFFICIENT_HISTORY, or EQUITY_PERP outside REGULAR_OPEN
  (EXTENDED_HOURS tracked as REJECTED_EXTENDED_HOURS).
- Never treats model/signal confidence as win probability. In Phase 1 (N_oos < 100),
  ranks strictly on post-cost RR_net (>= 1.35) and CostDrag (<= 0.25) — noting that
  Phase 1 Shadow BOSS selections will mainly reflect CRYPTO.
- Strictly read-only: NEVER imports app.execution or mutates trading records.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Optional

from app.agents.judge_v2 import compute_post_cost_metrics
from app.agents.llm_client import LLMClient
from app.core.config import Settings
from app.risk.engine import get_correlation_group

CRITICAL_FIELDS_BY_STRATEGY: dict[str, tuple[str, ...]] = {
    "trend_following": ("ema_12_1h_native", "ema_26_1h_native", "prior_20h_range", "structure_4h_resampled_from_1h"),
    "mean_reversion": ("rsi_14_1h_native", "bb_20_2sigma_1h_native", "trend_slope_6h"),
    "momentum_breakout": ("prior_20h_range", "rel_volume_20h_1h_native", "orderbook_imbalance"),
    "funding_market_structure": ("funding_rate_hourly", "orderbook_imbalance", "basis_bps"),
    "trend_pullback": ("ema_12_1h_native", "ema_26_1h_native", "rsi_14_1h_native", "structure_4h_resampled_from_1h"),
    "volatility_squeeze": ("bb_20_2sigma_1h_native", "rel_volume_20h_1h_native"),
}

NON_CRITICAL_CONTEXT_FIELDS: tuple[str, ...] = (
    "funding_zscore_14d",
    "oi_change_1h_pct",
    "oi_change_4h_pct",
    "oi_change_24h_pct",
)

MIN_RR_NET = 1.35
MAX_COST_DRAG = 0.25


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def evaluate_candidate_eligibility(
    candidate: dict[str, Any],
    symbol_intel: Optional[dict[str, Any]],
    settings: Settings,
    *,
    now_utc: Optional[datetime] = None,
    enforce_wave_age: bool = True,
) -> dict[str, Any]:
    """Check Critical Fields, NYSE REGULAR_OPEN policy, liquidity, wave age/drift, RR_net & CostDrag."""
    now = now_utc or datetime.now(timezone.utc)
    proposal = candidate["proposal"]
    guard = candidate.get("guard_report") or {}
    sym = str(proposal.get("symbol", ""))
    asset_class = str(proposal.get("asset_class", ""))
    strategy = str(proposal.get("strategy_name", ""))
    ev = proposal.get("evidence_json") or {}

    data_quality_flags: list[str] = []
    if symbol_intel is None:
        return {
            "eligible": False,
            "rejection_code": "REJECTED_STALE_DATA",
            "reason": f"Missing MarketIntelligence for {sym}.",
            "data_quality_flags": ["SYMBOL_INTEL_UNAVAILABLE"],
            "cost_metrics": compute_post_cost_metrics(proposal, guard),
        }

    metrics = symbol_intel.get("metrics") or {}
    for nc in NON_CRITICAL_CONTEXT_FIELDS:
        m = metrics.get(nc) or {}
        if m.get("status") != "OK":
            data_quality_flags.append(f"{nc}:{m.get('status', 'UNAVAILABLE')}")

    # Base critical checks
    if symbol_intel.get("is_stale", True):
        return {
            "eligible": False,
            "rejection_code": "REJECTED_STALE_DATA",
            "reason": f"Market data for {sym} is stale (> {settings.market_data_stale_seconds}s).",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": compute_post_cost_metrics(proposal, guard),
        }

    if symbol_intel.get("liquidity_status") == "NO_BOOK":
        return {
            "eligible": False,
            "rejection_code": "REJECTED_NO_ORDERBOOK",
            "reason": f"{sym} has NO active L2 bid/ask orderbook (NO_BOOK).",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": compute_post_cost_metrics(proposal, guard),
        }

    # Equities session policy: REGULAR_OPEN only; EXTENDED_HOURS explicitly tagged for counterfactuals
    if asset_class == "EQUITY_PERP":
        session_info = symbol_intel.get("us_equity_session") or {}
        s_state = str(session_info.get("session_state", "UNKNOWN"))
        if s_state == "EXTENDED_HOURS":
            return {
                "eligible": False,
                "rejection_code": "REJECTED_EXTENDED_HOURS",
                "reason": f"{sym} is in NYSE EXTENDED_HOURS; Phase 1 Shadow BOSS allows REGULAR_OPEN only.",
                "data_quality_flags": data_quality_flags,
                "cost_metrics": compute_post_cost_metrics(proposal, guard),
            }
        if s_state != "REGULAR_OPEN":
            return {
                "eligible": False,
                "rejection_code": "REJECTED_SESSION_CLOSED",
                "reason": f"{sym} NYSE session is {s_state} (requires REGULAR_OPEN).",
                "data_quality_flags": data_quality_flags,
                "cost_metrics": compute_post_cost_metrics(proposal, guard),
            }

    # Wave signal age & price drift guards
    if enforce_wave_age:
        snap_dt = _parse_iso(ev.get("proposal_snapshot_at"))
        if snap_dt is not None:
            age_s = (now - snap_dt).total_seconds()
            if age_s > float(settings.wave_max_signal_age_seconds):
                return {
                    "eligible": False,
                    "rejection_code": "REJECTED_SIGNAL_EXPIRED",
                    "reason": f"Signal age ({age_s:.1f}s) exceeds max ({settings.wave_max_signal_age_seconds}s).",
                    "data_quality_flags": data_quality_flags,
                    "cost_metrics": compute_post_cost_metrics(proposal, guard),
                }
        live_px = (metrics.get("last_price") or {}).get("value")
        entry_px = float(proposal.get("entry_price") or 0.0)
        if live_px is not None and entry_px > 0:
            drift_pct = abs(float(live_px) - entry_px) / entry_px * 100.0
            if drift_pct > float(settings.max_slippage_pct) + 1e-6:
                return {
                    "eligible": False,
                    "rejection_code": "REJECTED_PRICE_DRIFT",
                    "reason": f"Price drift ({drift_pct:.3f}%) exceeds max ({settings.max_slippage_pct:.2f}%).",
                    "data_quality_flags": data_quality_flags,
                    "cost_metrics": compute_post_cost_metrics(proposal, guard),
                }

    # Base price / mark / ATR critical fields
    for base_field in ("last_price", "mark_price", "atr_14_1h_native"):
        m = metrics.get(base_field) or {}
        if m.get("status") != "OK":
            return {
                "eligible": False,
                "rejection_code": "REJECTED_INSUFFICIENT_HISTORY",
                "reason": f"Critical base field '{base_field}' has status '{m.get('status', 'UNAVAILABLE')}'.",
                "data_quality_flags": data_quality_flags,
                "cost_metrics": compute_post_cost_metrics(proposal, guard),
            }

    stop_dist_pct = float(guard.get("stop_distance_pct") or 0.0)
    if stop_dist_pct < 0.05:
        return {
            "eligible": False,
            "rejection_code": "REJECTED_STOP_TOO_TIGHT",
            "reason": f"Stop distance ({stop_dist_pct:.4f}%) is below 0.05% minimum.",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": compute_post_cost_metrics(proposal, guard),
        }

    # Strategy-specific critical fields
    for field_name in CRITICAL_FIELDS_BY_STRATEGY.get(strategy, ()):
        m = metrics.get(field_name) or {}
        if m.get("status") != "OK":
            return {
                "eligible": False,
                "rejection_code": "REJECTED_INSUFFICIENT_HISTORY",
                "reason": f"Critical field '{field_name}' for {strategy} has status '{m.get('status', 'UNAVAILABLE')}'.",
                "data_quality_flags": data_quality_flags,
                "cost_metrics": compute_post_cost_metrics(proposal, guard),
            }

    # Mean reversion forbids EXTREME or unknown volatility regime
    vol_regime = str((symbol_intel.get("volatility_regime_30d") or {}).get("regime", "INSUFFICIENT_HISTORY"))
    if strategy == "mean_reversion" and vol_regime == "EXTREME":
        return {
            "eligible": False,
            "rejection_code": "REJECTED_EXTREME_VOLATILITY",
            "reason": "mean_reversion blocked in EXTREME volatility regime.",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": compute_post_cost_metrics(proposal, guard),
        }
    if strategy == "mean_reversion" and vol_regime == "INSUFFICIENT_HISTORY":
        return {
            "eligible": False,
            "rejection_code": "REJECTED_INSUFFICIENT_HISTORY",
            "reason": "mean_reversion requires known volatility_regime_30d baseline.",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": compute_post_cost_metrics(proposal, guard),
        }

    # Locked Phase 1 post-cost thresholds (crypto-dominant scope noted)
    cost_metrics = compute_post_cost_metrics(proposal, guard)
    if cost_metrics["cost_drag"] > MAX_COST_DRAG:
        return {
            "eligible": False,
            "rejection_code": "REJECTED_HIGH_COST_DRAG",
            "reason": f"CostDrag ({cost_metrics['cost_drag']:.3f}) exceeds {MAX_COST_DRAG:.2f} (requires stop >= ~0.48% at 12 bps friction).",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": cost_metrics,
        }
    if cost_metrics["rr_net"] < MIN_RR_NET:
        return {
            "eligible": False,
            "rejection_code": "REJECTED_LOW_RR_NET",
            "reason": f"RR_net ({cost_metrics['rr_net']:.3f}) below minimum {MIN_RR_NET:.2f}.",
            "data_quality_flags": data_quality_flags,
            "cost_metrics": cost_metrics,
        }

    return {
        "eligible": True,
        "rejection_code": None,
        "reason": "Eligible under all critical-data, session, and post-cost checks.",
        "data_quality_flags": data_quality_flags,
        "cost_metrics": cost_metrics,
        "vol_regime": vol_regime,
    }


def evaluate_portfolio_boss_v2(
    candidates: list[dict[str, Any]],
    pre_exec_portfolio_snapshot: dict[str, Any],
    intelligence_digest: dict[str, Any],
    settings: Settings,
    *,
    judge_verdicts: Optional[dict[str, str]] = None,
    llm_client: Optional[LLMClient] = None,
    quota_check: Optional[Callable[[str], tuple[bool, str]]] = None,
    record_call: Optional[Callable[[str, str, float], None]] = None,
    now_utc: Optional[datetime] = None,
    use_llm: bool = False,
) -> dict[str, Any]:
    """
    Collectively evaluate & rank ALL pre-slot-filter candidates against `pre_exec_portfolio_snapshot`.
    Returns selected UIDs, rejected UIDs + codes, full unconstrained ranking, and audit metadata.
    """
    now = now_utc or datetime.now(timezone.utc)
    symbols_intel = intelligence_digest.get("symbols") or {}
    judge_map = judge_verdicts or {}

    equity = float(pre_exec_portfolio_snapshot.get("equity") or settings.paper_initial_equity)
    open_positions = list(pre_exec_portfolio_snapshot.get("open_positions") or [])
    open_symbols = {str(p["symbol"]).upper() for p in open_positions}
    corr_counts: dict[str, int] = {}
    existing_risk_usd = 0.0
    for p in open_positions:
        grp = str(p.get("correlation_group") or get_correlation_group(str(p["symbol"])))
        corr_counts[grp] = corr_counts.get(grp, 0) + 1
        existing_risk_usd += float(p.get("risk_usd") or 0.0)

    open_slots = max(0, int(settings.max_concurrent_positions) - len(open_positions))

    ranked_eligible: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for cand in candidates:
        prop = cand["proposal"]
        p_uid = str(prop.get("proposal_uid", ""))
        sym = str(prop.get("symbol", ""))
        intel = symbols_intel.get(sym)

        elig = evaluate_candidate_eligibility(cand, intel, settings, now_utc=now, enforce_wave_age=True)
        cm = elig["cost_metrics"]
        j_verdict = judge_map.get(p_uid)

        if not elig["eligible"]:
            rejected.append(
                {
                    "proposal_uid": p_uid,
                    "signal_uid": prop.get("signal_uid"),
                    "symbol": sym,
                    "asset_class": prop.get("asset_class"),
                    "strategy_name": prop.get("strategy_name"),
                    "rejection_code": elig["rejection_code"],
                    "reason": elig["reason"],
                    "rr_net": cm["rr_net"],
                    "cost_drag": cm["cost_drag"],
                    "breakeven_win_prob": cm["breakeven_win_prob"],
                    "data_quality_flags": elig["data_quality_flags"],
                    "judge_v12_verdict": j_verdict,
                }
            )
            continue

        if j_verdict is not None and j_verdict != "PASS":
            rejected.append(
                {
                    "proposal_uid": p_uid,
                    "signal_uid": prop.get("signal_uid"),
                    "symbol": sym,
                    "asset_class": prop.get("asset_class"),
                    "strategy_name": prop.get("strategy_name"),
                    "rejection_code": f"REJECTED_SHADOW_JUDGE_{j_verdict}",
                    "reason": f"Shadow JUDGE v1.2 returned {j_verdict}.",
                    "rr_net": cm["rr_net"],
                    "cost_drag": cm["cost_drag"],
                    "breakeven_win_prob": cm["breakeven_win_prob"],
                    "data_quality_flags": elig["data_quality_flags"],
                    "judge_v12_verdict": j_verdict,
                }
            )
            continue

        grp = get_correlation_group(sym)
        same_grp_open = 1 if corr_counts.get(grp, 0) > 0 else 0
        vol_elevated = 1 if elig.get("vol_regime") == "ELEVATED" else 0
        score = cm["rr_net"] - (0.50 * cm["cost_drag"]) - (0.25 * same_grp_open) - (0.25 * vol_elevated)

        ranked_eligible.append(
            {
                "proposal_uid": p_uid,
                "signal_uid": prop.get("signal_uid"),
                "symbol": sym,
                "asset_class": prop.get("asset_class"),
                "strategy_name": prop.get("strategy_name"),
                "correlation_group": grp,
                "risk_usd": float((cand.get("guard_report") or {}).get("max_potential_loss_usd") or 0.0),
                "rr_net": cm["rr_net"],
                "cost_drag": cm["cost_drag"],
                "breakeven_win_prob": cm["breakeven_win_prob"],
                "ev_status": cm["ev_status"],
                "ranking_score": round(score, 4),
                "data_quality_flags": elig["data_quality_flags"],
                "judge_v12_verdict": j_verdict,
            }
        )

    # Sort descending strictly by deterministic post-cost S_rank (never LLM confidence)
    ranked_eligible.sort(key=lambda x: (x["ranking_score"], x["rr_net"], -x["cost_drag"]), reverse=True)

    # Allocate greedily against pre_exec_portfolio_snapshot constraints
    selected: list[dict[str, Any]] = []
    sim_open_symbols = set(open_symbols)
    sim_corr_counts = dict(corr_counts)
    sim_risk_usd = existing_risk_usd
    slots_left = open_slots

    for item in ranked_eligible:
        sym_u = item["symbol"].upper()
        grp = item["correlation_group"]
        projected_risk_pct = ((sim_risk_usd + item["risk_usd"]) / equity * 100.0) if equity > 0 else 100.0

        if slots_left <= 0:
            rejected.append({**item, "rejection_code": "NO_TRADE_PORTFOLIO_FULL", "reason": "All concurrent slots occupied in pre-execution snapshot."})
            continue
        if sym_u in sim_open_symbols:
            rejected.append({**item, "rejection_code": "REJECTED_DUPLICATE_SYMBOL", "reason": f"Open position already exists for {item['symbol']}."})
            continue
        if sim_corr_counts.get(grp, 0) >= settings.max_correlated_positions:
            rejected.append({**item, "rejection_code": "REJECTED_CORRELATION_CAP", "reason": f"Correlation cap reached for '{grp}'."})
            continue
        if projected_risk_pct > settings.max_total_open_risk_pct + 1e-6:
            rejected.append({**item, "rejection_code": "REJECTED_OPEN_RISK_CAP", "reason": f"Projected open risk ({projected_risk_pct:.3f}%) exceeds cap."})
            continue

        selected.append(item)
        sim_open_symbols.add(sym_u)
        sim_corr_counts[grp] = sim_corr_counts.get(grp, 0) + 1
        sim_risk_usd += item["risk_usd"]
        slots_left -= 1

    # Optional Shadow BOSS LLM narrative summary (never overrides deterministic slot/risk limits)
    fallback_used = True
    quota_status = "OK"
    llm_rationale: Optional[str] = None
    if use_llm and llm_client is not None and ranked_eligible:
        allowed, q_status = quota_check("BOSS_V20") if quota_check else (True, "OK")
        if allowed:
            out, model_used, lat_ms = llm_client.generate_json(
                "BOSS_V20",
                system_prompt=(
                    "You are BOSS v2.0, Portfolio Manager reviewing ranked post-cost candidates. "
                    "Summarize selection rationale concisely; never invent win probabilities or override risk caps. "
                    "Return JSON: {rationale: str, recommend_no_trade: bool}."
                ),
                user_payload={
                    "selected": selected,
                    "unconstrained_ranking": ranked_eligible,
                    "rejected_count": len(rejected),
                    "regimes": intelligence_digest.get("regimes"),
                    "ev_status": "UNCALIBRATED_NO_VALID_WIN_PROB",
                },
                temperature=0.0,
                allow_ollama_fallback=False,
            )
            if record_call is not None and not model_used.startswith("deterministic:"):
                record_call("BOSS_V20", model_used, lat_ms)
            if isinstance(out, dict) and "rationale" in out:
                llm_rationale = str(out["rationale"])
                fallback_used = False
        else:
            quota_status = q_status

    overall_verdict = (
        "SELECT"
        if selected
        else ("NO_TRADE_PORTFOLIO_FULL" if (ranked_eligible and open_slots == 0) else "NO_TRADE")
    )

    return {
        "verdict": overall_verdict,
        "selected": selected,
        "rejected": rejected,
        "unconstrained_ranking": ranked_eligible,
        "pre_exec_portfolio_snapshot": {
            "equity": equity,
            "open_positions_count": len(open_positions),
            "open_slots_available": open_slots,
            "existing_risk_usd": round(existing_risk_usd, 4),
            "correlation_group_counts": corr_counts,
        },
        "regimes": intelligence_digest.get("regimes"),
        "fallback_used": fallback_used,
        "quota_status": quota_status,
        "llm_rationale": llm_rationale,
        "scope_note": "Phase 1 keeps CostDrag <= 0.25 & RR_net >= 1.35; active selections mainly reflect CRYPTO.",
        "evaluated_at": now.isoformat(),
    }
