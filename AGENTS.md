# Agent Verification Rule

This codebase is self-governing via deterministic checks. Do not rely on prose memory — let the compiler, type checker, contract check, and invariant tests verify your work.

## Single Verification Command
Before finishing any change, run and pass:

```bash
./run-tests.sh
```

It enforces (fastest-fail first):
1. `ruff` lint (`backend/app`, `backend/tests`)
2. `mypy` static types (`backend/app`)
3. OpenAPI → TypeScript contract sync (`scripts/sync-api-types.py --check`)
4. Strict TypeScript & React Hooks ESLint (`frontend/tsconfig.json`, `tsc --noEmit`, `npm run lint`)
5. `pytest` including architectural & security invariants (`backend/tests/test_architecture_invariants.py`)
6. Security & shell checks (`scripts/security-check.sh`)
7. Next.js production build

## When Changing Backend API Schemas
Edit Pydantic models in `backend/app/schemas/` and regenerate frontend types:

```bash
backend/.venv/bin/python scripts/sync-api-types.py
```

## Non-Negotiable Rules
- Never weaken `pyproject.toml`, `tsconfig.json`, or `test_architecture_invariants.py` to make a check pass.
- Put new API request/response models in `backend/app/schemas/api.py` and execution contracts in `backend/app/schemas/trading.py`.
