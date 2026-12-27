from datetime import datetime, timedelta, timezone
import math
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agents.llm_client import _score_gemini_model, validate_gemini_key_format
from app.backtest.engine import HistoricalBacktester
from app.core.config import Settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.logging import redact_secrets_processor
from app.db.session import Base
from app.execution.service import ExecutionSecurityError, IsolatedExecutionService


def _generate_synthetic_candles(n: int = 240) -> list[dict]:
    now = datetime.now(timezone.utc)
    candles = []
    price = 1000.0
    for i in range(n):
        t_open = now - timedelta(hours=n - i)
        t_close = t_open + timedelta(hours=1)
        # Oscillating trend regimes so strategies generate entries and exits
        drift = 4.5 * math.sin(i / 18.0) + 1.2
        o = price
        c = max(50.0, price + drift)
        h = max(o, c) + 8.0
        low = max(10.0, min(o, c) - 8.0)
        vol = 1000.0 + (600.0 if i % 7 == 0 else 0.0)
        candles.append(
            {
                "open_time": t_open.isoformat(),
                "close_time": t_close.isoformat(),
                "open": o,
                "high": h,
                "low": low,
                "close": c,
                "volume": vol,
            }
        )
        price = c
    return candles


def test_backtest_chronological_oos_split_and_metrics():
    bt = HistoricalBacktester(Settings())
    candles = _generate_synthetic_candles(240)
    res = bt.run_backtest(
        symbol="BTC",
        strategy_name="trend_following",
        candles=candles,
        initial_equity=10000.0,
    )
    assert res["split_bars"] == {"train": 120, "validation": 60, "out_of_sample_test": 60}
    for key in ("train_metrics", "validation_metrics", "out_of_sample_test_metrics"):
        m = res[key]
        assert "net_profit_usd" in m
        assert "max_drawdown_pct" in m
        assert "sharpe_ratio" in m
        assert "sortino_ratio" in m
        assert "profit_factor" in m
        assert "win_rate_pct" in m
        assert "expectancy_usd" in m
        assert "time_in_market_pct" in m


def test_sniper_rejects_unapproved_ticket_and_blocks_live_by_default():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    settings = Settings(trading_mode="PAPER", enable_live_trading=False)
    sniper = IsolatedExecutionService(db, settings)

    # Missing banker approval must fail
    bad_ticket = {
        "proposal_uid": "prop_123",
        "symbol": "BTC",
        "side": "LONG",
        "order_type": "LIMIT",
        "entry_price": 50000.0,
        "stop_loss": 49000.0,
        "take_profit": 52000.0,
        "quantity": 0.01,
        "effective_leverage": 1.0,
        "risk_amount_usd": 10.0,
        "banker_approved": False,
    }
    with pytest.raises(ExecutionSecurityError):
        sniper.execute_ticket(bad_ticket, live_market_price=50000.0)

    # Leverage above hard limit must fail
    high_lev_ticket = {**bad_ticket, "banker_approved": True, "effective_leverage": 10.0}
    with pytest.raises(ExecutionSecurityError):
        sniper.execute_ticket(high_lev_ticket, live_market_price=50000.0)

    # LIVE mode must be blocked even if SystemControl were forced to LIVE
    ctrl, _ = sniper.paper_engine.ensure_initialized()
    ctrl.trading_mode = "LIVE"
    db.commit()
    valid_ticket = {**bad_ticket, "banker_approved": True, "effective_leverage": 1.0}
    with pytest.raises(ExecutionSecurityError, match="ENABLE_LIVE_TRADING"):
        sniper.execute_ticket(valid_ticket, live_market_price=50000.0)
    db.close()


def test_secret_redaction_and_safe_public_config():
    fake_key = "0x" + "a" * 64
    settings = Settings(
        hyperliquid_api_wallet_private_key=fake_key,
        llm_api_key="sk-secret-test-key",
    )
    pub = settings.safe_public_dict()
    serialized = str(pub)
    assert fake_key not in serialized
    assert "sk-secret-test-key" not in serialized

    log_event = {"msg": f"oops leaked {fake_key}", "private_key": fake_key}
    redacted = redact_secrets_processor(None, "info", log_event)
    assert fake_key not in str(redacted)
    assert redacted["private_key"] == "[REDACTED]"


def test_aes_256_gcm_byok_encryption_and_gemini_ranking():
    enc_key = "separate-test-encryption-key-32-bytes-minimum"
    sample_gemini = "AIzaSyD-ExampleKeyValue1234567890"
    sample_gemini_aq = "AQ.Ab8RN6ExampleKeyValue1234567890"
    assert validate_gemini_key_format(sample_gemini) is True
    assert validate_gemini_key_format(sample_gemini_aq) is True
    assert validate_gemini_key_format("bad-key") is False

    ct1 = encrypt_secret(sample_gemini, enc_key)
    ct2 = encrypt_secret(sample_gemini, enc_key)
    # Random IV ensures identical plaintext produces different ciphertexts
    assert ct1 != ct2
    assert decrypt_secret(ct1, enc_key) == sample_gemini
    assert decrypt_secret(ct2, enc_key) == sample_gemini

    # Gemini 4 Hydrogen > 3.8 Flash > 3.5 Flash-Lite > deprecated 2.5 Flash > preview
    candidates = [
        "gemini-3-flash-preview",
        "gemini-2.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
    ]
    ranked = sorted(candidates, key=_score_gemini_model, reverse=True)
    assert ranked[0] == "gemini-4-hydrogen"
    assert ranked[1] == "gemini-3.8-flash"
    assert ranked[2] == "gemini-3.5-flash-lite"
    assert ranked[-1] == "gemini-3-flash-preview"


def test_new_research_strategies_backtest_and_default_disabled():
    from app.strategies.engine import DEFAULT_STRATEGY_ENABLED, DEFAULT_STRATEGY_PARAMS

    assert "trend_pullback" in DEFAULT_STRATEGY_PARAMS
    assert "volatility_squeeze" in DEFAULT_STRATEGY_PARAMS
    assert DEFAULT_STRATEGY_ENABLED["trend_pullback"] is False
    assert DEFAULT_STRATEGY_ENABLED["volatility_squeeze"] is False

    candles = _generate_synthetic_candles(240)
    bt = HistoricalBacktester(Settings(secret_key="test-secret-key-for-unit-tests-only"))
    for strat in ("trend_pullback", "volatility_squeeze"):
        res = bt.run_backtest(
            symbol="BTC",
            strategy_name=strat,
            candles=candles,
            initial_equity=10000.0,
        )
        assert res["strategy_name"] == strat
        assert "train_metrics" in res and "validation_metrics" in res and "out_of_sample_test_metrics" in res
        assert res["out_of_sample_test_metrics"]["final_equity"] > 0
