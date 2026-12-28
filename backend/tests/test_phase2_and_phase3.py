from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app.agents.discovery import AIDiscoveryEngine
from app.core.config import Settings
from app.db.session import Base, build_engine
from app.execution.service import ExecutionSecurityError, IsolatedExecutionService
from app.models.domain import Candle, Instrument, MarketSnapshot, SystemControl
from app.services.learning import LearningAnalyticsService
from app.services.paper_trading import STREAM_A, STREAM_B, PaperTradingEngine


def _make_session():
    eng = build_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=eng)
    return eng, sessionmaker(autocommit=False, autoflush=False, bind=eng)


def test_stream_a_and_stream_b_ledgers_are_completely_isolated():
    eng, Session = _make_session()
    settings = Settings()
    try:
        with Session() as db:
            paper_a = PaperTradingEngine(db, settings, stream=STREAM_A)
            paper_b = PaperTradingEngine(db, settings, stream=STREAM_B)
            _, acct_a0 = paper_a.ensure_initialized()
            _, acct_b0 = paper_b.ensure_initialized()
            assert acct_a0.equity == 10000.0
            assert acct_b0.equity == 10000.0

            # Open a Stream B position — Stream A must see 0 open positions and unchanged equity
            ticket_b = {
                "proposal_uid": "prop_b_1",
                "symbol": "BTC",
                "side": "LONG",
                "strategy_name": "ai_momentum",
                "order_type": "LIMIT",
                "entry_price": 50000.0,
                "stop_loss": 49500.0,
                "take_profit": 51000.0,
                "quantity": 0.05,
                "effective_leverage": 1.0,
                "risk_amount_usd": 25.0,
                "banker_approved": True,
            }
            res_b = paper_b.execute_paper_ticket(ticket_b, market_price=50000.0)
            assert res_b["status"] == "FILLED"
            assert len(paper_b.get_open_positions("PAPER")) == 1
            assert len(paper_a.get_open_positions("PAPER")) == 0

            # Close Stream B at a loss — Stream A equity stays untouched at $10,000
            paper_b.close_position(res_b["position_uid"], exit_price=49500.0, reason="STOP_LOSS")
            _, acct_a1 = paper_a.ensure_initialized()
            _, acct_b1 = paper_b.ensure_initialized()
            assert acct_a1.equity == 10000.0
            assert acct_b1.equity < 10000.0
    finally:
        eng.dispose()


def test_sniper_blocks_stream_b_in_live_or_testnet():
    eng, Session = _make_session()
    settings = Settings()
    try:
        with Session() as db:
            db.add(SystemControl(id=1, trading_mode="TESTNET", kill_switch_active=False, live_trading_enabled=False))
            db.commit()
            sniper_b = IsolatedExecutionService(db, settings, stream=STREAM_B)
            ticket = {
                "proposal_uid": "prop_b_live",
                "symbol": "BTC",
                "side": "LONG",
                "order_type": "LIMIT",
                "entry_price": 50000.0,
                "stop_loss": 49500.0,
                "take_profit": 51000.0,
                "quantity": 0.05,
                "effective_leverage": 1.0,
                "risk_amount_usd": 25.0,
                "banker_approved": True,
            }
            with pytest.raises(ExecutionSecurityError, match="PAPER-only"):
                sniper_b.execute_ticket(ticket, live_market_price=50000.0)
    finally:
        eng.dispose()


