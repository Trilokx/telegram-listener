# Architecture

Telegram Listener is a generic, self-hosted stack with three small services:

1. **`gateway`** (FastAPI + Telethon, port 8003 bound to `127.0.0.1`) owns one
   Telegram user session. It monitors the channels configured at runtime,
   forwards new and edited messages to HTTP subscribers, and exposes an
   authenticated REST API for discovery and management.
2. **`intel-pipeline`** (FastAPI + APScheduler + DuckDB, port 8005 bound to
   `127.0.0.1`) pulls or receives messages, stores them, groups them into
   stories, scores them with a configurable LLM through OpenRouter, produces
   briefings and enforces retention.
3. **`intel-mcp`** (stdio) is a thin MCP wrapper around the authenticated REST
   APIs of the gateway and pipeline. It reads `config/groups.yaml` for group
   names and channel mappings.

`<runtime>` is `TL_RUNTIME_DIR`, by default `~/.local/state/telegram-listener`. The
`config/groups.yaml` in the repository is only the template.

## Overview

```mermaid
flowchart LR
  user([Operator or agent]) -->|authenticated REST| gw[Gateway: FastAPI + Telethon]
  tg([Telegram channels]) --> gw
  gw -->|authenticated webhook| pipe[Intel pipeline: FastAPI + DuckDB]
  gw -->|polling fallback| pipe
  pipe -->|optional scoring and story matching| or[OpenRouter]
  pipe -->|briefing and alert delivery| bot[Telegram Bot API]
  pipe --> db[(DuckDB intelligence.db)]
  pipe --> ret[Retention cleanup job]
  mcp[intel-mcp stdio] -->|authenticated REST| gw
  mcp -->|authenticated REST| pipe
  agent([MCP client]) --> mcp
  cfg[config/groups.yaml] --> pipe
  cfg --> mcp
```

## Component responsibilities

### Gateway (`services/gateway`)

- **Telegram session:** one Telethon user session stored under
  `<runtime>/gateway/sessions/`. Session credentials come from
  `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`.
- **Connection supervisor:** a single background task owns the connection
  lifecycle. On startup and after any disconnect it retries with exponential
  backoff (2s base, 300s cap). A watchdog checks the Telethon connection and
  listener task every 30 seconds, sets `connected=False` on loss, cancels old
  tasks and reconnects. The listener and polling tasks are started at most once
  per live connection, so reconnect or re-login cannot register duplicate
  handlers or tasks.
- **Readiness:** `GET /health` is liveness and returns 503 when config or
  database is missing or unreadable. `GET /health/ready` returns 200
  only while Telegram is connected and 503 otherwise. Both Dockerfile and
  Compose healthchecks use `/health/ready`; the pipeline waits for a healthy
  gateway.
- **Listener and polling:** Telethon handlers are registered once per connection
  without a static chat filter; they check the live runtime channel map, so a
  channel added through the REST API starts being delivered without a gateway
  restart. Polling fallback runs every `POLL_INTERVAL_MINUTES` and replays
  unseen messages using the same dedup cache. Edits are not discarded by the
  seen cache.
- **Fan-out:** messages are posted asynchronously to subscribers for the
  matching channel with a 10 second timeout. Headers are copied (never mutated
  in place), media larger than `GATEWAY_MAX_MEDIA_BYTES` is skipped, and logs
  contain subscriber labels and counters, never message bodies or webhook URLs.
- **Config persistence:** `load_config()` reads the raw JSON into `raw_config`
  and builds a runtime view with `${VAR}` placeholders resolved. Mutations
  update the raw model only, persist atomically (temp file in the same
  directory, `fsync`, `os.replace`) and refresh the runtime view. Resolved
  values can never be written back to disk. `GET /subscribers` returns
  `headers_configured` instead of stored or resolved headers.
- **Authentication:** every endpoint except `/health` and `/health/ready`
  requires `Authorization: Bearer <GATEWAY_API_TOKEN>` or `X-API-Token`.
  Missing token configuration returns 503 (fail-closed); missing or wrong
  tokens return 401. This includes setup, channels, subscribers, messages,
  recent messages and dialogs.

### Intel pipeline (`services/intel-pipeline`)

