#!/bin/bash
# Telegram-intel — host-side pipeline runner (optional; Docker Compose is the
# primary runtime). Set PYTHON to select a virtualenv interpreter.
# Usage: ./run_pipeline.sh [ingest|process|hourly|morning|evening|report|alert|cleanup]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PIPELINE_DIR="$SCRIPT_DIR/services/intel-pipeline"
PYTHON="${PYTHON:-python3}"

export PYTHONPATH="$PIPELINE_DIR"
RUNTIME_DIR="${TL_RUNTIME_DIR:-$HOME/.local/state/telegram-listener}"
export DB_PATH="${DB_PATH:-$RUNTIME_DIR/db/intelligence.db}"
export CONFIG_PATH="${CONFIG_PATH:-$RUNTIME_DIR/config/groups.yaml}"

case "${1:-}" in
    ingest)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/ingest.py"
        ;;
    process)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/processor.py"
        ;;
    hourly)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/briefing.py" hourly
        ;;
    morning)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/briefing.py" morning
        ;;
    evening)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/briefing.py" evening
        ;;
    report)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/briefing.py" report
        ;;
    alert)
        cd "$SCRIPT_DIR" && "$PYTHON" "$PIPELINE_DIR/briefing.py" alert
        ;;
    cleanup)
        cd "$SCRIPT_DIR" && "$PYTHON" -c "import retention; print(retention.run_cleanup())"
        ;;
    *)
        echo "Usage: $0 [ingest|process|hourly|morning|evening|report|alert|cleanup]"
        exit 1
        ;;
esac
