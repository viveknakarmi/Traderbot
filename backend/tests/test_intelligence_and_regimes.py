from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.db.session import Base, build_engine
from app.models.domain import Candle, FundingObservation, Instrument, MarketSnapshot
from app.services.intelligence import (
    MarketIntelligenceService,
    classify_volatility_regime,
    compute_funding_zscore_from_series,
    resample_4h_from_1h_strict,
)
from app.services.nyse_calendar import classify_us_equity_session


def test_nyse_calendar_2027_01_01_holiday_and_early_closes():
    # Mandatory test: Friday 1 Jan 2027 10:00 ET (15:00 UTC) -> NYSE_HOLIDAY_CLOSED
    nyd_2027 = datetime(2027, 1, 1, 15, 0, 0, tzinfo=timezone.utc)
    s_nyd = classify_us_equity_session(nyd_2027)
    assert s_nyd["session_state"] == "NYSE_HOLIDAY_CLOSED"
    assert s_nyd["is_regular_open"] is False
    assert "New Year" in (s_nyd["holiday_name"] or "")

    # Regular open: Tuesday 5 Jan 2027 10:30 ET (15:30 UTC)
    reg = datetime(2027, 1, 5, 15, 30, 0, tzinfo=timezone.utc)
    s_reg = classify_us_equity_session(reg)
    assert s_reg["session_state"] == "REGULAR_OPEN"
    assert s_reg["is_regular_open"] is True

    # Extended hours pre-market: 07:00 ET (12:00 UTC)
    pre = datetime(2027, 1, 5, 12, 0, 0, tzinfo=timezone.utc)
    assert classify_us_equity_session(pre)["session_state"] == "EXTENDED_HOURS"

    # Extended hours after-hours: 17:00 ET (22:00 UTC)
    ah = datetime(2027, 1, 5, 22, 0, 0, tzinfo=timezone.utc)
    assert classify_us_equity_session(ah)["session_state"] == "EXTENDED_HOURS"

    # Black Friday 2026 (27 Nov 2026): 12:30 ET (17:30 UTC) open; 13:30 ET (18:30 UTC) early-close extended
    bf_open = datetime(2026, 11, 27, 17, 30, 0, tzinfo=timezone.utc)
    s_bf_open = classify_us_equity_session(bf_open)
    assert s_bf_open["is_early_close"] is True
    assert s_bf_open["session_state"] == "REGULAR_OPEN"

    bf_after = datetime(2026, 11, 27, 18, 30, 0, tzinfo=timezone.utc)
    s_bf_after = classify_us_equity_session(bf_after)
    assert s_bf_after["is_early_close"] is True
    assert s_bf_after["session_state"] == "EXTENDED_HOURS"
    assert s_bf_after["is_regular_open"] is False

    # Weekend closed: Sunday 3 Jan 2027 15:00 UTC
    assert classify_us_equity_session(datetime(2027, 1, 3, 15, 0, 0, tzinfo=timezone.utc))["session_state"] == "WEEKEND_CLOSED"


def test_resample_4h_drops_incomplete_buckets():
    base = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    # Full bucket 00:00-03:00 (4 bars), incomplete bucket 04:00-06:00 (only 3 bars)
    hours = [0, 1, 2, 3, 4, 5, 6]
    bars = [
        {
            "open_time": (base + timedelta(hours=h)).isoformat(),
            "open": 100.0 + h,
            "high": 102.0 + h,
            "low": 99.0 + h,
            "close": 101.0 + h,
            "volume": 10.0,
        }
        for h in hours
    ]
    res = resample_4h_from_1h_strict(bars)
    assert len(res) == 1
    assert res[0]["timeframe_label"] == "4h_resampled_from_1h"
    assert res[0]["open"] == 100.0
    assert res[0]["close"] == 104.0
    assert res[0]["volume"] == 40.0


def test_funding_zscore_requires_168_hours():
    short = compute_funding_zscore_from_series(0.0005, [0.0001] * 100, min_hours=168)
    assert short["status"] == "INSUFFICIENT_HISTORY"
    assert short["value"] is None

    series = [0.0001 + (0.00005 if i % 2 == 0 else -0.00005) for i in range(200)]
    ok = compute_funding_zscore_from_series(0.0003, series, min_hours=168)
    assert ok["status"] == "OK"
    assert ok["value"] is not None and ok["value"] > 3.0


