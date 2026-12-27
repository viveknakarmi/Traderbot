// AUTO-GENERATED from FastAPI OpenAPI schema by scripts/sync-api-types.py
// Do NOT edit manually. Re-run: backend/.venv/bin/python scripts/sync-api-types.py

export interface AutoPilotRequest {
  enabled: boolean;
  pipeline_interval_seconds?: number | null;
  sync_interval_seconds?: number | null;
}

export interface BacktestRequest {
  initial_equity?: number;
  interval?: string;
  params?: Record<string, unknown> | null;
  strategy_name?: "trend_following" | "mean_reversion" | "momentum_breakout" | "trend_pullback" | "volatility_squeeze";
  symbol?: string;
}

export interface ChartCandlePoint {
  close: number;
  high: number;
  low: number;
  open: number;
  open_time: string;
  time: number;
  volume: number;
}

export interface ChartDataResponse {
  asset_class: string;
  candles: ChartCandlePoint[];
  interval: string;
  positions: ChartPositionOverlay[];
  symbol: string;
  ticker: ChartTickerSummary;
}

export interface ChartPositionOverlay {
  close_reason?: string | null;
  closed_at?: string | null;
  closed_ts?: number | null;
  current_price: number;
  entry_price: number;
  opened_at: string;
  opened_ts: number;
  position_uid: string;
  quantity: number;
  realised_pnl: number;
  side: string;
  status: string;
  stop_loss: number;
  symbol: string;
  take_profit: number;
  unrealised_pnl: number;
}

export interface ChartTickerSummary {
  change_pct?: number | null;
  funding_rate?: number | null;
  observed_at?: string | null;
  period_high?: number | null;
  period_low?: number | null;
  price?: number | null;
  spread_bps?: number | null;
  volume_24h?: number | null;
}

export interface ClosePositionRequest {
  exit_price?: number | null;
  reason?: string;
}

export interface CounterfactualOutcomeResponse {
  ambiguous_intrabar: boolean;
  asset_class: string;
  entry_price: number;
  evaluated_from: string;
  evaluated_to?: string | null;
  first_barrier_hit?: string | null;
  horizon_hours: number;
  hypothetical_r_net?: number | null;
  id: number;
  mae_r?: number | null;
  mfe_r?: number | null;
  proposal_uid?: string | null;
  rejection_code?: string | null;
  resolved_at?: string | null;
  side: string;
  signal_uid?: string | null;
  source_gate: string;
  status: string;
  stop_loss: number;
  strategy_name: string;
  symbol: string;
  take_profit: number;
}

export interface CounterfactualsListResponse {
  count: number;
  outcomes: CounterfactualOutcomeResponse[];
  power_summary: Record<string, unknown>;
}

export interface ExecutionHealthResponse {
  credentials_configured: boolean;
  healthy: boolean;
  kill_switch_active: boolean;
  live_trading_enabled: boolean;
  trading_mode: string;
}

export interface GeminiKeyRequest {
  api_key: string;
}

export interface GeminiKeyValidateResponse {
  models_discovered: number;
  top_models: string[];
  valid: boolean;
}

export interface HTTPValidationError {
  detail?: ValidationError[];
}

export interface HealthResponse {
  app: string;
  execution: ExecutionHealthResponse;
  status: "ok";
  timestamp: string;
}

export interface InviteUserRequest {
  role?: "owner" | "member";
  username: string;
}

export interface KillSwitchRequest {
  active: boolean;
  reason?: string;
}

export interface LearningAnalyticsResponse {
  attribution: Record<string, unknown>;
  benchmarks: Record<string, unknown>;
  confidence_calibration: Record<string, unknown>[];
  generated_at: string;
  governance_note: string;
  stream_b_enabled: boolean;
  streams: Record<string, unknown>;
}

export interface LoginRequest {
  password: string;
  username: string;
}

export interface MarketIntelligenceResponse {
  build_ms: number;
  generated_at: string;
  regimes: Record<string, unknown>;
  symbols: Record<string, unknown>;
  symbols_count: number;
  us_equity_session: Record<string, unknown>;
}

export interface MfaCodeRequest {
  code: string;
}

export interface MfaDisableRequest {
  code: string;
  password: string;
}

export interface MfaVerifyRequest {
  code: string;
  mfa_token: string;
}

export interface RunPipelineRequest {
  interval?: string;
}

export interface SetupPasskeyRequest {
  passkey: string;
  token: string;
}

export interface ShadowDecisionResponse {
  breakeven_win_prob?: number | null;
  component: string;
  cost_drag?: number | null;
  cycle_uid: string;
  evaluated_at: string;
  fallback_used: boolean;
  id: number;
  payload_json: Record<string, unknown>;
  proposal_uid?: string | null;
  quota_status: string;
  ranking_score?: number | null;
  rejection_code?: string | null;
  rr_net?: number | null;
  signal_uid?: string | null;
  strategy_name?: string | null;
  symbol?: string | null;
  verdict: string;
}

export interface ShadowDecisionsListResponse {
  count: number;
  decisions: ShadowDecisionResponse[];
  quota: Record<string, unknown>;
}

export interface StrategyUpdateRequest {
  enabled: boolean;
  parameters?: Record<string, unknown> | null;
}

export interface SyncCandlesRequest {
  interval?: string;
  lookback_bars?: number;
  symbols?: string[];
}

export interface TradingModeRequest {
  mode: "PAPER" | "TESTNET" | "LIVE";
  owner_confirmation?: string;
}

export interface ValidationError {
  ctx?: Record<string, unknown>;
  input?: unknown;
  loc: (string | number)[];
  msg: string;
  type: string;
}

export type ApiPath =
  | "/api/agents/status"
  | "/api/audit-log"
  | "/api/auth/login"
  | "/api/auth/login/mfa"
  | "/api/auth/logout"
  | "/api/auth/me"
  | "/api/auth/mfa/disable"
  | "/api/auth/mfa/enable"
  | "/api/auth/mfa/setup"
  | "/api/auth/setup-passkey"
  | "/api/backtests"
  | "/api/backtests/run"
  | "/api/controls/autopilot"
  | "/api/controls/kill-switch"
  | "/api/controls/reset-lockouts"
  | "/api/controls/trading-mode"
  | "/api/health"
  | "/api/learning/analytics"
  | "/api/market-data/chart"
  | "/api/market-data/instruments"
  | "/api/market-data/intelligence"
  | "/api/market-data/sync"
  | "/api/market-data/sync-candles"
  | "/api/market-data/watch"
  | "/api/overview"
  | "/api/performance"
  | "/api/pipeline/run"
  | "/api/positions"
  | "/api/positions/{position_uid}/close"
  | "/api/proposals"
  | "/api/reports"
  | "/api/reports/generate"
  | "/api/reports/tax-csv"
  | "/api/settings"
  | "/api/settings/gemini-key"
  | "/api/settings/strategies/{strategy_name}"
  | "/api/settings/test-gemini-key"
  | "/api/shadow/counterfactuals"
  | "/api/shadow/decisions"
  | "/api/users"
  | "/api/users/invite"
;
