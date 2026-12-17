# Architecture

The stack is intentionally small and generic:

1. **`gateway`** (FastAPI + Telethon, port 8003 bound to `127.0.0.1`) owns one
   Telegram user session. It monitors the channels configured at runtime,
   forwards new/edited messages to HTTP subscribers, and exposes an
   authenticated REST API for discovery and management.
2. **`intel-pipeline`** (FastAPI + APScheduler + DuckDB, port 8005 bound to
   `127.0.0.1`) pulls or receives messages, stores them, groups them into
   stories, scores them with a configurable LLM via OpenRouter, produces
   briefings and enforces retention.
3. **`intel-mcp`** (stdio) is a thin MCP wrapper around the authenticated REST
   APIs of the gateway and pipeline. It reads `config/groups.yaml` for group
   names and channel mappings.

There are no other services, no domain-specific routing, and no third routing
blueprint.

## Component responsibilities

### Gateway (`services/gateway`)

- **Telegram session:** one Telethon user session stored under
  `services/gateway/data/sessions/` (gitignored). Session credentials come from
  `TELEGRAM_API_ID` / `TELEGRAM_API_HASH`.
- **Connection supervisor:** a single background task owns the connection
  lifecycle. On startup and after any disconnect it retries with exponential
  backoff (2s base, 300s cap). A watchdog checks the Telethon connection and
  listener task every 30 seconds, sets `connected=False` on loss, cancels old
  tasks and reconnects. The listener and polling tasks are started at most once
  per live connection, so reconnect/re-login cannot register duplicate handlers
  or tasks.
- **Readiness:** `GET /health` is liveness only. `GET /health/ready` returns 200
  only while Telegram is connected and 503 otherwise. Both Dockerfile and
  Compose healthchecks use `/health/ready`; the pipeline waits for a healthy
  gateway.
- **Listener and polling:** the Telethon handlers are registered once per
  connection without a static chat filter; they check the live runtime channel
  map, so a channel added through the REST API starts being delivered without a
  gateway restart. Polling fallback runs every `POLL_INTERVAL_MINUTES` and
  replays unseen messages using the same dedup cache. Edits are not discarded
  by the seen cache.
- **Fan-out:** messages are posted asynchronously to subscribers for the
  matching channel with a 10 second timeout. Headers are copied (never mutated
  in place), media larger than `GATEWAY_MAX_MEDIA_BYTES` is skipped, and logs
  contain subscriber labels/counters, never message bodies or webhook URLs.
- **Config persistence:** `load_config()` reads the raw JSON into
  `raw_config` and builds a runtime view with `${VAR}` placeholders resolved.
  Mutations update the raw model only, persist atomically (temp file in the
  same directory, `fsync`, `os.replace`) and refresh the runtime view. Resolved
  values can never be written back to disk. `GET /subscribers` returns
  `headers_configured` instead of stored or resolved headers.
- **Authentication:** every endpoint except `/health` and `/health/ready`
  requires `Authorization: Bearer <GATEWAY_API_TOKEN>` or `X-API-Token`.
  Missing token configuration returns 503 (fail-closed); missing/wrong tokens
  return 401. This includes setup, channels, subscribers, messages, recent
  messages and dialogs.

### Intel pipeline (`services/intel-pipeline`)

Modules:

- `schema.py` — additive DuckDB migrations (messages, stories, story_events,
  feedback, source_weights, llm_usage, dedup_log, runs, message_steps,
  channels, briefings). This is the only active schema; the old standalone
  schema file was removed.
- `ingest.py` — syncs monitored channels from the gateway's authenticated
  `GET /channels` into DuckDB, resolves group/type/filter metadata from
  `config/groups.yaml` (with `defaults` fallback), and polls
  `GET /messages/history`. Applied filters are generic: `keywords_banned`,
  `keywords_required`, `min_length`, `llm_enabled`.
