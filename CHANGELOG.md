# Changelog

All notable changes to the **AI Multi-Agent Personal Trading Fund** are documented here.

## [1.0.0] - 2026-12-26

### Phase 1 — Core Setup, Database, API & UI Shell
- Initialized modular repository (`backend/`, `frontend/`, `docker-compose.yml`, `.env.example`, `.gitignore`).
- Implemented `pydantic-settings` configuration with strict secret isolation and `structlog` JSON logging with automatic secret redaction.
- Created 14 persistent SQLAlchemy 2.0 domain tables and initial Alembic migration (`5ab8ec746463_initial_schema.py`).
- Implemented JWT owner authentication and sliding-window API rate limiting.

### Phase 2 — Hyperliquid Market Data Engine
- Built `HyperliquidMarketDataClient` and `MarketDataService` supporting `metaAndAssetCtxs`, `allMids`, `l2Book`, `candleSnapshot` (`1m`, `5m`, `15m`, `1h`, `4h`), and account state.
- Implemented dynamic instrument discovery across Crypto (`BTC`, `ETH`, `SOL`), Equity Perpetuals, and Gold instruments without hardcoding or substituting unavailable instruments.
- Added OHLCV validation, duplicate candle protection, missing-bar gap detection, and explicit staleness checks (`MARKET_DATA_STALE_SECONDS`).

### Phase 3 — Quantitative Strategies, 9-Agent Pipeline & Deterministic Risk Engine
- Implemented 4 independent quantitative strategies (`trend_following`, `mean_reversion`, `momentum_breakout`, `funding_market_structure`) with owner-only configuration.
- Implemented `DeterministicRiskEngine` with risk-based position sizing (`Equity * Risk% / StopDistance`), fee/slippage adjustments, leverage cap (2x), exposure cap, liquidation distance check, duplicate & correlation guards, and automatic drawdown/daily/weekly lockouts.
- Built formal `ProposalState` state machine preventing skipped stages.
- Implemented provider-independent `LLMClient` (OpenAI, Anthropic, Gemini, Ollama, OpenAI-compatible, or deterministic mode) with prompt versioning.
- Implemented all 9 agents: `BOSS`, `HUNTER`, `ORACLE`, `MINER`, `GUARD`, `JUDGE` (Bull/Bear/Adjudicator), `BANKER`, `SNIPER`, and `SCRIBE`.

### Phase 4 — Backtesting & Paper Trading Engines
- Implemented `HistoricalBacktester` with next-bar-open execution (zero look-ahead bias), fees, funding, slippage, risk-based sizing, and chronological 50/25/25 Train/Validation/Out-of-Sample Test reporting.
- Implemented `PaperTradingEngine` with virtual equity, simulated limit/market fills, SL/TP triggers, mark-to-market equity curves, and live-eligibility observation tracking.

### Phase 5 — Testnet Execution & Live Safety Gate
- Implemented `IsolatedExecutionService` (`SNIPER`) using the official `hyperliquid-python-sdk` for testnet/live order submission, reduce-only SL/TP triggers, cancellation, and position reconciliation.
- Enforced multi-gate live trading lockout (`ENABLE_LIVE_TRADING=false` by default).

### Phase 6 — Dashboard Wiring, Security & Automated Tests
- Built full 8-tab Next.js + TypeScript financial terminal UI (`Overview`, `Agents`, `Trade Pipeline`, `Positions`, `Performance`, `Backtesting`, `Audit Log`, `Settings`) with protected login and emergency Kill Switch.
- Added Pytest unit & integration suite covering risk calculations, state machine, 9-agent pipeline, backtesting, execution security, secret redaction, and API routes.