Modules:

- `schema.py` — additive DuckDB migrations (messages, stories, story_events,
  feedback, source_weights, llm_usage, dedup_log, runs, message_steps,
  channels, briefings).
- `ingest.py` — syncs monitored channels from the gateway's authenticated
  `GET /channels` into DuckDB, resolves group/type/filter metadata from
  `config/groups.yaml` (with `defaults` fallback), and polls
  `GET /messages/history`. Applied filters are generic: `keywords_banned`,
  `keywords_required`, `min_length`, `llm_enabled`.
- `processor.py` — durable dedup and story folding plus batched Hype/Facts/Signal
  scoring. Story identity is generic: hashtags (`#Topic`) or explicit
  references (`Ref: ...`) form canonical story keys; otherwise recent candidates
  may be matched through the configured LLM. Responses are cached for idempotent
  replay with a bounded size. Auth, 429, 4xx and timeout handling is isolated
  per batch, and malformed LLM JSON cannot poison later batches. A channel or
  group with `llm_enabled: false` is excluded from LLM calls.
- `durable.py` — checkpointed `ingest → dedup → score` workflow with `runs` and
  `message_steps` so restarts resume without repeating committed work.
- `briefing.py` — generic group briefings, morning/evening delivery and
  HIGH-confidence alerts via the Telegram Bot API. Delivery is visible in logs
  (no message content) and a missing bot token is reported instead of silently
  succeeding.
- `retention.py` — reads the single `retention` block from `config/groups.yaml`
  and deletes aged rows in dependency order while clearing old LLM response
  text.
- `runtime_config.py` — validates required environment variables, ranges,
  Telegram delivery pairing and the retention block at startup.
- `scheduler.py` — APScheduler jobs: ingest interval, score cron hours, alert
  interval, morning/evening cron, and daily retention cleanup at
  `retention.cleanup_hour_utc`. Startup validates configuration, initialises
  the schema, registers channels from the gateway **before** polling jobs run,
  and starts the scheduler. Every channel sync or ingest failure is logged and
  does not crash the scheduler.

#### Pipeline API and authentication

`INTEL_API_TOKEN` protects all endpoints except `/health` and `/health/ready`:

- `POST /ingest` accepts `X-Webhook-Token` or a Bearer token, uses the same
  group/default mapping as polling, applies generic filters, and skips
  duplicate `(source_id, message_hash)` pairs.
- `GET /stats`, `/signals`, `/stories`, `/briefing/{group}`, `POST /feedback`
  and `POST /run/{step}` require a Bearer token or `X-Webhook-Token`.
- `/health` and `/health/ready` check the config file and the DuckDB schema and
  return 503 on failure.

`GET /signals` filters by `group` (and optional confidence), computes a
weighted score using learned `source_weights`, and returns stored items.
`POST /feedback` persists a vote and adjusts the source weight (clamped
0.2–3.0). Groups are generic; no domain-specific groups are hardcoded.

### Intel MCP (`services/intel-mcp`)

- Reads group names and channel mappings from `config/groups.yaml`.
- Sends `GATEWAY_API_TOKEN` to the gateway and `INTEL_API_TOKEN` to the
  pipeline; if a token is missing the client fails clearly instead of sending
  unauthenticated requests.
- Tools cover discovery (`list_dialogs`, `list_active_channels`,
  `list_subscribers`, `recent_messages`), groups (`list_groups`,
  `channels_in_group`, `suggest_group`), subscriptions (`subscribe`,
  `unsubscribe`, `remove_channel`, `prune_orphan_channels`), classified items
  (`signals`, `briefing_draft`) and `health`.
- `subscribe` adds the channel to the gateway (effective immediately) and
  creates a subscriber to the pipeline ingestion endpoint with the
  `${INTEL_API_TOKEN}` header placeholder, resolved by the gateway from its own
  environment.

## Data flow

1. A monitored Telegram channel receives or edits a message. The gateway
   listener forwards it as an authenticated webhook to the pipeline's
   `POST /ingest`; polling from the gateway's `/messages/history` covers gaps.
2. The pipeline resolves the channel's group, type and filters from
   `config/groups.yaml`, stores the message in DuckDB and skips duplicates on
   `(source_id, message_hash)`.
