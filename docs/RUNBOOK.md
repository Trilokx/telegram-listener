# Operations runbook

## Start, stop and inspect

```bash
cp .env.example .env       # once; fill in values locally, never commit .env
./scripts/init_runtime.sh --new-database  # first install only
docker compose up -d --build
docker compose ps
docker compose logs -f gateway intel-pipeline
docker compose down        # add -v only if you also want named volumes removed
```

Both services publish only on localhost:

```bash
curl -s  http://127.0.0.1:8003/health
curl -sf http://127.0.0.1:8003/health/ready
curl -s  http://127.0.0.1:8005/health
curl -sf http://127.0.0.1:8005/health/ready
```

`/health/ready` on the gateway returns 503 until Telegram is connected and
authorized. Compose uses this as the gateway healthcheck and starts the
pipeline only after the gateway is healthy.

Runtime data lives in `TL_RUNTIME_DIR` (default `~/.local/state/telegram-listener`):
`config/groups.yaml`, `db/intelligence.db`, `gateway/config.json` and
`gateway/sessions/`. The commands below assume:

```bash
RUNTIME="${TL_RUNTIME_DIR:-$HOME/.local/state/telegram-listener}"
```

`/health` returns 503 when a service cannot read its config or database.
The pipeline never recreates a missing database: restore the file and restart
`intel-pipeline`. `--new-database` is for a first install only.
See [OVERSTAP.md](OVERSTAP.md) for replacing an older running stack.

If the containers cannot write bind mounts, fix ownership on the host:

```bash
sudo chown -R "${HOST_UID:-1000}:${HOST_GID:-1000}" "$RUNTIME"
```

## Initial Telegram login

1. Ensure `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `GATEWAY_API_TOKEN` and
   `INTEL_API_TOKEN` are set in `.env`.
2. Start the stack (the gateway remains `disconnected` until authorized; the
   supervisor retries with backoff and exposes readiness as 503).
3. Load `.env` into the shell and request a code (authenticated):

```bash
set -a && . ./.env && set +a
curl -s -X POST http://127.0.0.1:8003/setup/request-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"phone\": \"$TELEGRAM_PHONE\"}"
```

Set `TELEGRAM_PHONE` in `.env` to your phone number in full country-code
format, or pass a `phone` field in the request body.

4. Verify the code returned by Telegram:

```bash
curl -s -X POST http://127.0.0.1:8003/setup/verify-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"code": "<code>", "phone_code_hash": "<hash>"}'
```

5. Check `curl -sf http://127.0.0.1:8003/health/ready`. The session is stored
   in `$RUNTIME/gateway/sessions/`. Protect it with host
   permissions (`chmod 700` directory, `chmod 600` files).

To revoke a session: log out the device from Telegram, stop the gateway,
delete the session file and re-run setup.

## Channels, subscribers and groups

- **Gateway channels/subscribers** live in runtime
  `$RUNTIME/gateway/config.json` and are managed through the
  authenticated gateway API or `intel-mcp`. New channels are picked up by the
  live listener without a restart.
- **Groups, filters, schedule and retention** live in
  `$RUNTIME/config/groups.yaml`.
  Channels not listed in a group use the `defaults` mapping. The pipeline
  registers monitored channels from the gateway at startup and refreshes that
  list at the start of each ingest run.
- **Add a channel:** `POST /channels`, then subscribe it to
  `http://intel-pipeline:8005/ingest` with header
  `X-Webhook-Token: ${INTEL_API_TOKEN}`. If it needs a non-default group, add
  its numeric ID mapping to `$RUNTIME/config/groups.yaml`.
- **Remove a channel:** `DELETE /channels/{id}` removes its subscribers too.
- **Verify:** authenticated `GET http://127.0.0.1:8005/stats`, or
  `POST /run/ingest` to trigger an immediate poll.

## Gateway troubleshooting

| Symptom | Check / action |
|---|---|
| `/health/ready` returns 503 while `/health` is 200 | Expected when Telegram is disconnected. Check `docker compose logs gateway` for connect/auth errors; verify credentials and session. The supervisor retries automatically with exponential backoff (2s → 300s). Complete `/setup/*` if the session is not authorized. |
| Repeated reconnect logs | Check host network/DNS and Telegram availability. Do not set `restart: always` to hide it; the supervisor already reconnects. |
| 401 from gateway API | Send `Authorization: Bearer $GATEWAY_API_TOKEN` (or `X-API-Token`). 503 means `GATEWAY_API_TOKEN` is not configured in the container; recreate it after editing `.env`. |
| Subscriber receives 401 from pipeline | Ensure the subscriber header is `X-Webhook-Token: ${INTEL_API_TOKEN}` and `INTEL_API_TOKEN` is present in **both** the gateway (to resolve the placeholder) and pipeline environments. Never store the literal token in `config.json`. |
| Media not forwarded | Payload exceeds `GATEWAY_MAX_MEDIA_BYTES`; adjust intentionally and note memory impact. |
| Config change not applied | Container environment is loaded at start: recreate with `docker compose up -d gateway intel-pipeline` (restart does not reload env). |

