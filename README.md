# Telegram Listener & Intelligence Stack

A generic, reusable Telegram monitoring and intelligence stack. One Telegram
user session ingests messages from the channels you choose, forwards them over
authenticated HTTP webhooks, stores and classifies them in a durable pipeline,
and exposes the resulting stories, briefings and search APIs to agents through
an MCP server.

This project is a general-purpose listening and research tool. It is **not** a
financial, investment or advice service and it ships no domain-specific
routing, prompts, sample channels or data. You decide which sources to monitor
and how to group them.

## Components

| Service | Transport | Purpose |
|---|---|---|
| `gateway` | HTTP `127.0.0.1:8003` | Telegram MTProto ingest with one user session, monitored channel management, authenticated REST API and HTTP webhook fan-out. Reconnects with backoff and exposes a real readiness check. |
| `intel-pipeline` | HTTP `127.0.0.1:8005` | Polling ingest, generic grouping and filtering, durable dedup/stories, batched LLM scoring, briefings, retention cleanup and authenticated REST API. |
| `intel-mcp` | stdio | Thin MCP server wrapping the gateway and pipeline APIs for agent workflows: discovery, subscriptions, group suggestions and reading items/briefings. |

The core design, security model and data handling are described in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/SECURITY.md](docs/SECURITY.md) and [docs/DATA.md](docs/DATA.md).

## How it fits together

```
Telegram user session (gateway, 127.0.0.1:8003)
        │  live events + polling fallback
        ├── HTTP webhook fan-out ──► intel-pipeline POST /ingest (authenticated)
        └── /channels, /messages/history (authenticated) ◄── polling ingest
                                                             │
                                                   DuckDB intelligence.db
                                                   dedup/stories → scoring
                                                   → briefings / retention
                                                             │
                                                    intel-pipeline REST
                                                    (127.0.0.1:8005, auth)
                                                             │
                                                     intel-mcp (stdio)
```

The gateway is the only component holding a Telegram user session. The
pipeline can receive messages through authenticated webhooks, polling, or both;
both paths deduplicate on `(source_id, message_hash)`.

## Quick start (Docker Compose)

Prerequisites: Docker with Compose v2, and Telegram API credentials from
https://my.telegram.org (API ID and API hash). Do not use real credentials in
shared files or commits.

```bash
git clone <your-private-repo-url> telegram-listener
cd telegram-listener
cp .env.example .env
# Edit .env:
#   - set TELEGRAM_API_ID / TELEGRAM_API_HASH
#   - generate GATEWAY_API_TOKEN and INTEL_API_TOKEN: openssl rand -hex 32
#   - set OPENROUTER_API_KEY and OPENROUTER_JEV_MODEL
#   - optionally set TELEGRAM_BOT_TOKEN + TELEGRAM_BRIEFING_CHAT_ID
#   - set HOST_UID / HOST_GID if your host user is not 1000:1000
chown -R "${HOST_UID:-1000}:${HOST_GID:-1000}" db services/gateway/data 2>/dev/null || true
docker compose up -d --build
```

Both services bind their host ports to `127.0.0.1` only. Each container
receives only the environment variables listed in `docker-compose.yml` (no
wholesale `env_file`), runs as a non-root user, with a read-only root filesystem,
all capabilities dropped and `no-new-privileges`.

Check health and readiness:

```bash
curl -s http://127.0.0.1:8003/health
curl -sf http://127.0.0.1:8003/health/ready   # 503 until Telegram is connected
curl -s http://127.0.0.1:8005/health
curl -sf http://127.0.0.1:8005/health/ready
```

### One-time Telegram login

The session file lives in `services/gateway/data/sessions/` (gitignored). The
setup endpoints are authenticated like every other sensitive gateway endpoint:

```bash
export GATEWAY_API_TOKEN=<your-gateway-token>
curl -s -X POST http://127.0.0.1:8003/setup/request-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"phone": "<international-phone-number>"}'
# response contains phone_code_hash
curl -s -X POST http://127.0.0.1:8003/setup/verify-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"code": "<login-code>", "phone_code_hash": "<hash>"}'
```

When verification succeeds the supervisor reconnects once and
`/health/ready` starts returning 200. If you leave the session unauthorized the
gateway keeps retrying with backoff and `intel-pipeline` waits for a healthy
gateway.

### Add channels and subscribers

Channels and webhook subscribers are managed through the authenticated gateway
REST API (or `intel-mcp`). `services/gateway/data/config.json` is runtime state
and is gitignored; it is created when you first add something. A minimal
example lives in `services/gateway/data/config.example.json` (empty, because
this repository ships no channel IDs).

```bash
# List dialogs visible to the Telegram session
curl -s "http://127.0.0.1:8003/dialogs?limit=100" \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN"

# Add a channel (the live listener picks it up without a restart)
curl -s -X POST http://127.0.0.1:8003/channels \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"channel_id": <numeric-channel-id>, "name": "Example channel"}'

# Route it to intel-pipeline using an environment placeholder (never a secret)
curl -s -X POST http://127.0.0.1:8003/subscribers \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "channel_id": <numeric-channel-id>,
    "webhook_url": "http://intel-pipeline:8005/ingest",
    "label": "general-example",
    "headers": {"X-Webhook-Token": "${INTEL_API_TOKEN}"}
  }'
```

