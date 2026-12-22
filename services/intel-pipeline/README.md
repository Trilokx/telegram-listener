# Intel pipeline

Telegram intelligence pipeline: polling and webhook ingest, grouping and
filters, durable same-story deduplication, batched LLM scoring, briefings,
retention cleanup and an authenticated REST API.

- Container name: `telegram-intel-pipeline`
- Host port: `127.0.0.1:8005` (container listens on 8005 internally)
- Database: DuckDB at `DB_PATH` (`/app/db/intelligence.db` in Compose, mounted
  from `<TL_RUNTIME_DIR>/db`)
- Config: `CONFIG_PATH` (`/app/config/groups.yaml` in Compose, read-only mount)

## Flow

```text
sync channels from gateway ──► channels table
gateway POST /ingest ──┐
polling /messages/history ─┴──► messages (dedup on source_id + message_hash)
                                  │
                           durable.run_pipeline: ingest → dedup → score
                                  │
                           stories / story_events / dedup_log
                                  │
                           llm_usage + Hype/Facts/Signal scores
                                  │
                           briefings + REST queries (intel-mcp)
                                  │
                           retention cleanup job
```

- **Channel registration:** `startup()` initialises the schema, calls
  `ingest.register_channels_from_listener()` (authenticated `GET /channels` on
  the gateway) and then starts the scheduler. Each `run_ingest()` also
  refreshes channel mappings, so a fresh deployment registers monitored
  channels before polling.
- **Grouping:** `config/groups.yaml` maps channel IDs to groups, types and
  filters; unlisted channels use `defaults`. Supported filters:
  `keywords_banned`, `keywords_required`, `min_length`, `llm_enabled`.
- **Stored only:** a group with `digest: false` is ingested and kept, but its
  messages are marked `APART` without model calls and never appear in
  `/stories`, `/signals`, briefings or alerts. This covers the stored group
  name and every channel currently listed in such a group.
- **Durability:** `durable.py` checkpoints steps in `runs` and `message_steps`;
  restarts resume committed work without repeating paid calls. LLM requests
  are cached by deterministic `request_key`; 429 retries, 4xx fail/reserve,
  timeout/5xx `uncertain` and hard 401/403 behaviour are covered by tests.
- **Story dedup:** generic canonical identity from hashtags (`#Topic`) or
  explicit references (`Ref: ...`), plus optional recent-candidate LLM
  matching. Updates and coverage are folded; exact-source duplicates are
  logged in `dedup_log`.
- **Scoring:** batches of up to 20 first-in-story messages; daily budget and
  score stop limits; `provider.max_price` always set; optional
  `provider.data_collection` via `OPENROUTER_DATA_COLLECTION`. Malformed JSON
  marks only that batch `LLM_PARSE_ERROR` so later batches continue.
- **Privacy opt-out:** `llm_enabled: false` on a channel filter or group keeps
  that source's text out of LLM scoring and story matching (`LLM_DISABLED`).
- **Briefings:** morning and evening briefings plus HIGH-confidence alerts via
  the Telegram Bot API. Missing token configuration is logged (without message
  content) and returns `False`.
- **Retention:** `retention.py` reads the single `retention` block from
  `config/groups.yaml` and runs daily at `cleanup_hour_utc`:15 UTC (job id
  `cleanup`) as well as on demand through `POST /run/cleanup`. It deletes aged
  messages (with per-group overrides), story events and stories, feedback,
  dedup log, message steps, runs and LLM usage, and clears cached
  `llm_usage.response_text` older than `llm_response_text_hours`.
- **Startup validation:** `runtime_config.py` fails fast on missing required
  environment variables (`OPENROUTER_API_KEY`, `OPENROUTER_JEV_MODEL`,
  `INTEL_API_TOKEN`, `GATEWAY_API_TOKEN`), invalid ranges, half-configured
  Telegram delivery or invalid retention config.

## Endpoints

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /health` | public | Schedule summary; 503 when config or database is missing or unreadable |
| `GET /health/ready` | public | Config and DuckDB readiness; 503 on failure |
| `POST /ingest` | `X-Webhook-Token` or Bearer | Store a webhook message (same mapping and filters as polling; deduplicated) |
| `GET /stats` | Bearer or `X-Webhook-Token` | Message counts by group and confidence |
| `GET /signals?group=&confidence=&min_signal=&since_hours=&limit=` | required | Ranked scored items with learned source weights |
| `GET /stories?since=&limit=` | required | Stories with coverage and update events |
| `POST /feedback` | required | Vote (`up`/`down`) on message or story; adjusts source weight |
| `GET /briefing/{group}?hours=` | required | Briefing preview |
| `POST /run/{step}` | required | Trigger `ingest`, `classify`, `morning`, `evening`, `alert` or `cleanup` |

`INTEL_API_TOKEN` is fail-closed: if unset the API returns 503; missing or
wrong tokens return 401. Only `/health` and `/health/ready` are public.

## Environment

| Variable | Required | Default | Notes |
|---|---|---|---|
| `OPENROUTER_API_KEY` | yes | — | OpenRouter API key |
| `OPENROUTER_JEV_MODEL` | yes | — | Model used for scoring and same-story matching |
| `OPENROUTER_DATA_COLLECTION` | no | `deny` in Compose | `deny`, `allow` or empty |
| `INTEL_API_TOKEN` | yes | — | Protects REST and `/ingest` |
| `GATEWAY_API_TOKEN` | yes | — | Outbound gateway API token |
| `GATEWAY_URL` | no | `http://localhost:8003` | Compose sets `http://gateway:8003` |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_BRIEFING_CHAT_ID` | together or both empty | — | Briefing and alert delivery |
| `INTEL_POLL_MINUTES` | no | `5` | Ingest interval |
| `INTEL_SCORE_HOURS_UTC` | no | `6,18` | One or two cron hours |
| `INTEL_MORNING_HOUR_UTC` / `INTEL_EVENING_HOUR_UTC` | no | `6` / `18` | Briefing hours |
| `INTEL_ALERT_MINUTES` | no | `15` | Alert scan interval |
| `LLM_DAILY_BUDGET_USD` / `LLM_SCORE_STOP_USD` | no | `0.05` / `0.045` | Cost boundaries |
| `INTEL_DEDUP_LLM_HOURS` | no | `48` | Older items skip LLM dedup |
| `LLM_RESPONSE_MAX_CHARS` | no | `8000` | Cap for cached response body |
| `CONFIG_PATH` / `DB_PATH` | no | repo-relative defaults | Compose sets container paths |

The root [`.env.example`](../../.env.example) and
[`.env.example`](.env.example) list the current variables.

## Data and privacy

See [../../docs/DATA.md](../../docs/DATA.md). In brief: raw message text is
sent to OpenRouter only when LLM processing is enabled for the source; cached
response text is bounded and cleared by retention; logs contain counts,
channel IDs and exception types, not message bodies; prompts are never stored.

## Tests

```bash
python -m pip install -r requirements.txt pytest
python -m pytest tests -q
```

The offline suite covers checkpointing, DuckDB index regression, feedback, LLM
resilience, scoring, story dedup, API auth, retention across all tables,
runtime environment validation, Compose and environment consistency, channel
registration, scheduler startup wiring and repository hygiene.
