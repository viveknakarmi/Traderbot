#!/usr/bin/env python3
"""
Paired side-by-side JUDGE v1.1 vs JUDGE v1.2 replay stability harness.

Evaluates BOTH:
  - JUDGE v1.1 (temperature=0.2, asymmetric bear_risks matching pipeline.py:_run_judge)
  - JUDGE v1.2 (temperature=0.0, symmetric frozen evidence packet, parallel Bull || Bear)
on the exact same frozen fixtures across N repeated runs.

Quota-safe multi-day execution:
  - Append-only JSONL checkpoint (--checkpoint) resumes cleanly across days.
  - --max-llm-calls-per-day (default 120 -> 5 days for 600 calls across 20 fixtures x 5 runs x 2 versions).
  - Supports --offline-mock for deterministic CI testing without burning API quota.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "backend"))

from app.agents.judge_v2 import build_symmetric_evidence_packet, run_judge_v12  # noqa: E402
from app.agents.llm_client import LLMClient, has_active_rate_limit_cooldown  # noqa: E402
from app.core.config import get_settings  # noqa: E402


def _run_v11_replay(
    fixture: dict[str, Any],
    llm_client: LLMClient,
    *,
    use_llm: bool,
) -> dict[str, Any]:
    proposal = fixture["proposal"]
    guard = fixture["guard_report"]
    snap = fixture.get("snapshot") or {}
    rr = float(guard.get("risk_reward_ratio", 2.0))
    breakeven = round(1.0 / (1.0 + rr), 4) if rr > 0 else 0.5

    judge_ctx = {
        "strategy_name": proposal.get("strategy_name"),
        "side": proposal.get("side"),
        "thesis": proposal.get("thesis", ""),
        "indicators": (proposal.get("evidence_json") or {}).get("indicators") or {},
        "guard": guard,
        "math_context": {"breakeven_win_prob_for_rr": breakeven},
    }
    bear_risks: list[str] = []
    if snap.get("spread_bps") is not None and float(snap["spread_bps"]) > 10.0:
        bear_risks.append(f"Wide spread {snap['spread_bps']} bps")
    if float(guard.get("stop_distance_pct") or 0.0) < 0.35:
        bear_risks.append(f"Tight stop {guard.get('stop_distance_pct')}%")

    if not use_llm:
        verdict = "PASS" if (float(guard.get("expected_value_usd") or 0.0) > 0 and not bear_risks) else "KILL"
        return {"verdict": verdict, "calls": 0, "fallback_used": True}

    bull, b_m, _ = llm_client.generate_json(
        "JUDGE_BULL",
        "You are the Bull Analyst. Return JSON: {argument: str, strengths: [str], score: float}.",
        judge_ctx,
        temperature=0.2,
        allow_ollama_fallback=False,
    )
    bear, br_m, _ = llm_client.generate_json(
        "JUDGE_BEAR",
        "You are the Bear Analyst. Return JSON: {argument: str, risks: [str], severity_score: float}.",
        {**judge_ctx, "detected_risks": bear_risks},
        temperature=0.2,
        allow_ollama_fallback=False,
    )
    adj, a_m, _ = llm_client.generate_json(
        "JUDGE_ADJUDICATOR",
        "Return JSON: {verdict: 'PASS' | 'KILL' | 'INSUFFICIENT_DATA', rationale: str}.",
        {"bull": bull or {}, "bear": bear or {}, "guard": guard},
        temperature=0.2,
        allow_ollama_fallback=False,
    )
    calls = sum(1 for m in (b_m, br_m, a_m) if not m.startswith("deterministic:"))
    verdict = str(adj["verdict"]) if (isinstance(adj, dict) and adj.get("verdict") in ("PASS", "KILL", "INSUFFICIENT_DATA")) else "KILL"
    return {"verdict": verdict, "calls": calls, "fallback_used": calls < 3}


def _summarize_version(records: list[dict[str, Any]], version: str) -> dict[str, Any]:
    by_fix: dict[str, list[str]] = {}
    for r in records:
        if r["version"] == version:
            by_fix.setdefault(r["fixture_id"], []).append(r["verdict"])

    if not by_fix:
        return {"fixtures": 0, "runs": 0, "modal_flip_rate_pct": 0.0, "any_flip_fixture_rate_pct": 0.0, "pass_rate_pct": 0.0}

    total_runs = 0
    total_modal_flips = 0
    any_flip_fixtures = 0
    total_pass = 0
    modal_by_fixture: dict[str, str] = {}

    for fid, verdicts in by_fix.items():
        cnt = Counter(verdicts)
        modal_v, modal_n = cnt.most_common(1)[0]
        modal_by_fixture[fid] = modal_v
        total_runs += len(verdicts)
        total_modal_flips += len(verdicts) - modal_n
        if len(cnt) > 1:
            any_flip_fixtures += 1
        total_pass += cnt.get("PASS", 0)

    return {
        "fixtures": len(by_fix),
        "runs": total_runs,
        "modal_flip_rate_pct": round(total_modal_flips / total_runs * 100.0, 2) if total_runs else 0.0,
        "any_flip_fixture_rate_pct": round(any_flip_fixtures / len(by_fix) * 100.0, 2),
        "pass_rate_pct": round(total_pass / total_runs * 100.0, 2) if total_runs else 0.0,
        "modal_by_fixture": modal_by_fixture,
    }


def _load_checkpoint(path: Path) -> tuple[set[tuple[str, str, int]], list[dict[str, Any]], int]:
    done: set[tuple[str, str, int]] = set()
    rows: list[dict[str, Any]] = []
    today_calls = 0
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not path.exists():
        return done, rows, today_calls
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        done.add((rec["fixture_id"], rec["version"], int(rec["run_idx"])))
        rows.append(rec)
        if str(rec.get("timestamp", "")).startswith(today_str):
            today_calls += int(rec.get("calls", 0))
    return done, rows, today_calls


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", type=str, required=True, help="JSON file containing list of frozen fixtures")
    parser.add_argument("--runs-per-fixture", type=int, default=5)
    parser.add_argument("--checkpoint", type=str, default="/tmp/judge_replay_checkpoint.jsonl")
    parser.add_argument("--max-llm-calls-per-day", type=int, default=120)
    parser.add_argument("--separate-budget", action="store_true")
    parser.add_argument("--offline-mock", action="store_true")
    args = parser.parse_args()

    fixtures = json.loads(Path(args.fixtures).read_text(encoding="utf-8"))
    ckpt = Path(args.checkpoint)
    done, rows, calls_today = _load_checkpoint(ckpt)
    settings = get_settings()
    llm_client = LLMClient(settings)
    use_llm = not args.offline_mock

    if use_llm and not args.separate_budget:
        print(
            f"Shared-budget replay mode: daily cap={args.max_llm_calls_per_day} "
            f"(Control reserve={settings.llm_control_reserved_calls_per_day} protected)."
        )

    for fix in fixtures:
        fid = str(fix["fixture_id"])
        for run_idx in range(args.runs_per_fixture):
            for version in ("v1.1", "v1.2"):
                if (fid, version, run_idx) in done:
                    continue
                if use_llm and (calls_today + 3 > args.max_llm_calls_per_day or has_active_rate_limit_cooldown()):
                    print(f"Stopping cleanly for today: calls_today={calls_today}/{args.max_llm_calls_per_day}")
                    break
                if version == "v1.1":
                    res = _run_v11_replay(fix, llm_client, use_llm=use_llm)
                else:
                    pkt = build_symmetric_evidence_packet(
                        fix["proposal"],
                        fix["guard_report"],
                        fix.get("symbol_intel"),
                        fix.get("cross_market_regimes"),
                        settings,
                    )
                    call_count = 0

                    def _count(_role: str, _model: str, _ms: float) -> None:
                        nonlocal call_count
                        call_count += 1

                    out = run_judge_v12(pkt, llm_client, record_call=_count, use_llm=use_llm)
                    res = {"verdict": out["verdict"], "calls": call_count, "fallback_used": out["fallback_used"]}

                rec = {
                    "fixture_id": fid,
                    "version": version,
                    "run_idx": run_idx,
                    "verdict": res["verdict"],
                    "calls": res["calls"],
                    "fallback_used": res["fallback_used"],
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
                with ckpt.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
                rows.append(rec)
                done.add((fid, version, run_idx))
                calls_today += int(res["calls"])

    s11 = _summarize_version(rows, "v1.1")
    s12 = _summarize_version(rows, "v1.2")
    print("\n=== PAIRED JUDGE REPLAY SUMMARY (v1.1 vs v1.2) ===")
    print(json.dumps({"v1.1": s11, "v1.2": s12}, indent=2))


if __name__ == "__main__":
    main()
