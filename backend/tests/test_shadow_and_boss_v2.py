from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.agents.boss_v2 import evaluate_portfolio_boss_v2
from app.agents.shadow import (
    LLMQuotaTracker,
    compute_evaluation_power_summary,
    resolve_single_counterfactual_from_candles,
)
from app.core.config import Settings


def _make_intel(
    *,
    is_stale: bool = False,
    liquidity_status: str = "ACTIVE",
    session_state: str = "REGULAR_OPEN",
    vol_regime: str = "NORMAL",
    last_price: float = 50000.0,
) -> dict:
    ok_m = {"value": 1.0, "status": "OK"}
    return {
        "is_stale": is_stale,
        "liquidity_status": liquidity_status,
        "us_equity_session": {"session_state": session_state} if session_state else None,
        "volatility_regime_30d": {"regime": vol_regime},
        "metrics": {
            "last_price": {"value": last_price, "status": "OK"},
            "mark_price": {"value": last_price, "status": "OK"},
            "atr_14_1h_native": ok_m,
            "ema_12_1h_native": ok_m,
            "ema_26_1h_native": ok_m,
            "prior_20h_range": ok_m,
            "structure_4h_resampled_from_1h": ok_m,
            "rsi_14_1h_native": ok_m,
            "bb_20_2sigma_1h_native": ok_m,
            "trend_slope_6h": ok_m,
            "rel_volume_20h_1h_native": ok_m,
            "orderbook_imbalance": ok_m,
            "funding_rate_hourly": ok_m,
            "basis_bps": ok_m,
            "funding_zscore_14d": {"value": None, "status": "INSUFFICIENT_HISTORY"},
            "oi_change_4h_pct": {"value": None, "status": "INSUFFICIENT_HISTORY"},
        },
    }


def _make_candidate(
    uid: str,
    symbol: str,
    asset_class: str,
    *,
    entry: float = 50000.0,
    stop: float = 49500.0,
    tp: float = 51000.0,
    qty: float = 0.05,
    fee: float = 2.25,
    slip: float = 0.75,
    snap_at: datetime | None = None,
    confidence: float = 0.40,
) -> dict:
    ts = (snap_at or datetime(2027, 1, 5, 15, 30, 0, tzinfo=timezone.utc)).isoformat()
    stop_pct = abs(entry - stop) / entry * 100.0
    return {
        "proposal": {
            "proposal_uid": uid,
            "signal_uid": f"sig_{uid}",
            "symbol": symbol,
            "asset_class": asset_class,
            "side": "LONG",
            "strategy_name": "trend_following",
            "entry_price": entry,
            "stop_loss": stop,
            "take_profit": tp,
            "confidence": confidence,
            "evidence_json": {"proposal_snapshot_at": ts},
        },
        "guard_report": {
            "recommended_quantity": qty,
            "estimated_fee_usd": fee,
            "estimated_slippage_usd": slip,
            "estimated_funding_cost_usd": 0.0,
            "stop_distance_pct": round(stop_pct, 4),
            "max_potential_loss_usd": round(qty * abs(entry - stop), 4),
        },
    }


def test_boss_v2_pre_slot_collective_ranking_and_regular_open_and_no_book():
    settings = Settings()
    now = datetime(2027, 1, 5, 15, 30, 0, tzinfo=timezone.utc)

    # Pre-exec snapshot has 1 slot left (2/3 open: ETH, SOL -> CRYPTO_ALT=1, BTC group=0)
    pre_exec = {
        "equity": 10000.0,
        "available_balance": 5000.0,
        "open_positions": [
            {"symbol": "ETH", "side": "LONG", "risk_usd": 20.0, "correlation_group": "CRYPTO_MAJOR"},
            {"symbol": "SOL", "side": "LONG", "risk_usd": 20.0, "correlation_group": "CRYPTO_ALT"},
        ],
    }

    # Lower-confidence BTC has higher RR_net (2.5 gross) than higher-confidence AVAX (1.9 gross)
    # Confidence MUST NOT be used as win probability!
    c_avax = _make_candidate("p_avax", "AVAX", "CRYPTO", entry=10.0, stop=9.90, tp=10.19, qty=250.0, fee=1.0, slip=0.3, snap_at=now, confidence=0.95)
    c_btc = _make_candidate("p_btc", "BTC", "CRYPTO", entry=50000.0, stop=49500.0, tp=51300.0, qty=0.05, fee=1.5, slip=0.5, snap_at=now, confidence=0.35)
    c_nvda_ext = _make_candidate("p_nvda", "xyz:NVDA", "EQUITY_PERP", entry=140.0, stop=138.0, tp=145.0, qty=10.0, fee=0.8, slip=0.3, snap_at=now)
    c_uranium = _make_candidate("p_u", "xyz:URANIUM", "GOLD", entry=85.0, stop=84.0, tp=88.0, qty=10.0, fee=0.5, slip=0.2, snap_at=now)
    c_tight_gold = _make_candidate("p_gold", "xyz:GOLD", "GOLD", entry=3600.0, stop=3595.0, tp=3615.0, qty=1.0, fee=3.24, slip=1.08, snap_at=now)

    digest = {
        "regimes": {"crypto": {"regime": "TRENDING_UP"}},
        "symbols": {
            "AVAX": _make_intel(last_price=10.0),
            "BTC": _make_intel(last_price=50000.0),
            "xyz:NVDA": _make_intel(last_price=140.0, session_state="EXTENDED_HOURS"),
            "xyz:URANIUM": _make_intel(last_price=85.0, liquidity_status="NO_BOOK"),
            "xyz:GOLD": _make_intel(last_price=3600.0),
        },
    }

    res = evaluate_portfolio_boss_v2(
        [c_avax, c_btc, c_nvda_ext, c_uranium, c_tight_gold],
        pre_exec,
        digest,
        settings,
        now_utc=now,
        use_llm=False,
    )

    assert res["verdict"] == "SELECT"
    assert len(res["selected"]) == 1
    assert res["selected"][0]["proposal_uid"] == "p_btc"

    rej_by_uid = {r["proposal_uid"]: r["rejection_code"] for r in res["rejected"]}
    assert rej_by_uid["p_avax"] == "NO_TRADE_PORTFOLIO_FULL"
    assert rej_by_uid["p_nvda"] == "REJECTED_EXTENDED_HOURS"
    assert rej_by_uid["p_u"] == "REJECTED_NO_ORDERBOOK"
    assert rej_by_uid["p_gold"] == "REJECTED_HIGH_COST_DRAG"


