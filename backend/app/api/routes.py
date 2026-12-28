from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import secrets
from typing import Any, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.agents.llm_client import list_live_gemini_models, validate_gemini_key_format
from app.agents.pipeline import MultiAgentTradingPipeline
from app.agents.scribe import ScribeAgent
from app.agents.shadow import compute_evaluation_power_summary, list_recent_shadow_decisions, quota_tracker
from app.backtest.engine import HistoricalBacktester
from app.core.config import Settings, get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.security import (
    authenticate_user,
    create_access_token,
    create_mfa_pending_token,
    decode_token_raw,
    get_current_owner,
    hash_password,
    hash_payload,
    require_owner_role,
    verify_password,
)
from app.core.totp import (
    build_otpauth_uri,
    generate_qr_data_url,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    verify_totp,
)
from app.db.session import SessionLocal, get_db
from app.execution.service import IsolatedExecutionService
from app.models.domain import (
    AccountState,
    AgentRunLog,
    AuditEvent,
    BacktestRun,
    CounterfactualOutcome,
    EncryptedSecret,
    PositionRecord,
    ReportRecord,
    RiskEvent,
    SetupToken,
    StrategyConfig,
    TradeProposal,
    UserAccount,
)
from app.schemas.api import (
    AutoPilotRequest,
    BacktestRequest,
    ChartCandlePoint,
    ChartDataResponse,
    ChartPositionOverlay,
    ChartTickerSummary,
    ClosePositionRequest,
    CounterfactualOutcomeResponse,
    CounterfactualsListResponse,
    GeminiKeyRequest,
    GeminiKeyValidateResponse,
    HealthResponse,
    InviteUserRequest,
    KillSwitchRequest,
    LearningAnalyticsResponse,
    LoginRequest,
    MarketIntelligenceResponse,
    MfaCodeRequest,
    MfaDisableRequest,
    MfaVerifyRequest,
    RunPipelineRequest,
    SetupPasskeyRequest,
    ShadowDecisionResponse,
    ShadowDecisionsListResponse,
    StrategyUpdateRequest,
    SyncCandlesRequest,
    TradingModeRequest,
)
from app.services.autopilot import autopilot_worker, pipeline_run_lock
from app.services.intelligence import MarketIntelligenceService
from app.services.learning import LearningAnalyticsService
from app.services.market_data import MarketDataService, SUPPORTED_INTERVALS, classify_asset
from app.services.paper_trading import PaperTradingEngine, STREAM_A, STREAM_B
from app.strategies.engine import DEFAULT_STRATEGY_ENABLED, DEFAULT_STRATEGY_PARAMS, candles_to_df, compute_rsi

router = APIRouter(prefix="/api")


