"""
Symmetric JUDGE v1.2 for Shadow Mode evaluation.

- Builds ONE frozen `judge_evidence_packet` delivered byte-identically to both
  JUDGE_BULL_V12 and JUDGE_BEAR_V12 concurrently at temperature=0.0.
- Neither analyst sees the other's prompt or output.
- JUDGE_ADJUDICATOR_V12 runs strictly AFTER both Bull and Bear complete.
- Shadow calls pass allow_ollama_fallback=False so Shadow never contends on _ollama_lock.
- Strictly read-only: NEVER imports app.execution or mutates trading records.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import json
from typing import Any, Callable, Optional

from app.agents.llm_client import LLMClient
from app.core.config import Settings


def compute_post_cost_metrics(
    proposal: dict[str, Any],
    guard_report: dict[str, Any],
) -> dict[str, Any]:
    """Compute RR_net, post-cost breakeven win rate p_BE, and CostDrag without AI confidence."""
    entry = float(proposal.get("entry_price") or 0.0)
    sl = float(proposal.get("stop_loss") or 0.0)
    tp = float(proposal.get("take_profit") or 0.0)
    qty = float(guard_report.get("recommended_quantity") or 0.0)

    stop_dist = abs(entry - sl)
    reward_dist = abs(tp - entry)
    fee = float(guard_report.get("estimated_fee_usd") or 0.0)
    slip = float(guard_report.get("estimated_slippage_usd") or 0.0)
    fund = float(guard_report.get("estimated_funding_cost_usd") or 0.0)
    c_total = fee + slip + fund

    gross_win = qty * reward_dist
    gross_loss = qty * stop_dist
    w_net = gross_win - c_total
    l_net = gross_loss + c_total

    rr_gross = (reward_dist / stop_dist) if stop_dist > 0 else 0.0
    rr_net = (w_net / l_net) if l_net > 0 else 0.0
    p_be = (1.0 / (1.0 + rr_net)) if rr_net > 0 else 1.0
    cost_drag = (c_total / gross_loss) if gross_loss > 0 else 999.0

    return {
        "gross_win_usd": round(gross_win, 4),
        "gross_loss_usd": round(gross_loss, 4),
        "total_cost_usd": round(c_total, 4),
        "net_win_usd": round(w_net, 4),
        "net_loss_usd": round(l_net, 4),
        "rr_gross": round(rr_gross, 4),
        "rr_net": round(rr_net, 4),
        "breakeven_win_prob": round(p_be, 4),
        "cost_drag": round(cost_drag, 4),
        "ev_status": "UNCALIBRATED_NO_VALID_WIN_PROB",
    }


def build_symmetric_evidence_packet(
    proposal: dict[str, Any],
    guard_report: dict[str, Any],
    symbol_intel: Optional[dict[str, Any]],
    cross_market_regimes: Optional[dict[str, Any]],
    settings: Settings,
) -> dict[str, Any]:
    """Construct a single frozen evidence packet shared identically by Bull, Bear, and Adjudicator."""
    cost_metrics = compute_post_cost_metrics(proposal, guard_report)
    metrics = (symbol_intel or {}).get("metrics") or {}
    spread_m = metrics.get("spread_bps") or {}
    atr_m = metrics.get("atr_14_1h_native") or {}
    funding_m = metrics.get("funding_rate_hourly") or {}
    session_info = (symbol_intel or {}).get("us_equity_session")
    liquidity_status = (symbol_intel or {}).get("liquidity_status", "UNAVAILABLE")

    entry = float(proposal.get("entry_price") or 0.0)
    sl = float(proposal.get("stop_loss") or 0.0)
    stop_dist = abs(entry - sl)
    atr_val = atr_m.get("value")
    stop_to_atr = round(stop_dist / float(atr_val), 3) if (atr_val is not None and float(atr_val) > 0) else None

    funding_rate = float(funding_m.get("value") or 0.0)
    side = str(proposal.get("side", "")).upper()
    funding_opposes = (side == "LONG" and funding_rate > 0.0002) or (side == "SHORT" and funding_rate < -0.0002)

    structural_flags = {
        "liquidity_status": liquidity_status,
        "spread_bps": spread_m.get("value"),
        "wide_spread": bool(spread_m.get("value") is not None and float(spread_m["value"]) > 10.0),
        "funding_rate_hourly": funding_m.get("value"),
        "funding_opposes_side": funding_opposes,
        "stop_distance_pct": guard_report.get("stop_distance_pct"),
        "stop_to_atr_ratio": stop_to_atr,
        "tight_stop_lt_0_5pct": bool(float(guard_report.get("stop_distance_pct") or 0.0) < 0.50),
        "high_cost_drag_gt_0_25": bool(cost_metrics["cost_drag"] > 0.25),
        "correlated_open_positions": guard_report.get("correlated_open_positions", []),
        "us_equity_session_state": session_info["session_state"] if session_info else "NOT_APPLICABLE",
    }

    packet: dict[str, Any] = {
        "proposal_summary": {
            "proposal_uid": proposal.get("proposal_uid"),
            "symbol": proposal.get("symbol"),
            "asset_class": proposal.get("asset_class"),
            "side": side,
            "strategy_name": proposal.get("strategy_name"),
            "entry_price": entry,
            "stop_loss": sl,
            "take_profit": float(proposal.get("take_profit") or 0.0),
            "thesis": proposal.get("thesis", ""),
            "indicators": (proposal.get("evidence_json") or {}).get("indicators") or {},
        },
        "math_context": {
            **cost_metrics,
            "actual_account_risk_pct": settings.risk_per_trade_pct,
            "note": (
                "Do NOT treat model/signal confidence as a statistically validated win probability. "
                "Use post-cost RR_net, breakeven_win_prob (p_BE), and CostDrag. "
                "Max account loss is hard-capped at 0.25% of equity."
            ),
        },
        "structural_flags": structural_flags,
        "symbol_intelligence_summary": {
            "liquidity_status": liquidity_status,
            "is_stale": (symbol_intel or {}).get("is_stale", True),
            "volatility_regime_30d": (symbol_intel or {}).get("volatility_regime_30d", {"regime": "INSUFFICIENT_HISTORY"}),
            "funding_zscore_14d": metrics.get("funding_zscore_14d"),
            "oi_change_4h_pct": metrics.get("oi_change_4h_pct"),
            "structure_4h_resampled_from_1h": metrics.get("structure_4h_resampled_from_1h"),
            "basis_bps": metrics.get("basis_bps"),
        },
        "cross_market_regimes": cross_market_regimes or {},
    }
    # Deep-copy via JSON round-trip to guarantee canonical immutability
    return json.loads(json.dumps(packet, sort_keys=True, default=str))


def run_judge_v12(
    evidence_packet: dict[str, Any],
    llm_client: LLMClient,
    *,
    quota_check: Optional[Callable[[str], tuple[bool, str]]] = None,
    record_call: Optional[Callable[[str, str, float], None]] = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """
    Execute symmetric independent Bull || Bear -> Adjudicator debate at temperature=0.0.
    If quota_check denies or LLM fails, deterministically falls back and sets fallback_used=True.
    """
    flags = evidence_packet.get("structural_flags") or {}
    math_ctx = evidence_packet.get("math_context") or {}
    summary = evidence_packet.get("proposal_summary") or {}

    bull_packet = copy.deepcopy(evidence_packet)
    bear_packet = copy.deepcopy(evidence_packet)

    quota_status = "OK"
    fallback_used = False

    def _call_role(role: str, sys_prompt: str, payload: dict[str, Any]) -> tuple[Optional[dict[str, Any]], str, float]:
        nonlocal quota_status, fallback_used
        if not use_llm:
            fallback_used = True
            return None, "deterministic:offline_mode", 0.0
        if quota_check is not None:
            allowed, status = quota_check(role)
            if not allowed:
                quota_status = status
                fallback_used = True
                return None, f"deterministic:{status.lower()}", 0.0
        out, model_used, lat_ms = llm_client.generate_json(
            role,
            system_prompt=sys_prompt,
            user_payload=payload,
            temperature=0.0,
            allow_ollama_fallback=False,
        )
        if record_call is not None and not model_used.startswith("deterministic:"):
            record_call(role, model_used, lat_ms)
        if out is None or model_used.startswith("deterministic:"):
            fallback_used = True
        return out, model_used, lat_ms

    bull_prompt = (
        "You are the Bull Analyst in a symmetric adversarial investment debate. "
        "Review ONLY the frozen evidence_packet objectively (post-cost RR_net, p_BE, CostDrag, structural_flags, regimes). "
        "Return JSON: {argument: str, strengths: [str], score: float (0-1)}."
    )
    bear_prompt = (
        "You are the Bear Analyst in a symmetric adversarial investment debate. "
        "Review ONLY the frozen evidence_packet objectively (post-cost RR_net, p_BE, CostDrag, structural_flags, regimes). "
        "Focus on concrete flaws (NO_BOOK, closed equity session, high CostDrag, tight stops, opposing funding, regime mismatch). "
        "Return JSON: {argument: str, risks: [str], severity_score: float (0-1)}."
    )

    # Strict independence: Bull and Bear execute concurrently on identical frozen packets
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="judge_v12") as pool:
        fut_bull = pool.submit(_call_role, "JUDGE_BULL_V12", bull_prompt, bull_packet)
        fut_bear = pool.submit(_call_role, "JUDGE_BEAR_V12", bear_prompt, bear_packet)
        bull_llm, bull_model, bull_ms = fut_bull.result()
        bear_llm, bear_model, bear_ms = fut_bear.result()

    bull_case: dict[str, Any] = (
        bull_llm
        if isinstance(bull_llm, dict) and "argument" in bull_llm
        else {
            "argument": (
                f"Symmetric deterministic Bull case for {summary.get('symbol')} {summary.get('side')}: "
                f"RR_net={math_ctx.get('rr_net', 0):.2f}, p_BE={math_ctx.get('breakeven_win_prob', 1):.2%}, "
                f"CostDrag={math_ctx.get('cost_drag', 0):.2f}."
            ),
            "strengths": [f"RR_net={math_ctx.get('rr_net', 0):.2f}", "Hard 0.25% equity stop cap"],
            "score": round(0.70 if (float(math_ctx.get("rr_net") or 0) >= 1.35 and float(math_ctx.get("cost_drag") or 99) <= 0.25) else 0.35, 3),
        }
    )

    auto_risks: list[str] = []
    if flags.get("liquidity_status") == "NO_BOOK":
        auto_risks.append("NO_BOOK: instrument lacks active L2 bid/ask orderbook.")
    if flags.get("us_equity_session_state") not in ("REGULAR_OPEN", "NOT_APPLICABLE"):
        auto_risks.append(f"EQUITY_SESSION_NOT_REGULAR_OPEN ({flags.get('us_equity_session_state')}).")
    if flags.get("high_cost_drag_gt_0_25"):
        auto_risks.append(f"High CostDrag ({math_ctx.get('cost_drag', 0):.3f} > 0.25).")
    if flags.get("wide_spread"):
        auto_risks.append(f"Wide spread ({flags.get('spread_bps')} bps).")
    if flags.get("funding_opposes_side"):
        auto_risks.append("Funding rate opposes trade direction.")
    if flags.get("tight_stop_lt_0_5pct"):
        auto_risks.append(f"Tight stop distance ({flags.get('stop_distance_pct')}% < 0.50%).")

    bear_case: dict[str, Any] = (
        bear_llm
        if isinstance(bear_llm, dict) and "argument" in bear_llm
        else {
            "argument": (
                f"Symmetric deterministic Bear case identified {len(auto_risks)} structural flag(s)."
                if auto_risks
                else "No critical structural flags in evidence_packet."
            ),
            "risks": auto_risks or ["Standard market noise and slippage risk."],
            "severity_score": round(min(0.95, 0.20 + 0.22 * len(auto_risks)), 3),
        }
    )

    # Adjudicator runs STRICTLY AFTER both Bull and Bear complete
    adj_prompt = (
        "You are the independent Adjudicator. Review the frozen evidence_packet plus Bull and Bear arguments. "
        "Output INSUFFICIENT_DATA if liquidity_status is NO_BOOK, market data is stale, or required equity session is closed. "
        "Output KILL for high CostDrag (>0.25), RR_net < 1.35, or concrete structural contradictions. "
        "Output PASS only for clean setups with RR_net >= 1.35 and CostDrag <= 0.25. "
        "Return JSON: {verdict: 'PASS' | 'KILL' | 'INSUFFICIENT_DATA', rationale: str}."
    )
    adj_payload = {
        "evidence_packet": evidence_packet,
        "bull": bull_case,
        "bear": bear_case,
    }
    adj_llm, adj_model, adj_ms = _call_role("JUDGE_ADJUDICATOR_V12", adj_prompt, adj_payload)

    if isinstance(adj_llm, dict) and adj_llm.get("verdict") in ("PASS", "KILL", "INSUFFICIENT_DATA"):
        verdict = str(adj_llm["verdict"])
        rationale = str(adj_llm.get("rationale", ""))
    else:
        # Deterministic adjudication fallback
        if (
            flags.get("liquidity_status") == "NO_BOOK"
            or (evidence_packet.get("symbol_intelligence_summary") or {}).get("is_stale", True)
            or flags.get("us_equity_session_state") not in ("REGULAR_OPEN", "NOT_APPLICABLE")
        ):
            verdict = "INSUFFICIENT_DATA"
            rationale = "Deterministic adjudication: NO_BOOK, stale data, or equity session not REGULAR_OPEN."
        elif float(math_ctx.get("rr_net") or 0) >= 1.35 and float(math_ctx.get("cost_drag") or 99) <= 0.25:
            verdict = "PASS"
            rationale = (
                f"Deterministic adjudication: PASS (RR_net={math_ctx.get('rr_net'):.2f} >= 1.35, "
                f"CostDrag={math_ctx.get('cost_drag'):.3f} <= 0.25)."
            )
        else:
            verdict = "KILL"
            rationale = (
                f"Deterministic adjudication: KILL (RR_net={math_ctx.get('rr_net'):.2f}, "
                f"CostDrag={math_ctx.get('cost_drag'):.3f})."
            )

    return {
        "verdict": verdict,
        "rationale": rationale,
        "bull": bull_case,
        "bear": bear_case,
        "models": {"bull": bull_model, "bear": bear_model, "adjudicator": adj_model},
        "latencies_ms": {"bull": bull_ms, "bear": bear_ms, "adjudicator": adj_ms},
        "quota_status": quota_status,
        "fallback_used": fallback_used,
        "evidence_packet": evidence_packet,
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }
