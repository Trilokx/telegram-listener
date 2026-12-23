"""Retention cleanup driven by the single ``retention`` block in groups.yaml."""

from __future__ import annotations

import logging
import os
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

import storage

log = logging.getLogger("intel-pipeline.retention")

BASE_DIR = Path(__file__).parent.parent.parent

DEFAULT_RETENTION = {
    "messages_days": 14,
    "message_days_by_group": {},
    "stories_days": 30,
    "story_events_days": 30,
    "llm_usage_days": 30,
    "llm_response_text_hours": 24,
    "dedup_log_days": 30,
    "runs_days": 30,
    "message_steps_days": 30,
    "feedback_days": 14,
    "cleanup_hour_utc": 3,
}


def _positive_number(name: str, value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"retention.{name} must be a number") from exc
    if number <= 0:
        raise ValueError(f"retention.{name} must be positive")
    return number


def normalize_retention(raw: dict | None) -> dict:
    """Validate and merge a retention config block with safe defaults."""
    result = deepcopy(DEFAULT_RETENTION)
    if not raw:
        return result
    if not isinstance(raw, dict):
        raise ValueError("retention config must be a mapping")

    for key in (
        "messages_days",
        "stories_days",
        "story_events_days",
        "llm_usage_days",
        "llm_response_text_hours",
        "dedup_log_days",
        "runs_days",
        "message_steps_days",
        "feedback_days",
    ):
        if key in raw:
            result[key] = _positive_number(key, raw[key])

    if "message_days_by_group" in raw:
        groups = raw.get("message_days_by_group") or {}
        if not isinstance(groups, dict):
            raise ValueError("retention.message_days_by_group must be a mapping")
        result["message_days_by_group"] = {
            str(group): _positive_number(f"message_days_by_group.{group}", days)
            for group, days in groups.items()
        }

    if "cleanup_hour_utc" in raw:
        try:
            hour = int(raw["cleanup_hour_utc"])
        except (TypeError, ValueError) as exc:
            raise ValueError("retention.cleanup_hour_utc must be an integer") from exc
        if hour < 0 or hour > 23:
            raise ValueError("retention.cleanup_hour_utc must be between 0 and 23")
        result["cleanup_hour_utc"] = hour
    return result


def load_retention_config(config_path: str | Path | None = None) -> dict:
    """Read retention settings from groups.yaml (CONFIG_PATH or default)."""
    path = Path(config_path) if config_path else Path(
        os.getenv("CONFIG_PATH", str(BASE_DIR / "config" / "groups.yaml"))
    )
    if not path.exists():
        log.warning("Config file not found; using default retention values")
        return normalize_retention(None)
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return normalize_retention(data.get("retention"))


def _connect():
    db_path = Path(os.getenv("DB_PATH", str(BASE_DIR / "db" / "intelligence.db")))
    return storage.connect(db_path)


