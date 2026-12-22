# Agent setup

This guide helps an assistant or operator start using Telegram Listener safely
on a workstation. It uses generic examples only and contains no real channels,
chat IDs, credentials or personal paths.

## 1. Prepare the repository locally

```bash
git clone https://github.com/Trilokx/telegram-listener.git
cd telegram-listener
cp .env.example .env
chmod 600 .env
```

Edit `.env` and fill in:

- `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` (from https://my.telegram.org)
- `GATEWAY_API_TOKEN` and `INTEL_API_TOKEN` (distinct values; generate with
  `openssl rand -hex 32`)
- `OPENROUTER_API_KEY`, `OPENROUTER_JEV_MODEL`
- optionally `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BRIEFING_CHAT_ID`
- `HOST_UID` / `HOST_GID` if your host user is not 1000:1000

Never paste real values into chats, tickets, docs or commits.

## 2. Start and verify

```bash
./scripts/init_runtime.sh --new-database   # first install only
docker compose up -d --build
docker compose ps
curl -s http://127.0.0.1:8003/health
curl -sf http://127.0.0.1:8003/health/ready
curl -s http://127.0.0.1:8005/health
curl -sf http://127.0.0.1:8005/health/ready
```

If the gateway is disconnected, complete the authenticated one-time login in
[RUNBOOK.md](RUNBOOK.md#initial-telegram-login). The gateway reconnects
automatically with backoff and reports readiness through `/health/ready`.

## 3. Configure channels and groups

- Inspect available Telegram dialogs through the authenticated gateway:
  `GET http://127.0.0.1:8003/dialogs` with the gateway token.
- Add channels and subscribers through the gateway API or `intel-mcp`.
- Add optional grouping/filters in `~/.local/state/telegram-listener/config/groups.yaml` using your own numeric
  channel IDs. Channels without an explicit mapping use `defaults`.
- Keep `config/groups.yaml` free of secrets; it is committed as a generic
  template and should not contain real private identifiers if the repository
  is shared.

## 4. Connect the MCP server (optional)

Follow [MCP-SETUP.md](MCP-SETUP.md). The MCP needs `GATEWAY_API_TOKEN` and
`INTEL_API_TOKEN` and uses localhost backend URLs.

## 5. Agent behaviour rules

- Use the MCP tools or authenticated REST endpoints; never bypass tokens.
- Treat raw messages, channel names and briefings as private. Do not print or
  share them unless the user asked in that session.
- Before destructive actions (`remove_channel`, `unsubscribe`,
  `prune_orphan_channels(dry_run=False)`), confirm with the user.
- For LLM suggestions, be aware that `suggest_group` may send channel samples
  to Anthropic if a key is configured; otherwise it is local.
- Do not modify `.env`, session files, `db/intelligence.db` or runtime
  `config.json` without explicit instruction, and never commit them.
- Report blockers (for example disconnected gateway, missing token, budget
  reached) plainly; see troubleshooting in [RUNBOOK.md](RUNBOOK.md).

## 6. Offline checks

```bash
python scripts/secret_scan.py
python -m pytest services/gateway/tests -q
python -m pytest services/intel-pipeline/tests -q
PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q
docker compose config -q
```
