<p align="center">
  <img src="docs/assets/banner.png" alt="Telegram Listener — authenticated Telegram ingest, durable pipeline and MCP access" width="100%">
</p>

<h1 align="center">Telegram Listener</h1>

<p align="center"><strong>Authenticated Telegram ingest, a durable pipeline and MCP access for the channels you choose.</strong></p>

<p align="center">
  <a href="https://github.com/Trilokx/telegram-listener/actions/workflows/ci.yml"><img src="https://github.com/Trilokx/telegram-listener/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Trilokx/telegram-listener" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
</p>

<p align="center">
  <a href="#demo">Demo</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="docs/MCP-SETUP.md">MCP setup</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

Following many Telegram channels means switching apps, missing context and
re-reading duplicates. Telegram Listener captures messages from the channels
you select, deduplicates and scores them into stories, and exposes briefings and
search through authenticated REST APIs and an MCP server. It is for operators,
researchers and developers who want a private, self-hosted monitoring stack that
their scripts, assistants or agents can read.

## Why Telegram Listener

Telegram has no built-in way to turn many noisy channels into a deduplicated
feed that other tools can query. Copying messages into a spreadsheet or a chat
bot loses edits, duplicates and history, and exposes credentials along the way.
Telegram Listener keeps one Telegram user session behind a localhost-only
gateway, sends authenticated webhooks to a durable DuckDB pipeline, and lets any
MCP-compatible client read the results without touching your Telegram account.

## Features

- **Authenticated Telegram gateway** — one Telethon user session monitors only
  the channels you add at runtime; new channels take effect without a restart.
- **Two ingest paths** — live webhook fan-out plus a polling fallback, both
  deduplicated on `(source_id, message_hash)`.
- **Durable processing** — checkpointed `ingest → dedup → score` steps in DuckDB
  let restarts resume without repeating paid LLM calls.
- **Generic grouping and filters** — map channels to groups and filter by
  required or banned keywords, minimum length and per-channel LLM opt-out.
- **Batched LLM scoring and briefings** — configurable OpenRouter model with
  daily budget caps, story folding, morning/evening briefings and
  HIGH-confidence Telegram alerts.
- **Retention controls** — one `retention` block in `config/groups.yaml` drives a
  scheduled cleanup job for messages, stories, feedback, runs and cached LLM
  response text.
- **Fail-closed security** — bearer-token authentication on sensitive endpoints,
  redacted subscriber headers, localhost-only ports and hardened containers.
- **MCP server** — a stdio server exposing 14 tools for discovery, subscription
  management, group suggestions, signals and briefing drafts.

## Demo

<p align="center">
  <img src="docs/assets/workflow.png" alt="Illustrative workflow: MTProto gateway, authenticated ingest, pipeline, retention and MCP server with fictional payloads" width="820">
</p>

*Illustrative diagram — not a product screenshot. Example payloads and values
are fictional.*

<p align="center">
  <img src="docs/assets/demo.gif" alt="Animated illustration stepping through the Telegram Listener workflow from gateway ingest to retention and MCP briefing" width="760">
</p>

The animation steps through the same illustrative workflow: the gateway
receives a channel event, forwards an authenticated webhook, the pipeline
deduplicates and scores it, retention ages old data, and the MCP server returns
a briefing draft. *Demo data is fictional; this is an illustrative animation,
not a recording of the running product.*

## Quick start

**Prerequisites:** Docker with Compose v2, a Telegram API ID and API hash from
<https://my.telegram.org> (a Telegram user account is required for the one-time
login), and an OpenRouter API key plus a model ID for scoring. Optional:
Python 3.11+ on the host for the MCP server and tests, and a Telegram bot token
for briefing delivery.

```bash
git clone https://github.com/Trilokx/telegram-listener.git
cd telegram-listener
cp .env.example .env
# Edit .env: set TELEGRAM_API_ID, TELEGRAM_API_HASH, OPENROUTER_API_KEY,
# OPENROUTER_JEV_MODEL and generated GATEWAY_API_TOKEN / INTEL_API_TOKEN values.
# If your host user is not 1000:1000, set HOST_UID / HOST_GID in .env.
./scripts/init_runtime.sh --new-database   # first install only
docker compose up -d --build
```

