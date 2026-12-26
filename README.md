# AI Multi-Agent Personal Trading Fund

A production-oriented personal algorithmic trading research, backtesting, paper trading, and risk-controlled execution platform built around a **9-agent AI architecture** and **Hyperliquid** market data.

> **Safety Notice:** Default mode is **PAPER TRADING**. Live execution is strictly disabled by default and gated behind explicit environment flags, owner confirmation, paper observation minimums, and deterministic code-enforced risk controls. Quantitative strategies are research hypotheses, not proven profitable strategies.

---

## Architecture Overview

### 9 Specialized Agents & Strict Pipeline Sequence

```text
HUNTER (Crypto) / ORACLE (Equities) / MINER (Gold)
                      ↓
            GUARD (Quantitative Risk Validator)
                      ↓
     JUDGE (Bull vs Bear Debate + Adjudicator)
                      ↓
        BANKER (Portfolio & Position Sizing)
                      ↓
       DETERMINISTIC RISK ENGINE FINAL CHECK
                      ↓
         SNIPER (Isolated Execution Engine)
                      ↓
          SCRIBE (Persistent Audit & Reports)
                      ↓
            BOSS (Fund Manager Monitoring)
```

- **Formal State Machine** (`backend/app/agents/state_machine.py`): No agent can skip a stage. Any rejection terminates the proposal immediately.
- **Deterministic Risk Engine** (`backend/app/risk/engine.py`): Hard-coded in Python — AI agents cannot alter risk limits, widen stop-losses, martingale, or average down.
  - Default risk per trade: **0.25%** of equity (`RISK_PER_TRADE_PCT`)
  - Max total open risk: **1.0%** (`MAX_TOTAL_OPEN_RISK_PCT`)
  - Daily loss lockout: **-1.5%** | Weekly loss lockout: **-4.0%** | Max drawdown lockout: **5.0%**
  - Max concurrent positions: **3** | Max correlated positions: **2** | Max leverage: **2.0x** | Max instrument exposure: **25%**
- **Auto-Pilot & Automatic Trade Closing** (`backend/app/services/autopilot.py`, `backend/app/services/paper_trading.py`):
  - When **Auto-Pilot** is enabled, the background worker periodically syncs live market data, marks open paper positions to market, and automatically closes them when Stop-Loss (`STOP_LOSS`) or Take-Profit (`TAKE_PROFIT`) is hit.
  - In `TESTNET` / `LIVE` mode, SNIPER attaches exchange-side `reduce_only` SL and TP trigger orders on Hyperliquid at entry.
- **Isolated Execution Service** (`backend/app/execution/service.py`): Only SNIPER can access `HYPERLIQUID_API_WALLET_PRIVATE_KEY` (enforced by AST invariant tests). Every incoming order ticket is independently validated against the `BankerTradeTicket` Pydantic contract before execution.
- **Security & Auth**:
  - Owner/member JWT auth, TOTP QR 2FA (`MFA`), and invite-based passkey onboarding.
  - BYOK Gemini API keys encrypted at rest with AES-256-GCM (`backend/app/core/crypto.py`).
  - Automatic secret redaction in `structlog`, security headers, and login rate limiting.

---

## Project Structure

```text
.
├── AGENTS.md                        # Minimal agent rule pointing to ./run-tests.sh
├── run-tests.sh                     # Single 7-stage deterministic verification gate
├── start-trading-fund.sh            # One-command launcher (optional --tunnel via Cloudflare)
├── docker-compose.yml               # PostgreSQL + FastAPI Backend + Next.js Frontend
├── .env.example                     # Configuration template (never commit .env)
├── .githooks/                       # Pre-commit security scan & pre-push full verification
├── scripts/
│   ├── sync-api-types.py            # FastAPI OpenAPI -> TypeScript type generator & drift check
│   ├── security-check.sh            # Secret leak scan, static guard checks, npm audit
│   └── backup-db.sh                 # Compressed SQLite/DB backup helper
├── backend/
│   ├── pyproject.toml               # ruff, mypy, and pytest configuration
│   ├── requirements.txt             # Python dependencies (runtime + pytest/ruff/mypy)
│   ├── alembic/                     # Database migrations (PostgreSQL & SQLite)
│   ├── app/
│   │   ├── agents/                  # 9-agent pipeline, LLM gateway, state machine, SCRIBE
│   │   ├── api/                     # Protected FastAPI REST endpoints
│   │   ├── backtest/                # Chronological Train/Val/OOS Test backtester
│   │   ├── core/                    # Config, JWT auth, TOTP MFA, AES-GCM crypto, logging
│   │   ├── db/                      # SQLAlchemy 2.0 session & Base
│   │   ├── execution/               # Isolated SNIPER service (Paper / Testnet / Gated Live)
│   │   ├── models/                  # Persistent SQLAlchemy domain models
│   │   ├── risk/                    # Deterministic risk engine & risk-based position sizing
│   │   ├── schemas/                 # Shared Pydantic API models & BankerTradeTicket contract
│   │   ├── services/                # Hyperliquid market data, Paper Trading, Auto-Pilot worker
│   │   └── strategies/              # 4 quantitative strategies (Trend, Mean Rev, Breakout, Funding)
│   └── tests/                       # Pytest suite + architectural & security invariant tests
└── frontend/
    ├── tsconfig.json                # Strict TypeScript (noUncheckedIndexedAccess, allowJs=false)
    └── src/
        ├── app/                     # Next.js 15 dashboard UI (same-origin /api proxy)
        └── lib/
            ├── api.ts               # API client helper
            └── api-types.generated.ts # Auto-generated from FastAPI OpenAPI schema
```

