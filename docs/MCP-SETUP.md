# MCP setup

`intel-mcp` is a host-side stdio MCP server that wraps the authenticated
gateway and intel-pipeline APIs and reads `config/groups.yaml` for group
discovery. It does not hold Telegram credentials itself.

## Prerequisites

1. The stack is running locally (`docker compose up -d --build`) and both
   services are ready:
   - `curl -sf http://127.0.0.1:8003/health/ready`
   - `curl -sf http://127.0.0.1:8005/health/ready`
2. You have the same `GATEWAY_API_TOKEN` and `INTEL_API_TOKEN` values as in
   the root `.env`. The MCP refuses to make unauthenticated backend calls.

## Install

```bash
cd services/intel-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# Smoke test import (waits on stdio; Ctrl-C to exit)
.venv/bin/python -m app.main
```

Keep `.venv/` untracked. Do not commit tokens or personal absolute paths.

## MCP client configuration

Replace `/ABSOLUTE/PATH/TO/telegram-listener` with your local checkout path
and provide the tokens through your MCP client's environment (or a local
secret manager). Never write literal tokens into a committed `.mcp.json`.

```json
{
  "mcpServers": {
    "telegram-intel": {
      "command": "/ABSOLUTE/PATH/TO/telegram-listener/services/intel-mcp/.venv/bin/python",
      "args": ["-m", "app.main"],
      "cwd": "/ABSOLUTE/PATH/TO/telegram-listener/services/intel-mcp",
      "env": {
        "GATEWAY_URL": "http://localhost:8003",
        "INTEL_PIPELINE_URL": "http://localhost:8005",
        "GATEWAY_API_TOKEN": "set-in-your-client",
        "INTEL_API_TOKEN": "set-in-your-client",
        "TELEGRAM_INTEL_ROOT": "/ABSOLUTE/PATH/TO/.local/state/telegram-listener"
      }
    }
  }
}
```

The repository `.mcp.json` is a portable template with placeholder paths and
`${VAR}` references. `${VAR}` expansion depends on the MCP client; if your
client does not expand placeholders, set the values in the client's own
environment configuration.

## Environment variables

| Variable | Default | Notes |
|---|---|---|
| `GATEWAY_URL` | `http://localhost:8003` | Gateway base URL (host view). |
| `INTEL_PIPELINE_URL` | `http://localhost:8005` | Pipeline base URL. |
| `GATEWAY_API_TOKEN` | empty (required) | Bearer token for gateway calls. |
| `INTEL_API_TOKEN` | empty (required) | Bearer token for pipeline calls. |
| `TELEGRAM_INTEL_ROOT` | repository root auto-derived | Directory containing `config/groups.yaml`; point it at the runtime directory to use the live file. |
| `ANTHROPIC_API_KEY` | empty | Optional; enables LLM-backed `suggest_group`; otherwise local heuristics. |
| `INTEL_MCP_SUGGEST_MODEL` | `claude-haiku-4-5-20251001` | Model when the optional key is set. |
| `INTEL_MCP_HTTP_TIMEOUT` | `10` | HTTP timeout in seconds. |

## Typical workflow

1. `list_groups()` — see configured groups from `config/groups.yaml`.
2. `list_dialogs(limit=300)` — find channel IDs visible to the gateway session.
3. `suggest_group(channel_id)` — get a heuristic or LLM suggestion (uses the
   optional Anthropic key or sends nothing externally).
4. `subscribe(channel_ids=[...], group="research")` — adds the channel(s) to
   the gateway (the live listener picks them up without a restart) and creates
   a subscriber to the pipeline ingestion endpoint with the
   `${INTEL_API_TOKEN}` placeholder resolved by the gateway.
5. `signals(group="research")` / `briefing_draft(group="research")` — read
   classified results after the pipeline scores them.
6. `health()` — aggregate downstream health.

To route a channel to a custom webhook, pass `webhook_url` explicitly and
configure that subscriber's authentication headers separately; the default
placeholder header is only applied to the pipeline ingestion endpoint.

## Data and privacy

`recent_messages`, `suggest_group`, `signals` and `briefing_draft` can return
raw Telegram content or derived summaries. Treat tool output as sensitive and
do not paste it into public places. Only `suggest_group` sends message samples
to Anthropic, and only when `ANTHROPIC_API_KEY` is configured. For raw Telegram
account operations beyond this MCP (joining/leaving chats, sending messages),
use a separate client with its own explicit permissions and pinned version;
this repository does not bundle one.

## Troubleshooting

- **401/503 from backend:** verify tokens match `.env` and containers were
  recreated after changing values (`docker compose up -d gateway intel-pipeline`).
- **403/404 on pipeline:** ensure the pipeline is running and the group name
  exists in `config/groups.yaml`.
- **No dialogs:** the gateway session may be disconnected; check
  `http://127.0.0.1:8003/health/ready` and the gateway logs.
- **Tests:** `PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q`.
