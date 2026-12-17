# intel-mcp

Thin stdio MCP server for the generic Telegram intelligence stack. It exposes
gateway subscription management and classified-item queries to MCP clients
(Claude Desktop, Claude Code, Cursor, etc.) through the authenticated REST
APIs of the gateway and intel-pipeline.

It reads `config/groups.yaml` for group names and channel mappings. It does
not hold Telegram credentials or touch the Telegram session directly. See
[../../docs/MCP-SETUP.md](../../docs/MCP-SETUP.md) for installation and client
configuration.

Runs on the host (not containerised), launched by the MCP client over stdio.

## Tools (14)

| Tool | Backend | Purpose |
|---|---|---|
| `list_dialogs(limit=300)` | gateway | Every Telegram chat visible to the gateway session. |
| `list_active_channels()` | gateway | Channels currently monitored by the gateway. |
| `list_subscribers(group?)` | gateway | Webhook subscribers; optional label-prefix filter. Headers are already redacted by the gateway. |
| `list_groups()` | `config/groups.yaml` | Configured groups, filters, schedule and retention. |
| `channels_in_group(group)` | `config/groups.yaml` | Channels mapped to a group. |
| `subscribe(channel_ids, group, webhook_url?)` | gateway | Add channels (effective immediately, no restart) and subscribe them to the pipeline ingestion webhook with the `${INTEL_API_TOKEN}` placeholder header. |
| `unsubscribe(subscriber_ids)` | gateway | Remove subscribers. |
| `remove_channel(channel_id)` | gateway | Drop a channel and all its subscribers. |
| `prune_orphan_channels(dry_run=True)` | gateway | Find monitored channels missing from `/dialogs`; default dry run, `dry_run=False` removes them and their subscribers. |
| `recent_messages(channel_id, limit=20)` | gateway | Recent messages from a channel. |
| `suggest_group(channel_id, limit=15)` | Anthropic or local heuristic | Suggest a configured group from recent message samples. |
| `signals(group?, confidence?, since_hours=24, limit=50)` | intel-pipeline | Scored items (raw text included). |
| `briefing_draft(group)` | intel-pipeline | Briefing snapshot for a group. |
| `health()` | gateway + pipeline | Aggregated `/health` of downstream services. |

Notes:

- The client sends `Authorization: Bearer <GATEWAY_API_TOKEN>` to the gateway
  and `Authorization: Bearer <INTEL_API_TOKEN>` to the pipeline. If a token is
  configured empty, the client raises a clear error instead of calling without
  authentication.
- `subscribe` uses the pipeline `/ingest` webhook by default and stores the
  `X-Webhook-Token: ${INTEL_API_TOKEN}` placeholder in the gateway config. The
  gateway resolves it from its own environment, so `INTEL_API_TOKEN` must be
  present in both containers (Compose does this). For a custom `webhook_url`,
  configure that subscriber's authentication headers separately.
- The gateway listener checks the live channel map, so newly added channels are
  picked up without a restart.
- `suggest_group` sends up to 15 recent messages (max 400 chars each) to
  Anthropic only when `ANTHROPIC_API_KEY` is set; otherwise it uses a local
  keyword heuristic and sends nothing externally.
- `signals`, `recent_messages` and `briefing_draft` can return raw Telegram
  content or derived summaries. Treat tool output as sensitive.

## Config (env)

| Variable | Default | Notes |
|---|---|---|
| `GATEWAY_URL` | `http://localhost:8003` | Gateway REST base URL (host view). |
| `INTEL_PIPELINE_URL` | `http://localhost:8005` | Intel-pipeline base URL. |
| `GATEWAY_API_TOKEN` | empty (required) | Bearer token for gateway requests. |
| `INTEL_API_TOKEN` | empty (required) | Bearer token for pipeline requests. |
| `TELEGRAM_INTEL_ROOT` | repository root (auto-derived) | Directory containing `config/groups.yaml`. |
| `ANTHROPIC_API_KEY` | empty | Optional; enables LLM group suggestion. |
| `INTEL_MCP_SUGGEST_MODEL` | `claude-haiku-4-5-20251001` | Model when the optional key is set. |
| `INTEL_MCP_HTTP_TIMEOUT` | `10` | HTTP timeout in seconds. |

No API keys belong in this README or in committed `.mcp.json`; use
environment references and the MCP client's own env configuration.

## Install / run (stdio)

```bash
cd /ABSOLUTE/PATH/TO/telegram-listener/services/intel-mcp
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m app.main   # waits on stdio
```

Keep `.venv/` untracked. Register the server in your MCP client with the
absolute path to that interpreter and the environment variables listed above
(see `docs/MCP-SETUP.md`). Restart the MCP client after config changes.

## Tests

```bash
PYTHONPATH=services/intel-mcp python -m pytest services/intel-mcp/tests -q
```

Offline tests cover required/sent bearer headers, group loading from
`config/groups.yaml`, heuristic group suggestions, placeholder headers on
`subscribe` and the removal of domain-specific tools. No live backend is
required.
