# Security

This project is designed to run privately and locally. It handles Telegram
account credentials, raw channel messages and optional LLM API keys, so treat
the host, `.env`, session files and databases as sensitive.

## Security model and defaults

- **Localhost-only ports:** Compose publishes `127.0.0.1:8003` (gateway) and
  `127.0.0.1:8005` (pipeline) only. Nothing is bound to all interfaces. If you
  need remote access, place the services behind an authenticated TLS reverse
  proxy; do not expose them directly to a network or the internet.
- **Fail-closed authentication:** all mutating and sensitive endpoints require
  a bearer token. If the token variable is not configured, the API returns
  `503` (fail-closed); a missing or incorrect token returns `401`.
  - Gateway token: `GATEWAY_API_TOKEN` (`Authorization: Bearer` or
    `X-API-Token`).
  - Pipeline token: `INTEL_API_TOKEN` (`Authorization: Bearer` or
    `X-Webhook-Token` for `/ingest`).
  - MCP: the host-side client requires both tokens and refuses to make
    unauthenticated calls.
- **No resolved-secret exposure:** `GET /subscribers` never returns stored or
  resolved webhook headers; it reports only `headers_configured`. Gateway
  config persists placeholders (`${VAR}`) and writes atomically; resolved
  values exist only in memory.
- **Least-privilege environment:** Compose does not use `env_file: .env` for
  containers. It interpolates `.env` and passes each service only the
  variables listed in `docker-compose.yml`. The gateway gets Telegram
  credentials, polling settings, `GATEWAY_API_TOKEN` and `INTEL_API_TOKEN`
  (needed to resolve the pipeline webhook placeholder). The pipeline gets its
  own token, the gateway token for outbound calls, OpenRouter credentials,
  Telegram bot delivery settings and pipeline tunables. No credential from
  another service or unrelated domain is injected.
- **Container hardening:** non-root user, `read_only: true`, `tmpfs: /tmp`,
  `cap_drop: [ALL]`, `no-new-privileges:true`, minimal packages, pinned
  dependencies and pinned base image tags. Bind mounts (the runtime
  directory, `TL_RUNTIME_DIR`) must be owned by `HOST_UID:HOST_GID` (default
  1000:1000).
- **Log redaction:** gateway and pipeline logs contain message metadata,
  counters, labels and status codes — never raw message bodies, session
  credentials, resolved headers or full webhook URLs. Briefing delivery does
  not print message content when the bot token is missing.
- **Repository hygiene:** `.env`, sessions, databases, WAL files, runtime
  `config.json` and local overrides are gitignored. `scripts/secret_scan.py`
  scans tracked files for credential patterns, personal host paths and
  repository hygiene rules; CI runs it before tests.

## Endpoint access matrix

| Service | Public (no token) | Token required |
|---|---|---|
| gateway | `GET /health`, `GET /health/ready` | `GET/POST/DELETE /channels`, `GET/POST/DELETE /subscribers`, `GET /messages/recent`, `GET /messages/history`, `GET /dialogs`, `POST /setup/request-code`, `POST /setup/verify-code` |
| intel-pipeline | `GET /health`, `GET /health/ready` | `POST /ingest`, `GET /stats`, `GET /signals`, `GET /stories`, `POST /feedback`, `GET /briefing/{group}`, `POST /run/{step}` |

Health endpoints are intentionally unauthenticated so container healthchecks
work, and expose only liveness/readiness state (the gateway `/health` does not
return counts, stats, message content or secrets).

## Telegram session and setup handling

- The gateway holds one Telegram user session under
  `<TL_RUNTIME_DIR>/gateway/sessions/`. The directory is outside the checkout and the files
  are full account credentials; restrict host permissions (for example
  `chmod 700` on the directory and `chmod 600` on the session files).
- `/setup/request-code` and `/setup/verify-code` are authenticated. Prefer
  performing setup on localhost over an SSH tunnel or local terminal. The
  phone number can be passed in the request or via `TELEGRAM_PHONE`.
