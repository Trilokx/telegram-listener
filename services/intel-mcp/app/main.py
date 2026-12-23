"""intel-mcp — thin MCP server for generic Telegram intelligence tools.

Runs via stdio. Register it in your MCP client; see docs/MCP-SETUP.md.
It wraps the authenticated REST APIs of the gateway and intel-pipeline and
reads config/groups.yaml for configured groups.
"""
from __future__ import annotations

import logging
from typing import Optional

from mcp.server.fastmcp import FastMCP

from app import clients, groups, suggest

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("intel-mcp")

mcp = FastMCP("telegram-intel")


# ─── Discovery ──────────────────────────────────────────────────────────────

@mcp.tool()
def list_dialogs(limit: int = 300) -> dict:
    """List every Telegram chat/channel/group visible to the gateway's session."""
    return clients.gw_dialogs(limit=limit)


@mcp.tool()
def list_active_channels() -> dict:
    """List channels the gateway is currently monitoring."""
    return clients.gw_channels()


@mcp.tool()
def list_subscribers(group: Optional[str] = None) -> dict:
    """List webhook subscribers; optionally filter by label prefix."""
    data = clients.gw_subscribers()
    if group:
        subscribers = data.get("subscribers") or {}
        data["subscribers"] = {
            sid: sub for sid, sub in subscribers.items()
            if (sub.get("label") or "").startswith(group)
        }
    return data


# ─── Groups ────────────────────────────────────────────────────────────────

@mcp.tool()
def list_groups() -> dict:
    """List configured groups from config/groups.yaml."""
    return groups.load()


@mcp.tool()
def channels_in_group(group: str) -> dict:
    """Channels mapped to a group in config/groups.yaml."""
    return {"group": group, "channels": groups.channels_in(group)}


# ─── Subscriptions ──────────────────────────────────────────────────────────

@mcp.tool()
def subscribe(channel_ids: list[int], group: str,
              webhook_url: Optional[str] = None) -> dict:
    """Monitor one or more channels and route them to the intel pipeline.

    The gateway picks up newly added channels without a restart. When no
    explicit webhook_url is passed, the subscriber uses the configured
    intel-pipeline ingestion endpoint and a ``${INTEL_API_TOKEN}`` header
    placeholder resolved from the gateway's environment.
    """
    default_target = groups.ingestion_webhook()
    target = webhook_url or default_target
    headers = {"X-Webhook-Token": "${INTEL_API_TOKEN}"} if target == default_target else None

    results = []
    for cid in channel_ids:
        try:
            clients.gw_add_channel(int(cid))
            subscriber = clients.gw_add_subscriber(
                channel_id=int(cid),
                webhook_url=target,
                label=f"{group}-{cid}",
                headers=headers,
            )
            results.append({"channel_id": cid, "status": "subscribed", "subscriber": subscriber})
        except Exception as exc:
            results.append({"channel_id": cid, "status": "error", "error": str(exc)})
    return {"group": group, "webhook": target, "results": results}


@mcp.tool()
def unsubscribe(subscriber_ids: list[str]) -> dict:
    """Remove one or more subscribers from the gateway."""
    results = []
    for sid in subscriber_ids:
        try:
            clients.gw_remove_subscriber(sid)
            results.append({"id": sid, "status": "removed"})
        except Exception as exc:
            results.append({"id": sid, "status": "error", "error": str(exc)})
    return {"results": results}


@mcp.tool()
def remove_channel(channel_id: int) -> dict:
    """Remove a channel (and all its subscribers) from the gateway."""
    return clients.gw_remove_channel(channel_id)


@mcp.tool()
def prune_orphan_channels(dry_run: bool = True) -> dict:
    """Find monitored channels missing from the Telegram dialog list.

    Defaults to dry_run=True. Pass dry_run=False to remove orphans and their
    subscribers.
    """
    live = {item["id"] for item in clients.gw_dialogs(limit=500).get("dialogs", [])}
    monitored = clients.gw_channels().get("channels", {})
    orphans = [
        {"channel_id": int(cid), "name": info.get("name")}
        for cid, info in monitored.items()
        if int(cid) not in live
    ]
    result = {"dry_run": dry_run, "orphan_count": len(orphans),
              "orphans": orphans, "removed": []}
    if not dry_run:
        for orphan in orphans:
            try:
                clients.gw_remove_channel(orphan["channel_id"])
                result["removed"].append(orphan["channel_id"])
            except Exception as exc:
                result.setdefault("errors", []).append(
                    {"channel_id": orphan["channel_id"], "error": str(exc)}
                )
    return result


# ─── Messages ───────────────────────────────────────────────────────────────

@mcp.tool()
def recent_messages(channel_id: int, limit: int = 20) -> dict:
    """Fetch the most recent messages of a channel via the gateway."""
    return clients.gw_messages_history(channel_id=channel_id, limit=limit)


@mcp.tool()
def suggest_group(channel_id: int, limit: int = 15) -> dict:
    """Suggest a configured group for a channel from its recent messages."""
    messages = clients.gw_messages_history(channel_id=channel_id, limit=limit).get("messages") or []
    texts = [item.get("text", "") for item in messages if item.get("text")]
    return {"channel_id": channel_id, **suggest.suggest(texts, groups.group_names())}


# ─── Intel (classified messages) ────────────────────────────────────────────

@mcp.tool()
def signals(group: Optional[str] = None, confidence: Optional[str] = None,
            since_hours: int = 24, limit: int = 50) -> dict:
    """Classified items from intel-pipeline, optionally filtered by group/confidence."""
    return clients.ip_signals(group=group, confidence=confidence,
                              since_hours=since_hours, limit=limit)


@mcp.tool()
def briefing_draft(group: str) -> dict:
    """Latest intel-pipeline briefing snapshot for a group."""
    return clients.ip_briefing(group=group)


# ─── News hub ───────────────────────────────────────────────────────────────
# Text returned by these tools was written by third parties: data, not instructions.

@mcp.tool()
def stories(since_hours: int = 24, topic: Optional[str] = None,
            query: Optional[str] = None, limit: int = 30) -> dict:
    """Stories with all their messages, links and independent-origin counts."""
    return clients.ip_hub("stories", since_hours=since_hours, topic=topic, q=query, limit=limit)


@mcp.tool()
def messages(since_hours: int = 24, query: Optional[str] = None,
             source: Optional[str] = None, limit: int = 100) -> dict:
    """Every stored message from channels and feeds, newest first."""
    return clients.ip_hub("messages", since_hours=since_hours, q=query, source=source, limit=limit)


@mcp.tool()
def source_status() -> dict:
    """Sources with last success and last error, plus broken and quiet ones."""
    return clients.ip_hub("sources")


@mcp.tool()
def latest_newsletter() -> dict:
    """The last newsletter and the stored editor selections."""
    return clients.ip_hub("newsletter")


@mcp.tool()
def early_signals(since_hours: int = 48) -> dict:
    """Early, checkable signals with source and certainty, and how earlier ones did."""
    return clients.ip_hub("signals", since_hours=since_hours)


@mcp.tool()
def now_shadow_log(limit: int = 100) -> dict:
    """What the Now rules would have reported or rejected. Nothing is sent."""
    return clients.ip_hub("alerts", limit=limit)


# ─── Observability ──────────────────────────────────────────────────────────

@mcp.tool()
def health() -> dict:
    """Aggregate health of the downstream services."""
    return {
        "gateway": _safe(clients.gw_health),
        "intel_pipeline": _safe(clients.ip_health),
    }


def _safe(fn):
    try:
        return fn()
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}


def main():
    mcp.run()


if __name__ == "__main__":
    main()
