#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="$ROOT_DIR/backups"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%d_%H%M%S)"

mkdir -p "$BACKUP_DIR"

# Load DATABASE_URL from backend/.env if present
DB_URL=""
if [[ -f "$ROOT_DIR/backend/.env" ]]; then
  DB_URL="$(grep -E '^DATABASE_URL=' "$ROOT_DIR/backend/.env" | head -n 1 | cut -d= -f2- || true)"
fi

if [[ "$DB_URL" == postgresql* ]]; then
  OUT_FILE="$BACKUP_DIR/trading_fund_pg_${TIMESTAMP}.sql.gz"
  PG_URL="${DB_URL/postgresql+psycopg:/postgresql:}"
  echo "Backing up PostgreSQL database to $OUT_FILE ..."
  pg_dump "$PG_URL" | gzip > "$OUT_FILE"
else
  SQLITE_FILE="$ROOT_DIR/backend/trading_fund.db"
  if [[ ! -f "$SQLITE_FILE" ]]; then
    echo "ERROR: SQLite database not found at $SQLITE_FILE"
    exit 1
  fi
  OUT_FILE="$BACKUP_DIR/trading_fund_sqlite_${TIMESTAMP}.db.gz"
  TMP_COPY="$BACKUP_DIR/.tmp_${TIMESTAMP}.db"
  echo "Backing up SQLite database (online consistent snapshot) to $OUT_FILE ..."
  "$ROOT_DIR/backend/.venv/bin/python" -c "
import sqlite3
src = sqlite3.connect('$SQLITE_FILE')
dst = sqlite3.connect('$TMP_COPY')
with dst:
    src.backup(dst)
dst.close()
src.close()
"
  gzip -c "$TMP_COPY" > "$OUT_FILE"
  rm -f "$TMP_COPY"

  # Verify backup by decompressing to a temporary file and running PRAGMA integrity_check + core row counts
  VERIFY_DB="/tmp/verify_backup_${TIMESTAMP}.db"
  trap 'rm -f "$VERIFY_DB"' EXIT
  echo "Verifying SQLite backup restore & integrity at $VERIFY_DB ..."
  gzip -dc "$OUT_FILE" > "$VERIFY_DB"
  "$ROOT_DIR/backend/.venv/bin/python" -c "
import sqlite3, sys
conn = sqlite3.connect('$VERIFY_DB')
cur = conn.cursor()
check = cur.execute('PRAGMA integrity_check;').fetchall()
if check != [('ok',)]:
    print(f'ERROR: PRAGMA integrity_check failed: {check}', file=sys.stderr)
    sys.exit(1)
print('PRAGMA integrity_check: ok')
for tbl in ('trade_proposals', 'orders', 'positions', 'account_states', 'candles', 'market_snapshots'):
    cnt = cur.execute(f'SELECT COUNT(*) FROM {tbl}').fetchone()[0]
    print(f'  {tbl}: {cnt} rows')
conn.close()
"
  rm -f "$VERIFY_DB"
  trap - EXIT
fi

chmod 600 "$OUT_FILE"
echo "Backup created: $OUT_FILE ($(du -h "$OUT_FILE" | awk '{print $1}'))"

# Prune backups older than retention window
find "$BACKUP_DIR" -name "trading_fund_*.gz" -type f -mtime +"$RETENTION_DAYS" -delete 2>/dev/null || true
echo "Retention cleanup complete (keeping last ${RETENTION_DAYS} days)."