---

## Setup & Running the App

### 1. Initial Configuration

```bash
cp .env.example .env
# Edit .env and set strong SECRET_KEY and OWNER_PASSWORD
```

Install dependencies once (for local runs):

```bash
# Backend
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/alembic upgrade head
cd ..

# Frontend
cd frontend
npm install
npm run build
cd ..
```

Optional — enable the repo's git hooks (runs security checks on commit and full verification on push):

```bash
git config core.hooksPath .githooks
```

### 2. Start the App

#### Option A: One-Command Local Launcher (Recommended)
Runs migrations and starts both FastAPI (`:8000`) and the production Next.js dashboard (`:3000`):

```bash
./start-trading-fund.sh
```

To also expose the dashboard over HTTPS via a Cloudflare Quick Tunnel (works from mobile with zero CORS config because the frontend proxies `/api` same-origin):

```bash
./start-trading-fund.sh --tunnel
```

- Local Dashboard: `http://localhost:3000`
- Backend API & OpenAPI Docs: `http://localhost:8000/docs`

#### Option B: Docker Compose (PostgreSQL + Backend + Frontend)

```bash
docker compose up --build
```

#### Option C: Manual Dev Servers (Hot Reload)

```bash
# Terminal 1 — Backend
cd backend && PYTHONPATH=. .venv/bin/uvicorn app.main:app --reload --port 8000

# Terminal 2 — Frontend
cd frontend && npm run dev
```

---

## Verification & Self-Governing Checks

This repository uses a single deterministic command to verify linting, static types, API contracts, architectural invariants, security guards, and the production build:

```bash
./run-tests.sh
```

It runs 7 stages (fastest-fail first):
1. **Backend Lint:** `ruff check app tests`
2. **Backend Static Types:** `mypy app`
3. **API Contract Sync:** `scripts/sync-api-types.py --check` (fails if `frontend/src/lib/api-types.generated.ts` drifts from FastAPI's OpenAPI schema)
4. **Frontend Strict Types:** `npx tsc --noEmit`
5. **Backend Pytest & Architecture Invariants:** `pytest -v` (includes `test_architecture_invariants.py`, which enforces private-key isolation, layer import boundaries, route authentication coverage, and `BankerTradeTicket` safety rules)
6. **Shell Syntax & Security Guards:** `bash -n` + `scripts/security-check.sh`
7. **Frontend Production Build:** `npm run build`

Whenever you add or update Pydantic schemas in `backend/app/schemas/`, regenerate the frontend TypeScript types:

```bash
backend/.venv/bin/python scripts/sync-api-types.py
```

---

## Enabling Testnet or Live Execution

1. **Paper Trading (Default):** Runs immediately using live Hyperliquid market prices with simulated fills, fees, and slippage. No wallet credentials required.
2. **Testnet:** Set `TRADING_MODE=TESTNET`, `HYPERLIQUID_NETWORK=testnet`, and configure a dedicated Hyperliquid **API Wallet** (`HYPERLIQUID_ACCOUNT_ADDRESS`, `HYPERLIQUID_API_WALLET_ADDRESS`, `HYPERLIQUID_API_WALLET_PRIVATE_KEY`) in `.env`. Never use your primary wallet private key.
3. **Live Trading (Disabled by Default):** Requires ALL of:
   - `ENABLE_LIVE_TRADING=true` in `.env`
   - `LIVE_TRADING_OWNER_CONFIRMATION=I_UNDERSTAND_LIVE_RISK`
   - Completion of the paper observation window (`PAPER_MIN_OBSERVATION_DAYS=14`) and minimum sample (`PAPER_MIN_TRADE_SAMPLE=30`)
   - Explicit owner mode switch via authenticated API/Dashboard
   - Kill switch inactive and no active risk lockouts
