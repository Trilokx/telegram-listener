# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses semantic
versioning.

## [Unreleased]

### Daily note (opt-in)

- After a bulletin has gone out, `scripts/daily_note.py` can keep the day's
  editions in one Markdown note in a folder you name. No model is involved, and a
  note that cannot be written never affects sending.

### Fixed morning layout (opt-in, `hub.morning.enabled`)

- A sectioned Telegram HTML morning edition with every figure produced by code,
  bounded source lookups, checks before sending and the ordinary bulletin as
  fallback. `--proef` writes a preview without sending.
- The insider source also keeps large open-market sales (with the 10b5-1 mark)
  and the filer's role; only the morning edition uses them.

### News hub (opt-in, `hub.enabled`)

- RSS/Atom, Hacker News, Techmeme and Polymarket sources next to Telegram, each
  with its own interval, time-out, back-off and last success.
- Stories grouped locally, without a model; independent origins are counted.
- Up to three editions a day in the owner's private chat, chosen by the Claude
  CLI on the host and sent by one command that also keeps a JSON and HTML copy.
  Sections, a price table, views of opinion channels and an agenda, as a rich
  message. Numbers and links are checked against the sources, and a second, blind reading
  drops every sentence its source does not support. Nothing is sent
  when the editor fails, and an edition that may have arrived is never sent twice.
- "Now" rules, sent to the same chat only with `hub.now.send: true`.
- A read-only search command and read APIs; MCP tools.
- `fetch: host` for feeds that refuse the container.
- `kind: newsletter` sources: stored in full, offered only to the editor, never
  posted and never counted as an origin. At most one point about work.
- Opt-in signals (`hub.alpha`): filings, insider purchases, transaction reports,
  hacks, supply changes, listings, positions, large prediction-market trades,
  agenda and results; stored, measured against a benchmark after 1 hour,
  24 hours and 7 days, and listed in the newsletter only when they matter.
- Routine "bug fixes" releases, look-back press releases and markets about post
  counts are low priority; channel footers are stripped from headlines.
- Wider "Now" word list, and a lower channel bar for grave headlines.
- New dependency: pypdf, to read transaction reports. Each file is read in a
  separate process, at most 5 MB, 100 pages and 30 seconds.

### Behaviour changes

- The paid OpenRouter model is **off** unless `INTEL_LLM_ENABLED=true`, and has a
  monthly ceiling (`LLM_MONTHLY_BUDGET_USD`, default 1.00).
- Ingest stores every non-empty message except `keywords_banned` matches; the
  other channel filters apply at selection time. Text is kept up to 4096
  characters.
- Messages join a story by shared link or similar wording, also without a model.
- Message checkpoints are kept at least as long as messages.
- HTTP request logging is silenced: Bot API URLs contain the token.

### Changed

- Runtime data moved out of the checkout to `TL_RUNTIME_DIR` (default
  `~/.local/state/telegram-listener`); create it with `scripts/init_runtime.sh`.
  Bind mounts no longer create missing host directories.
- `/health` returns `503` when the config or database is missing or unreadable.
- The compose project is named `telegram-listener-stack`.
- The pipeline no longer creates a missing database on start; a first install
  needs `scripts/init_runtime.sh --new-database`.
- `skip_backlog.py` marks unprocessed messages as handled without model calls.

### Fixed

- A group with `digest: false` is now stored only: its messages are marked
  `APART` without model calls and are left out of stories, `/signals`,
  briefings and alerts.
- A missing `TELEGRAM_BRIEFING_CHAT_ID` skips briefing delivery with a warning
  instead of failing the scheduled job.

### Added

- Generic Telegram listener stack: a gateway with one Telethon user session and
  authenticated HTTP webhook fan-out, an `intel-pipeline` with DuckDB storage,
  grouping, durable deduplication and stories, batched LLM scoring, briefings
  and retention cleanup, and a host-side stdio MCP server with 14 tools.
- Fail-closed bearer-token authentication on all mutating and sensitive
  gateway, pipeline and MCP endpoints. Missing token configuration returns
  `503`; missing or invalid tokens return `401`.
- Gateway connection supervisor with exponential reconnect backoff, watchdog,
  `/health/ready` readiness checks used by container healthchecks, and
  single-instance listener and polling task startup.
- Authenticated one-time Telegram setup flow, atomic config persistence that
  keeps `${VAR}` placeholders unresolved, redacted subscriber headers in API
  responses, a media size cap and metadata-only logging.
- Single-source retention configuration in `config/groups.yaml` with a daily
  cleanup job for messages (with per-group overrides), stories, story events,
  feedback, dedup log, runs, message steps and LLM usage, including clearing
  aged cached response text.
- Generic story identity from hashtags or explicit references, generic
  filters, per-channel and per-group LLM opt-out, bounded LLM response caching,
  malformed-response isolation and an OpenRouter data-collection preference.
- Hardened Compose setup: localhost-only published ports, least-privilege
  per-service environments, non-root user, read-only root filesystem, tmpfs,
  `cap_drop: [ALL]` and `no-new-privileges`.
- Showcase documentation and assets: README with hero banner and workflow
  illustration, architecture and data documentation, runbook, security policy,
  MCP and agent setup guides, contributing and development guides, changelog,
  third-party notices, and illustrative assets with an attribution log.

### Security

- Credentials and runtime state (`.env`, Telegram sessions, DuckDB files,
  runtime gateway config, backups) are excluded by `.gitignore` and checked by
  `scripts/secret_scan.py` in CI.
