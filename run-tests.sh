#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "=== Stage 1: Python Syntax Check ==="
find backend/app -name "*.py" -exec backend/.venv/bin/python -m py_compile {} +
echo "OK: Python syntax clean."

echo "=== Stage 2: Backend Pytest Suite ==="
(cd backend && PYTHONPATH=. .venv/bin/pytest -v)

echo "=== Stage 3: Frontend Next.js Production Build ==="
(cd frontend && npm run build)

echo "=== Stage 4: Shell Script Syntax Check ==="
bash -n start-trading-fund.sh scripts/security-check.sh run-tests.sh
echo "ALL TEST STAGES PASSED."
