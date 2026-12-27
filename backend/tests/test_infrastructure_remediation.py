"""
Regression tests for all 7 infrastructure remediation priorities from the forensic audit:
  1. Deterministic portfolio pre-checks in GUARD before JUDGE + mandatory final risk gate
  2. Market data freshness refresh & re-pricing before final risk approval
  3. PaperTradingEngine fill-price & stop-loss integrity validation
  4. MarketSnapshot tracked-only persistence & safe 7-day retention pruning
  5. Deterministic opposing-signal conflict resolution before GUARD/JUDGE
  6. MFE / MAE observability tracking (without altering exit logic)
  7. Paper perpetual hourly funding simulation & exact accounting reconciliation
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agents.pipeline import MultiAgentTradingPipeline
from app.agents.state_machine import ProposalState
from app.core.config import Settings
from app.db.session import Base
from app.models.domain import (
    AccountState,
    AuditEvent,
    Candle,
    Instrument,
    MarketSnapshot,
    PositionRecord,
    TradeProposal,
)
from app.services.market_data import MarketDataService
from app.services.paper_trading import PaperTradingEngine


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _test_settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="sqlite:///:memory:",
        trading_mode="PAPER",
        enable_live_trading=False,
        llm_default_provider="none",
        secret_key="test-secret-key-for-unit-tests-only",
    )


def _seed_instrument_and_snapshot(db, symbol: str, asset_class: str, mid: float, age_seconds: float = 5.0, funding: float = 0.0):
    now = datetime.now(timezone.utc)
    if db.execute(select(Instrument).where(Instrument.symbol == symbol)).scalar_one_or_none() is None:
        db.add(Instrument(symbol=symbol, asset_class=asset_class, sz_decimals=4, max_leverage=5.0, min_order_size=0.001))
    db.add(
        MarketSnapshot(
            symbol=symbol,
            mid_price=mid,
            bid_price=mid * 0.9999,
            ask_price=mid * 1.0001,
            mark_price=mid,
            oracle_price=mid,
            funding_rate=funding,
            spread_bps=2.0,
            is_stale=False,
            observed_at=now - timedelta(seconds=age_seconds),
        )
    )
    db.commit()


def _make_proposal(
    db,
    symbol: str,
    side: str,
    entry: float,
    sl: float,
    tp: float,
    strategy: str = "trend_following",
    snap_obs: str | None = None,
) -> TradeProposal:
    obs = snap_obs or datetime.now(timezone.utc).isoformat()
    prop = TradeProposal(
        symbol=symbol,
        asset_class="CRYPTO",
        side=side,
        strategy_name=strategy,
        source_agent="HUNTER",
        state=ProposalState.RESEARCHED.value,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        proposed_rr=round(abs(tp - entry) / abs(entry - sl), 3),
        confidence=0.75,
        thesis=f"Test {strategy} {side} {symbol}",
        evidence_json={
            "snapshot": {"mid_price": entry, "funding_rate": 0.0, "spread_bps": 2.0, "is_stale": False, "observed_at": obs},
            "proposal_snapshot_at": obs,
            "indicators": {"atr": abs(entry - sl) / 2.0},
            "interval": "1h",
            "candle_open_time": "2026-12-27T15:00:00+00:00",
        },
    )
    db.add(prop)
    db.commit()
    db.refresh(prop)
    return prop


def test_priority1_guard_blocks_portfolio_limits_before_judge_and_final_gate_remains_mandatory(db_session):
    settings = _test_settings()
    pipeline = MultiAgentTradingPipeline(db_session, settings)
    pipeline.paper_engine.ensure_initialized()

    # Open 2 CRYPTO_ALT positions (fills 2/2 correlation cap)
    for sym in ("AVAX", "ARB"):
        _seed_instrument_and_snapshot(db_session, sym, "CRYPTO", 10.0)
        db_session.add(
            PositionRecord(
                mode="PAPER",
                symbol=sym,
                side="SHORT",
                strategy_name="trend_following",
                quantity=100.0,
                entry_price=10.0,
                current_price=10.0,
                notional_usd=1000.0,
                margin_usd=1000.0,
                leverage=1.0,
                stop_loss=10.25,
                take_profit=9.5,
                risk_usd=25.0,
                status="OPEN",
            )
        )
    db_session.commit()

    # 3rd CRYPTO_ALT (SUI) must be rejected in GUARD BEFORE JUDGE is ever invoked
    _seed_instrument_and_snapshot(db_session, "SUI", "CRYPTO", 1.0)
    sui_prop = _make_proposal(db_session, "SUI", "SHORT", entry=1.0, sl=1.02, tp=0.95)
    assert pipeline._run_guard(sui_prop) is False
    assert sui_prop.state == ProposalState.REJECTED.value
    assert sui_prop.rejected_by == "GUARD"
    assert "Correlation limit" in (sui_prop.rejection_reason or "")
    assert sui_prop.judge_verdict is None  # JUDGE never ran!

    # Final risk gate remains mandatory even if GUARD passed earlier
    _seed_instrument_and_snapshot(db_session, "BTC", "CRYPTO", 50000.0)
    btc_prop = _make_proposal(db_session, "BTC", "LONG", entry=50000.0, sl=49500.0, tp=51200.0)
    assert pipeline._run_guard(btc_prop) is True
    assert pipeline._run_judge(btc_prop) is True
    assert pipeline._run_banker(btc_prop) is True

    # Activate kill switch AFTER BANKER — final risk validation must still block!
    ctrl, _ = pipeline.paper_engine.ensure_initialized()
    ctrl.kill_switch_active = True
    db_session.commit()
    assert pipeline._run_final_risk_validation(btc_prop) is False
    assert btc_prop.state == ProposalState.REJECTED.value
    assert btc_prop.rejected_by == "RISK_ENGINE"


def test_priority2_freshness_refresh_and_excessive_drift_rejection(db_session):
    settings = _test_settings()
    pipeline = MultiAgentTradingPipeline(db_session, settings)
    pipeline.paper_engine.ensure_initialized()

    # Seed an initially stale snapshot (150s old > 120s limit)
    _seed_instrument_and_snapshot(db_session, "BTC", "CRYPTO", 50000.0, age_seconds=150.0)
    prop = _make_proposal(db_session, "BTC", "LONG", entry=50000.0, sl=49500.0, tp=51200.0)
    assert pipeline._run_guard(prop) is True
    assert pipeline._run_judge(prop) is True
    assert "judge_snapshot_at" in (prop.judge_debate_json or {})
    assert pipeline._run_banker(prop) is True

    # Mock live client returning a slightly moved fresh price (50050 = +0.10% drift <= 0.25% max)
    pipeline.market_data.client.fetch_all_mids = MagicMock(return_value={"BTC": 50050.0})
    pipeline.market_data.client.fetch_l2_book = MagicMock(
        return_value={"bid": 50049.0, "ask": 50051.0, "imbalance": 0.1, "spread_bps": 0.4}
    )
    assert pipeline._run_final_risk_validation(prop) is True
    assert prop.state == ProposalState.FINAL_RISK_APPROVED.value
    assert prop.banker_ticket_json["entry_price"] == 50050.0
    assert prop.banker_ticket_json["planned_entry_price"] == 50000.0

    # Now test excessive drift (+0.60% > 0.25% max_slippage_pct) -> must be rejected!
    prop2 = _make_proposal(db_session, "BTC", "LONG", entry=50000.0, sl=49500.0, tp=51200.0)
    assert pipeline._run_guard(prop2) is True
    assert pipeline._run_judge(prop2) is True
    assert pipeline._run_banker(prop2) is True
    # Age latest snapshot so refresh triggers
    latest_snap = db_session.execute(select(MarketSnapshot).order_by(MarketSnapshot.id.desc())).scalars().first()
    latest_snap.observed_at = datetime.now(timezone.utc) - timedelta(seconds=150)
    db_session.commit()
    pipeline.market_data.client.fetch_all_mids = MagicMock(return_value={"BTC": 50300.0})
    assert pipeline._run_final_risk_validation(prop2) is False
    assert prop2.rejected_by == "RISK_ENGINE"
    assert "drifted" in (prop2.rejection_reason or "")


def test_priority3_paper_fill_price_and_stop_loss_integrity(db_session):
    settings = _test_settings()
    engine = PaperTradingEngine(db_session, settings)
    engine.ensure_initialized()

    base_ticket = {
        "proposal_uid": "prop_fill_test",
        "symbol": "BTC",
        "side": "LONG",
        "strategy_name": "trend_following",
        "order_type": "LIMIT",
        "planned_entry_price": 50000.0,
        "entry_price": 50000.0,
        "stop_loss": 49500.0,
        "take_profit": 51000.0,
        "quantity": 0.045,  # risk at 50000 = 500 * 0.045 = $22.50 <= $25
        "effective_leverage": 1.0,
        "planned_risk_usd": 22.5,
        "risk_amount_usd": 22.5,
        "banker_approved": True,
    }

    # 1. Excessive drift (>0.25%) must be rejected
    with pytest.raises(ValueError, match="drifted"):
        engine.execute_paper_ticket(base_ticket, market_price=50200.0)

    # 2. Stop-distance shrinkage below 0.05% must be rejected
    tight_ticket = {**base_ticket, "stop_loss": 49985.0}
    with pytest.raises(ValueError, match="below 0.05%"):
        engine.execute_paper_ticket(tight_ticket, market_price=50000.0)

    # 3. Actual fill risk exceeding planned/hard risk cap must be rejected
    oversized_ticket = {**base_ticket, "quantity": 0.06}  # 500 * 0.06 = $30 > $22.50 * 1.10
    with pytest.raises(ValueError, match="exceeds"):
        engine.execute_paper_ticket(oversized_ticket, market_price=50000.0)

    # 4. Valid fill preserves original SL/TP and records observability fields
    res = engine.execute_paper_ticket(base_ticket, market_price=50000.0)
    assert res["status"] == "FILLED"
    pos = db_session.execute(select(PositionRecord)).scalar_one()
    assert pos.stop_loss == 49500.0
    assert pos.take_profit == 51000.0
    assert pos.planned_entry_price == 50000.0
    assert pos.actual_stop_distance_pct is not None and pos.actual_stop_distance_pct >= 0.9


def test_priority4_snapshot_filtering_and_safe_retention_pruning(db_session):
    settings = _test_settings()
    mds = MarketDataService(db_session, settings)
    mds.client.fetch_meta_and_asset_ctxs = MagicMock(
        side_effect=[
            (
                [{"name": "BTC", "szDecimals": 4, "maxLeverage": 20}, {"name": "RANDOM_MEME", "szDecimals": 1, "maxLeverage": 5}],
                [{"midPx": "50000.0", "markPx": "50000.0", "funding": "0.0001"}, {"midPx": "0.12", "markPx": "0.12"}],
            ),
            (
                [{"name": "xyz:NVDA", "szDecimals": 3, "maxLeverage": 10}, {"name": "xyz:UNTRACKED", "szDecimals": 2, "maxLeverage": 5}],
                [{"midPx": "140.0", "markPx": "140.0", "funding": "0.00005"}, {"midPx": "12.0", "markPx": "12.0"}],
            ),
        ]
    )
    mds.client.fetch_l2_book = MagicMock(return_value={"bid": 100.0, "ask": 100.1, "imbalance": 0.0, "spread_bps": 1.0})

    res = mds.sync_instruments_and_snapshots()
    assert res["total_instruments"] == 4
    # Only BTC (CRYPTO) and xyz:NVDA (EQUITY_PERP) get snapshots — OTHER instruments skipped!
    snaps = db_session.execute(select(MarketSnapshot)).scalars().all()
    assert {s.symbol for s in snaps} == {"BTC", "xyz:NVDA"}

    # Add an old snapshot (10 days old) + a candle + an audit event; verify pruning ONLY removes old snapshot
    old_ts = datetime.now(timezone.utc) - timedelta(days=10)
    db_session.add(MarketSnapshot(symbol="BTC", mid_price=48000.0, observed_at=old_ts))
    db_session.add(
        Candle(
            symbol="BTC",
            interval="1h",
            open_time=old_ts,
            close_time=old_ts + timedelta(hours=1),
            open=48000.0,
            high=48100.0,
            low=47900.0,
            close=48050.0,
            volume=100.0,
        )
    )
    db_session.commit()

    deleted = mds.prune_old_snapshots(retention_days=7)
    assert deleted == 1
    assert len(db_session.execute(select(MarketSnapshot)).scalars().all()) == 2
    assert len(db_session.execute(select(Candle)).scalars().all()) == 1
    assert len(db_session.execute(select(AuditEvent)).scalars().all()) >= 1


def test_priority5_opposing_signal_conflicts_rejected_conservatively(db_session):
    settings = _test_settings()
    pipeline = MultiAgentTradingPipeline(db_session, settings)
    pipeline.paper_engine.ensure_initialized()

    p_long = _make_proposal(db_session, "AVAX", "LONG", entry=10.0, sl=9.8, tp=10.5, strategy="mean_reversion")
    p_short = _make_proposal(db_session, "AVAX", "SHORT", entry=10.0, sl=10.2, tp=9.5, strategy="trend_following")
    p_btc = _make_proposal(db_session, "BTC", "LONG", entry=50000.0, sl=49500.0, tp=51200.0, strategy="trend_following")

    remaining = pipeline._resolve_opposing_signal_conflicts([p_long, p_short, p_btc])
    assert [p.proposal_uid for p in remaining] == [p_btc.proposal_uid]
    assert p_long.state == ProposalState.REJECTED.value
    assert p_short.state == ProposalState.REJECTED.value
    assert p_long.rejected_by == "CONFLICT_RESOLVER"
    assert p_short.rejected_by == "CONFLICT_RESOLVER"

    conflict_events = db_session.execute(select(AuditEvent).where(AuditEvent.event_type == "SIGNAL_CONFLICT")).scalars().all()
    assert len(conflict_events) == 1
    assert conflict_events[0].symbol == "AVAX"


def test_priority6_and_7_mfe_mae_and_paper_funding_reconciliation(db_session):
    settings = _test_settings()
    engine = PaperTradingEngine(db_session, settings)
    engine.ensure_initialized()

    # Open 1 LONG (BTC) and 1 SHORT (ETH)
    t0 = datetime.now(timezone.utc) - timedelta(hours=3)
    long_pos = PositionRecord(
        mode="PAPER",
        symbol="BTC",
        side="LONG",
        strategy_name="trend_following",
        quantity=0.04,
        planned_entry_price=50000.0,
        entry_price=50000.0,
        current_price=50000.0,
        notional_usd=2000.0,
        margin_usd=2000.0,
        leverage=1.0,
        stop_loss=49375.0,
        take_profit=51500.0,
        risk_usd=25.0,
        fees_paid=0.30,
        realised_pnl=-0.30,
        opened_at=t0,
        last_funding_at=t0,
        status="OPEN",
    )
    short_pos = PositionRecord(
        mode="PAPER",
        symbol="ETH",
        side="SHORT",
        strategy_name="trend_following",
        quantity=1.0,
        planned_entry_price=2000.0,
        entry_price=2000.0,
        current_price=2000.0,
        notional_usd=2000.0,
        margin_usd=2000.0,
        leverage=1.0,
        stop_loss=2025.0,
        take_profit=1940.0,
        risk_usd=25.0,
        fees_paid=0.30,
        realised_pnl=-0.30,
        opened_at=t0,
        last_funding_at=t0,
        status="OPEN",
    )
    db_session.add_all([long_pos, short_pos])
    db_session.commit()

    # Move BTC favorably (+$250 => +$10 / +0.4R) and ETH adversely (+$10 => -$10 / -0.4R)
    # Apply positive hourly funding (+0.0005/h) on BTC (LONG pays) and negative (-0.0005/h) on ETH (SHORT pays)
    t1 = t0 + timedelta(hours=2)
    engine.mark_to_market(
        {"BTC": 50250.0, "ETH": 2010.0},
        funding_rates={"BTC": 0.0005, "ETH": -0.0005},
        now_override=t1,
    )
    db_session.refresh(long_pos)
    db_session.refresh(short_pos)

    # Verify MFE / MAE
    assert long_pos.mfe_usd == pytest.approx(10.0, abs=0.01)
    assert long_pos.mfe_r == pytest.approx(0.4, abs=0.01)
    assert long_pos.mfe_at is not None
    assert short_pos.mae_usd == pytest.approx(-10.0, abs=0.01)
    assert short_pos.mae_r == pytest.approx(-0.4, abs=0.01)
    assert short_pos.mae_at is not None

    # Verify funding direction: positive rate -> LONG pays (>0); negative rate -> SHORT pays (>0)
    assert long_pos.funding_paid > 0
    assert short_pos.funding_paid > 0

    # Now apply negative rate on BTC (LONG receives credit!) after 1 more hour
    prev_btc_funding = long_pos.funding_paid
    t2 = t1 + timedelta(hours=1)
    engine.mark_to_market(
        {"BTC": 50100.0, "ETH": 1990.0},
        funding_rates={"BTC": -0.0005, "ETH": 0.0005},
        now_override=t2,
    )
    db_session.refresh(long_pos)
    db_session.refresh(short_pos)
    assert long_pos.funding_paid < prev_btc_funding  # LONG received funding credit
    assert long_pos.mfe_usd == pytest.approx(10.0, abs=0.01)  # MFE preserved!

    # Verify exact accounting reconciliation: equity == 10000 + sum(realised) + sum(unrealised)
    latest_acct = db_session.execute(select(AccountState).order_by(AccountState.id.desc())).scalars().first()
    all_pos = db_session.execute(select(PositionRecord)).scalars().all()
    calc_equity = 10000.0 + sum(p.realised_pnl for p in all_pos) + sum(p.unrealised_pnl for p in all_pos if p.status == "OPEN")
    assert latest_acct.equity == pytest.approx(calc_equity, abs=1e-3)
    assert latest_acct.realised_pnl == pytest.approx(sum(p.realised_pnl for p in all_pos), abs=1e-3)

    # Confirm funding audit events recorded
    funding_events = db_session.execute(select(AuditEvent).where(AuditEvent.event_type == "PAPER_FUNDING_ACCRUED")).scalars().all()
    assert len(funding_events) == 4

    # Confirm safety invariants untouched
    assert settings.trading_mode == "PAPER"
    assert settings.enable_live_trading is False
