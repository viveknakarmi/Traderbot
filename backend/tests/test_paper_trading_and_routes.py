import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import Base
from app.main import app
from app.models.domain import RiskEvent, SystemControl
from app.services.paper_trading import PaperTradingEngine


@pytest.fixture
def isolated_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def test_paper_trading_sl_tp_and_drawdown_lockout(isolated_db):
    settings = Settings(_env_file=None, paper_initial_equity=10000.0, max_drawdown_pct=5.0)
    paper = PaperTradingEngine(isolated_db, settings)
    paper.ensure_initialized()

    # 1. Open a LONG BTC paper position and trigger Take-Profit
    ticket_tp = {
        "proposal_uid": "prop_tp_1",
        "symbol": "BTC",
        "side": "LONG",
        "strategy_name": "trend_following",
        "order_type": "LIMIT",
        "entry_price": 50000.0,
        "stop_loss": 49000.0,
        "take_profit": 52000.0,
        "quantity": 0.05,
        "effective_leverage": 1.0,
        "risk_amount_usd": 50.0,
        "banker_approved": True,
    }
    paper.execute_paper_ticket(ticket_tp, market_price=50000.0)
    mtm_tp = paper.mark_to_market({"BTC": 52500.0})
    assert len(mtm_tp["closed_positions"]) == 1
    assert mtm_tp["closed_positions"][0]["reason"] == "TAKE_PROFIT"
    assert mtm_tp["closed_positions"][0]["net_realised_pnl"] > 0

    # 2. Open a large SHORT ETH position and trigger Stop-Loss causing > 5% drawdown -> lockout!
    ticket_sl = {
        "proposal_uid": "prop_sl_1",
        "symbol": "ETH",
        "side": "SHORT",
        "strategy_name": "mean_reversion",
        "order_type": "MARKET",
        "entry_price": 3000.0,
        "stop_loss": 3600.0,
        "take_profit": 2400.0,
        "quantity": 1.0,
        "effective_leverage": 1.0,
        "risk_amount_usd": 600.0,
        "banker_approved": True,
    }
    paper.execute_paper_ticket(ticket_sl, market_price=3000.0)
    mtm_sl = paper.mark_to_market({"ETH": 3700.0})
    assert len(mtm_sl["closed_positions"]) == 1
    assert mtm_sl["closed_positions"][0]["reason"] == "STOP_LOSS"
    assert mtm_sl["drawdown_pct"] >= 5.0

    ctrl = isolated_db.execute(select(SystemControl).where(SystemControl.id == 1)).scalar_one()
    assert ctrl.drawdown_lockout is True
    risk_events = isolated_db.execute(select(RiskEvent)).scalars().all()
    assert any(e.event_type == "MAX_DRAWDOWN_BREACH" for e in risk_events)