3. The durable workflow folds messages into stories (hashtag or explicit
   reference keys, optionally LLM-matched for recent items), then scores
   first-in-story messages in batches through OpenRouter within the daily
   budget.
4. The scheduler produces briefings and HIGH-confidence alerts through the
   Telegram Bot API, while retention removes aged rows on its daily schedule.
5. The host-side MCP server or a script reads signals, stories, briefings and
   stats through the authenticated pipeline REST API.

## Configuration boundaries

| File | Owner | Contents | Source of truth for |
|---|---|---|---|
| `<runtime>/gateway/config.json` | gateway | monitored channels, webhook subscribers (URLs + header placeholders) | routing topology |
| `<runtime>/config/groups.yaml` | pipeline + MCP | defaults, groups, channel mappings/filters, briefing groups, retention | grouping, filtering, schedule, retention, MCP group discovery |
| `.env` (local, gitignored) | Compose | credentials and per-service settings | secrets and runtime tunables |

`.env.example` is the only tracked root environment template and matches the
variables read by code and Compose. The pipeline's Compose environment does not
receive unrelated secrets; the gateway receives Telegram credentials, its own
token, polling settings and `INTEL_API_TOKEN` for resolving subscriber header
placeholders.

## Key decisions

| Decision | Alternatives considered | Why |
|---|---|---|
| DuckDB as a single local database file | PostgreSQL, SQLite | Zero external service for a single-host stack; keeps raw messages local and easy to back up. |
| One gateway user session with runtime routing | One bot per channel, static channel config | Channels can be added through the authenticated API without a restart, and the session stays in one place. |
| Fail-closed bearer tokens even on localhost | No auth on localhost | Prevents other local processes and misconfigured proxies from reaching sensitive endpoints. |
| Header placeholders persisted in gateway config | Storing resolved secrets | Resolved values stay in memory and never get written back to disk or returned by the API. |
| Retention as configuration, not code | Hardcoded table ages | Operators can set per-group message ages and one schedule in `config/groups.yaml`. |

## Boundaries and trust

- Telegram messages, channel names and media are untrusted input. The pipeline
  applies generic filters, truncates raw text at ingest and treats LLM output as
  untrusted JSON that is isolated per batch.
- MCP tool output can contain raw Telegram content or derived summaries; treat
  it as private and do not paste it into public places.
- Raw message text and metadata leave the host only towards OpenRouter when LLM
  processing is enabled for a source, and optional `suggest_group` samples leave
  only when `ANTHROPIC_API_KEY` is configured on the host. See
  [DATA.md](DATA.md) for exact fields and opt-outs.
- There is no TLS termination or reverse proxy in this repository. Host ports
  are published on `127.0.0.1` only; if remote access is required, put the APIs
  behind an authenticated TLS proxy and never publish the ports publicly.

## Network and container hardening

- Host ports: `127.0.0.1:8003` (gateway) and `127.0.0.1:8005` (pipeline).
  Containers listen on their internal interface; nothing is published on all
  host interfaces.
- Containers run as the host UID/GID (`HOST_UID`/`HOST_GID`, default
  1000:1000), with `read_only: true`, `/tmp` as tmpfs, `cap_drop: [ALL]` and
  `no-new-privileges:true`.
- Images run as an unprivileged user (UID 10001 in the image, overridden by
  Compose), install only required packages, and use pinned base tags and pinned
  Python dependencies.

## Extending

To add a pipeline step or filter: update the affected module, keep tables in
`schema.py` additive, document new environment variables in `.env.example`,
`docker-compose.yml` and the service README, and add offline tests. To add an
MCP tool: implement it in `services/intel-mcp/app/`, call the existing
authenticated clients, and extend the tests. To change grouping, filters or
retention: edit `config/groups.yaml` schema and update `ingest.py`,
`retention.py`, docs and tests.

## Known limitations

See [ROADMAP.md](ROADMAP.md). In short: webhook delivery has no persistent
outbox, retry queue or payload signing, alert sending has no durable
sent-tracking, and per-process DuckDB connections are not coordinated across
concurrent scheduler and API triggers.
