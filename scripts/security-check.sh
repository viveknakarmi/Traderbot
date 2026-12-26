#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

WITH_TESTS=false
if [[ "${1:-}" == "--with-tests" ]]; then
  WITH_TESTS=true
fi

PASS=true
ISSUES=()

echo "=== [1/4] Tracked Secret Leak Scan ==="
if git ls-files | grep -E '(^|/)\.env($|\.)' | grep -qv '\.env\.example$'; then
  echo "FAIL: Tracked .env file detected in git!"
  PASS=false
  ISSUES+=("tracked_env_file")
else
  echo "OK: No tracked .env files."
fi

if git grep -nE '(AIza[0-9A-Za-z_-]{20,}|ghp_[0-9A-Za-z]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (RSA |EC )?PRIVATE KEY-----)' -- ':!scripts/security-check.sh' ':!backend/tests/*' >/dev/null 2>&1; then
  echo "FAIL: Potential hardcoded secret found in tracked files!"
  PASS=false
  ISSUES+=("hardcoded_secret_pattern")
else
  echo "OK: No hardcoded secret patterns in tracked files."
fi

echo "=== [2/4] Shell Script Syntax Check ==="
for shfile in "$ROOT_DIR"/*.sh "$ROOT_DIR"/scripts/*.sh; do
  [[ -f "$shfile" ]] || continue
  bash -n "$shfile"
done
echo "OK: All shell scripts pass bash -n."

echo "=== [3/5] Static Risky-Pattern & Guard Check ==="
if grep -rnE '(dangerouslySetInnerHTML|\.innerHTML\s*=|eval\(|new Function\(|verify=False)' "$ROOT_DIR/backend/app" "$ROOT_DIR/frontend/src" >/dev/null 2>&1; then
  echo "FAIL: Risky pattern detected in application source!"
  PASS=false
  ISSUES+=("risky_static_pattern")
else
  echo "OK: No risky static patterns found."
fi

for guard in "get_current_owner" "validate_ticket_independently" "ENABLE_LIVE_TRADING" "SecurityHeadersMiddleware"; do
  if ! grep -rq "$guard" "$ROOT_DIR/backend/app"; then
    echo "FAIL: Critical security guard missing: $guard"
    PASS=false
    ISSUES+=("missing_guard_$guard")
  fi
done
echo "OK: Critical backend security guards intact."

echo "=== [4/5] Frontend Dependency Audit (npm audit) ==="
NPM_AUDIT_OUT="$(cd "$ROOT_DIR/frontend" && npm audit --json 2>/dev/null || true)"
HIGH_CRIT="$(python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); v=d.get("metadata",{}).get("vulnerabilities",{}); print(v.get("high",0)+v.get("critical",0))' <<< "$NPM_AUDIT_OUT" 2>/dev/null || echo 0)"
echo "Frontend high/critical advisories: $HIGH_CRIT"

echo "=== [5/5] Writing security-status.json ==="
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
cat > "$ROOT_DIR/security-status.json" <<EOF
{
  "timestamp": "$TIMESTAMP",
  "passed": $PASS,
  "issues": [$(printf '"%s",' "${ISSUES[@]:-}" | sed 's/,$//' | sed 's/^""$//')]
}
EOF

if [[ "$WITH_TESTS" == "true" ]]; then
  echo "=== Running Full Test Suite (--with-tests) ==="
  "$ROOT_DIR/run-tests.sh"
fi

if [[ "$PASS" != "true" ]]; then
  echo "SECURITY AUDIT FAILED!"
  exit 1
fi
echo "SECURITY AUDIT PASSED."
