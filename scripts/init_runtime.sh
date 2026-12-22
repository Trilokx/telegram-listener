#!/bin/sh
# Create the runtime directory used by docker-compose. Never overwrites files.
set -eu
umask 077

repo="$(cd "$(dirname "$0")/.." && pwd)"
runtime="${TL_RUNTIME_DIR:-$HOME/.local/state/telegram-listener}"

mkdir -p "$runtime/config" "$runtime/db" "$runtime/gateway/sessions"
[ -e "$runtime/config/groups.yaml" ] || cp "$repo/config/groups.yaml" "$runtime/config/groups.yaml"
[ -e "$runtime/gateway/config.json" ] ||
    cp "$repo/services/gateway/data/config.example.json" "$runtime/gateway/config.json"

echo "Runtime directory ready: $runtime"