def test_ai_discovery_disabled_by_default_and_clamps_prices_deterministically():
    eng, Session = _make_session()
    try:
        with Session() as db:
            # Default flag is False -> must return DISABLED
            engine_off = AIDiscoveryEngine(db, Settings(enable_stream_b_ai_discovery=False))
            assert engine_off.run_stream_b_cycle()["status"] == "DISABLED"

            # Materializing a hypothesis clamps extreme LLM multipliers deterministically
            now = datetime(2027, 1, 5, 15, 30, 0, tzinfo=timezone.utc)
            db.add(Instrument(symbol="BTC", asset_class="CRYPTO", is_active=True, sz_decimals=4, max_leverage=2.0))
            db.add(
                MarketSnapshot(
                    symbol="BTC",
                    mid_price=50000.0,
                    bid_price=49995.0,
                    ask_price=50005.0,
                    mark_price=50000.0,
                    oracle_price=50000.0,
                    funding_rate=0.0001,
                    spread_bps=2.0,
                    observed_at=now,
                )
            )
            db.commit()

            digest = {
                "generated_at": now.isoformat(),
                "regimes": {"crypto": {"regime": "TRENDING_UP"}},
                "symbols": {
                    "BTC": {
                        "asset_class": "CRYPTO",
                        "is_stale": False,
                        "liquidity_status": "ACTIVE",
                        "metrics": {
                            "last_price": {"value": 50000.0, "status": "OK"},
                            "atr_14_1h_native": {"value": 250.0, "status": "OK"},
                        },
                    },
                    "xyz:URANIUM": {
                        "asset_class": "GOLD",
                        "is_stale": False,
                        "liquidity_status": "NO_BOOK",
                        "metrics": {"last_price": {"value": 85.0, "status": "OK"}, "atr_14_1h_native": {"value": 1.0, "status": "OK"}},
                    },
                },
            }
            engine_on = AIDiscoveryEngine(db, Settings(enable_stream_b_ai_discovery=True))
            # Extreme LLM stop_atr_mult=99.0 and target_rr=50.0 MUST be clamped to [1.0, 3.0] and [1.5, 3.0]
            prop = engine_on.materialize_hypothesis_to_proposal(
                {
                    "symbol": "BTC",
                    "side": "LONG",
                    "approach": "breakout",
                    "stop_atr_mult": 99.0,
                    "target_rr": 50.0,
                    "confidence": 0.99,
                    "thesis": "AI breakout thesis",
                    "_source_agent": "HUNTER",
                    "_asset_class": "CRYPTO",
                },
                digest,
            )
            assert prop is not None
            assert prop.research_stream == STREAM_B
            assert prop.discovery_source == "ai_discovery"
            assert prop.entry_price == 50000.0
            assert prop.stop_loss == 50000.0 - (250.0 * 3.0)  # Clamped at 3.0x ATR
            assert prop.proposed_rr == 3.0  # Clamped at 3.0 R:R
            assert prop.confidence == 0.85  # Clamped at 0.85

            # NO_BOOK instrument is rejected cleanly
            assert (
                engine_on.materialize_hypothesis_to_proposal(
                    {"symbol": "xyz:URANIUM", "side": "LONG", "approach": "breakout"}, digest
                )
                is None
            )
    finally:
        eng.dispose()


def test_learning_analytics_report_ab_and_calibration():
    eng, Session = _make_session()
    settings = Settings(enable_stream_b_ai_discovery=False)
    try:
        with Session() as db:
            now = datetime(2027, 1, 5, 15, 0, 0, tzinfo=timezone.utc)
            paper_a = PaperTradingEngine(db, settings, stream=STREAM_A)
            paper_b = PaperTradingEngine(db, settings, stream=STREAM_B)
            paper_a.ensure_initialized()
            paper_b.ensure_initialized()

            for h in range(3):
                ot = now - timedelta(hours=3 - h)
                db.add(
                    Candle(
                        symbol="BTC",
                        interval="1h",
                        open_time=ot,
                        close_time=ot + timedelta(hours=1) - timedelta(milliseconds=1),
                        open=50000.0 + h * 500.0,
                        high=50500.0 + h * 500.0,
                        low=49800.0 + h * 500.0,
                        close=50000.0 + h * 500.0,
                        volume=100.0,
                        source="hyperliquid:live_sync",
                    )
                )
            db.commit()

            rep = LearningAnalyticsService(db, settings).build_report()
            assert rep["stream_b_enabled"] is False
            assert STREAM_A in rep["streams"] and STREAM_B in rep["streams"]
            assert rep["benchmarks"]["no_trade"]["return_pct"] == 0.0
            assert len(rep["confidence_calibration"]) == 3
            assert all(r["calibration_status"] == "INSUFFICIENT_SAMPLE" for r in rep["confidence_calibration"])
    finally:
        eng.dispose()


def test_overview_stream_toggle_isolation():
    from app.api.routes import get_overview

    eng, Session = _make_session()
    settings = Settings(enable_stream_b_ai_discovery=True)
    try:
        with Session() as db:
            paper_a = PaperTradingEngine(db, settings, stream=STREAM_A)
            paper_b = PaperTradingEngine(db, settings, stream=STREAM_B)
            _, acct_a = paper_a.ensure_initialized()
            _, acct_b = paper_b.ensure_initialized()

            acct_b.equity = 9840.0
            acct_b.daily_pnl_pct = -1.60
            acct_b.drawdown_pct = 1.60
            db.commit()

            ov_a = get_overview(stream=STREAM_A, db=db, settings=settings, _owner={"sub": "admin", "role": "owner"})
            ov_b = get_overview(stream=STREAM_B, db=db, settings=settings, _owner={"sub": "admin", "role": "owner"})

            assert ov_a["account"]["research_stream"] == STREAM_A
            assert ov_a["account"]["equity"] == acct_a.equity
            assert ov_a["controls"]["daily_loss_lockout"] is False

            assert ov_b["account"]["research_stream"] == STREAM_B
            assert ov_b["account"]["equity"] == 9840.0
            assert ov_b["controls"]["daily_loss_lockout"] is True
    finally:
        eng.dispose()
