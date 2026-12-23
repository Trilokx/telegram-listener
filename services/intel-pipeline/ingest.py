"""Listener ingest — pulls monitored channels and stores new messages in DuckDB."""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

import storage

log = logging.getLogger("intel-pipeline.ingest")

# ─── Config ─────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent.parent.parent
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", str(BASE_DIR / "config" / "groups.yaml")))
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "db" / "intelligence.db")))
LISTENER_URL = os.getenv("GATEWAY_URL", "http://localhost:8003")


def get_db():
    return storage.connect(DB_PATH)


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as config_file:
        return yaml.safe_load(config_file) or {}


def _gateway_headers() -> dict:
    token = os.getenv("GATEWAY_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GATEWAY_API_TOKEN environment variable not set")
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


# ─── Channel Registration ─────────────────────────────────────────────────

def get_channel_group_map(config: dict) -> dict:
    """Map channel_id → group_name + type + filter from groups.yaml."""
    mapping = {}
    for group_name, group_config in (config.get("groups", {}) or {}).items():
        for channel in (group_config or {}).get("channels", []) or []:
            mapping[str(channel["channel_id"])] = {
                "group_name": group_name,
                "type": channel.get("type", "news"),
                "filter": channel.get("filter", {}) or {},
            }
    return mapping


def resolve_channel_info(config: dict, channel_id) -> dict:
    """Resolve group metadata, falling back to configured defaults."""
    mapping = get_channel_group_map(config)
    cid = str(channel_id)
    if cid in mapping:
        return mapping[cid]
    defaults = config.get("defaults", {}) or {}
    return {
        "group_name": defaults.get("group", "general"),
        "type": defaults.get("type", "news"),
        "filter": defaults.get("filter", {}) or {},
    }


def register_channels_from_listener() -> int:
    """Read monitored channels from the gateway and upsert them into DuckDB."""
    config = load_config()
    mapping = get_channel_group_map(config)
    headers = _gateway_headers()
    try:
        resp = httpx.get(f"{LISTENER_URL}/channels", headers=headers, timeout=10)
        resp.raise_for_status()
        channels = resp.json().get("channels", {}) or {}
    except Exception as exc:
        log.warning("Could not fetch monitored channels from gateway (%s)", type(exc).__name__)
        return 0

    defaults = config.get("defaults", {}) or {}
    conn = get_db()
    registered = 0
    try:
        for cid_str, info in channels.items():
            cid = int(cid_str)
            name = (info or {}).get("name") or f"channel_{cid}"
            mapped = mapping.get(str(cid), {
                "group_name": defaults.get("group", "general"),
                "type": defaults.get("type", "news"),
                "filter": defaults.get("filter", {}) or {},
            })
            conn.execute(
                """
                INSERT OR REPLACE INTO channels
                    (channel_id, name, group_name, channel_type, filter_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    name,
                    mapped["group_name"],
                    mapped["type"],
                    json.dumps(mapped.get("filter", {})),
                ),
            )
            registered += 1
        conn.commit()
    finally:
        conn.close()
    log.info("Registered %d channels from gateway", registered)
    return registered


# ─── Message Fetching ────────────────────────────────────────────────────

def fetch_recent_messages(channel_id: str, limit: int = 20) -> list[dict]:
    """Fetch recent messages for a single channel from the gateway."""
    try:
        resp = httpx.get(
            f"{LISTENER_URL}/messages/history",
            params={"channel_id": channel_id, "limit": limit},
            headers=_gateway_headers(),
            timeout=15,
        )
        if resp.status_code == 200:
            return resp.json().get("messages", []) or []
        log.warning("Gateway history for channel %s returned HTTP %d", channel_id, resp.status_code)
    except Exception as exc:
        log.warning("Gateway history request failed for channel %s (%s)", channel_id, type(exc).__name__)
    return []


def already_seen(source_id: str, message_id: int, conn=None) -> bool:
    """Return True if this source/message-id pair is already stored."""
    own_conn = conn is None
    db = conn or get_db()
    try:
        row = db.execute(
            "SELECT 1 FROM messages WHERE source_id = ? AND message_hash = ?",
            (str(source_id), str(message_id)),
        ).fetchone()
        return row is not None
    finally:
        if own_conn:
            db.close()


def published_at(value: str | None) -> datetime | None:
    """The message's own time as naive UTC, never later than now."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return min(parsed, datetime.now(timezone.utc).replace(tzinfo=None))


def spam_only(filter_config: dict) -> dict:
    """Everything is stored except spam; other filters apply at selection time."""
    return {"keywords_banned": (filter_config or {}).get("keywords_banned") or []}


# ─── Main Ingest Loop ───────────────────────────────────────────────────

def ingest_channel(channel_id: str, channel_name: str, group_name: str,
                   channel_type: str, filter_config: dict) -> int:
    """Fetch messages for one channel, apply filters, and store new items."""
    messages = fetch_recent_messages(channel_id, limit=30)
    if not messages:
        return 0

    from processor import should_process_message

    conn = get_db()
    stored = 0
    try:
        for msg in messages:
            msg_id = msg.get("id", 0)
            raw_text = msg.get("text", "") or ""
            if not raw_text.strip():
                continue
            if already_seen(channel_id, msg_id, conn=conn):
                continue
            if not should_process_message(raw_text, str(channel_id), spam_only(filter_config)):
                continue
            try:
                conn.execute(
                    """
                    INSERT INTO messages (source_id, source_name, group_name, type, raw_text,
                                          message_hash, published_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(channel_id),
                        channel_name,
                        group_name,
                        channel_type,
                        raw_text[:4096],
                        str(msg_id),
                        published_at(msg.get("date")),
                    ),
                )
                stored += 1
            except Exception as exc:
                log.warning("Insert failed for channel %s message %s (%s)", channel_id, msg_id, type(exc).__name__)
        conn.commit()
    finally:
        conn.close()
    return stored


def run_ingest() -> int:
    """Pull new messages for every registered channel."""
    try:
        register_channels_from_listener()
    except Exception as exc:
        log.warning("Channel sync failed (%s); continuing with registered channels", type(exc).__name__)

    conn = get_db()
    try:
        # Channels switched off through the bot are not read; they stay joined.
        channels = conn.execute(
            """
            SELECT channel_id, name, group_name, channel_type, filter_json
            FROM channels
            WHERE CAST(channel_id AS VARCHAR) NOT IN (
                SELECT source_id FROM source_state WHERE NOT enabled)
            """
        ).fetchall()
    finally:
        conn.close()

    log.info("Ingest start — %d channels to check", len(channels))
    total_stored = 0
    for cid, name, group_name, channel_type, filter_json in channels:
        try:
            filter_config = json.loads(filter_json) if filter_json else {}
        except (TypeError, ValueError):
            filter_config = {}
        stored = ingest_channel(str(cid), name, group_name, channel_type, filter_config)
        if stored > 0:
            log.info("Channel %s: %d new messages", cid, stored)
            total_stored += stored
        time.sleep(0.5)  # gentle pacing for the gateway API

    log.info("Ingest done — %d new messages", total_stored)
    return total_stored


if __name__ == "__main__":
    register_channels_from_listener()
    run_ingest()
