#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
USE_TUNNEL=false
if [[ "${1:-}" == "--tunnel" ]]; then
  USE_TUNNEL=true
fi

BACKEND_PID=""
FRONTEND_PID=""
TUNNEL_PID=""

cleanup() {
  echo ""
  echo "Shutting down AI Multi-Agent Personal Trading Fund..."
  [[ -n "$TUNNEL_PID" ]] && kill "$TUNNEL_PID" 2>/dev/null || true
  [[ -n "$FRONTEND_PID" ]] && kill "$FRONTEND_PID" 2>/dev/null || true
  [[ -n "$BACKEND_PID" ]] && kill "$BACKEND_PID" 2>/dev/null || true
  wait 2>/dev/null || true
  echo "Shutdown complete."
}
trap cleanup INT TERM EXIT

# Kill stale processes on ports 8000 / 3000
fuser -k 8000/tcp 2>/dev/null || true
fuser -k 3000/tcp 2>/dev/null || true

echo "[1/3] Running database migrations..."
(cd "$ROOT_DIR/backend" && .venv/bin/alembic upgrade head >/dev/null)

echo "[2/3] Starting FastAPI backend on http://127.0.0.1:8000 ..."
(cd "$ROOT_DIR/backend" && PYTHONPATH=. .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000) &
BACKEND_PID=$!

echo "[3/3] Starting Next.js dashboard on http://127.0.0.1:3000 ..."
(cd "$ROOT_DIR/frontend" && npm run start -- -H 0.0.0.0 -p 3000) &
FRONTEND_PID=$!

TUNNEL_URL=""
if [[ "$USE_TUNNEL" == "true" ]]; then
  CF_BIN="$(command -v cloudflared || echo "$HOME/.local/bin/cloudflared")"
  if [[ -x "$CF_BIN" ]]; then
    rm -f /tmp/trading-fund-tunnel.log
    echo "Starting Cloudflare Quick Tunnel (IPv4 + HTTP/2)..."
    "$CF_BIN" tunnel --edge-ip-version 4 --protocol http2 --url http://localhost:3000 > /tmp/trading-fund-tunnel.log 2>&1 &
    TUNNEL_PID=$!
    for _ in $(seq 1 15); do
      TUNNEL_URL="$(grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' /tmp/trading-fund-tunnel.log | head -n 1 || true)"
      [[ -n "$TUNNEL_URL" ]] && break
      sleep 1
    done
  else
    echo "WARNING: cloudflared not found. Skipping tunnel."
  fi
fi

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || echo '127.0.0.1')"
echo ""
echo "=========================================================="
echo "  AI MULTI-AGENT PERSONAL TRADING FUND — RUNNING (PAPER)"
echo "=========================================================="
echo "  Local Dashboard : http://localhost:3000"
echo "  LAN Dashboard   : http://${LAN_IP}:3000"
echo "  Backend API Docs: http://localhost:8000/docs"
[[ -n "$TUNNEL_URL" ]] && echo "  Cloudflare URL  : ${TUNNEL_URL}"
echo "  Press Ctrl+C to stop all services cleanly."
echo "=========================================================="

wait
