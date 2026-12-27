from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from app.agents.judge_v2 import build_symmetric_evidence_packet, run_judge_v12
from app.core.config import Settings


class _RecordingMockLLM:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.payloads: dict[str, dict[str, Any]] = {}
        self.events: list[tuple[str, float]] = []
        self.temperatures: dict[str, float] = {}
        self.ollama_flags: dict[str, bool] = {}

    def generate_json(
        self,
        agent_name: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        *,
        temperature: float = 0.2,
        allow_ollama_fallback: bool = True,
    ) -> tuple[Optional[dict[str, Any]], str, float]:
        if agent_name in ("JUDGE_BULL_V12", "JUDGE_BEAR_V12"):
            time.sleep(0.05)
        with self.lock:
            self.payloads[agent_name] = user_payload
            self.events.append((agent_name, time.monotonic()))
            self.temperatures[agent_name] = temperature
            self.ollama_flags[agent_name] = allow_ollama_fallback
        if agent_name == "JUDGE_BULL_V12":
            return {"argument": "solid", "strengths": ["rr"], "score": 0.72}, "gemini:mock-flash", 50.0
        if agent_name == "JUDGE_BEAR_V12":
            return {"argument": "minor", "risks": ["noise"], "severity_score": 0.25}, "gemini:mock-flash", 50.0
        return {"verdict": "PASS", "rationale": "Clean positive RR_net."}, "gemini:mock-flash", 10.0


def test_judge_v12_symmetric_packet_and_barrier():
    settings = Settings()
    proposal = {
        "proposal_uid": "prop_test_1",
        "symbol": "BTC",
        "asset_class": "CRYPTO",
        "side": "LONG",
        "strategy_name": "trend_following",
        "entry_price": 50000.0,
        "stop_loss": 49500.0,
        "take_profit": 51000.0,
        "thesis": "Uptrend breakout",
        "evidence_json": {"indicators": {"atr": 250.0}},
    }
    guard = {
        "recommended_quantity": 0.05,
        "estimated_fee_usd": 2.25,
        "estimated_slippage_usd": 0.75,
        "estimated_funding_cost_usd": 0.0,
        "stop_distance_pct": 1.0,
        "correlated_open_positions": [],
    }
    symbol_intel = {
        "liquidity_status": "ACTIVE",
        "is_stale": False,
        "metrics": {
            "spread_bps": {"value": 1.2, "status": "OK"},
            "atr_14_1h_native": {"value": 250.0, "status": "OK"},
            "funding_rate_hourly": {"value": 0.0001, "status": "OK"},
        },
        "us_equity_session": None,
        "volatility_regime_30d": {"regime": "NORMAL"},
    }
    pkt = build_symmetric_evidence_packet(proposal, guard, symbol_intel, {"crypto": {"regime": "TRENDING_UP"}}, settings)
    mock_llm = _RecordingMockLLM()
    res = run_judge_v12(pkt, mock_llm, use_llm=True)  # type: ignore[arg-type]

    assert res["verdict"] == "PASS"
    assert res["fallback_used"] is False
    # Byte-identical evidence packet to Bull and Bear
    assert json.dumps(mock_llm.payloads["JUDGE_BULL_V12"], sort_keys=True) == json.dumps(
        mock_llm.payloads["JUDGE_BEAR_V12"], sort_keys=True
    )
    # Temperature 0.0 and no Ollama fallback lock contention
    for role in ("JUDGE_BULL_V12", "JUDGE_BEAR_V12", "JUDGE_ADJUDICATOR_V12"):
        assert mock_llm.temperatures[role] == 0.0
        assert mock_llm.ollama_flags[role] is False

    # Strict barrier: Adjudicator ran AFTER both Bull and Bear finished
    ts_by_role = dict(mock_llm.events)
    assert ts_by_role["JUDGE_ADJUDICATOR_V12"] >= ts_by_role["JUDGE_BULL_V12"]
    assert ts_by_role["JUDGE_ADJUDICATOR_V12"] >= ts_by_role["JUDGE_BEAR_V12"]


def test_judge_v12_deterministic_offline_zero_disagreement():
    settings = Settings()
    pkt = build_symmetric_evidence_packet(
        {
            "proposal_uid": "prop_no_book",
            "symbol": "xyz:URANIUM",
            "asset_class": "GOLD",
            "side": "LONG",
            "strategy_name": "trend_following",
            "entry_price": 85.0,
            "stop_loss": 84.0,
            "take_profit": 87.0,
        },
        {"recommended_quantity": 1.0, "estimated_fee_usd": 0.1, "estimated_slippage_usd": 0.05, "stop_distance_pct": 1.18},
        {"liquidity_status": "NO_BOOK", "is_stale": False, "metrics": {}},
        {},
        settings,
    )
    mock_llm = _RecordingMockLLM()
    verdicts = [run_judge_v12(pkt, mock_llm, use_llm=False)["verdict"] for _ in range(5)]  # type: ignore[arg-type]
    assert verdicts == ["INSUFFICIENT_DATA"] * 5


def test_replay_script_offline_mock_cli(tmp_path: Path):
    fixtures = [
        {
            "fixture_id": "fix_btc_ok",
            "proposal": {
                "proposal_uid": "p1",
                "symbol": "BTC",
                "asset_class": "CRYPTO",
                "side": "LONG",
                "strategy_name": "trend_following",
                "entry_price": 50000.0,
                "stop_loss": 49500.0,
                "take_profit": 51000.0,
            },
            "guard_report": {
                "recommended_quantity": 0.05,
                "estimated_fee_usd": 2.25,
                "estimated_slippage_usd": 0.75,
                "expected_value_usd": 5.0,
                "risk_reward_ratio": 2.0,
                "stop_distance_pct": 1.0,
            },
            "symbol_intel": {"liquidity_status": "ACTIVE", "is_stale": False, "metrics": {}},
        }
    ]
    fix_path = tmp_path / "fixtures.json"
    ckpt_path = tmp_path / "ckpt.jsonl"
    fix_path.write_text(json.dumps(fixtures), encoding="utf-8")

    script_path = Path(__file__).resolve().parent.parent.parent / "scripts" / "replay_judge_stability.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--fixtures",
            str(fix_path),
            "--runs-per-fixture",
            "3",
            "--checkpoint",
            str(ckpt_path),
            "--offline-mock",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "PAIRED JUDGE REPLAY SUMMARY" in proc.stdout
    assert '"modal_flip_rate_pct": 0.0' in proc.stdout
