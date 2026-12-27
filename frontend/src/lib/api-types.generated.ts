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

export interface LoginRequest {
  password: string;
  username: string;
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
  | "/api/market-data/chart"
  | "/api/market-data/instruments"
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
  | "/api/users"
  | "/api/users/invite"
;