## Pipeline troubleshooting

| Symptom | Check / action |
|---|---|
| Container exits at startup | Startup validation failed. Logs name the missing/invalid variable (for example `OPENROUTER_JEV_MODEL`, `INTEL_API_TOKEN`, `GATEWAY_API_TOKEN`, `INTEL_SCORE_HOURS_UTC`, Telegram delivery pairing, or the retention block). Fix `.env`/`groups.yaml` and recreate. |
| Zero channels registered | Confirm the gateway is ready and authenticated (`GET /channels` with the gateway token), and that `GATEWAY_URL` / `GATEWAY_API_TOKEN` are set in the pipeline. Startup logs channel registration; the ingest job retries sync each run. |
| LLM scoring skipped / budget error | Check `LLM_DAILY_BUDGET_USD`, `LLM_SCORE_STOP_USD` and `llm_usage` costs. Missing keys fail validation at startup. A `401`/`403` from OpenRouter fails hard; 429 is retried then cooled down. |
| Malformed LLM response | The affected batch is marked `LLM_PARSE_ERROR` and later batches continue; safe to retry after investigating. |
| Briefings not delivered | `TELEGRAM_BOT_TOKEN` and `TELEGRAM_BRIEFING_CHAT_ID` must be configured together; missing delivery is logged without message content. Check the scheduler log and `GET /health`. |
| Pipeline API 401/503 | Use `Authorization: Bearer $INTEL_API_TOKEN`; 503 means the token is not configured in the container. |

## Retention and cleanup

Retention is read from `$RUNTIME/config/groups.yaml` (`retention:` block) at startup and
scheduled daily at `cleanup_hour_utc`:15 UTC. To run it immediately (requires
the pipeline token):

```bash
curl -s -X POST http://127.0.0.1:8005/run/cleanup \
  -H "Authorization: Bearer $INTEL_API_TOKEN"
```

Or host-side (with pipeline dependencies installed and `DB_PATH`/`CONFIG_PATH`
pointing at the data): `./run_pipeline.sh cleanup`.

The response reports deleted row counts per table and the number of cached
LLM responses cleared. See [DATA.md](DATA.md#retention) for keys and defaults.
Cleanup requires exclusive write access to DuckDB; avoid running host-side
cleanup at the same time as the container is writing the same database.

## Backup and restore

Backups contain raw messages and possibly session credentials; encrypt them,
restrict permissions and store them outside the repository.

**Backup (planned maintenance window):**

1. Stop writers to get a consistent snapshot:
   `docker compose stop gateway intel-pipeline`.
2. Create a private backup directory on the host (for example
   `backups/$(date +%Y%m%d-%H%M%S)`; `backups/` is gitignored) with
   `chmod 700`.
3. From `$RUNTIME`, copy `db/intelligence.db` (and any
   `db/intelligence.db.wal`), `config/groups.yaml` and
   `gateway/config.json`. Only include `gateway/sessions/` if you need to back up account
   credentials; protect it accordingly.
4. Encrypt the archive (for example with `age` or `gpg`) and store it with
   appropriate access controls and retention. Do not commit or upload it
   unencrypted.
5. Restart the stack: `docker compose up -d gateway intel-pipeline`.

**Restore (temporary or real environment):**

1. Stop the stack: `docker compose stop intel-pipeline gateway`.
2. Restore the files into the same places under `$RUNTIME`.
3. Restore ownership to `HOST_UID:HOST_GID` (`chown -R` as above).
4. Start the stack and verify `/health/ready` for both services and an
   authenticated `GET /stats`.
5. Never test restores against real data in development; use a temporary
   directory and dummy data.

## Credential rotation checklist (owner action)

See [SECURITY.md](SECURITY.md#secrets-and-credential-rotation-checklist) for
the full checklist: rotate OpenRouter, gateway/pipeline tokens, Telegram bot
token, Telegram API credentials/session and optional Anthropic key; update
`.env` and MCP client configs; recreate containers; review provider usage and
sessions; run the secret scan. If a credential was ever present in git history,
rotate it and scrub that history separately.

## CI and local verification

```bash
python scripts/secret_scan.py
python -m pytest services/gateway/tests -q
python -m pytest services/intel-pipeline/tests -q
PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q
docker compose config -q
```

Run these in temporary/offline environments; no real Telegram login or live
container is required for the tests.