- `processor.py` — durable dedup/story folding and batched
  Hype/Facts/Signal scoring. Story identity is generic: hashtags (`#Topic`)
  or explicit references (`Ref: ...`) form canonical story keys; otherwise
  recent candidates may be matched through the configured LLM. Responses are
  cached for idempotent replay with a bounded size. Auth/429/4xx/timeout
  behaviour is unchanged from the tested design, and malformed LLM JSON is
  isolated so it cannot poison later batches. A channel or group with
  `llm_enabled: false` is excluded from LLM calls.
- `durable.py` — checkpointed `ingest → dedup → score` workflow with `runs` and
  `message_steps` so restarts resume without repeating committed work.
- `briefing.py` — generic group briefings, morning/evening delivery and
  HIGH-confidence alerts via the Telegram Bot API. Delivery is visible in logs
  (no message content) and a missing bot token is reported instead of silently
  pretending success. No duplicate per-group evening send.
- `retention.py` — reads the single `retention` block from
  `config/groups.yaml` and deletes aged rows in dependency order while clearing
  old LLM response text.
- `runtime_config.py` — validates required environment variables, ranges,
  Telegram delivery pairing and the retention block at startup.
- `scheduler.py` — APScheduler jobs: ingest interval, score cron hours, alert
  interval, morning/evening cron, and daily retention cleanup at
  `retention.cleanup_hour_utc`. Startup validates configuration, initialises
  the schema, registers channels from the gateway **before** polling jobs run,
  and starts the scheduler. Every channel sync/ingest failure is logged and
  does not crash the scheduler.

#### Pipeline API and authentication

`INTEL_API_TOKEN` protects all endpoints except `/health` and `/health/ready`:

- `POST /ingest` accepts `X-Webhook-Token` or a Bearer token, uses the same
  group/default mapping as polling, applies generic filters, and skips
  duplicate `(source_id, message_hash)` pairs.
- `GET /stats`, `/signals`, `/stories`, `/briefing/{group}`, `POST /feedback`
  and `POST /run/{step}` require a Bearer token or `X-Webhook-Token`.
- `/health/ready` checks DuckDB connectivity and returns 503 on failure.

`GET /signals` filters by `group` (and optional confidence), computes a
weighted score using learned `source_weights`, and returns stored items.
`POST /feedback` persists a vote and adjusts the source weight (clamped
0.2–3.0). Groups are generic; no domain-specific groups are hardcoded.

### Intel MCP (`services/intel-mcp`)

- Reads group names and channel mappings from `config/groups.yaml`; there is no
  separate routing blueprint.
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

## Configuration boundaries

| File | Owner | Contents | Source of truth for |
|---|---|---|---|
| `services/gateway/data/config.json` (runtime, gitignored) | gateway | monitored channels, webhook subscribers (URLs + header placeholders) | routing topology |
| `config/groups.yaml` | pipeline + MCP | defaults, groups, channel mappings/filters, briefing groups, retention | grouping, filtering, schedule, retention, MCP group discovery |
| `.env` (local, gitignored) | Compose | credentials and per-service settings | secrets and runtime tunables |

`.env.example` is the only tracked environment template and matches the
variables actually read by code and Compose. Dead variables
(`OPENROUTER_MODEL`, `INTEL_CLASSIFY_MINUTES`, old service tokens) are gone.
The pipeline's Compose environment does not receive unrelated secrets; the
gateway only receives Telegram credentials, its own token, polling settings
and `INTEL_API_TOKEN` for resolving subscriber header placeholders.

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
- There is no TLS termination or reverse proxy in this repository. If remote
  access is required, put the APIs behind an authenticated TLS proxy and never
  publish the ports publicly.

## Known limitations / remaining roadmap

See [ROADMAP.md](ROADMAP.md). In short: webhook delivery currently has no
persistent outbox/retry queue or payload signing, alert sending has no durable
sent-tracking, and per-process DuckDB connections are not coordinated across
concurrent scheduler/API triggers. These are P1 hardening items and are
documented rather than hidden.
