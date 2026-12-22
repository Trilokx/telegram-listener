#!/bin/bash
# Telegram-intel — quick local status summary.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON="${PYTHON:-python3}"

echo "=== Telegram-intel status ==="
echo ""

echo "1. Containers:"
docker compose ps 2>/dev/null | tail -n +2 || true
echo ""

echo "2. Database snapshot:"
"$PYTHON" - "${TL_RUNTIME_DIR:-$HOME/.local/state/telegram-listener}/db/intelligence.db" <<'PY'
import pathlib
import sys

db = pathlib.Path(sys.argv[1])
if not db.exists():
    print("   (no runtime database yet — run the pipeline first)")
    raise SystemExit(0)
try:
    import duckdb
except ImportError:
    print("   (duckdb not installed for this interpreter)")
    raise SystemExit(0)
conn = duckdb.connect(str(db), read_only=True)
try:
    total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    processed = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE processed = TRUE"
    ).fetchone()[0]
    by_group = conn.execute(
        "SELECT group_name, COUNT(*) FROM messages GROUP BY group_name"
    ).fetchall()
finally:
    conn.close()
print(f"   total={total} | pending={total - processed}")
for group, count in by_group:
    print(f"   - {group}: {count}")
PY

echo ""
echo "Run pipeline:    ./run_pipeline.sh process"
echo "Send briefing:   ./run_pipeline.sh morning"