- After login the old client is disconnected and the supervisor reconnects
  once with a single set of handlers/tasks. There is no duplicate handler
  registration on re-login.
- To revoke access, log out the session from Telegram (Devices/Sessions) or
  call Telethon's logout, stop the container, delete the session files and
  re-authenticate. Do this immediately if a session file is exposed.

## Secrets and credential rotation checklist

No secret values belong in code, docs, issues, commit messages, fixtures or
logs. Use `.env` (gitignored) locally and a secret manager for deployments.

Rotate credentials when exposure is suspected or on a regular schedule. These
actions are for the repository owner/operator; this repository does not rotate
anything automatically:

1. **OpenRouter API key** — revoke the old key in the OpenRouter dashboard,
   create a new one, update `OPENROUTER_API_KEY` in `.env`, recreate the
   pipeline container. Review usage/billing for unexpected calls.
2. **Service tokens** — generate new `GATEWAY_API_TOKEN` and `INTEL_API_TOKEN`
   with `openssl rand -hex 32`, update `.env` and every MCP client configuration
   using them, then recreate both containers. Keep the two tokens distinct.
3. **Telegram bot token** — revoke via BotFather, update `TELEGRAM_BOT_TOKEN`,
   recreate the pipeline container.
4. **Telegram API credentials / session** — if the API hash or a session file
   may have leaked, create a new API app at https://my.telegram.org, log out
   the old session from Telegram, delete the old session files and re-run the
   authenticated setup flow. Review active sessions.
5. **Anthropic API key** (optional MCP suggestion feature) — rotate in the
   Anthropic console and update the host MCP environment if used.
6. **Check for exposure** — run `python scripts/secret_scan.py`, inspect logs
   and provider usage, and check any clones/forks/CI artifacts that could
   contain old values. If a credential was ever committed to git history,
   rotate it and scrub the history separately from this repository's normal
   commits.
7. **Local cleanup** — remove old `.env` backups, shell history entries and
   old session copies from machines that no longer need them.

## Data and external processing

Raw message text and source metadata are sent to OpenRouter for optional LLM
scoring/story matching and, on explicit `suggest_group` calls, to Anthropic
when an Anthropic key is configured. See [DATA.md](DATA.md) for the exact
fields, per-channel opt-out (`llm_enabled: false`) and the
`OPENROUTER_DATA_COLLECTION` setting. Do not add channels whose content may
not leave your environment unless you disable LLM processing for them.

## Backups and local data

Backups of `db/intelligence.db`, `config.json` and session files are sensitive:
they contain raw messages and credentials. Store them encrypted, restrict who
can read them, and follow [RUNBOOK.md](RUNBOOK.md#backup-and-restore). Never
commit backups or databases.

## Offline and CI verification

```bash
python scripts/secret_scan.py
python -m pytest services/gateway/tests -q
python -m pytest services/intel-pipeline/tests -q
PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q
docker compose config -q
```

## Known security limitations and open items

These are documented honestly rather than presented as finished:

- No built-in TLS/reverse proxy, rate limiting or CORS/CSRF policy; deploy
  behind a local authenticated proxy if remote access or stricter abuse
  controls are needed.
- Webhook fan-out has no persistent outbox, retry/backoff or payload signing;
  a failed delivery is counted and logged but not retried automatically.
- Alert delivery is not durably deduplicated across scheduler restarts.
- Setup endpoints remain available while the gateway runs (authenticated);
  restrict host access to `127.0.0.1` and consider blocking them in production.
- Credential rotation and history scrubbing are maintainer operations and are
  not automated by this codebase.

## Reporting a vulnerability

Do not open a public issue containing credentials or raw message content.
Report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/Trilokx/telegram-listener/security/advisories/new);
see [SECURITY.md](../SECURITY.md) for scope and response expectations.
