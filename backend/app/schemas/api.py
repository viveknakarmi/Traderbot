from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# ------------------------------------------------------------------
# Request Schemas
# ------------------------------------------------------------------
class LoginRequest(BaseModel):
    username: str
    password: str


class SyncCandlesRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)
    interval: str = "1h"
    lookback_bars: int = Field(default=200, ge=50, le=1000)


class RunPipelineRequest(BaseModel):
    interval: str = "1h"


class BacktestRequest(BaseModel):
    symbol: str = "BTC"
    strategy_name: Literal[
        "trend_following",
        "mean_reversion",
        "momentum_breakout",
        "trend_pullback",
        "volatility_squeeze",
    ] = "trend_following"
    interval: str = "1h"
    initial_equity: float = Field(default=10000.0, gt=0)
    params: Optional[dict[str, Any]] = None


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str = "Owner manual toggle"


class AutoPilotRequest(BaseModel):
    enabled: bool
    sync_interval_seconds: Optional[int] = Field(default=None, ge=15, le=3600)
    pipeline_interval_seconds: Optional[int] = Field(default=None, ge=60, le=14400)


class TradingModeRequest(BaseModel):
    mode: Literal["PAPER", "TESTNET", "LIVE"]
    owner_confirmation: str = ""


class StrategyUpdateRequest(BaseModel):
    enabled: bool
    parameters: Optional[dict[str, Any]] = None


class ClosePositionRequest(BaseModel):
    exit_price: Optional[float] = None
    reason: str = "OWNER_MANUAL_CLOSE"


class GeminiKeyRequest(BaseModel):
    api_key: str


class MfaVerifyRequest(BaseModel):
    mfa_token: str
    code: str


class MfaCodeRequest(BaseModel):
    code: str


class MfaDisableRequest(BaseModel):
    password: str
    code: str


class InviteUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=48)
    role: Literal["owner", "member"] = "member"


class SetupPasskeyRequest(BaseModel):
    token: str
    passkey: str = Field(min_length=8, max_length=128)


# ------------------------------------------------------------------
# Typed Response Schemas (exported to OpenAPI -> frontend TS types)
# ------------------------------------------------------------------
class ExecutionHealthResponse(BaseModel):
    healthy: bool
    trading_mode: str
    kill_switch_active: bool
    credentials_configured: bool
    live_trading_enabled: bool


class HealthResponse(BaseModel):
    status: Literal["ok"]
    app: str
    timestamp: str
    execution: ExecutionHealthResponse


class GeminiKeyValidateResponse(BaseModel):
    valid: bool
    models_discovered: int
    top_models: list[str]


class ChartCandlePoint(BaseModel):
    time: int
    open_time: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class ChartPositionOverlay(BaseModel):
    position_uid: str
    symbol: str
    side: str
    status: str
    entry_price: float
    current_price: float
    stop_loss: float
    take_profit: float
    quantity: float
    realised_pnl: float
    unrealised_pnl: float
    close_reason: Optional[str] = None
    opened_at: str
    opened_ts: int
    closed_at: Optional[str] = None
    closed_ts: Optional[int] = None


class ChartTickerSummary(BaseModel):
    price: Optional[float] = None
    change_pct: Optional[float] = None
    period_high: Optional[float] = None
    period_low: Optional[float] = None
    volume_24h: Optional[float] = None
    funding_rate: Optional[float] = None
    spread_bps: Optional[float] = None
    observed_at: Optional[str] = None


class ChartDataResponse(BaseModel):
    symbol: str
    interval: str
    asset_class: str
    ticker: ChartTickerSummary
    candles: list[ChartCandlePoint]
    positions: list[ChartPositionOverlay]


class MarketIntelligenceResponse(BaseModel):
    generated_at: str
    build_ms: float
    us_equity_session: dict[str, Any]
    regimes: dict[str, Any]
    symbols_count: int
    symbols: dict[str, Any]


class ShadowDecisionResponse(BaseModel):
    id: int
    cycle_uid: str
    evaluated_at: str
    component: str
    proposal_uid: Optional[str] = None
    signal_uid: Optional[str] = None
    symbol: Optional[str] = None
    strategy_name: Optional[str] = None
    verdict: str
    rejection_code: Optional[str] = None
    quota_status: str
    fallback_used: bool
    rr_net: Optional[float] = None
    cost_drag: Optional[float] = None
    breakeven_win_prob: Optional[float] = None
    ranking_score: Optional[float] = None
    payload_json: dict[str, Any]


class ShadowDecisionsListResponse(BaseModel):
    count: int
    quota: dict[str, Any]
    decisions: list[ShadowDecisionResponse]


class CounterfactualOutcomeResponse(BaseModel):
    id: int
    proposal_uid: Optional[str] = None
    signal_uid: Optional[str] = None
    source_gate: str
    rejection_code: Optional[str] = None
    symbol: str
    asset_class: str
    side: str
    strategy_name: str
    entry_price: float
    stop_loss: float
    take_profit: float
    horizon_hours: int
    evaluated_from: str
    evaluated_to: Optional[str] = None
    status: str
    first_barrier_hit: Optional[str] = None
    ambiguous_intrabar: bool
    hypothetical_r_net: Optional[float] = None
    mfe_r: Optional[float] = None
    mae_r: Optional[float] = None
    resolved_at: Optional[str] = None


class CounterfactualsListResponse(BaseModel):
    count: int
    power_summary: dict[str, Any]
    outcomes: list[CounterfactualOutcomeResponse]


class LearningAnalyticsResponse(BaseModel):
    generated_at: str
    stream_b_enabled: bool
    streams: dict[str, Any]
    benchmarks: dict[str, Any]
    attribution: dict[str, Any]
    confidence_calibration: list[dict[str, Any]]
    governance_note: str
