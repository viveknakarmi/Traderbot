import pytest

from app.core.config import Settings
from app.risk.engine import DeterministicRiskEngine


def make_settings(**overrides) -> Settings:
    defaults = dict(
        risk_per_trade_pct=0.25,
        max_total_open_risk_pct=1.0,
        max_daily_loss_pct=1.5,
        max_weekly_loss_pct=4.0,
        max_drawdown_pct=5.0,
        max_concurrent_positions=3,
        max_leverage=2.0,
        max_exposure_per_instrument_pct=25.0,
        max_correlated_positions=2,
        max_slippage_pct=0.25,
        min_liquidation_distance_pct=15.0,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_position_sizing_risk_based_math():
    engine = DeterministicRiskEngine(make_settings())
    # Equity = 10,000, Risk = 0.25% => $25 risk budget
    # Entry = 100, Stop = 95 => $5 stop distance
    # Raw qty before costs = 5.0; after round-trip fees + slippage, qty should be slightly under 5.0
    res = engine.calculate_position_size(
        account_equity=10000.0,
        available_balance=10000.0,
        entry_price=100.0,
        stop_loss=95.0,
        side="LONG",
        sz_decimals=4,
        min_order_size=0.001,
        instrument_max_leverage=20.0,
    )
    assert res.approved is True
    assert res.risk_amount_usd == pytest.approx(25.0, rel=1e-4)
    assert res.quantity > 0 and res.quantity < 5.0
    assert res.max_loss_usd <= 25.05  # strictly bounded by risk budget
    assert res.effective_leverage <= 2.0  # NEVER automatically 10x or 20x
    assert res.margin_required_usd < 10000.0  # NEVER consumes entire balance


def test_position_sizing_rejects_invalid_stop_direction():
    engine = DeterministicRiskEngine(make_settings())
    res_long = engine.calculate_position_size(
        account_equity=10000.0,
        available_balance=10000.0,
        entry_price=100.0,
        stop_loss=105.0,  # Invalid for LONG
        side="LONG",
    )
    assert res_long.approved is False

    res_short = engine.calculate_position_size(
        account_equity=10000.0,
        available_balance=10000.0,
        entry_price=100.0,
        stop_loss=95.0,  # Invalid for SHORT
        side="SHORT",
    )
    assert res_short.approved is False


def test_position_sizing_caps_exposure_and_leverage():
    engine = DeterministicRiskEngine(make_settings(max_exposure_per_instrument_pct=25.0, max_leverage=2.0))
    # Very tight stop (0.5%) would otherwise demand 50% notional ($5000); must be capped at 25% ($2500)
    res = engine.calculate_position_size(
        account_equity=10000.0,
        available_balance=10000.0,
        entry_price=100.0,
        stop_loss=99.5,
        side="LONG",
        sz_decimals=2,
        instrument_max_leverage=50.0,
    )
    assert res.approved is True
    assert res.notional_usd <= 2500.0 + 1e-6
    assert res.effective_leverage <= 2.0


def test_portfolio_risk_blocks_stale_data_and_negative_ev():
    engine = DeterministicRiskEngine(make_settings())
    res = engine.validate_portfolio_risk(
        symbol="BTC",
        side="LONG",
        entry_price=50000.0,
        stop_loss=49000.0,
        take_profit=52000.0,
        account_equity=10000.0,
        available_balance=10000.0,
        daily_pnl_pct=0.0,
        weekly_pnl_pct=0.0,
        drawdown_pct=0.0,
        open_positions=[],
        kill_switch_active=False,
        drawdown_lockout=False,
        daily_loss_lockout=False,
        weekly_loss_lockout=False,
        market_data_is_stale=True,
        execution_healthy=True,
        proposed_risk_usd=25.0,
        expected_value_usd=-1.5,
    )
    assert res.approved is False
    assert any("STALE" in r for r in res.reasons)
    assert any("Expected value" in r for r in res.reasons)


def test_portfolio_risk_enforces_drawdown_duplicate_correlation_and_concurrency():
    engine = DeterministicRiskEngine(make_settings())
    # Duplicate BTC + correlation group CRYPTO_MAJOR at 2/2 + drawdown breach
    open_pos = [
        {"symbol": "BTC", "risk_usd": 45.0},
        {"symbol": "ETH", "risk_usd": 45.0},
    ]
    res = engine.validate_portfolio_risk(
        symbol="BTC",
        side="LONG",
        entry_price=50000.0,
        stop_loss=49000.0,
        take_profit=52500.0,
        account_equity=10000.0,
        available_balance=8000.0,
        daily_pnl_pct=-2.0,
        weekly_pnl_pct=-4.5,
        drawdown_pct=5.2,
        open_positions=open_pos,
        kill_switch_active=False,
        drawdown_lockout=False,
        daily_loss_lockout=False,
        weekly_loss_lockout=False,
        market_data_is_stale=False,
        execution_healthy=True,
        proposed_risk_usd=25.0,  # Total open risk = 115 / 10000 = 1.15% > 1.0%
        expected_value_usd=10.0,
    )
    assert res.approved is False
    assert res.requires_lockout is True
    assert any("Drawdown" in r for r in res.reasons)
    assert any("Daily loss" in r for r in res.reasons)
    assert any("Weekly loss" in r for r in res.reasons)
    assert any("Equivalent position" in r for r in res.reasons)
    assert any("Correlation limit" in r for r in res.reasons)
    assert any("Total open risk" in r for r in res.reasons)


def test_hip3_xyz_stocks_and_commodities_classification_and_correlation():
    from app.risk.engine import get_correlation_group
    from app.services.market_data import classify_asset, strip_dex_prefix

    assert strip_dex_prefix("xyz:NVDA") == "NVDA"
    assert strip_dex_prefix("BTC") == "BTC"

    assert classify_asset("xyz:NVDA") == "EQUITY_PERP"
    assert classify_asset("xyz:TSLA") == "EQUITY_PERP"
    assert classify_asset("xyz:XYZ100") == "EQUITY_PERP"
    assert classify_asset("xyz:GOLD") == "GOLD"
    assert classify_asset("xyz:SILVER") == "GOLD"
    assert classify_asset("xyz:CL") == "GOLD"
    assert classify_asset("PAXG") == "GOLD"
    assert classify_asset("BTC") == "CRYPTO"

    assert get_correlation_group("xyz:NVDA") == "US_TECH_EQUITY"
    assert get_correlation_group("xyz:TSLA") == "US_TECH_EQUITY"
    assert get_correlation_group("xyz:GOLD") == "GOLD"
    assert get_correlation_group("PAXG") == "GOLD"
    assert get_correlation_group("xyz:CL") == "COMMODITIES"

    # Risk engine enforces correlation cap across HIP-3 prefixed stocks
    engine = DeterministicRiskEngine(make_settings())
    res = engine.validate_portfolio_risk(
        symbol="xyz:AAPL",
        side="LONG",
        entry_price=200.0,
        stop_loss=195.0,
        take_profit=212.0,
        account_equity=10000.0,
        available_balance=9000.0,
        daily_pnl_pct=0.0,
        weekly_pnl_pct=0.0,
        drawdown_pct=0.0,
        open_positions=[
            {"symbol": "xyz:NVDA", "risk_usd": 20.0},
            {"symbol": "xyz:TSLA", "risk_usd": 20.0},
        ],
        kill_switch_active=False,
        drawdown_lockout=False,
        daily_loss_lockout=False,
        weekly_loss_lockout=False,
        market_data_is_stale=False,
        execution_healthy=True,
        proposed_risk_usd=20.0,
        expected_value_usd=8.0,
    )
    assert res.approved is False
    assert any("US_TECH_EQUITY" in r for r in res.reasons)