# ------------------------------------------------------------------
# Public Health & Auth
# ------------------------------------------------------------------
@router.get("/health", response_model=HealthResponse)
def health_check(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    sniper = IsolatedExecutionService(db, settings)
    exec_health = sniper.health_check()
    return {
        "status": "ok",
        "app": settings.app_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "execution": exec_health,
    }


@router.post("/auth/login")
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    user = authenticate_user(db, payload.username.strip(), payload.password, settings)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    if user.mfa_enabled:
        mfa_token = create_mfa_pending_token(user, settings)
        return {
            "mfa_required": True,
            "mfa_token": mfa_token,
            "username": user.username,
        }

    token = create_access_token(
        user.username,
        settings,
        user_id=user.id,
        role=user.role,
        token_version=user.token_version,
    )
    return {
        "mfa_required": False,
        "access_token": token,
        "token_type": "bearer",
        "username": user.username,
        "role": user.role,
    }


@router.post("/auth/login/mfa")
def login_mfa(
    payload: MfaVerifyRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    claims = decode_token_raw(payload.mfa_token, settings)
    if not claims.get("mfaPending"):
        raise HTTPException(status_code=400, detail="Invalid MFA pending token.")
    user = db.execute(
        select(UserAccount).where(UserAccount.username == claims.get("sub"))
    ).scalar_one_or_none()
    if user is None or not user.is_active or not user.mfa_enabled or not user.mfa_secret_encrypted:
        raise HTTPException(status_code=401, detail="MFA session invalid.")

    secret = decrypt_secret(user.mfa_secret_encrypted, settings.encryption_key.get_secret_value())
    verified = verify_totp(secret, payload.code)

    # Also allow one-time recovery codes
    if not verified and user.mfa_recovery_hashes_json:
        code_hash = hash_recovery_code(payload.code)
        remaining = [h for h in user.mfa_recovery_hashes_json if h != code_hash]
        if len(remaining) < len(user.mfa_recovery_hashes_json):
            user.mfa_recovery_hashes_json = remaining
            db.commit()
            verified = True

    if not verified:
        raise HTTPException(status_code=401, detail="Invalid 6-digit authenticator or recovery code.")

    token = create_access_token(
        user.username,
        settings,
        user_id=user.id,
        role=user.role,
        token_version=user.token_version,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "username": user.username,
        "role": user.role,
    }


@router.get("/auth/me")
def get_me(db: Session = Depends(get_db), current: dict = Depends(get_current_owner)):
    user = db.execute(select(UserAccount).where(UserAccount.id == current["uid"])).scalar_one()
    return {
        "username": user.username,
        "role": user.role,
        "mfa_enabled": user.mfa_enabled,
        "recovery_codes_remaining": len(user.mfa_recovery_hashes_json or []),
    }


@router.post("/auth/mfa/setup")
def mfa_setup(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current: dict = Depends(get_current_owner),
):
    user = db.execute(select(UserAccount).where(UserAccount.id == current["uid"])).scalar_one()
    secret = generate_totp_secret()
    user.mfa_secret_encrypted = encrypt_secret(secret, settings.encryption_key.get_secret_value())
    user.mfa_enabled = False
    db.commit()
    uri = build_otpauth_uri(secret, user.username)
    qr_url = generate_qr_data_url(uri)
    return {"secret": secret, "otpauth_uri": uri, "qr_data_url": qr_url}


@router.post("/auth/mfa/enable")
def mfa_enable(
    payload: MfaCodeRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current: dict = Depends(get_current_owner),
):
    user = db.execute(select(UserAccount).where(UserAccount.id == current["uid"])).scalar_one()
    if not user.mfa_secret_encrypted:
        raise HTTPException(status_code=400, detail="Run MFA setup first.")
    secret = decrypt_secret(user.mfa_secret_encrypted, settings.encryption_key.get_secret_value())
    if not verify_totp(secret, payload.code):
        raise HTTPException(status_code=400, detail="Invalid 6-digit authenticator code.")

    plain_codes, hashed_codes = generate_recovery_codes(8)
    user.mfa_enabled = True
    user.mfa_recovery_hashes_json = hashed_codes
    db.commit()
    ScribeAgent(db).record_event(
        event_type="MFA_ENABLED",
        actor=f"USER:{user.username}",
        summary=f"Enabled QR TOTP MFA for '{user.username}'.",
    )
    return {"mfa_enabled": True, "recovery_codes": plain_codes}


@router.post("/auth/mfa/disable")
def mfa_disable(
    payload: MfaDisableRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    current: dict = Depends(get_current_owner),
):
    user = db.execute(select(UserAccount).where(UserAccount.id == current["uid"])).scalar_one()
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid password.")
    if user.mfa_enabled and user.mfa_secret_encrypted:
        secret = decrypt_secret(user.mfa_secret_encrypted, settings.encryption_key.get_secret_value())
        ok = verify_totp(secret, payload.code) or (
            hash_recovery_code(payload.code) in (user.mfa_recovery_hashes_json or [])
        )
        if not ok:
            raise HTTPException(status_code=401, detail="Invalid MFA code.")
    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.mfa_recovery_hashes_json = []
    user.token_version += 1
    db.commit()
    ScribeAgent(db).record_event(
        event_type="MFA_DISABLED",
        actor=f"USER:{user.username}",
        severity="WARNING",
        summary=f"Disabled MFA for '{user.username}' and revoked prior sessions.",
    )
    return {"mfa_enabled": False}


@router.post("/users/invite")
def invite_user(
    payload: InviteUserRequest,
    db: Session = Depends(get_db),
    owner: dict = Depends(require_owner_role),
):
    uname = payload.username.strip()
    existing = db.execute(select(UserAccount).where(UserAccount.username == uname)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"Username '{uname}' already exists.")

    user = UserAccount(
        username=uname,
        role=payload.role,
        password_hash=hash_password(secrets.token_urlsafe(32)),
        is_active=False,
        token_version=1,
        mfa_enabled=False,
    )
    db.add(user)
    db.flush()

    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=48)
    db.add(
        SetupToken(
            user_id=user.id,
            token_hash=hash_payload(raw_token),
            token_type="INVITE",
            expires_at=expires_at,
            used=False,
        )
    )
    db.commit()
    ScribeAgent(db).record_event(
        event_type="USER_INVITED",
        actor=f"OWNER:{owner['sub']}",
        summary=f"Created one-time passkey invite for '{uname}' (role={payload.role}, expires in 48h).",
    )
    return {
        "username": uname,
        "role": payload.role,
        "invite_path": f"/?setup_token={raw_token}",
        "setup_token": raw_token,
        "expires_at": expires_at.isoformat(),
    }


@router.post("/auth/setup-passkey")
def setup_passkey(
    payload: SetupPasskeyRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    t_hash = hash_payload(payload.token.strip())
    rec = db.execute(
        select(SetupToken).where(SetupToken.token_hash == t_hash)
    ).scalar_one_or_none()
    if rec is None or rec.used:
        raise HTTPException(status_code=400, detail="Invalid or already-used setup token.")
    exp = rec.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > exp:
        raise HTTPException(status_code=400, detail="Setup token has expired.")

    user = db.execute(select(UserAccount).where(UserAccount.id == rec.user_id)).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User account not found.")

    rec.used = True
    user.password_hash = hash_password(payload.passkey)
    user.is_active = True
    user.token_version += 1
    db.commit()

    ScribeAgent(db).record_event(
        event_type="PASSKEY_ACTIVATED",
        actor=f"USER:{user.username}",
        summary=f"Activated account '{user.username}' via single-use invite passkey token.",
    )
    token = create_access_token(
        user.username,
        settings,
        user_id=user.id,
        role=user.role,
        token_version=user.token_version,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "username": user.username,
        "role": user.role,
    }


@router.get("/users")
def list_users(db: Session = Depends(get_db), _owner: dict = Depends(require_owner_role)):
    users = db.execute(select(UserAccount).order_by(UserAccount.id.asc())).scalars().all()
    return {
        "users": [
            {
                "id": u.id,
                "username": u.username,
                "role": u.role,
                "is_active": u.is_active,
                "mfa_enabled": u.mfa_enabled,
                "created_at": u.created_at.isoformat(),
            }
            for u in users
        ]
    }


@router.post("/auth/logout")
def logout(db: Session = Depends(get_db), owner: dict = Depends(get_current_owner)):
    """Instantly revoke all active sessions for this user by incrementing token_version."""
    user = db.execute(select(UserAccount).where(UserAccount.id == owner["uid"])).scalar_one()
    user.token_version += 1
    db.commit()
    ScribeAgent(db).record_event(
        event_type="OWNER_LOGOUT_REVOKED",
        actor=f"USER:{user.username}",
        summary=f"Signed out '{user.username}'; all active JWT sessions revoked (token_version={user.token_version}).",
    )
    return {"logged_out": True, "token_version": user.token_version}


# ------------------------------------------------------------------
# Overview & Account
# ------------------------------------------------------------------
@router.get("/overview")
def get_overview(
    stream: str = Query(default=STREAM_A),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    resolved_stream = STREAM_B if stream == STREAM_B else STREAM_A
    paper = PaperTradingEngine(db, settings, stream=resolved_stream)
    ctrl, acct = paper.ensure_initialized()
    open_positions = paper.get_open_positions("PAPER")
    total_notional = sum(p.notional_usd for p in open_positions)
    exposure_pct = (total_notional / acct.equity * 100.0) if acct.equity > 0 else 0.0
    sniper_health = IsolatedExecutionService(db, settings).health_check()
    eligibility = paper.get_live_eligibility_status()

    if resolved_stream == STREAM_B:
        drawdown_lockout = acct.drawdown_pct >= settings.max_drawdown_pct
        daily_loss_lockout = acct.daily_pnl_pct <= -settings.max_daily_loss_pct
        weekly_loss_lockout = acct.weekly_pnl_pct <= -settings.max_weekly_loss_pct
    else:
        drawdown_lockout = ctrl.drawdown_lockout
        daily_loss_lockout = ctrl.daily_loss_lockout
        weekly_loss_lockout = ctrl.weekly_loss_lockout

    recent_risk = (
        db.execute(select(RiskEvent).order_by(desc(RiskEvent.created_at)).limit(5)).scalars().all()
    )
    return {
        "account": {
            "mode": ctrl.trading_mode,
            "research_stream": resolved_stream,
            "equity": acct.equity,
            "available_balance": acct.available_balance,
            "margin_used": acct.margin_used,
            "realised_pnl": acct.realised_pnl,
            "unrealised_pnl": acct.unrealised_pnl,
            "peak_equity": acct.peak_equity,
            "drawdown_pct": acct.drawdown_pct,
            "daily_pnl_pct": acct.daily_pnl_pct,
            "weekly_pnl_pct": acct.weekly_pnl_pct,
            "open_positions_count": len(open_positions),
            "total_notional_usd": round(total_notional, 2),
            "exposure_pct": round(exposure_pct, 2),
            "total_open_risk_pct": acct.total_open_risk_pct,
        },
        "controls": {
            "trading_mode": ctrl.trading_mode,
            "kill_switch_active": ctrl.kill_switch_active,
            "kill_switch_reason": ctrl.kill_switch_reason,
            "drawdown_lockout": drawdown_lockout,
            "daily_loss_lockout": daily_loss_lockout,
            "weekly_loss_lockout": weekly_loss_lockout,
            "live_trading_enabled": ctrl.live_trading_enabled,
        },
        "system_health": sniper_health,
        "live_eligibility": eligibility,
        "recent_risk_events": [
            {
                "id": r.id,
                "event_type": r.event_type,
                "severity": r.severity,
                "metric_name": r.metric_name,
                "metric_value": r.metric_value,
                "threshold_value": r.threshold_value,
                "action_taken": r.action_taken,
                "created_at": r.created_at.isoformat(),
            }
            for r in recent_risk
        ],
    }


# ------------------------------------------------------------------
# Market Data
# ------------------------------------------------------------------
@router.post("/market-data/sync")
def sync_market_data(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    mds = MarketDataService(db, settings)
    result = mds.sync_instruments_and_snapshots()
    # Mark paper positions to latest mid prices
    paper = PaperTradingEngine(db, settings)
    open_pos = paper.get_open_positions("PAPER")
    if open_pos:
        prices: dict[str, float] = {}
        funding_rates: dict[str, float] = {}
        for p in open_pos:
            snap = mds.get_latest_snapshot(p.symbol)
            if snap:
                prices[p.symbol] = snap["mid_price"]
                if snap.get("funding_rate") is not None:
                    funding_rates[p.symbol] = float(snap["funding_rate"])
        if prices:
            paper.mark_to_market(prices, funding_rates=funding_rates)
    return result


@router.post("/market-data/sync-candles")
def sync_candles(
    payload: SyncCandlesRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    if payload.interval not in SUPPORTED_INTERVALS:
        raise HTTPException(status_code=400, detail=f"Unsupported interval. Use one of {list(SUPPORTED_INTERVALS)}")
    mds = MarketDataService(db, settings)
    target_symbols = payload.symbols
    if not target_symbols:
        target_symbols = [
            inst.symbol
            for cls in ("CRYPTO", "GOLD", "EQUITY_PERP")
            for inst in mds.get_instruments_by_class(cls)
        ] or ["BTC", "ETH", "SOL", "PAXG"]
    results = []
    for sym in target_symbols:
        try:
            results.append(mds.sync_candles(sym, interval=payload.interval, lookback_bars=payload.lookback_bars))
        except Exception as exc:
            results.append({"symbol": sym, "error": str(exc)})
    return {"interval": payload.interval, "results": results}


@router.get("/market-data/instruments")
def list_instruments(
    asset_class: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    mds = MarketDataService(db, settings)
    instruments = mds.get_instruments_by_class(asset_class)
    out = []
    for inst in instruments[:100]:
        snap = mds.get_latest_snapshot(inst.symbol)
        out.append(
            {
                "symbol": inst.symbol,
                "asset_class": inst.asset_class,
                "sz_decimals": inst.sz_decimals,
                "max_leverage": inst.max_leverage,
                "snapshot": snap,
            }
        )
    return {"count": len(out), "instruments": out}


def _to_unix_seconds(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


@router.get("/market-data/chart", response_model=ChartDataResponse)
def get_market_chart(
    symbol: str = Query(default="BTC", min_length=1, max_length=32),
    interval: str = Query(default="1h"),
    limit: int = Query(default=200, ge=20, le=500),
    live: bool = Query(default=True),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    """
    Live OHLCV candlesticks + ticker + open/historical position overlays for charting.
    Fetches fresh candles from Hyperliquid when `live=true`, falling back to stored DB candles.
    """
    if interval not in SUPPORTED_INTERVALS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported interval '{interval}'. Allowed: {list(SUPPORTED_INTERVALS)}",
        )

    sym = symbol.strip()
    mds = MarketDataService(db, settings)
    candles_out: list[ChartCandlePoint] = []

    if live:
        try:
            raw_live = mds.client.fetch_candles(sym, interval=interval, lookback_bars=limit)
            for c in raw_live[-limit:]:
                ot: datetime = c["open_time"]
                candles_out.append(
                    ChartCandlePoint(
                        time=_to_unix_seconds(ot),
                        open_time=ot.isoformat(),
                        open=float(c["open"]),
                        high=float(c["high"]),
                        low=float(c["low"]),
                        close=float(c["close"]),
                        volume=float(c["volume"]),
                    )
                )
        except Exception:
            candles_out = []

    if not candles_out:
        stored = mds.get_candles(sym, interval=interval, limit=limit)
        for c in stored:
            ot_dt = datetime.fromisoformat(str(c["open_time"]))
            candles_out.append(
                ChartCandlePoint(
                    time=_to_unix_seconds(ot_dt),
                    open_time=str(c["open_time"]),
                    open=float(c["open"]),
                    high=float(c["high"]),
                    low=float(c["low"]),
                    close=float(c["close"]),
                    volume=float(c["volume"]),
                )
            )

    snap = mds.get_latest_snapshot(sym)
    last_price: Optional[float] = None
    if candles_out:
        last_price = candles_out[-1].close
    if last_price is None and snap and snap.get("mid_price"):
        last_price = float(snap["mid_price"])

    change_pct: Optional[float] = None
    period_high: Optional[float] = None
    period_low: Optional[float] = None
    if candles_out:
        first_open = candles_out[0].open
        if first_open > 0 and last_price is not None:
            change_pct = round(((last_price - first_open) / first_open) * 100.0, 2)
        period_high = max(c.high for c in candles_out)
        period_low = min(c.low for c in candles_out)

    ticker = ChartTickerSummary(
        price=last_price,
        change_pct=change_pct,
        period_high=period_high,
        period_low=period_low,
        volume_24h=float(snap["volume_24h"]) if snap and snap.get("volume_24h") is not None else None,
        funding_rate=float(snap["funding_rate"]) if snap and snap.get("funding_rate") is not None else None,
        spread_bps=float(snap["spread_bps"]) if snap and snap.get("spread_bps") is not None else None,
        observed_at=str(snap["observed_at"]) if snap and snap.get("observed_at") else (candles_out[-1].open_time if candles_out else None),
    )

    pos_rows = (
        db.execute(
            select(PositionRecord)
            .where(PositionRecord.symbol == sym)
            .order_by(desc(PositionRecord.opened_at))
            .limit(50)
        )
        .scalars()
        .all()
    )
    positions_out = [
        ChartPositionOverlay(
            position_uid=p.position_uid,
            symbol=p.symbol,
            side=p.side,
            status=p.status,
            entry_price=p.entry_price,
            current_price=p.current_price,
            stop_loss=p.stop_loss,
            take_profit=p.take_profit,
            quantity=p.quantity,
            realised_pnl=p.realised_pnl,
            unrealised_pnl=p.unrealised_pnl,
            close_reason=p.close_reason,
            opened_at=p.opened_at.isoformat(),
            opened_ts=_to_unix_seconds(p.opened_at),
            closed_at=p.closed_at.isoformat() if p.closed_at else None,
            closed_ts=_to_unix_seconds(p.closed_at) if p.closed_at else None,
        )
        for p in pos_rows
    ]

    return ChartDataResponse(
        symbol=sym,
        interval=interval,
        asset_class=classify_asset(sym),
        ticker=ticker,
        candles=candles_out,
        positions=positions_out,
    )


@router.get("/market-data/watch")
def market_watch(
    interval: str = Query(default="1h"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    """Live Market Watch readout for tracked Crypto, Equity Perp, and Gold instruments."""
    mds = MarketDataService(db, settings)
    tracked = []
    for cls in ("CRYPTO", "GOLD", "EQUITY_PERP"):
        tracked.extend(mds.get_instruments_by_class(cls))

    items = []
    for inst in tracked:
        snap = mds.get_latest_snapshot(inst.symbol)
        candles = mds.get_candles(inst.symbol, interval=interval, limit=60)
        rsi_val = None
        trend = "NO_DATA"
        change_24h_pct = None
        if candles and len(candles) >= 26:
            df = candles_to_df(candles)
            if len(df) >= 26:
                rsi_series = compute_rsi(df["close"], 14)
                rsi_val = round(float(rsi_series.iloc[-1]), 1)
                ema_fast = float(df["close"].ewm(span=12, adjust=False).mean().iloc[-1])
                ema_slow = float(df["close"].ewm(span=26, adjust=False).mean().iloc[-1])
                gap_pct = (ema_fast - ema_slow) / ema_slow * 100.0 if ema_slow > 0 else 0.0
                if gap_pct > 0.15:
                    trend = "UPTREND"
                elif gap_pct < -0.15:
                    trend = "DOWNTREND"
                else:
                    trend = "SIDEWAYS"
                if len(df) >= 24:
                    prev_24 = float(df["close"].iloc[-24])
                    last_c = float(df["close"].iloc[-1])
                    if prev_24 > 0:
                        change_24h_pct = round((last_c - prev_24) / prev_24 * 100.0, 2)

        items.append(
            {
                "symbol": inst.symbol,
                "asset_class": inst.asset_class,
                "mid_price": snap["mid_price"] if snap else None,
                "change_24h_pct": change_24h_pct,
                "volume_24h": snap["volume_24h"] if snap else None,
                "funding_rate": snap["funding_rate"] if snap else None,
                "spread_bps": snap["spread_bps"] if snap else None,
                "orderbook_imbalance": snap["orderbook_imbalance"] if snap else None,
                "rsi_14": rsi_val,
                "trend": trend,
                "is_stale": snap["is_stale"] if snap else True,
                "observed_at": snap["observed_at"] if snap else None,
            }
        )
    return {"interval": interval, "items": items}


@router.get("/market-data/intelligence", response_model=MarketIntelligenceResponse)
def get_market_intelligence(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    """Read-only Phase 1 Market Intelligence Digest (regimes, volatility, NYSE session, data quality)."""
    return MarketIntelligenceService(db, settings).build_digest()


@router.get("/shadow/decisions", response_model=ShadowDecisionsListResponse)
def get_shadow_decisions(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    """Read-only Shadow Mode decisions ledger (isolated from control orders & positions)."""
    rows = list_recent_shadow_decisions(db, limit=limit)
    return ShadowDecisionsListResponse(
        count=len(rows),
        quota=quota_tracker.snapshot(db),
        decisions=[
            ShadowDecisionResponse(
                id=r.id,
                cycle_uid=r.cycle_uid,
                evaluated_at=r.evaluated_at.isoformat(),
                component=r.component,
                proposal_uid=r.proposal_uid,
                signal_uid=r.signal_uid,
                symbol=r.symbol,
                strategy_name=r.strategy_name,
                verdict=r.verdict,
                rejection_code=r.rejection_code,
                quota_status=r.quota_status,
                fallback_used=bool(r.fallback_used),
                rr_net=r.rr_net,
                cost_drag=r.cost_drag,
                breakeven_win_prob=r.breakeven_win_prob,
                ranking_score=r.ranking_score,
                payload_json=r.payload_json or {},
            )
            for r in rows
        ],
    )


@router.get("/learning/analytics", response_model=LearningAnalyticsResponse)
def get_learning_analytics(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    """Read-only Phase 3 A/B stream performance, attribution, confidence calibration & benchmarks."""
    return LearningAnalyticsService(db, settings).build_report()


@router.get("/shadow/counterfactuals", response_model=CounterfactualsListResponse)
def get_shadow_counterfactuals(
    limit: int = Query(default=100, ge=1, le=500),
    source_gate: Optional[str] = Query(default=None),
    rejection_code: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    """Read-only counterfactual outcomes ledger (SL-first ambiguity resolution, separate from executed PnL)."""
    stmt = select(CounterfactualOutcome).order_by(desc(CounterfactualOutcome.created_at))
    if source_gate:
        stmt = stmt.where(CounterfactualOutcome.source_gate == source_gate)
    if rejection_code:
        stmt = stmt.where(CounterfactualOutcome.rejection_code == rejection_code)
    rows = list(db.execute(stmt.limit(limit)).scalars().all())
    resolved_r = [float(r.hypothetical_r_net) for r in rows if r.status == "RESOLVED" and r.hypothetical_r_net is not None]
    return CounterfactualsListResponse(
        count=len(rows),
        power_summary=compute_evaluation_power_summary(resolved_r),
        outcomes=[
            CounterfactualOutcomeResponse(
                id=r.id,
                proposal_uid=r.proposal_uid,
                signal_uid=r.signal_uid,
                source_gate=r.source_gate,
                rejection_code=r.rejection_code,
                symbol=r.symbol,
                asset_class=r.asset_class,
                side=r.side,
                strategy_name=r.strategy_name,
                entry_price=r.entry_price,
                stop_loss=r.stop_loss,
                take_profit=r.take_profit,
                horizon_hours=r.horizon_hours,
                evaluated_from=r.evaluated_from.isoformat(),
                evaluated_to=r.evaluated_to.isoformat() if r.evaluated_to else None,
                status=r.status,
                first_barrier_hit=r.first_barrier_hit,
                ambiguous_intrabar=bool(r.ambiguous_intrabar),
                hypothetical_r_net=r.hypothetical_r_net,
                mfe_r=r.mfe_r,
                mae_r=r.mae_r,
                resolved_at=r.resolved_at.isoformat() if r.resolved_at else None,
            )
            for r in rows
        ],
    )


# ------------------------------------------------------------------
# Multi-Agent Pipeline & Monitoring
# ------------------------------------------------------------------
def _run_pipeline_bg(interval: str) -> None:
    if not pipeline_run_lock.acquire(blocking=False):
        return
    try:
        settings = get_settings()
        with SessionLocal() as db:
            MultiAgentTradingPipeline(db, settings).run_cycle(interval=interval)
    finally:
        pipeline_run_lock.release()


@router.post("/pipeline/run")
def run_pipeline_cycle(
    payload: RunPipelineRequest,
    background_tasks: BackgroundTasks,
    _owner: dict = Depends(get_current_owner),
):
    background_tasks.add_task(_run_pipeline_bg, payload.interval)
    return {
        "status": "STARTED",
        "interval": payload.interval,
        "message": "9-agent pipeline started in the background. Results will appear shortly.",
    }


@router.get("/agents/status")
def get_agents_status(
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    agents = ["BOSS", "HUNTER", "ORACLE", "MINER", "GUARD", "JUDGE", "BANKER", "SNIPER", "SCRIBE"]
    result = []
    for name in agents:
        latest = (
            db.execute(
                select(AgentRunLog)
                .where(AgentRunLog.agent_name == name)
                .order_by(desc(AgentRunLog.created_at))
                .limit(1)
            )
            .scalars()
            .first()
        )
        result.append(
            {
                "agent_name": name,
                "status": latest.status if latest else "IDLE",
                "last_task": latest.task_type if latest else None,
                "model_used": latest.model_used if latest else "deterministic",
                "prompt_version": latest.prompt_version if latest else "v1.0",
                "symbol": latest.symbol if latest else None,
                "confidence": latest.confidence if latest else None,
                "proposal_uid": latest.proposal_uid if latest else None,
                "error_message": latest.error_message if latest else None,
                "last_run_at": latest.created_at.isoformat() if latest else None,
                "output_preview": latest.output_json if latest else {},
            }
        )
    return {"agents": result}


@router.get("/proposals")
def list_proposals(
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    rows = (
        db.execute(select(TradeProposal).order_by(desc(TradeProposal.created_at)).limit(limit))
        .scalars()
        .all()
    )
    return {
        "proposals": [
            {
                "proposal_uid": p.proposal_uid,
                "symbol": p.symbol,
                "asset_class": p.asset_class,
                "side": p.side,
                "strategy_name": p.strategy_name,
                "source_agent": p.source_agent,
                "discovery_source": p.discovery_source,
                "research_stream": p.research_stream,
                "state": p.state,
                "entry_price": p.entry_price,
                "stop_loss": p.stop_loss,
                "take_profit": p.take_profit,
                "proposed_rr": p.proposed_rr,
                "confidence": p.confidence,
                "thesis": p.thesis,
                "judge_verdict": p.judge_verdict,
                "rejection_reason": p.rejection_reason,
                "rejected_by": p.rejected_by,
                "guard_analysis": p.guard_analysis_json,
                "judge_debate": p.judge_debate_json,
                "banker_ticket": p.banker_ticket_json,
                "final_risk": p.final_risk_json,
                "execution_result": p.execution_result_json,
                "created_at": p.created_at.isoformat(),
            }
            for p in rows
        ]
    }


# ------------------------------------------------------------------
# Positions & Performance
# ------------------------------------------------------------------
@router.get("/positions")
def list_positions(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    stmt = select(PositionRecord).order_by(desc(PositionRecord.opened_at))
    if status_filter:
        stmt = stmt.where(PositionRecord.status == status_filter.upper())
    rows = db.execute(stmt.limit(100)).scalars().all()
    return {
        "positions": [
            {
                "position_uid": p.position_uid,
                "mode": p.mode,
                "research_stream": p.research_stream,
                "symbol": p.symbol,
                "side": p.side,
                "strategy_name": p.strategy_name,
                "quantity": p.quantity,
                "proposal_uid": p.proposal_uid,
                "planned_entry_price": p.planned_entry_price,
                "entry_price": p.entry_price,
                "current_price": p.current_price,
                "notional_usd": p.notional_usd,
                "margin_usd": p.margin_usd,
                "leverage": p.leverage,
                "stop_loss": p.stop_loss,
                "take_profit": p.take_profit,
                "liquidation_price": p.liquidation_price,
                "planned_risk_usd": p.planned_risk_usd,
                "risk_usd": p.risk_usd,
                "actual_stop_distance_pct": p.actual_stop_distance_pct,
                "entry_slippage_bps": p.entry_slippage_bps,
                "mfe_usd": p.mfe_usd,
                "mae_usd": p.mae_usd,
                "mfe_pct": p.mfe_pct,
                "mae_pct": p.mae_pct,
                "mfe_r": p.mfe_r,
                "mae_r": p.mae_r,
                "mfe_at": p.mfe_at.isoformat() if p.mfe_at else None,
                "mae_at": p.mae_at.isoformat() if p.mae_at else None,
                "unrealised_pnl": p.unrealised_pnl,
                "realised_pnl": p.realised_pnl,
                "fees_paid": p.fees_paid,
                "funding_paid": p.funding_paid,
                "status": p.status,
                "close_reason": p.close_reason,
                "opened_at": p.opened_at.isoformat(),
                "closed_at": p.closed_at.isoformat() if p.closed_at else None,
            }
            for p in rows
        ]
    }


@router.post("/positions/{position_uid}/close")
def close_position(
    position_uid: str,
    payload: ClosePositionRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    pos = db.execute(select(PositionRecord).where(PositionRecord.position_uid == position_uid)).scalar_one_or_none()
    if pos is None or pos.status != "OPEN":
        raise HTTPException(status_code=404, detail="Open position not found")
    paper = PaperTradingEngine(db, settings, stream=pos.research_stream)
    exit_px = payload.exit_price
    if exit_px is None:
        snap = MarketDataService(db, settings).get_latest_snapshot(pos.symbol)
        exit_px = snap["mid_price"] if snap else pos.current_price
    return paper.close_position(position_uid, exit_price=exit_px, reason=payload.reason)


@router.get("/performance")
def get_performance(
    stream: str = Query(default="stream_a_rules"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    states = (
        db.execute(
            select(AccountState)
            .where(AccountState.mode == "PAPER", AccountState.research_stream == stream)
            .order_by(AccountState.recorded_at.asc())
            .limit(500)
        )
        .scalars()
        .all()
    )
    closed = (
        db.execute(
            select(PositionRecord).where(
                PositionRecord.status == "CLOSED",
                PositionRecord.research_stream == stream,
            )
        )
        .scalars()
        .all()
    )
    by_strategy: dict[str, dict[str, Any]] = {}
    for p in closed:
        st = p.strategy_name or "unknown"
        bucket = by_strategy.setdefault(st, {"trades": 0, "wins": 0, "net_pnl": 0.0, "fees": 0.0})
        bucket["trades"] += 1
        if p.realised_pnl > 0:
            bucket["wins"] += 1
        bucket["net_pnl"] = round(bucket["net_pnl"] + p.realised_pnl, 4)
        bucket["fees"] = round(bucket["fees"] + p.fees_paid, 4)

    for b in by_strategy.values():
        b["win_rate_pct"] = round((b["wins"] / b["trades"] * 100.0) if b["trades"] else 0.0, 2)

    return {
        "equity_curve": [
            {
                "timestamp": s.recorded_at.isoformat(),
                "equity": s.equity,
                "drawdown_pct": s.drawdown_pct,
                "daily_pnl_pct": s.daily_pnl_pct,
            }
            for s in states
        ],
        "strategy_comparison": by_strategy,
        "total_closed_trades": len(closed),
        "total_fees_usd": round(sum(p.fees_paid for p in closed), 4),
        "total_funding_usd": round(sum(p.funding_paid for p in closed), 4),
    }


# ------------------------------------------------------------------
# Backtesting
# ------------------------------------------------------------------
@router.post("/backtests/run")
def run_backtest(
    payload: BacktestRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    mds = MarketDataService(db, settings)
    candles = mds.get_candles(payload.symbol, interval=payload.interval, limit=600)
    if len(candles) < 120:
        # Attempt automatic candle sync from Hyperliquid
        mds.sync_candles(payload.symbol, interval=payload.interval, lookback_bars=300)
        candles = mds.get_candles(payload.symbol, interval=payload.interval, limit=600)
    if len(candles) < 120:
        raise HTTPException(
            status_code=400,
            detail=f"Insufficient candles for {payload.symbol} ({len(candles)} available, 120 minimum).",
        )

    bt = HistoricalBacktester(settings)
    res = bt.run_backtest(
        symbol=payload.symbol,
        strategy_name=payload.strategy_name,
        candles=candles,
        initial_equity=payload.initial_equity,
        params=payload.params,
    )
    record = BacktestRun(
        strategy_name=payload.strategy_name,
        symbol=payload.symbol,
        interval=payload.interval,
        initial_equity=payload.initial_equity,
        params_json=res["params"],
        train_metrics_json=res["train_metrics"],
        val_metrics_json=res["validation_metrics"],
        test_metrics_json=res["out_of_sample_test_metrics"],
        trades_json=res["out_of_sample_trades"],
        equity_curve_json=res["out_of_sample_equity_curve"],
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    res["run_uid"] = record.run_uid
    return res


@router.get("/backtests")
def list_backtests(
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    rows = db.execute(select(BacktestRun).order_by(desc(BacktestRun.created_at)).limit(30)).scalars().all()
    return {
        "backtests": [
            {
                "run_uid": r.run_uid,
                "strategy_name": r.strategy_name,
                "symbol": r.symbol,
                "interval": r.interval,
                "initial_equity": r.initial_equity,
                "train_metrics": r.train_metrics_json,
                "validation_metrics": r.val_metrics_json,
                "test_metrics": r.test_metrics_json,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


# ------------------------------------------------------------------
# Audit Log & Reports (SCRIBE)
# ------------------------------------------------------------------
@router.get("/audit-log")
def get_audit_log(
    actor: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None),
    event_type: Optional[str] = Query(default=None),
    limit: int = Query(default=100, le=500),
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    stmt = select(AuditEvent).order_by(desc(AuditEvent.created_at))
    if actor:
        stmt = stmt.where(AuditEvent.actor == actor.upper())
    if symbol:
        stmt = stmt.where(AuditEvent.symbol == symbol.upper())
    if event_type:
        stmt = stmt.where(AuditEvent.event_type == event_type.upper())
    rows = db.execute(stmt.limit(limit)).scalars().all()
    return {
        "events": [
            {
                "id": e.id,
                "event_type": e.event_type,
                "actor": e.actor,
                "severity": e.severity,
                "proposal_uid": e.proposal_uid,
                "symbol": e.symbol,
                "summary": e.summary,
                "payload": e.payload_json,
                "created_at": e.created_at.isoformat(),
            }
            for e in rows
        ]
    }


@router.post("/reports/generate")
def generate_report(
    report_type: Literal["DAILY", "WEEKLY", "MONTHLY"] = "DAILY",
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    scribe = ScribeAgent(db)
    rec = scribe.generate_report(report_type=report_type, generated_by="SCRIBE")
    return {
        "id": rec.id,
        "report_type": rec.report_type,
        "summary_markdown": rec.summary_markdown,
        "metrics": rec.metrics_json,
        "created_at": rec.created_at.isoformat(),
    }


@router.get("/reports")
def list_reports(
    db: Session = Depends(get_db),
    _owner: dict = Depends(get_current_owner),
):
    rows = db.execute(select(ReportRecord).order_by(desc(ReportRecord.created_at)).limit(30)).scalars().all()
    return {
        "reports": [
            {
                "id": r.id,
                "report_type": r.report_type,
                "summary_markdown": r.summary_markdown,
                "metrics": r.metrics_json,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


def _csv_safe(val: Any) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@"):
        return f"'{s}"
    return s


@router.get("/reports/tax-csv")
def export_tax_csv(
    mode: Optional[Literal["PAPER", "TESTNET", "LIVE"]] = Query(default=None),
    db: Session = Depends(get_db),
    owner: dict = Depends(get_current_owner),
):
    """Export all closed trades as an accountant/tax-software-ready CSV with safe download headers."""
    stmt = (
        select(PositionRecord)
        .where(PositionRecord.status == "CLOSED")
        .order_by(PositionRecord.closed_at.asc())
    )
    if mode:
        stmt = stmt.where(PositionRecord.mode == mode)
    rows = db.execute(stmt).scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "position_uid",
            "mode",
            "symbol",
            "side",
            "strategy_name",
            "opened_at_utc",
            "closed_at_utc",
            "quantity",
            "entry_price",
            "exit_price",
            "notional_usd",
            "gross_pnl_usd",
            "fees_paid_usd",
            "funding_paid_usd",
            "net_realised_pnl_usd",
            "close_reason",
        ]
    )
    for p in rows:
        direction = 1.0 if p.side == "LONG" else -1.0
        gross_pnl = round((p.current_price - p.entry_price) * p.quantity * direction, 6)
        writer.writerow(
            [
                _csv_safe(p.position_uid),
                _csv_safe(p.mode),
                _csv_safe(p.symbol),
                _csv_safe(p.side),
                _csv_safe(p.strategy_name),
                p.opened_at.isoformat() if p.opened_at else "",
                p.closed_at.isoformat() if p.closed_at else "",
                p.quantity,
                p.entry_price,
                p.current_price,
                p.notional_usd,
                gross_pnl,
                p.fees_paid,
                p.funding_paid,
                p.realised_pnl,
                _csv_safe(p.close_reason or ""),
            ]
        )

    ScribeAgent(db).record_event(
        event_type="TAX_CSV_EXPORTED",
        actor=f"USER:{owner['sub']}",
        summary=f"Exported tax CSV ({len(rows)} closed trades, mode={mode or 'ALL'}).",
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    label = (mode or "all").lower()
    filename = f"trading_fund_tax_{label}_{stamp}.csv"
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


# ------------------------------------------------------------------
# Settings, Strategies, Kill Switch & Trading Mode Controls
# ------------------------------------------------------------------
@router.get("/settings")
def get_system_settings(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _owner: dict = Depends(get_current_owner),
):
    paper = PaperTradingEngine(db, settings)
    ctrl, _ = paper.ensure_initialized()
    strategies = db.execute(select(StrategyConfig).order_by(StrategyConfig.strategy_name.asc())).scalars().all()
    existing_names = {s.strategy_name for s in strategies}
    seeded = False
    for name, params in DEFAULT_STRATEGY_PARAMS.items():
        if name not in existing_names:
            db.add(
                StrategyConfig(
                    strategy_name=name,
                    enabled=DEFAULT_STRATEGY_ENABLED.get(name, False),
                    parameters_json=params,
                    updated_by="system",
                )
            )
            seeded = True
    if seeded:
        db.commit()
        strategies = db.execute(select(StrategyConfig).order_by(StrategyConfig.strategy_name.asc())).scalars().all()

    has_gemini_key = (
        bool(settings.gemini_api_key.get_secret_value())
        or db.execute(select(EncryptedSecret.id).where(EncryptedSecret.key_name == "GEMINI_API_KEY"))
        .scalar_one_or_none()
        is not None
    )
    pub_cfg = settings.safe_public_dict()
    pub_cfg["llm"]["has_gemini_key"] = has_gemini_key

    return {
        "config": pub_cfg,
        "controls": {
            "trading_mode": ctrl.trading_mode,
            "kill_switch_active": ctrl.kill_switch_active,
            "kill_switch_reason": ctrl.kill_switch_reason,
            "drawdown_lockout": ctrl.drawdown_lockout,
            "daily_loss_lockout": ctrl.daily_loss_lockout,
            "weekly_loss_lockout": ctrl.weekly_loss_lockout,
            "live_trading_enabled": ctrl.live_trading_enabled,
        },
        "strategies": [
            {
                "strategy_name": s.strategy_name,
                "enabled": s.enabled,
                "parameters": s.parameters_json,
                "updated_by": s.updated_by,
            }
            for s in strategies
        ],
    }


@router.put("/settings/strategies/{strategy_name}")
def update_strategy_config(
    strategy_name: str,
    payload: StrategyUpdateRequest,
    db: Session = Depends(get_db),
    owner: dict = Depends(get_current_owner),
):
    if strategy_name not in DEFAULT_STRATEGY_PARAMS:
        raise HTTPException(status_code=404, detail=f"Unknown strategy '{strategy_name}'")
    row = db.execute(select(StrategyConfig).where(StrategyConfig.strategy_name == strategy_name)).scalar_one_or_none()
    if row is None:
        row = StrategyConfig(
            strategy_name=strategy_name,
            enabled=payload.enabled,
            parameters_json=payload.parameters or DEFAULT_STRATEGY_PARAMS[strategy_name],
            updated_by=owner.get("sub", "owner"),
        )
        db.add(row)
    else:
        row.enabled = payload.enabled
        if payload.parameters is not None:
            row.parameters_json = payload.parameters
        row.updated_by = owner.get("sub", "owner")
    db.commit()
    ScribeAgent(db).record_event(
        event_type="STRATEGY_CONFIG_UPDATED",
        actor=f"OWNER:{owner.get('sub', 'admin')}",
        summary=f"Updated strategy '{strategy_name}' (enabled={payload.enabled}).",
        payload={"strategy_name": strategy_name, "enabled": payload.enabled, "parameters": row.parameters_json},
    )
    return {"strategy_name": row.strategy_name, "enabled": row.enabled, "parameters": row.parameters_json}


@router.post("/settings/test-gemini-key", response_model=GeminiKeyValidateResponse)
def test_gemini_key(
    payload: GeminiKeyRequest,
    _owner: dict = Depends(get_current_owner),
):
    """Validate format and live-query Gemini models with bypass_cache=True."""
    api_key = payload.api_key.strip()
    if not validate_gemini_key_format(api_key):
        raise HTTPException(
            status_code=400,
            detail="Invalid Gemini API key format (expected 'AIza...' or 'AQ....' with 24+ characters).",
        )
    try:
        models = list_live_gemini_models(api_key, bypass_cache=True)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail="Gemini API key was rejected by Google (401/403).") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not verify Gemini key with upstream API.") from exc
    if not models:
        raise HTTPException(status_code=400, detail="Key authenticated, but no Gemini Flash generateContent models are enabled.")
    return {"valid": True, "models_discovered": len(models), "top_models": models[:6]}


@router.post("/settings/gemini-key")
def save_gemini_key(
    payload: GeminiKeyRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    owner: dict = Depends(get_current_owner),
):
    """Encrypt BYOK Gemini API key with AES-256-GCM and store at rest. Never returned in plaintext."""
    api_key = payload.api_key.strip()
    if not validate_gemini_key_format(api_key):
        raise HTTPException(status_code=400, detail="Invalid Gemini API key format.")
    enc = encrypt_secret(api_key, settings.encryption_key.get_secret_value())
    row = db.execute(select(EncryptedSecret).where(EncryptedSecret.key_name == "GEMINI_API_KEY")).scalar_one_or_none()
    if row is None:
        row = EncryptedSecret(key_name="GEMINI_API_KEY", encrypted_value=enc, updated_by=owner.get("sub", "owner"))
        db.add(row)
    else:
        row.encrypted_value = enc
        row.updated_by = owner.get("sub", "owner")
    db.commit()
    ScribeAgent(db).record_event(
        event_type="BYOK_KEY_SAVED",
        actor=f"OWNER:{owner.get('sub', 'admin')}",
        summary="Encrypted Gemini API key saved at rest (AES-256-GCM).",
    )
    return {"saved": True, "has_gemini_key": True}


@router.delete("/settings/gemini-key")
def delete_gemini_key(
    db: Session = Depends(get_db),
    owner: dict = Depends(get_current_owner),
):
    row = db.execute(select(EncryptedSecret).where(EncryptedSecret.key_name == "GEMINI_API_KEY")).scalar_one_or_none()
    if row:
        db.delete(row)
        db.commit()
        ScribeAgent(db).record_event(
            event_type="BYOK_KEY_REMOVED",
            actor=f"OWNER:{owner.get('sub', 'admin')}",
            summary="Removed stored Gemini API key.",
        )
    return {"deleted": True, "has_gemini_key": False}


@router.post("/controls/kill-switch")
def toggle_kill_switch(
    payload: KillSwitchRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    owner: dict = Depends(get_current_owner),
):
    paper = PaperTradingEngine(db, settings)
    ctrl, _ = paper.ensure_initialized()
    ctrl.kill_switch_active = payload.active
    ctrl.kill_switch_reason = payload.reason if payload.active else None
    db.commit()
    ScribeAgent(db).record_event(
        event_type="KILL_SWITCH_TOGGLED",
        actor=f"OWNER:{owner.get('sub', 'admin')}",
        severity="CRITICAL" if payload.active else "WARNING",
        summary=f"Emergency kill switch {'ACTIVATED' if payload.active else 'DEACTIVATED'}: {payload.reason}",
    )
    return {"kill_switch_active": ctrl.kill_switch_active, "reason": ctrl.kill_switch_reason}


@router.get("/controls/autopilot")
def get_autopilot_status(_owner: dict = Depends(get_current_owner)):
    return autopilot_worker.status()


@router.post("/controls/autopilot")
def toggle_autopilot(
    payload: AutoPilotRequest,
    db: Session = Depends(get_db),
    owner: dict = Depends(get_current_owner),
):
    st = autopilot_worker.configure(
        enabled=payload.enabled,
        sync_interval_seconds=payload.sync_interval_seconds,
        pipeline_interval_seconds=payload.pipeline_interval_seconds,
    )
    ScribeAgent(db).record_event(
        event_type="AUTOPILOT_TOGGLED",
        actor=f"OWNER:{owner.get('sub', 'admin')}",
        summary=f"Auto-Pilot {'ENABLED' if payload.enabled else 'DISABLED'} (sync={st['sync_interval_seconds']}s, pipeline={st['pipeline_interval_seconds']}s).",
        payload=st,
    )
    return st


@router.post("/controls/reset-lockouts")
def reset_lockouts(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    owner: dict = Depends(get_current_owner),
):
    paper = PaperTradingEngine(db, settings)
    ctrl, _ = paper.ensure_initialized()
    ctrl.drawdown_lockout = False
    ctrl.daily_loss_lockout = False
    ctrl.weekly_loss_lockout = False
    db.commit()
    ScribeAgent(db).record_event(
        event_type="LOCKOUTS_RESET",
        actor=f"OWNER:{owner.get('sub', 'admin')}",
        severity="WARNING",
        summary="Owner explicitly acknowledged and reset risk lockouts.",
    )
    return {"drawdown_lockout": False, "daily_loss_lockout": False, "weekly_loss_lockout": False}


@router.post("/controls/trading-mode")
def set_trading_mode(
    payload: TradingModeRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    owner: dict = Depends(get_current_owner),
):
    paper = PaperTradingEngine(db, settings)
    ctrl, _ = paper.ensure_initialized()
    if payload.mode == "LIVE":
        if not settings.enable_live_trading:
            raise HTTPException(
                status_code=403,
                detail="LIVE mode is disabled in environment config (ENABLE_LIVE_TRADING=false).",
            )
        if payload.owner_confirmation != "I_UNDERSTAND_LIVE_RISK":
            raise HTTPException(
                status_code=403,
                detail="Explicit owner confirmation string 'I_UNDERSTAND_LIVE_RISK' required to enable LIVE mode.",
            )
        eligibility = paper.get_live_eligibility_status()
        if not eligibility["eligible_for_live_review"]:
            raise HTTPException(
                status_code=403,
                detail="Paper observation period and minimum trade sample requirements not yet met.",
            )
        ctrl.live_trading_enabled = True
    else:
        ctrl.live_trading_enabled = False

    ctrl.trading_mode = payload.mode
    db.commit()
    ScribeAgent(db).record_event(
        event_type="TRADING_MODE_CHANGED",
        actor=f"OWNER:{owner.get('sub', 'admin')}",
        severity="CRITICAL" if payload.mode == "LIVE" else "WARNING",
        summary=f"Trading mode changed to {payload.mode}.",
    )
    return {"trading_mode": ctrl.trading_mode, "live_trading_enabled": ctrl.live_trading_enabled}