def test_all_new_api_endpoints_and_byok_key_lifecycle():
    settings = get_settings()
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "username": settings.owner_username,
                "password": settings.owner_password.get_secret_value(),
            },
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Market watch endpoint
        mw = client.get("/api/market-data/watch?interval=1h", headers=headers)
        assert mw.status_code == 200
        assert "items" in mw.json()

        # Auto-Pilot status & toggle ON/OFF
        ap_get = client.get("/api/controls/autopilot", headers=headers)
        assert ap_get.status_code == 200
        ap_on = client.post(
            "/api/controls/autopilot",
            headers=headers,
            json={"enabled": True, "sync_interval_seconds": 60, "pipeline_interval_seconds": 900},
        )
        assert ap_on.status_code == 200
        assert ap_on.json()["enabled"] is True
        ap_off = client.post("/api/controls/autopilot", headers=headers, json={"enabled": False})
        assert ap_off.status_code == 200
        assert ap_off.json()["enabled"] is False

        # BYOK Gemini key format validation, encrypted save, no plaintext leak, delete
        bad_key = client.post(
            "/api/settings/test-gemini-key",
            headers=headers,
            json={"api_key": "not-a-valid-key"},
        )
        assert bad_key.status_code == 400

        fake_valid_fmt = "AIzaSyTestFakeKeyFormatOnly1234567890"
        save_res = client.post(
            "/api/settings/gemini-key",
            headers=headers,
            json={"api_key": fake_valid_fmt},
        )
        assert save_res.status_code == 200
        assert save_res.json()["has_gemini_key"] is True

        # GET /api/settings must return boolean only, NEVER plaintext key
        setg = client.get("/api/settings", headers=headers)
        assert setg.status_code == 200
        assert setg.json()["config"]["llm"]["has_gemini_key"] is True
        assert fake_valid_fmt not in setg.text

        del_res = client.delete("/api/settings/gemini-key", headers=headers)
        assert del_res.status_code == 200
        assert del_res.json()["has_gemini_key"] is False

        # Strategy toggle & unknown strategy 404
        st_ok = client.put(
            "/api/settings/strategies/mean_reversion",
            headers=headers,
            json={"enabled": False},
        )
        assert st_ok.status_code == 200
        assert st_ok.json()["enabled"] is False
        client.put("/api/settings/strategies/mean_reversion", headers=headers, json={"enabled": True})

        st_404 = client.put(
            "/api/settings/strategies/nonexistent_strategy",
            headers=headers,
            json={"enabled": False},
        )
        assert st_404.status_code == 404

        # Reports & Audit log filtering & Reset lockouts
        rep = client.post("/api/reports/generate?report_type=DAILY", headers=headers)
        assert rep.status_code == 200
        reps = client.get("/api/reports", headers=headers)
        assert reps.status_code == 200
        assert len(reps.json()["reports"]) >= 1

        aud = client.get("/api/audit-log?actor=SCRIBE&limit=10", headers=headers)
        assert aud.status_code == 200
        assert "events" in aud.json()

        rst = client.post("/api/controls/reset-lockouts", headers=headers)
        assert rst.status_code == 200
        assert rst.json()["drawdown_lockout"] is False

        # Tax CSV export endpoint
        csv_resp = client.get("/api/reports/tax-csv", headers=headers)
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers.get("content-type", "")
        assert "attachment;" in csv_resp.headers.get("content-disposition", "")
        assert csv_resp.headers.get("x-content-type-options") == "nosniff"
        assert "net_realised_pnl_usd" in csv_resp.text

        # Candlestick chart endpoint (offline/stored mode + invalid interval validation)
        chart_1h = client.get("/api/market-data/chart?symbol=BTC&interval=1h&live=false", headers=headers)
        assert chart_1h.status_code == 200
        chart_body = chart_1h.json()
        assert chart_body["symbol"] == "BTC"
        assert chart_body["interval"] == "1h"
        assert chart_body["asset_class"] == "CRYPTO"
        assert isinstance(chart_body["candles"], list)
        assert isinstance(chart_body["positions"], list)

        chart_1d = client.get("/api/market-data/chart?symbol=xyz:NVDA&interval=1d&live=false", headers=headers)
        assert chart_1d.status_code == 200
        assert chart_1d.json()["asset_class"] == "EQUITY_PERP"

        chart_1w = client.get("/api/market-data/chart?symbol=xyz:GOLD&interval=1w&live=false", headers=headers)
        assert chart_1w.status_code == 200
        assert chart_1w.json()["asset_class"] == "GOLD"

        chart_bad = client.get("/api/market-data/chart?symbol=BTC&interval=99m&live=false", headers=headers)
        assert chart_bad.status_code == 400


def test_login_rate_limiting_returns_429():
    with TestClient(app) as client:
        statuses = []
        for _ in range(17):
            r = client.post("/api/auth/login", json={"username": "admin", "password": "wrong-password"})
            statuses.append(r.status_code)
        assert 401 in statuses
        assert 429 in statuses
