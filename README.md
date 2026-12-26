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
  - Default risk per trade: **0.25%** of equity
  - Max total open risk: **1.0%**
  - Daily loss lockout: **-1.5%** | Weekly loss lockout: **-4.0%** | Max drawdown lockout: **5.0%**
  - Max concurrent positions: **3** | Max leverage: **2.0x** | Max instrument exposure: **25%**
- **Isolated Execution Service** (`backend/app/execution/service.py`): Only SNIPER can access `HYPERLIQUID_API_WALLET_PRIVATE_KEY`. Secrets are never passed to LLMs, frontend, or logs (automatic secret redaction in `structlog`).

---

## Project Structure

```text
.
├── backend/
│   ├── alembic/                 # Database migrations (PostgreSQL & SQLite)
│   ├── app/
│   │   ├── agents/              # 9-agent pipeline, LLM gateway, state machine, SCRIBE
│   │   ├── api/                 # Protected FastAPI REST endpoints
│   │   ├── backtest/            # Chronological Train/Val/OOS Test backtester
│   │   ├── core/                # Config, JWT auth, rate limiting, secret-redacting logs
│   │   ├── db/                  # SQLAlchemy 2.0 session & Base
│   │   ├── execution/           # Isolated SNIPER service (Paper / Testnet / Gated Live)
│   │   ├── models/              # 14 persistent domain tables
│   │   ├── risk/                # Deterministic risk engine & risk-based position sizing
│   │   ├── services/            # Hyperliquid market data engine & Paper Trading engine
│   │   └── strategies/          # 4 quantitative strategies (Trend, Mean Rev, Breakout, Funding)
│   ├── tests/                   # Pytest unit & integration test suite
│   ├── Dockerfile
│   └── requirements.txt
├── frontend/                    # Next.js + TypeScript financial terminal UI
├── docker-compose.yml           # PostgreSQL + FastAPI Backend + Next.js Frontend
├── .env.example                 # Configuration template (never commit .env)
└── CHANGELOG.md
```

---

## Quick Start

### Option 1: Docker Compose (PostgreSQL + Backend + Frontend)

```bash
cp .env.example .env
# Edit .env and set strong SECRET_KEY and OWNER_PASSWORD
docker compose up --build
```

- Dashboard: `http://localhost:3000`
- Backend API & OpenAPI Docs: `http://localhost:8000/docs`

### Option 2: Local Development

**Backend:**
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

**Frontend:**
```bash
cd frontend
npm install
npm run dev
```

### Running Tests

```bash
cd backend
.venv/bin/pytest -v
```

---

## Enabling Testnet or Live Execution (Phase 5 & Phase 7)

1. **Paper Trading (Default):** Runs immediately using live Hyperliquid market prices with simulated fills, fees, and slippage. No wallet credentials required.
2. **Testnet:** Set `TRADING_MODE=TESTNET`, `HYPERLIQUID_NETWORK=testnet`, and configure a dedicated Hyperliquid **API Wallet** (`HYPERLIQUID_ACCOUNT_ADDRESS`, `HYPERLIQUID_API_WALLET_ADDRESS`, `HYPERLIQUID_API_WALLET_PRIVATE_KEY`) in `.env`. Never use your primary wallet private key.
3. **Live Trading (Disabled by Default):** Requires ALL of:
   - `ENABLE_LIVE_TRADING=true` in `.env`
   - `LIVE_TRADING_OWNER_CONFIRMATION=I_UNDERSTAND_LIVE_RISK`
   - Completion of the paper observation window (`PAPER_MIN_OBSERVATION_DAYS=14`) and minimum sample (`PAPER_MIN_TRADE_SAMPLE=30`)
   - Explicit owner mode switch via authenticated API/Dashboard
   - Kill switch inactive and no active risk lockouts
