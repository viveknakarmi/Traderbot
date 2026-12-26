from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import time
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models.domain import UserAccount

security_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    """Salted scrypt password hash (stdlib, memory-hard, Python 3.14 clean)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_hex, dk_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# Pre-computed dummy hash for constant-time failure when username does not exist
DUMMY_PASSWORD_HASH = hash_password("dummy-constant-time-placeholder-password-never-used")


def ensure_owner_account(db: Session, settings: Settings) -> UserAccount:
    """Ensure the primary owner account exists in DB and syncs env password if untouched."""
    owner = db.execute(
        select(UserAccount).where(UserAccount.username == settings.owner_username)
    ).scalar_one_or_none()
    if owner is None:
        owner = UserAccount(
            username=settings.owner_username,
            role="owner",
            password_hash=hash_password(settings.owner_password.get_secret_value()),
            is_active=True,
            token_version=1,
            mfa_enabled=False,
        )
        db.add(owner)
        db.commit()
        db.refresh(owner)
    return owner


def authenticate_user(db: Session, username: str, password: str, settings: Settings) -> Optional[UserAccount]:
    """Constant-time authentication against UserAccount (never leaks whether username exists)."""
    ensure_owner_account(db, settings)
    user = db.execute(select(UserAccount).where(UserAccount.username == username)).scalar_one_or_none()

    # For owner account, also allow current env OWNER_PASSWORD if it was rotated in .env
    if user is None or not user.is_active:
        verify_password(password, DUMMY_PASSWORD_HASH)
        return None

    if verify_password(password, user.password_hash):
        return user

    if user.username == settings.owner_username and hmac.compare_digest(
        password, settings.owner_password.get_secret_value()
    ):
        user.password_hash = hash_password(password)
        db.commit()
        return user

    return None


def create_access_token(
    subject: str,
    settings: Settings,
    *,
    user_id: Optional[int] = None,
    role: str = "owner",
    token_version: int = 1,
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.access_token_expire_minutes
    )
    payload = {
        "sub": subject,
        "uid": user_id,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "role": role,
        "tv": token_version,
        "mfaPending": False,
    }
    return jwt.encode(
        payload,
        settings.secret_key.get_secret_value(),
        algorithm="HS256",
    )


def create_mfa_pending_token(user: UserAccount, settings: Settings) -> str:
    """Short-lived (5m) Step-1 MFA token — explicitly rejected by get_current_owner."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=5)
    payload = {
        "sub": user.username,
        "uid": user.id,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "role": user.role,
        "tv": user.token_version,
        "mfaPending": True,
    }
    return jwt.encode(
        payload,
        settings.secret_key.get_secret_value(),
        algorithm="HS256",
    )


def decode_token_raw(token: str, settings: Settings) -> dict:
    try:
        return jwt.decode(
            token,
            settings.secret_key.get_secret_value(),
            algorithms=["HS256"],
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        ) from exc


def get_current_owner(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication credentials",
        )
    payload = decode_token_raw(credentials.credentials, settings)
    if payload.get("mfaPending"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="MFA verification required before accessing API.",
        )

    username = payload.get("sub")
    user = db.execute(select(UserAccount).where(UserAccount.username == username)).scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is inactive or not found.",
        )
    if payload.get("tv") != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has been revoked. Please sign in again.",
        )
    return {"sub": user.username, "uid": user.id, "role": user.role, "tv": user.token_version}


def require_owner_role(user: dict = Depends(get_current_owner)) -> dict:
    if user.get("role") != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner role required for this operation.",
        )
    return user


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Hardened HTTP security headers on all API responses."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Tiered sliding-window rate limiter per client IP (stricter on /api/auth/login*)."""

    def __init__(self, app, max_requests_per_minute: int = 120):
        super().__init__(app)
        self.max_requests = max_requests_per_minute
        self._hits: dict[str, list[float]] = defaultdict(list)
        self._login_hits: dict[str, list[float]] = defaultdict(list)

    async def dispatch(self, request: Request, call_next):
        if request.url.path in ("/api/health", "/docs", "/openapi.json"):
            return await call_next(request)
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()

        if request.url.path in ("/api/auth/login", "/api/auth/login/mfa") and request.method == "POST":
            login_window = now - 900.0
            l_hits = [t for t in self._login_hits[client_ip] if t > login_window]
            if len(l_hits) >= 15:
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Too many login attempts. Try again later."},
                )
            l_hits.append(now)
            self._login_hits[client_ip] = l_hits

        window_start = now - 60.0
        timestamps = [t for t in self._hits[client_ip] if t > window_start]
        if len(timestamps) >= self.max_requests:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Rate limit exceeded. Try again shortly."},
            )
        timestamps.append(now)
        self._hits[client_ip] = timestamps
        return await call_next(request)


def hash_payload(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