Generate the two service tokens with `openssl rand -hex 32`; use distinct
values. Complete the [one-time Telegram login](#one-time-telegram-login) after
the gateway starts. Both services publish only on `127.0.0.1`.

Runtime data (database, gateway config, Telegram session and the live
`groups.yaml`) lives outside the checkout in `~/.local/state/telegram-listener`,
so removing or re-cloning the repository does not destroy it. Override with
`TL_RUNTIME_DIR`. Compose refuses to start if the directory is missing. The
pipeline creates an empty database only after `--new-database`; if a database
goes missing later, `/health` stays `503` until you restore it.

Expected output once the gateway is connected:

```text
$ curl -s http://127.0.0.1:8003/health
{"status":"ok","connected":true}
$ curl -sf http://127.0.0.1:8003/health/ready
{"ready":true,"connected":true}
$ curl -s http://127.0.0.1:8005/health
{"status":"ok","schedules":{"poll_minutes":5,"score_hours_utc":[6,18],"alert_minutes":15,"morning_hour_utc":6,"evening_hour_utc":18}}
$ curl -sf http://127.0.0.1:8005/health/ready
{"status":"ready"}
```

`/health` on either service returns `503` when its config (or, for the
pipeline, the database) is missing or unreadable.
`/health/ready` on the gateway returns `503` until Telegram is connected and
authorized; Compose starts the pipeline only after the gateway is healthy.
Time to first result: about 5–10 minutes after the required credentials are
available (first image build plus the one-time Telegram login).

### One-time Telegram login

The gateway keeps its Telethon session in `~/.local/state/telegram-listener/gateway/sessions/`. Setup endpoints are authenticated like every other sensitive
gateway endpoint. Load your `.env` into the shell first:

```bash
set -a && . ./.env && set +a
curl -s -X POST http://127.0.0.1:8003/setup/request-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"phone\": \"$TELEGRAM_PHONE\"}"
# The response contains phone_code_hash. Set LOGIN_CODE and PHONE_CODE_HASH
# from the Telegram code and the response, then verify the login:
curl -s -X POST http://127.0.0.1:8003/setup/verify-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"code\": \"$LOGIN_CODE\", \"phone_code_hash\": \"$PHONE_CODE_HASH\"}"
```

If your account has two-step verification enabled, resend the verify request
with a `password` field. When verification succeeds the supervisor reconnects
once and `/health/ready` starts returning `200`. If the session stays
unauthorized, the gateway keeps retrying with backoff and the pipeline waits for
a healthy gateway.

### Add channels and subscribers

Channels and webhook subscribers are managed through the authenticated gateway
REST API or the MCP server. `~/.local/state/telegram-listener/gateway/config.json` is runtime state;
`scripts/init_runtime.sh` creates it empty.
`services/gateway/data/config.example.json` shows the empty structure.

```bash
set -a && . ./.env && set +a

# List dialogs visible to the Telegram session and note a numeric channel ID.
curl -s "http://127.0.0.1:8003/dialogs?limit=100" \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN"

# Add a channel (the live listener picks it up without a restart).
export CHANNEL_ID=1234567890   # replace with the numeric ID from /dialogs
curl -s -X POST http://127.0.0.1:8003/channels \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"channel_id\": $CHANNEL_ID, \"name\": \"Example channel\"}"

# Route it to intel-pipeline using an environment placeholder (never a secret).
curl -s -X POST http://127.0.0.1:8003/subscribers \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{
    \"channel_id\": $CHANNEL_ID,
    \"webhook_url\": \"http://intel-pipeline:8005/ingest\",
    \"label\": \"general-example\",
    \"headers\": {\"X-Webhook-Token\": \"\${INTEL_API_TOKEN}\"}
  }"
```

`GET /subscribers` never returns stored or resolved header values; it reports
only whether headers are configured. Placeholders such as `${INTEL_API_TOKEN}`
are resolved in memory at runtime and persisted unchanged with atomic file
replacement.

### Channel grouping, filters and retention

`~/.local/state/telegram-listener/config/groups.yaml` (seeded from the
repository template `config/groups.yaml`) is the single configuration source for:

- mapping monitored channels to groups, types and filters (with `defaults` for
  channels not listed explicitly),
- briefing group selection,
- the daily retention cleanup schedule and table ages.

The pipeline registers monitored channels from the gateway at startup and
refreshes that list on each ingest run. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the configuration boundaries
and [services/intel-pipeline/README.md](services/intel-pipeline/README.md) for
the file format. Keep channel IDs, chat IDs and secrets out of the repository.

### Intel MCP (optional, host-side)

`services/intel-mcp` is a stdio MCP server compatible with any MCP client. It
requires `GATEWAY_API_TOKEN` and `INTEL_API_TOKEN` (the same values as Compose)
plus the backend URLs. See [docs/MCP-SETUP.md](docs/MCP-SETUP.md),
[docs/AGENT-SETUP.md](docs/AGENT-SETUP.md) and
[services/intel-mcp/README.md](services/intel-mcp/README.md).

## How it works

```mermaid
flowchart LR
  TG[Telegram channels] --> GW[Gateway: MTProto user session]
  GW -->|authenticated webhook or polling| PIPE[Intel pipeline: DuckDB, dedup, stories]
  PIPE --> LLM[OpenRouter: optional scoring and matching]
  PIPE --> RET[Retention cleanup]
  PIPE --> BOT[Telegram Bot API: briefings and alerts]
  PIPE -->|authenticated REST| MCP[intel-mcp stdio server]
  MCP --> CLIENT[Agent or script]
```

The **gateway** is the only component that holds a Telegram user session. It
monitors configured channels and forwards messages over authenticated webhooks;
the **intel-pipeline** can also poll the gateway, stores messages in DuckDB,
folds duplicates into stories, scores them through the configured LLM model and
produces briefings. The **intel-mcp** server wraps the gateway and pipeline REST
APIs for agent workflows. Both ingest paths deduplicate on
`(source_id, message_hash)`. For depth, see
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Configuration

Copy [.env.example](.env.example) to `.env` and adjust the values. Every
variable read by Compose and the services is listed there; containers receive
only the variables named in [docker-compose.yml](docker-compose.yml).

| Variable | Required | Default | Description |
|---|---|---|---|
| `GATEWAY_API_TOKEN` | yes | — | Bearer token for gateway REST API calls; generate with `openssl rand -hex 32`. |
| `INTEL_API_TOKEN` | yes | — | Bearer token for pipeline REST and `/ingest`; also resolves the gateway subscriber placeholder. |
| `TELEGRAM_API_ID` | yes | — | Telegram API ID from <https://my.telegram.org>. |
| `TELEGRAM_API_HASH` | yes | — | Telegram API hash from <https://my.telegram.org>. |
| `TELEGRAM_PHONE` | no | empty | Default phone number for the authenticated setup endpoints. |
| `TELEGRAM_SESSION_NAME` | no | `telegram_listener` | Telethon session file name under `SESSION_DIR`. |
| `POLL_INTERVAL_MINUTES` | no | `10` | Gateway polling fallback interval in minutes. |
| `POLL_LOOKBACK` | no | `30` | Messages fetched per channel on each poll. |
| `GATEWAY_MAX_MEDIA_BYTES` | no | `5242880` | Maximum media payload forwarded to subscribers. |
| `TL_RUNTIME_DIR` | no | `~/.local/state/telegram-listener` | Host directory holding config, database and session. |
| `HOST_UID` / `HOST_GID` | no | `1000` / `1000` | Host UID/GID for bind mounts and container processes. |
| `INTEL_LLM_ENABLED` | no | `false` | Switches the paid OpenRouter model on; off by default. |
| `OPENROUTER_API_KEY` | if enabled | — | OpenRouter API key for scoring and story matching. |
| `OPENROUTER_JEV_MODEL` | if enabled | — | OpenRouter model ID used for scoring and story matching. |
| `OPENROUTER_DATA_COLLECTION` | no | `deny` in Compose | Provider data-collection preference: `deny`, `allow` or empty. |
| `TELEGRAM_BOT_TOKEN` | together | empty | Bot token for briefings and alerts; configure with the chat ID or leave both empty. |
| `TELEGRAM_BRIEFING_CHAT_ID` | together | empty | Chat that receives briefings and HIGH-confidence alerts. |
| `GATEWAY_URL` | no | `http://localhost:8003` (Compose: `http://gateway:8003`) | Gateway base URL read by the pipeline and MCP server. |
| `INTEL_POLL_MINUTES` | no | `5` | Pipeline ingest interval in minutes. |
| `INTEL_SCORE_HOURS_UTC` | no | `6,18` | One or two UTC hours for scoring runs. |
| `INTEL_MORNING_HOUR_UTC` | no | `6` | UTC hour for the morning briefing. |
| `INTEL_EVENING_HOUR_UTC` | no | `18` | UTC hour for the evening briefing. |
| `INTEL_ALERT_MINUTES` | no | `15` | HIGH-confidence alert scan interval in minutes. |
| `LLM_DAILY_BUDGET_USD` | no | `0.05` | Daily LLM budget in USD. |
| `LLM_SCORE_STOP_USD` | no | `0.045` | Scoring stops before reaching this daily spend. |
| `INTEL_DEDUP_LLM_HOURS` | no | `48` | Items older than this skip LLM same-story matching. |
| `LLM_RESPONSE_MAX_CHARS` | no | `8000` | Maximum cached `llm_usage.response_text` length. |
| `CONFIG_PATH` | no | gateway `/app/data/config.json`; pipeline `<repo>/config/groups.yaml` | Runtime config path (Compose sets container paths). |
| `DB_PATH` | no | `<repo>/db/intelligence.db` | DuckDB database path (Compose sets `/app/db/intelligence.db`). |
| `SESSION_DIR` | no | `/app/data/sessions` | Gateway Telethon session directory. |
| `INTEL_PIPELINE_URL` | no | `http://localhost:8005` | Pipeline base URL for the host-side MCP server. |
| `INTEL_MCP_SUGGEST_MODEL` | no | `claude-haiku-4-5-20251001` | Model used for the optional LLM-backed `suggest_group` tool. |
| `ANTHROPIC_API_KEY` | no | empty | Optional host key enabling LLM-backed `suggest_group`; otherwise a local heuristic is used. |
| `TELEGRAM_INTEL_ROOT` | no | repository root | Directory containing `config/groups.yaml` for the MCP server. |
| `INTEL_MCP_HTTP_TIMEOUT` | no | `10` | HTTP timeout in seconds for the MCP server. |

Both services validate their required environment variables at startup and
fail fast with a clear error instead of running half-configured. See
[services/intel-pipeline/.env.example](services/intel-pipeline/.env.example)
for host-run pipeline defaults.

## News hub

Optionally, the pipeline turns everything it reads into one reading place: a
private Telegram group with a topic per subject, one message per story and a
short daily newsletter. It runs without a paid model. See
[docs/NEWS-HUB.md](docs/NEWS-HUB.md).

## Usage

Trigger a pipeline step or query results through the authenticated REST APIs:

```bash
set -a && . ./.env && set +a

# Trigger an immediate poll (ingest, classify, morning, evening, alert, cleanup).
curl -s -X POST http://127.0.0.1:8005/run/ingest \
  -H "Authorization: Bearer $INTEL_API_TOKEN"

# Read pipeline statistics and ranked signals for a group.
curl -s http://127.0.0.1:8005/stats -H "Authorization: Bearer $INTEL_API_TOKEN"
curl -s "http://127.0.0.1:8005/signals?group=research&since_hours=24" \
  -H "Authorization: Bearer $INTEL_API_TOKEN"

# Read a briefing preview.
curl -s "http://127.0.0.1:8005/briefing/research?hours=24" \
  -H "Authorization: Bearer $INTEL_API_TOKEN"
```

From an MCP client, a typical session calls `list_groups()`, `list_dialogs()`,
`suggest_group(channel_id)`, `subscribe(channel_ids=[...], group="research")`,
then `signals(group="research")` or `briefing_draft(group="research")`. See
[docs/MCP-SETUP.md](docs/MCP-SETUP.md) for client configuration and
[docs/AGENT-PROMPT.md](docs/AGENT-PROMPT.md) for a portable agent prompt.

## Testing & quality

Each service has an offline test suite with mocked Telegram and LLM calls:

```bash
python -m pip install -r services/gateway/requirements.txt pytest
python -m pytest services/gateway/tests -q

python -m pip install -r services/intel-pipeline/requirements.txt pytest
python -m pytest services/intel-pipeline/tests -q

python -m pip install -r services/intel-mcp/requirements.txt pytest
PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q

ruff check services scripts
python scripts/secret_scan.py
```

The GitHub Actions workflow
([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the secret and
repository hygiene scan, `ruff` lint, all three test suites, a byte-compile
check, `docker compose config -q` and a container image build on every push to
`main` and pull request.

## Security & privacy

- All mutating and sensitive gateway, pipeline and MCP endpoints are fail-closed
  token authenticated: a missing server-side token returns `503`, and a missing
  or invalid supplied token returns `401`.
- Host ports bind to `127.0.0.1` only. Put the services behind an authenticated
  TLS reverse proxy if you need remote access; never expose them directly.
- Subscriber header placeholders stay unresolved on disk, resolved values remain
  in memory only, and `GET /subscribers` redacts headers.
- Logs contain metadata and counters, never raw message bodies, session
  credentials, resolved headers or full webhook URLs.
- Raw message text and source metadata are sent to OpenRouter for scoring and
  story matching unless `llm_enabled: false` disables LLM processing for that
  channel or group. The optional `suggest_group` MCP tool sends short message
  samples to Anthropic only when `ANTHROPIC_API_KEY` is configured. See
  [docs/DATA.md](docs/DATA.md) for exact fields and opt-outs.
- Retention is configured once in `config/groups.yaml` and enforced by a daily
  cleanup job for messages, stories, story events, feedback, deduplication log,
  runs, message steps and LLM usage. Cached LLM response text is capped and
  cleared after 24 hours by default.
- Back up `db/intelligence.db`, `gateway/config.json`, `config/groups.yaml` and
  session files from the runtime directory, encrypted according to [docs/RUNBOOK.md](docs/RUNBOOK.md); never commit
  them.
- Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

For the full model, rotation checklist and endpoint matrix, see
[docs/SECURITY.md](docs/SECURITY.md).

## Limitations

- Webhook fan-out has no persistent outbox, automatic retry/backoff or payload
  signing; a failed delivery is counted and logged, then dropped.
- Alert and briefing delivery has no durable sent-tracking across scheduler
  restarts; alerts scan a rolling window and may repeat after a restart.
- The gateway's seen-message cache is in memory; after a restart the polling
  fallback covers recent gaps but is not a durable per-subscriber idempotency
  key.
- Pipeline scheduling and manual `POST /run/*` triggers do not share a lock or
  connection pool; avoid concurrent host-side writes to the same DuckDB file.
- There is no built-in TLS termination, rate limiting or CORS/CSRF policy; the
  stack is designed for localhost or a trusted local network behind a proxy.
- LLM scoring and same-story matching require OpenRouter; without a configured
  model or key the services fail startup validation rather than running
  partially.

See [docs/ROADMAP.md](docs/ROADMAP.md) for planned hardening work.

## Roadmap

Planned work is tracked in [docs/ROADMAP.md](docs/ROADMAP.md):

- Persistent webhook outbox, retry with backoff, optional payload signing and
  per-subscriber circuit breaking.
- Durable alert/briefing idempotence and persistent deduplication keys.
- Pipeline concurrency coordination with a lock/queue and DuckDB connection
  handling across threads.
- Rate limiting for `/ingest`, setup endpoints and LLM triggers, plus an
  example TLS reverse-proxy configuration.
- Structured logs, metrics, alerts and scheduled backups.

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for ground
rules, pull-request steps and code style, and
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for local setup and common tasks.

## License & credits

Telegram Listener is released under the [MIT License](LICENSE).

Third-party components and assets are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and
[docs/assets/README.md](docs/assets/README.md). All visuals in `docs/assets/`
are illustrative and use fictional demo data.

All product names, logos and brands are property of their respective owners.
Use of these names, logos and brands does not imply endorsement.