def _count(conn, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def run_cleanup(conn=None, now: datetime | None = None, config: dict | None = None,
                config_path: str | Path | None = None) -> dict:
    """Apply all retention rules in one transaction and return deletion counts."""
    if config is None:
        retention = load_retention_config(config_path)
    else:
        raw = config.get("retention") if isinstance(config, dict) and "retention" in config else config
        retention = normalize_retention(raw)

    own_conn = conn is None
    db = conn or _connect()
    if now is None:
        now = datetime.now(timezone.utc)
    else:
        now = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    now_naive = now.replace(tzinfo=None)

    def days_ago(days: float) -> datetime:
        return now_naive - timedelta(days=float(days))

    def hours_ago(hours: float) -> datetime:
        return now - timedelta(hours=float(hours))

    result: dict[str, int] = {}
    try:
        # 1. Messages (group-specific overrides plus the general cutoff).
        before = _count(db, "messages")
        per_group = retention.get("message_days_by_group") or {}
        if per_group:
            for group_name, days in per_group.items():
                db.execute(
                    "DELETE FROM messages WHERE group_name = ? AND received_at < ?",
                    (group_name, days_ago(days)),
                )
            placeholders = ",".join("?" for _ in per_group)
            params = (days_ago(retention["messages_days"]), *per_group.keys())
            db.execute(
                f"DELETE FROM messages WHERE received_at < ? "
                f"AND (group_name IS NULL OR group_name NOT IN ({placeholders}))",
                params,
            )
        else:
            db.execute(
                "DELETE FROM messages WHERE received_at < ?",
                (days_ago(retention["messages_days"]),),
            )
        result["messages_deleted"] = before - _count(db, "messages")

        # 2. Story events: old rows plus orphans of deleted messages.
        before = _count(db, "story_events")
        db.execute(
            "DELETE FROM story_events WHERE created_at < ? "
            "OR msg_id NOT IN (SELECT id FROM messages)",
            (days_ago(retention["story_events_days"]),),
        )
        result["story_events_deleted"] = before - _count(db, "story_events")

        # 3. Stories: old stories and stories with no remaining events.
        before = _count(db, "stories")
        db.execute(
            "DELETE FROM stories WHERE last_seen < ? "
            "OR id NOT IN (SELECT story_id FROM story_events)",
            (days_ago(retention["stories_days"]),),
        )
        result["stories_deleted"] = before - _count(db, "stories")

        # 4. Feedback: old votes and orphans.
        before = _count(db, "feedback")
        db.execute(
            "DELETE FROM feedback WHERE ts < ? "
            "OR (msg_id IS NOT NULL AND msg_id NOT IN (SELECT id FROM messages)) "
            "OR (story_id IS NOT NULL AND story_id NOT IN (SELECT id FROM stories))",
            (days_ago(retention["feedback_days"]),),
        )
        result["feedback_deleted"] = before - _count(db, "feedback")

        # 5. Dedup log.
        before = _count(db, "dedup_log")
        db.execute(
            "DELETE FROM dedup_log WHERE created_at < ?",
            (days_ago(retention["dedup_log_days"]),),
        )
        result["dedup_log_deleted"] = before - _count(db, "dedup_log")

        # 6. Message step checkpoints.
        before = _count(db, "message_steps")
        db.execute(
            "DELETE FROM message_steps WHERE completed_at < ? "
            "OR msg_id NOT IN (SELECT id FROM messages)",
            # A message that loses its checkpoints would be processed again, so
            # they are kept at least as long as the longest message retention.
            (days_ago(max(retention["message_steps_days"], retention["messages_days"],
                          *per_group.values())),),
        )
        result["message_steps_deleted"] = before - _count(db, "message_steps")

        # 7. Run history.
        before = _count(db, "runs")
        db.execute(
            "DELETE FROM runs WHERE updated_at < ? OR created_at < ?",
            (days_ago(retention["runs_days"]), days_ago(retention["runs_days"])),
        )
        result["runs_deleted"] = before - _count(db, "runs")

        # 8. LLM usage: delete old rows, then clear aged response bodies (privacy).
        before = _count(db, "llm_usage")
        db.execute(
            "DELETE FROM llm_usage WHERE created_at < ?",
            (hours_ago(retention["llm_usage_days"] * 24),),
        )
        result["llm_usage_deleted"] = before - _count(db, "llm_usage")

        non_null_before = int(
            db.execute("SELECT COUNT(*) FROM llm_usage WHERE response_text IS NOT NULL").fetchone()[0]
        )
        db.execute(
            "UPDATE llm_usage SET response_text = NULL "
            "WHERE response_text IS NOT NULL AND created_at < ?",
            (hours_ago(retention["llm_response_text_hours"]),),
        )
        non_null_after = int(
            db.execute("SELECT COUNT(*) FROM llm_usage WHERE response_text IS NOT NULL").fetchone()[0]
        )
        result["llm_usage_response_text_cleared"] = non_null_before - non_null_after

        # 9. News hub records follow their stories; the logs follow story retention.
        cutoff = days_ago(retention["stories_days"])
        for table, column in (("newsletters", "sent_at"), ("editor_picks", "created_at"),
                              ("alert_log", "at"), ("investigations", "requested_at"),
                              ("mutes", "until"), ("alpha_signals", "seen_at"),
                              ("agenda", "at")):
            db.execute(f"DELETE FROM {table} WHERE {column} < ?", (cutoff,))
        db.execute("DELETE FROM story_posts WHERE story_id NOT IN (SELECT id FROM stories)")
        db.execute("DELETE FROM polymarket_events WHERE updated_at < ?", (days_ago(7),))

        db.commit()
    finally:
        if own_conn:
            db.close()
    log.info("Retention cleanup completed: %s", result)
    return result
