from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


def test_api_auth_overview_kill_switch_and_live_gate():
    settings = get_settings()
    with TestClient(app) as client:
        # Health is public
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        # Overview requires auth
        unauth = client.get("/api/overview")
        assert unauth.status_code == 401

        # Login with configured owner credentials
        login = client.post(
            "/api/auth/login",
            json={
                "username": settings.owner_username,
                "password": settings.owner_password.get_secret_value(),
            },
        )
        assert login.status_code == 200
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Overview succeeds
        ov = client.get("/api/overview", headers=headers)
        assert ov.status_code == 200
        data = ov.json()
        assert data["controls"]["trading_mode"] == "PAPER"
        assert data["controls"]["live_trading_enabled"] is False

        # Attempting to switch to LIVE must be forbidden by default
        live_try = client.post(
            "/api/controls/trading-mode",
            headers=headers,
            json={"mode": "LIVE", "owner_confirmation": "I_UNDERSTAND_LIVE_RISK"},
        )
        assert live_try.status_code == 403

        # Kill switch toggles cleanly
        ks_on = client.post(
            "/api/controls/kill-switch",
            headers=headers,
            json={"active": True, "reason": "Pytest safety check"},
        )
        assert ks_on.status_code == 200
        assert ks_on.json()["kill_switch_active"] is True

        ks_off = client.post(
            "/api/controls/kill-switch",
            headers=headers,
            json={"active": False, "reason": "Clear test"},
        )
        assert ks_off.status_code == 200
        assert ks_off.json()["kill_switch_active"] is False

        # Security headers present on API responses
        assert ov.headers.get("x-content-type-options") == "nosniff"
        assert ov.headers.get("x-frame-options") == "DENY"
        assert ov.headers.get("cache-control") == "no-store"

        # Logout revokes active JWT immediately
        lo = client.post("/api/auth/logout", headers=headers)
        assert lo.status_code == 200
        revoked = client.get("/api/overview", headers=headers)
        assert revoked.status_code == 401