def test_volatility_regime_thresholds():
    baseline = [float(i) for i in range(1, 51)]  # median=25.5
    assert classify_volatility_regime(20.0, [1.0] * 10)["regime"] == "INSUFFICIENT_HISTORY"
    assert classify_volatility_regime(5.0, baseline)["regime"] == "LOW"
    assert classify_volatility_regime(25.0, baseline)["regime"] == "NORMAL"
    assert classify_volatility_regime(40.0, baseline)["regime"] == "ELEVATED"
    assert classify_volatility_regime(60.0, baseline)["regime"] == "EXTREME"


def test_intelligence_digest_no_book_and_regimes():
    eng = build_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    now = datetime(2027, 1, 5, 15, 30, 0, tzinfo=timezone.utc)  # REGULAR_OPEN

    with Session() as db:
        for sym, cls in [("BTC", "CRYPTO"), ("ETH", "CRYPTO"), ("xyz:URANIUM", "GOLD"), ("xyz:NVDA", "EQUITY_PERP")]:
            db.add(Instrument(symbol=sym, asset_class=cls, is_active=True, sz_decimals=3, max_leverage=2.0))
        # Active BTC/ETH/NVDA snapshots, NO_BOOK for xyz:URANIUM
        for sym in ("BTC", "ETH", "xyz:NVDA"):
            db.add(
                MarketSnapshot(
                    symbol=sym,
                    mid_price=100.0,
                    bid_price=99.9,
                    ask_price=100.1,
                    mark_price=100.0,
                    oracle_price=99.95,
                    funding_rate=0.0001,
                    open_interest=1000.0,
                    volume_24h=50000.0,
                    orderbook_imbalance=0.1,
                    spread_bps=2.0,
                    observed_at=now,
                )
            )
            for h in range(120):
                ot = now - timedelta(hours=120 - h)
                px = 100.0 + h * 0.2
                db.add(
                    Candle(
                        symbol=sym,
                        interval="1h",
                        open_time=ot,
                        close_time=ot + timedelta(hours=1) - timedelta(milliseconds=1),
                        open=px,
                        high=px + 0.5,
                        low=px - 0.5,
                        close=px + 0.1,
                        volume=100.0,
                        source="hyperliquid:live_sync",
                    )
                )
        db.add(
            MarketSnapshot(
                symbol="xyz:URANIUM",
                mid_price=85.0,
                bid_price=None,
                ask_price=None,
                mark_price=85.0,
                oracle_price=85.0,
                funding_rate=0.0,
                open_interest=100.0,
                volume_24h=0.0,
                orderbook_imbalance=None,
                spread_bps=None,
                observed_at=now,
            )
        )
        # Only 50 funding observations for BTC -> INSUFFICIENT_HISTORY
        for h in range(50):
            db.add(
                FundingObservation(
                    symbol="BTC",
                    funding_rate=0.0001,
                    premium=0.0,
                    source="hyperliquid:funding_backfill",
                    observed_at=now - timedelta(hours=50 - h),
                )
            )
        db.commit()

        digest = MarketIntelligenceService(db, Settings()).build_digest(as_of=now)
        assert digest["symbols"]["xyz:URANIUM"]["liquidity_status"] == "NO_BOOK"
        assert digest["symbols"]["xyz:URANIUM"]["metrics"]["spread_bps"]["status"] == "NO_BOOK"
        assert digest["symbols"]["BTC"]["metrics"]["funding_zscore_14d"]["status"] == "INSUFFICIENT_HISTORY"
        assert digest["symbols"]["BTC"]["metrics"]["funding_zscore_14d"]["value"] is None
        assert digest["regimes"]["crypto"]["regime"] == "TRENDING_UP"
        assert digest["regimes"]["commodities"]["regime"] == "INSUFFICIENT_HISTORY"
        assert digest["us_equity_session"]["session_state"] == "REGULAR_OPEN"
    eng.dispose()
