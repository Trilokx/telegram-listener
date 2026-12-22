# Gateway

FastAPI + Telethon service that owns one Telegram user session, monitors
configured channels, forwards messages over HTTP webhooks and exposes an
authenticated REST API.

- Container name: `telegram-listener-gateway`
- Host port: `127.0.0.1:8003` (container listens on 8003 internally)
- Runtime data: `<TL_RUNTIME_DIR>/gateway/` (`config.json`; `sessions/`
  holds Telethon session files)

## Reliability

- A single connection supervisor owns connect and reconnect. At startup and
  after any disconnect it retries with exponential backoff (2s base, capped at
  300s).
- A watchdog checks the Telethon connection and listener task every 30 seconds,
  sets `connected=False` on loss and triggers a clean reconnect.
- Listener and polling tasks start at most once per live client; re-login via
  setup disconnects the old client and cancels old tasks before reconnecting,
  so duplicate handlers and tasks are not registered.
- `GET /health` is liveness (503 when `config.json` is missing or unreadable); `GET /health/ready` returns 503 while Telegram is
  disconnected and 200 only when connected. Dockerfile and Compose healthchecks
  use `/health/ready`.
- The listener filters events against the live runtime channel map, so channels
  added through the API take effect without a restart. Edits are not dropped by
  the seen-message cache.
- Polling fallback (`POLL_INTERVAL_MINUTES`, `POLL_LOOKBACK`) replays unseen
  recent messages using the same dedup cache.

## Authentication

All endpoints except `/health` and `/health/ready` are fail-closed token
authenticated with `GATEWAY_API_TOKEN`:

- `Authorization: Bearer <token>` or `X-API-Token: <token>`
- Missing server-side token configuration returns `503`.
- Missing or incorrect supplied token returns `401`.

## Endpoints

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /health` | public | Liveness: `{"status", "connected"}`; 503 when the config is missing or unreadable |
| `GET /health/ready` | public | 200 when connected; 503 otherwise |
| `GET /channels` | required | List monitored channels |
| `POST /channels` | required | Add channel (`channel_id`, optional `name`); effective immediately |
| `DELETE /channels/{id}` | required | Remove channel and its subscribers |
| `GET /subscribers` | required | List subscribers; headers are redacted (`headers_configured` boolean only) |
| `POST /subscribers` | required | Add subscriber (`channel_id`, `webhook_url`, optional `label`, `headers`) |
| `DELETE /subscribers/{id}` | required | Remove subscriber |
| `GET /messages/recent` | required | Recent message metadata kept in memory (no text) |
| `GET /messages/history?channel_id=&limit=` | required | Fetch recent messages for a channel from Telegram |
| `GET /dialogs?limit=` | required | List Telegram dialogs visible to the session |
| `POST /setup/request-code` | required | Step 1 of one-time login |
| `POST /setup/verify-code` | required | Step 2 of one-time login; reconnects once |

Error responses are generic and contain no internal details or secrets.

## Config persistence and placeholders

`config.json` contains monitored channels and subscribers. It is runtime state
and ignored by git; `data/config.example.json` is empty. Header values can use
`${VAR}` placeholders:

```json
{"X-Webhook-Token": "${INTEL_API_TOKEN}"}
```

At load time placeholders are resolved from the gateway environment into an
in-memory runtime view. Mutations update a separate raw model, persist it
atomically (temp file in the same directory, `fsync`, `os.replace`) and then
refresh the runtime view, so resolved secrets are never written back to disk.
`GET /subscribers` never returns stored or resolved headers.

## Environment

| Variable | Required | Default | Notes |
|---|---|---|---|
| `TELEGRAM_API_ID` | yes | — | Positive integer from <https://my.telegram.org> |
| `TELEGRAM_API_HASH` | yes | — | API hash |
| `TELEGRAM_PHONE` | no | empty | Default phone for setup endpoints |
| `TELEGRAM_SESSION_NAME` | no | `telegram_listener` | Session filename under `SESSION_DIR` |
| `GATEWAY_API_TOKEN` | yes | — | Fail-closed API token |
| `INTEL_API_TOKEN` | in Compose | — | Resolves subscriber header placeholders |
| `POLL_INTERVAL_MINUTES` | no | `10` | Polling fallback interval |
| `POLL_LOOKBACK` | no | `30` | Messages fetched per channel per poll |
| `GATEWAY_MAX_MEDIA_BYTES` | no | `5242880` | Media size cap |
| `CONFIG_PATH` | no | `/app/data/config.json` | Runtime config path |
| `SESSION_DIR` | no | `/app/data/sessions` | Session directory |

Startup validation fails fast if required variables are missing or invalid.

## Privacy and resource limits

- No message bodies are logged at INFO; logs contain channel and subscriber
  labels, message IDs and counters. Webhook URLs and headers are not logged.
- `recent_messages` stores metadata only (channel, message ID, timestamp, edit
  and media flags) and is capped at 50 entries.
- Media larger than `GATEWAY_MAX_MEDIA_BYTES` is skipped before or after
  download.
- Adding or removing subscribers persists atomically under a config lock.

## Running and testing

Compose runs this service from the repository root (`docker compose up -d
gateway`). For local tests:

```bash
python -m pip install -r requirements.txt pytest
python -m pytest tests -q
```

Tests are offline and mock Telegram; they cover fail-closed auth on all
sensitive endpoints, readiness, reconnect handling and bounded backoff, no
duplicate background tasks, header redaction and placeholder-preserving atomic
saves.

## Known limitations

- Webhook delivery has no outbox, retry or payload signing yet; failed
  deliveries are counted, logged and dropped.
- `_seen_message_ids` is in-memory (bounded per channel); polling covers recent
  gaps after a restart.
- Setup endpoints stay enabled while the service runs; they are authenticated
  and should only be reachable on localhost.