def test_boss_v2_wave_signal_age_and_price_drift_guards():
    settings = Settings()
    now = datetime(2027, 1, 5, 15, 30, 0, tzinfo=timezone.utc)
    expired = _make_candidate("p_old", "BTC", "CRYPTO", snap_at=now - timedelta(seconds=250))
    drifted = _make_candidate("p_drift", "ETH", "CRYPTO", entry=2000.0, stop=1980.0, tp=2050.0, qty=1.0, snap_at=now)
    digest = {
        "symbols": {
            "BTC": _make_intel(last_price=50000.0),
            "ETH": _make_intel(last_price=2010.0),  # 0.5% drift > 0.25% max_slippage_pct
        }
    }
    res = evaluate_portfolio_boss_v2(
        [expired, drifted],
        {"equity": 10000.0, "open_positions": []},
        digest,
        settings,
        now_utc=now,
        use_llm=False,
    )
    rej = {r["proposal_uid"]: r["rejection_code"] for r in res["rejected"]}
    assert rej["p_old"] == "REJECTED_SIGNAL_EXPIRED"
    assert rej["p_drift"] == "REJECTED_PRICE_DRIFT"


def test_llm_quota_tracker_enforces_cycle_daily_and_control_reserve():
    settings = Settings(
        llm_daily_total_budget=500,
        llm_control_reserved_calls_per_day=300,
        shadow_max_llm_calls_per_day=150,
        shadow_max_llm_calls_per_cycle=10,
    )
    tracker = LLMQuotaTracker(settings)

    # Cycle cap (10)
    assert tracker.can_shadow_call(9, check_cooldown=False) == (True, "OK")
    assert tracker.can_shadow_call(10, check_cooldown=False) == (False, "SKIPPED_CYCLE_CAP")

    # Daily cap (150)
    for _ in range(150):
        tracker.record_shadow_call()
    assert tracker.can_shadow_call(0, check_cooldown=False) == (False, "SKIPPED_DAILY_CAP")

    # Control reserve protection: total=500, reserve=300, control=0 => shadow can never push past 200
    settings_tight = Settings(
        llm_daily_total_budget=500,
        llm_control_reserved_calls_per_day=300,
        shadow_max_llm_calls_per_day=250,
        shadow_max_llm_calls_per_cycle=10,
    )
    t2 = LLMQuotaTracker(settings_tight)
    for _ in range(200):
        t2.record_shadow_call()
    assert t2.can_shadow_call(0, check_cooldown=False) == (False, "SKIPPED_CONTROL_RESERVE")


def test_counterfactual_sl_first_on_ambiguous_intrabar_candle():
    candles = [
        {"open_time": "2027-01-05T16:00:00+00:00", "high": 115.0, "low": 90.0, "close": 105.0},
    ]
    # LONG entry=100, SL=95, TP=110 -> BOTH breached inside same candle -> MUST count SL first!
    res_long = resolve_single_counterfactual_from_candles("LONG", 100.0, 95.0, 110.0, candles)
    assert res_long["status"] == "RESOLVED"
    assert res_long["first_barrier_hit"] == "SL"
    assert res_long["ambiguous_intrabar"] is True
    assert res_long["hypothetical_r_net"] < -1.0

    # SHORT entry=100, SL=105, TP=90 -> BOTH breached inside same candle -> MUST count SL first!
    res_short = resolve_single_counterfactual_from_candles("SHORT", 100.0, 105.0, 90.0, candles)
    assert res_short["first_barrier_hit"] == "SL"
    assert res_short["ambiguous_intrabar"] is True


def test_power_summary_marks_100_as_review_checkpoint():
    p50 = compute_evaluation_power_summary([0.1] * 50)
    assert p50["status"] == "PRELIMINARY"
    p100 = compute_evaluation_power_summary([0.1] * 100)
    assert p100["status"] == "REVIEW_CHECKPOINT"
    assert p100["n_eff"] < 100.0
    assert p100["required_n_indep_for_80pct_power"] == 465
