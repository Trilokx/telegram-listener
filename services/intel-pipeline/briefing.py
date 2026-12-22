"""
Intelligence pipeline — briefing generator and Telegram delivery.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

import processor
import storage

log = logging.getLogger("intel-pipeline.briefing")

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


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ─── Telegram Delivery ──────────────────────────────────────────────────

def send_telegram(message: str, chat_id: str | None = None) -> bool:
    """Send a briefing via the Telegram Bot API; never prints message content."""
    chat_id = chat_id or os.getenv("TELEGRAM_BRIEFING_CHAT_ID")
    if not chat_id:
        log.warning(
            "TELEGRAM_BRIEFING_CHAT_ID is not set; briefing not sent (%d chars)",
            len(message),
        )
        return False

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        log.warning(
            "TELEGRAM_BOT_TOKEN is not configured; skipping Telegram delivery (%d chars)",
            len(message),
        )
        return False

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        resp = httpx.post(
            url,
            json={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
        if resp.status_code != 200:
            log.warning("Telegram delivery returned HTTP %d", resp.status_code)
        return resp.status_code == 200
    except Exception as exc:
        log.warning("Telegram delivery failed (%s)", type(exc).__name__)
        return False


# ─── Briefing Generator ─────────────────────────────────────────────────

def generate_group_briefing(group_name: str, hours: int = 2) -> str | None:
    """Generate briefing text for one group; None for a ``digest: false`` group."""
    exclusions = processor.digest_exclusions(load_config())
    if group_name in exclusions[0]:
        return None
    hidden, hidden_params = processor.digest_filter_sql(exclusions)
    conn = get_db()
    cutoff = _utcnow_naive() - timedelta(hours=hours)
    try:
        signals = conn.execute(
            f"""
            SELECT
                m.llm_verdict,
                m.llm_confidence,
                m.llm_tags,
                m.source_name,
                m.received_at::VARCHAR as received_at
            FROM messages m
            LEFT JOIN source_weights sw ON sw.source_id = m.source_id
            WHERE m.group_name = ?
              AND m.processed = TRUE
              AND m.signal IS NOT NULL
              AND m.received_at > ?{hidden}
            ORDER BY m.signal * COALESCE(sw.weight, 1.0) DESC,
                m.received_at DESC
            LIMIT 15
            """,
            (group_name, cutoff, *hidden_params),
        ).fetchall()
    finally:
        conn.close()

    if not signals:
        return None

    conf_marker = {"HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🔴"}
    time_now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    header = f"📊 {group_name.upper()} BRIEFING | {time_now} | {len(signals)} items\n"
    header += "=" * 40 + "\n\n"

    items = []
    for verdict, confidence, _tags, source, received in signals:
        marker = conf_marker.get(confidence, "⚪")
        recv_short = received[11:16] if received and len(received) > 16 else "??:??"
        verdict_clean = (verdict or "(no verdict)")[:300].strip()
        if verdict and len(verdict) > 300:
            verdict_clean += "..."
        items.append(f"{marker} [{recv_short}] {verdict_clean}\n   Source: {source}")

    return header + "\n\n".join(items)


def _selected_groups(config: dict) -> list[str]:
    groups = list((config.get("groups", {}) or {}).keys())
    if groups:
        return groups
    return ["general"]


def generate_morning_briefing() -> str:
    """Generate the morning briefing for the configured groups."""
    config = load_config()
    schedule = config.get("schedule", {}) or {}
    groups = (
        (schedule.get("morning_briefing", {}) or {}).get("groups")
        or _selected_groups(config)
    )
    time_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    header = f"🌅 MORNING BRIEFING | {time_now}\n" + "=" * 40 + "\n\n"

    briefings = []
    for group in groups:
        briefing = generate_group_briefing(group, hours=12)
        if briefing:
            briefings.append(briefing.split("\n\n", 1)[-1])

    if not briefings:
        return f"🌅 Morning briefing | {time_now} | No items in the last 12 hours"
    return header + "\n\n---\n\n".join(briefings)


# ─── Scheduled Briefings ──────────────────────────────────────────────────

def run_evening_briefing() -> bool:
    """Send one combined evening briefing (no duplicate per-group sends)."""
    config = load_config()
    time_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    header = f"🌙 EVENING BRIEFING | {time_now}\n" + "=" * 40 + "\n\n"

    briefings = []
    for group_name in _selected_groups(config):
        briefing = generate_group_briefing(group_name, hours=8)
        if briefing:
            briefings.append(briefing.split("\n\n", 1)[-1])

    if briefings:
        return send_telegram(header + "\n---\n\n".join(briefings))
    return send_telegram(f"🌙 Evening briefing | {time_now} | No items in the last 8 hours")


def run_morning_briefing() -> bool:
    briefing = generate_morning_briefing()
    return send_telegram(briefing) if briefing else False


def run_hourly_briefing() -> int:
    """Send a short briefing per group for the last hour."""
    config = load_config()
    sent = 0
    for group_name in _selected_groups(config):
        briefing = generate_group_briefing(group_name, hours=1)
        if briefing and send_telegram(briefing):
            sent += 1
    return sent


# ─── Alerts (high confidence only) ────────────────────────────────────────

def send_high_confidence_alert() -> int:
    """Send alerts for HIGH-confidence items in the last 15 minutes."""
    hidden, hidden_params = processor.digest_filter_sql(
        processor.digest_exclusions(load_config())
    )
    conn = get_db()
    cutoff = _utcnow_naive() - timedelta(minutes=15)
    try:
        alerts = conn.execute(
            f"""
            SELECT m.llm_verdict, m.source_name, m.group_name
            FROM messages m
            WHERE m.processed = TRUE
              AND m.llm_confidence = 'HIGH'
              AND m.llm_verdict NOT IN ('FILTERED', 'DEDUP', 'NO SIGNAL',
                                        'LLM_DISABLED', 'LLM_PARSE_ERROR')
              AND m.received_at > ?{hidden}
            ORDER BY m.received_at DESC
            LIMIT 5
            """,
            (cutoff, *hidden_params),
        ).fetchall()
    finally:
        conn.close()

    sent = 0
    for verdict, source, group in alerts:
        msg = f"🚨 HIGH CONFIDENCE ALERT\n\n🟢 {verdict}\nGroup: {group}\nSource: {source}"
        if send_telegram(msg):
            sent += 1
    return sent


# ─── Status Report ───────────────────────────────────────────────────────

def status_report() -> dict:
    """Return a status overview of stored items."""
    conn = get_db()
    try:
        total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        processed = conn.execute("SELECT COUNT(*) FROM messages WHERE processed = TRUE").fetchone()[0]
        pending = total - processed
        by_group = conn.execute(
            """
            SELECT group_name, COUNT(*) as count
            FROM messages
            GROUP BY group_name
            """
        ).fetchall()
        by_confidence = conn.execute(
            """
            SELECT llm_confidence, COUNT(*) as count
            FROM messages
            WHERE processed = TRUE
            GROUP BY llm_confidence
            """
        ).fetchall()
    finally:
        conn.close()

    return {
        "total_messages": total,
        "processed": processed,
        "pending": pending,
        "by_group": dict(by_group),
        "by_confidence": dict(by_confidence),
    }


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python briefing.py [hourly|morning|evening|alert|report|briefing]")
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == "hourly":
        print(f"Sent {run_hourly_briefing()} briefings")
    elif cmd == "morning":
        run_morning_briefing()
    elif cmd == "evening":
        run_evening_briefing()
    elif cmd == "alert":
        print(f"Sent {send_high_confidence_alert()} alerts")
    elif cmd == "report":
        print(json.dumps(status_report(), indent=2))
    elif cmd == "briefing":
        config = load_config()
        groups = _selected_groups(config)
        group = sys.argv[2] if len(sys.argv) > 2 else groups[0]
        result = generate_group_briefing(group, hours=2)
        print(result if result else "No items")
