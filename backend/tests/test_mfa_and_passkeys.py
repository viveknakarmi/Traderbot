import secrets
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.totp import compute_totp
from app.db.session import SessionLocal
from app.main import app
from app.models.domain import SetupToken, UserAccount


def test_full_qr_totp_mfa_and_invite_passkey_lifecycle():
    settings = get_settings()
    uname = f"trader_{secrets.token_hex(4)}"
    try:
        with TestClient(app) as client:
            # 1. Owner login
            login = client.post(
                "/api/auth/login",
                json={
                    "username": settings.owner_username,
                    "password": settings.owner_password.get_secret_value(),
                },
            )
            assert login.status_code == 200
            owner_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 2. Invite a new user with a single-use passkey token
            inv = client.post(
                "/api/users/invite",
                headers=owner_headers,
                json={"username": uname, "role": "member"},
            )
            assert inv.status_code == 200
            raw_token = inv.json()["setup_token"]

            # 3. Redeem passkey invite once -> succeeds
            act = client.post(
                "/api/auth/setup-passkey",
                json={"token": raw_token, "passkey": "StrongPasskey!2026"},
            )
            assert act.status_code == 200
            member_headers = {"Authorization": f"Bearer {act.json()['access_token']}"}

            # Replaying the same invite token must fail (single-use)
            replay = client.post(
                "/api/auth/setup-passkey",
                json={"token": raw_token, "passkey": "AnotherPasskey!2026"},
            )
            assert replay.status_code == 400

            # Member cannot call owner-only /api/users
            assert client.get("/api/users", headers=member_headers).status_code == 403

            # 4. Member sets up QR TOTP MFA
            setup = client.post("/api/auth/mfa/setup", headers=member_headers)
            assert setup.status_code == 200
            secret = setup.json()["secret"]
            assert setup.json()["qr_data_url"].startswith("data:image/svg+xml;base64,")

            # Enable MFA with valid 6-digit TOTP code
            code = compute_totp(secret)
            en = client.post("/api/auth/mfa/enable", headers=member_headers, json={"code": code})
            assert en.status_code == 200
            recovery_codes = en.json()["recovery_codes"]
            assert len(recovery_codes) == 8

            # 5. Step-1 MFA login returns mfa_required + mfa_token (which MUST be rejected on /api/overview!)
            step1 = client.post(
                "/api/auth/login",
                json={"username": uname, "password": "StrongPasskey!2026"},
            )
            assert step1.status_code == 200
            assert step1.json()["mfa_required"] is True
            mfa_token = step1.json()["mfa_token"]

            # Pending MFA token must NEVER be accepted as a real API session
            assert client.get("/api/overview", headers={"Authorization": f"Bearer {mfa_token}"}).status_code == 401

            # 6. Step-2 MFA login using one-time recovery code succeeds & consumes the code
            step2 = client.post(
                "/api/auth/login/mfa",
                json={"mfa_token": mfa_token, "code": recovery_codes[0]},
            )
            assert step2.status_code == 200
            assert "access_token" in step2.json()

            # Reusing the same one-time recovery code must fail
            reuse = client.post(
                "/api/auth/login/mfa",
                json={"mfa_token": mfa_token, "code": recovery_codes[0]},
            )
            assert reuse.status_code == 401
    finally:
        # Clean up test user so pytest never leaves dummy users in trading_fund.db
        with SessionLocal() as db:
            u = db.execute(select(UserAccount).where(UserAccount.username == uname)).scalar_one_or_none()
            if u is not None:
                for tok in db.execute(select(SetupToken).where(SetupToken.user_id == u.id)).scalars().all():
                    db.delete(tok)
                db.delete(u)
                db.commit()
