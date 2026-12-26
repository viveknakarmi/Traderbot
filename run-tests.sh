#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "=== Stage 1: Backend Lint (ruff) ==="
(cd backend && .venv/bin/ruff check app tests)

echo "=== Stage 2: Backend Static Types (mypy) ==="
(cd backend && .venv/bin/mypy app)

echo "=== Stage 3: API Contract Drift Check (OpenAPI -> TS) ==="
backend/.venv/bin/python scripts/sync-api-types.py --check

echo "=== Stage 4: Frontend Strict TypeScript & React Hooks Lint ==="
(cd frontend && npx tsc --noEmit && npm run lint)

echo "=== Stage 5: Backend Pytest & Architecture Invariants ==="
(cd backend && PYTHONPATH=. .venv/bin/pytest -v)

echo "=== Stage 6: Shell Syntax & Security Guards ==="
bash -n start-trading-fund.sh scripts/security-check.sh run-tests.sh
./scripts/security-check.sh

echo "=== Stage 7: Frontend Next.js Production Build ==="
(cd frontend && npm run build)

echo "ALL VERIFICATION STAGES PASSED."
