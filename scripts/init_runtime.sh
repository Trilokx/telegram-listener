#!/bin/sh
# Create the runtime directory used by docker-compose. Never overwrites files.
# Pass --new-database on a first install only: it allows the pipeline to create
# an empty database once. Never use it to "fix" a missing database.
set -eu
umask 077

new_database=
case "${1:-}" in
    "") ;;
    --new-database) new_database=1 ;;
    *) echo "Usage: $0 [--new-database]" >&2; exit 2 ;;
esac

repo="$(cd "$(dirname "$0")/.." && pwd)"
runtime="${TL_RUNTIME_DIR:-$HOME/.local/state/telegram-listener}"

mkdir -p "$runtime/config" "$runtime/db" "$runtime/gateway/sessions"
[ -e "$runtime/config/groups.yaml" ] || cp "$repo/config/groups.yaml" "$runtime/config/groups.yaml"
[ -e "$runtime/gateway/config.json" ] ||
    cp "$repo/services/gateway/data/config.example.json" "$runtime/gateway/config.json"
if [ -n "$new_database" ]; then
    if [ -e "$runtime/db/intelligence.db" ]; then
        echo "A database already exists; --new-database is not needed" >&2
        exit 1
    fi
    : > "$runtime/db/.init-new-database"
fi

echo "Runtime directory ready: $runtime"