`GET /subscribers` never returns stored or resolved header values; it only
reports whether headers are configured. Placeholders such as
`${INTEL_API_TOKEN}` are resolved in memory at runtime and are persisted
unchanged, with atomic file replacement.

### Channel grouping, filters and retention

`config/groups.yaml` is the single configuration source for:

- mapping monitored channels to groups/types/filters (with `defaults` for
  channels not listed explicitly),
- briefing group selection,
- the daily retention cleanup schedule and table ages.

The pipeline registers monitored channels from the gateway at startup and keeps
the list in sync on each ingest run, so a fresh deployment is no longer stuck
with zero registered channels. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
for the configuration boundaries and
[services/intel-pipeline/README.md](services/intel-pipeline/README.md) for the
file format. No channel IDs, chat IDs or secrets belong in this repository.

### Intel MCP (optional, host-side)

`services/intel-mcp` is a stdio MCP server. It requires `GATEWAY_API_TOKEN` and
`INTEL_API_TOKEN` (same values as Compose) plus the backend URLs. See
[docs/MCP-SETUP.md](docs/MCP-SETUP.md) and
[services/intel-mcp/README.md](services/intel-mcp/README.md).

## Environment variables

The root [.env.example](.env.example) documents every variable actually used by
Compose and the services:

- **Shared tokens:** `GATEWAY_API_TOKEN`, `INTEL_API_TOKEN`.
- **Gateway:** `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_PHONE`,
  `TELEGRAM_SESSION_NAME`, `POLL_INTERVAL_MINUTES`, `POLL_LOOKBACK`,
  `GATEWAY_MAX_MEDIA_BYTES`.
- **Pipeline:** `OPENROUTER_API_KEY`, `OPENROUTER_JEV_MODEL`,
  `OPENROUTER_DATA_COLLECTION`, `TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_BRIEFING_CHAT_ID`, `INTEL_POLL_MINUTES`,
  `INTEL_SCORE_HOURS_UTC`, `INTEL_MORNING_HOUR_UTC`, `INTEL_EVENING_HOUR_UTC`,
  `INTEL_ALERT_MINUTES`, `LLM_DAILY_BUDGET_USD`, `LLM_SCORE_STOP_USD`,
  `INTEL_DEDUP_LLM_HOURS`, `LLM_RESPONSE_MAX_CHARS`, `GATEWAY_URL`.
- **Host tooling:** `HOST_UID`, `HOST_GID`, `ANTHROPIC_API_KEY`,
  `INTEL_MCP_SUGGEST_MODEL`, `TELEGRAM_INTEL_ROOT`, `INTEL_MCP_HTTP_TIMEOUT`.

Both services validate their required environment variables at startup and fail
fast with a clear error instead of running half-configured.

## Security, privacy and retention at a glance

- Mutating and sensitive endpoints on the gateway, pipeline and MCP are
  fail-closed token authenticated. If a token is missing the API returns 503;
  an invalid token returns 401.
- Host ports are published on `127.0.0.1` only. Use a reverse proxy with TLS if
  you need remote access; do not expose these APIs directly.
- Logs contain metadata and counters, never raw message bodies. Message text is
  not written at INFO level.
- Retention is configured in one place (`config/groups.yaml`) and enforced by a
  scheduled cleanup job for messages, stories, story events, feedback,
  deduplication log, runs, message steps and LLM usage. Cached LLM response
  text is capped and cleared after 24 hours by default.
- Raw channel messages and source metadata are sent to OpenRouter for scoring
  and story matching unless a channel/group disables LLM processing. See
  [docs/DATA.md](docs/DATA.md) for the exact data flow, opt-out and provider
  data-collection setting.
- Back up `db/intelligence.db`, `services/gateway/data/config.json` and session
  files according to [docs/RUNBOOK.md](docs/RUNBOOK.md). Never commit them.

## Tests and CI

Each service has offline tests and pinned runtime dependencies:

```bash
# Gateway
python -m pip install -r services/gateway/requirements.txt pytest
python -m pytest services/gateway/tests -q

# Pipeline
python -m pip install -r services/intel-pipeline/requirements.txt pytest
python -m pytest services/intel-pipeline/tests -q

# MCP
python -m pip install -r services/intel-mcp/requirements.txt pytest
PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q

# Secret and repository hygiene scan
python scripts/secret_scan.py
```

The GitHub Actions workflow (`.github/workflows/ci.yml`) runs the secret scan,
all three test suites, a byte-compile check and `docker compose config -q`.
The pipeline suite includes the original checkpointing, scoring, feedback,
resilience and story-dedup tests plus new auth, retention, config validation
and generic-cleanup tests.

## Repository layout

```
config/groups.yaml              single source: groups, filters, schedule, retention
db/                             DuckDB data directory (runtime database ignored)
docker-compose.yml              gateway + intel-pipeline with hardening
services/gateway/               Telegram ingest + authenticated REST/webhooks
services/intel-pipeline/        durable pipeline, scheduler, REST, retention
services/intel-mcp/             stdio MCP server (host-side)
docs/                           architecture, security, data, runbook, roadmap, setup
scripts/secret_scan.py          secret/hygiene scan used in CI
.github/workflows/ci.yml        tests + compose validation + secret scan
.env.example                    environment template (no real values)
```

## License

MIT — see [LICENSE](LICENSE).
