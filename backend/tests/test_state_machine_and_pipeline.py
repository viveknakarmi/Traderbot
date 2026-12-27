from datetime import datetime, timedelta, timezone
import math
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agents.pipeline import MultiAgentTradingPipeline
from app.agents.scribe import ScribeAgent
from app.agents.state_machine import InvalidStateTransitionError, ProposalState, transition_proposal_state
from app.core.config import Settings
from app.db.session import Base
from app.models.domain import AuditEvent, Candle, Instrument, MarketSnapshot, PositionRecord


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_state_machine_prevents_stage_skipping():
    # Valid full progression
    s = ProposalState.RESEARCHED
    s = transition_proposal_state(s.value, ProposalState.RISK_VALIDATED)
    s = transition_proposal_state(s.value, ProposalState.DEBATED)
    s = transition_proposal_state(s.value, ProposalState.ALLOCATED)
    s = transition_proposal_state(s.value, ProposalState.FINAL_RISK_APPROVED)
    s = transition_proposal_state(s.value, ProposalState.EXECUTING)
    s = transition_proposal_state(s.value, ProposalState.COMPLETED)
    assert s == ProposalState.COMPLETED

    # Illegal skip: RESEARCHED -> EXECUTING must fail
    with pytest.raises(InvalidStateTransitionError):
        transition_proposal_state(ProposalState.RESEARCHED.value, ProposalState.EXECUTING)

    # Illegal skip: DEBATED -> FINAL_RISK_APPROVED (skipping BANKER) must fail
    with pytest.raises(InvalidStateTransitionError):
        transition_proposal_state(ProposalState.DEBATED.value, ProposalState.FINAL_RISK_APPROVED)


def _seed_trending_candles(db, symbol: str = "BTC", bars: int = 80):
    now = datetime.now(timezone.utc)
    price = 50000.0
    for i in range(bars):
        t_open = now - timedelta(hours=bars - i)
        t_close = t_open + timedelta(hours=1)
        # Steady uptrend with final breakout + strong volume
        step = 180.0 + (20.0 * math.sin(i / 4.0))
        if i == bars - 1:
            step = 900.0
        o = price
        c = price + step
        h = max(o, c) + 120.0
        low = min(o, c) - 80.0
        vol = 5000.0 if i == bars - 1 else 1200.0
        db.add(
            Candle(
                symbol=symbol,
                interval="1h",
                open_time=t_open,
                close_time=t_close,
                open=o,
                high=h,
                low=low,
                close=c,
                volume=vol,
                trade_count=200,
            )
        )
        price = c

    db.add(
        Instrument(
            symbol=symbol,
            asset_class="CRYPTO",
            sz_decimals=4,
            max_leverage=20.0,
            min_order_size=0.001,
            is_active=True,
        )
    )
    db.add(
        MarketSnapshot(
            symbol=symbol,
            mid_price=price,
            bid_price=price - 2.0,
            ask_price=price + 2.0,
            mark_price=price,
            oracle_price=price,
            funding_rate=0.00005,
            open_interest=500000.0,
            volume_24h=100000000.0,
            orderbook_imbalance=0.15,
            spread_bps=0.8,
            is_stale=False,
            observed_at=now,
        )
    )
    db.commit()


def test_full_nine_agent_pipeline_and_scribe_audit(db_session):
    _seed_trending_candles(db_session, "BTC", bars=80)
    settings = Settings(
        _env_file=None,
        database_url="sqlite:///:memory:",
        trading_mode="PAPER",
        llm_default_provider="none",
    )
    pipeline = MultiAgentTradingPipeline(db_session, settings)
    result = pipeline.run_cycle(interval="1h")

    assert result["status"] == "COMPLETED"
    assert result["proposals_total"] >= 1
    assert result["executed"] >= 1

    # Verify ORACLE and MINER transparently logged unavailability (no equities or gold seeded)
    unavail_events = (
        db_session.execute(select(AuditEvent).where(AuditEvent.event_type == "INSTRUMENT_UNAVAILABLE"))
        .scalars()
        .all()
    )
    actors = {e.actor for e in unavail_events}
    assert "ORACLE" in actors
    assert "MINER" in actors

    # Verify paper position was opened with valid risk-based sizing
    positions = db_session.execute(select(PositionRecord)).scalars().all()
    assert len(positions) == 1
    assert positions[0].mode == "PAPER"
    assert positions[0].leverage <= 2.0
    assert positions[0].stop_loss < positions[0].entry_price < positions[0].take_profit

    # Verify SCRIBE report generation works
    report = ScribeAgent(db_session).generate_report("DAILY")
    assert report.report_type == "DAILY"
    assert report.metrics_json["proposals_total"] >= 1

    # Verify per-candle deduplication: running a second cycle on the exact same candle
    # must NOT emit duplicate proposals for the same (symbol, strategy, side, candle_open_time)
    second = pipeline.run_cycle(interval="1h")
    assert second["status"] == "COMPLETED"
    assert second["proposals_total"] == 0
