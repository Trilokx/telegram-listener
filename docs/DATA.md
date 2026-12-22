# Data, privacy and retention

The stack stores raw Telegram messages, derived stories and briefings, LLM
usage metadata and gateway routing configuration. Treat all of it as private
data. No raw data, real channel IDs, chat IDs or secrets are committed to this
repository.

`<runtime>` is `TL_RUNTIME_DIR`, by default `~/.local/state/telegram-listener`.

## Where data lives

### DuckDB `<runtime>/db/intelligence.db`

| Table | Contents |
|---|---|
| `messages` | per-message record: source channel ID/name, group, type, `raw_text` (truncated to 2000 chars on ingest), message hash, processing state, LLM verdict/confidence, generic Hype/Facts/Signal scores, timestamps |
| `stories` | story key, first/last seen, coverage count |
| `story_events` | story ↔ message link with kind (`new`, `coverage`, `update`) |
| `feedback` | operator votes (`up`/`down`) and timestamps |
| `source_weights` | learned source preference weight (clamped 0.2–3.0) |
| `message_steps` | per-message checkpoint markers (`ingest`, `dedup`, `score`) |
| `runs` | durable workflow run state and cursors |
| `llm_usage` | request key, purpose, model, token counts, cost, status, timestamps and a bounded cached response body |
| `dedup_log` | exact-source duplicate fingerprints |
| `channels` | synced channel metadata and filters |
| `briefings` | reserved schema table (not populated by current code) |

### Gateway runtime files (gitignored)

- `<runtime>/gateway/config.json` — monitored channels (numeric IDs and
  names) and webhook subscriber topology. Header values are stored as
  `${VAR}` placeholders, never resolved secrets.
- `<runtime>/gateway/sessions/` — Telethon user session files (full
  account credentials). Never copy these into the repository or backups
  without access controls.

### Logs

Gateway and pipeline logs contain metadata, counts, labels and status codes.
Raw message bodies are **not** logged at INFO (or any level). The in-memory
`recent_messages` ring buffer on the gateway stores metadata only (channel,
message ID, timestamp, edit/media flags); message content is not cached there.
The `GET /messages/recent` and `/messages/history` endpoints are authenticated.

## Retention

Retention is configured in one place: the `retention` block in
`config/groups.yaml`. The pipeline loads and validates this block at startup
and schedules a daily cleanup job at `retention.cleanup_hour_utc` (minute 15,
UTC). The job can also be triggered manually through the authenticated
`POST /run/cleanup` endpoint or `./run_pipeline.sh cleanup`.

Default configuration in `config/groups.yaml`:

| Key | Default | Meaning |
|---|---:|---|
| `messages_days` | 14 | Default message age for groups without an override |
| `message_days_by_group` | `{general: 7, research: 30}` | Per-group message overrides |
| `stories_days` | 30 | Stories older than this are removed |
| `story_events_days` | 30 | Story event links older than this are removed |
| `llm_usage_days` | 30 | LLM usage/cost rows older than this are removed |
| `llm_response_text_hours` | 24 | Cached full response text is cleared after this many hours; the row and cost metadata remain |
| `dedup_log_days` | 30 | Exact-source dedup fingerprints older than this are removed |
| `runs_days` | 30 | Workflow run rows older than this are removed |
| `message_steps_days` | 30 | Checkpoint markers older than this are removed |
| `feedback_days` | 14 | Feedback votes older than this are removed |
| `cleanup_hour_utc` | 3 | UTC hour for the daily cleanup job (minute 15) |

Cleanup order (see `services/intel-pipeline/retention.py`): aged messages are
deleted first (respecting per-group cutoffs), then orphaned `story_events` and
old event rows, old/orphaned stories, feedback, `dedup_log`, `message_steps`,
`runs`, and finally old `llm_usage` rows while clearing aged
`response_text` bodies. The operation is idempotent and commits once; failures
are logged by the scheduler wrapper.

Validation (`runtime_config.py`) rejects negative/zero ages and invalid
cleanup hours at startup.

## LLM data flow and privacy

When LLM processing is enabled for a source, the pipeline sends data to
OpenRouter (`https://openrouter.ai/api/v1/chat/completions`):

- **Scoring batches (`hfs`):** up to 20 first-in-story messages per request,
  each including message ID, source name, group name, type and up to 2000
  characters of raw text.
- **Same-story matching (`same-story`):** the incoming message text (up to
  1200 characters) plus up to 12 recent candidate story snippets (up to 500
  characters each).
- **Model:** `OPENROUTER_JEV_MODEL`; API key from `OPENROUTER_API_KEY`;
  `temperature: 0`; `provider.max_price` is always sent for cost bounds.

Privacy controls:

- `OPENROUTER_DATA_COLLECTION=deny` is set by default in Compose and in the
  example env files. When set to `allow` or `deny`, the pipeline adds
  `provider.data_collection` to the request. Leave it empty to omit the field.
  This requests provider-side data-collection denial; review OpenRouter and
  provider policies for your deployment and plan, because it is not a
  substitute for a contract.
- Per-channel or per-group opt-out: set `llm_enabled: false` in
  `config/groups.yaml` under the channel `filter` or the group. Messages from
  disabled sources are still stored and deduplicated by tags, but their text is
  not sent for scoring or same-story LLM matching; scoring marks them
  `LLM_DISABLED`.
- Cached response text in `llm_usage.response_text` is bounded by
  `LLM_RESPONSE_MAX_CHARS` (default 8000) and cleared by cleanup after
  `llm_response_text_hours` (default 24). Token counts/cost remain for budget
  accounting. Prompts are not stored in the database.
- The optional `suggest_group` MCP tool sends up to 15 recent channel messages
  (max 400 chars each) to Anthropic only when `ANTHROPIC_API_KEY` is configured
  on the host; otherwise it uses a local heuristic and sends nothing.
- Budget controls (`LLM_DAILY_BUDGET_USD`, `LLM_SCORE_STOP_USD`) stop
  additional calls; they do not delete already sent data.

## Minimisation and repository policy

- Only messages at least 20 characters long are stored (configurable filters
  can require more).
- Raw text is truncated to 2000 characters at ingest; briefings and alerts use
  derived verdicts/source names, not raw message bodies.
- Media is forwarded as base64 only when present and within
  `GATEWAY_MAX_MEDIA_BYTES`; it is not persisted by the pipeline.
- `.env`, sessions, databases, WAL/SHM files, logs, runtime `config.json` and
  local compose overrides are gitignored. The example gateway config is empty
  and no fixture contains real channel/chat IDs or raw messages.
- `scripts/secret_scan.py` runs in CI and flags credential patterns, personal
  host paths, forbidden tracked runtime files and repository hygiene rules.

## Backup and restore (procedure only)

Backups are sensitive because they contain raw messages and session
credentials. Encrypt them, restrict access and never commit them. The detailed
step-by-step procedure is in
[RUNBOOK.md](RUNBOOK.md#backup-and-restore). In short:

1. Stop the writers (`docker compose stop gateway intel-pipeline`) or pause
   scheduled jobs so DuckDB is quiescent.
2. Copy `<runtime>/db/intelligence.db` (plus any `-wal` file) and
   `<runtime>/gateway/config.json`; include session files only if you
   intend to back up account credentials, and store them encrypted with
   `chmod 600`.
3. Store backups outside the repository with retention and access controls.
4. To restore, stop the stack, replace the files into the same paths, restore
   ownership to `HOST_UID:HOST_GID`, start the stack and check
   `/health/ready` and `GET /stats` (authenticated).

Do not run backup/restore against production data as part of development or
testing; use a temporary directory and dummy data.
