"""Retention cleanup tests across all configured tables."""
from datetime import datetime, timedelta, timezone

import duckdb
import pytest

import retention
from schema import migrate

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
RETENTION_CONFIG = {
    "retention": {
        "messages_days": 14,
        "message_days_by_group": {"general": 7, "research": 30},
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
}


def _ago(days=0, hours=0):
    return NOW - timedelta(days=days, hours=hours)


def _seed(conn):
    messages = {}
    for label, group, received in [
        ("general_old", "general", _ago(days=10)),
        ("general_new", "general", _ago(days=1)),
        ("research_old", "research", _ago(days=40)),
        ("research_new", "research", _ago(days=10)),
        ("other_old", "other", _ago(days=20)),
        ("other_new", "other", _ago(days=1)),
    ]:
        messages[label] = conn.execute(
            """
            INSERT INTO messages (source_id, source_name, group_name, type, raw_text, received_at)
            VALUES ('src', 'Source', ?, 'news', 'text', ?) RETURNING id
            """,
            (group, received),
        ).fetchone()[0]

    stories = {}
    for label, last_seen in [("old_a", _ago(days=40)), ("new_b", _ago(days=1)),
                             ("old_c", _ago(days=35)), ("new_d", _ago(days=10))]:
        stories[label] = conn.execute(
            """
            INSERT INTO stories (key, first_seen, last_seen)
            VALUES (?, ?, ?) RETURNING id
            """,
            (f"tag:{label}", last_seen, last_seen),
        ).fetchone()[0]

    conn.execute(
        "INSERT INTO story_events (story_id, msg_id, kind, created_at) VALUES (?, ?, ?, ?)",
        (stories["old_a"], messages["general_old"], "new", _ago(days=40)),
    )
    conn.execute(
        "INSERT INTO story_events (story_id, msg_id, kind, created_at) VALUES (?, ?, ?, ?)",
        (stories["new_b"], messages["general_new"], "new", _ago(days=1)),
    )
    conn.execute(
        "INSERT INTO story_events (story_id, msg_id, kind, created_at) VALUES (?, ?, ?, ?)",
        (stories["old_c"], messages["other_old"], "new", _ago(days=40)),
    )
    conn.execute(
        "INSERT INTO story_events (story_id, msg_id, kind, created_at) VALUES (?, ?, ?, ?)",
        (stories["new_d"], messages["research_new"], "new", _ago(days=10)),
    )

    conn.execute(
        "INSERT INTO feedback (msg_id, story_id, vote, ts) VALUES (?, ?, 'up', ?)",
        (messages["general_old"], stories["old_a"], _ago(days=20)),
    )
    conn.execute(
        "INSERT INTO feedback (msg_id, story_id, vote, ts) VALUES (?, ?, 'up', ?)",
        (messages["general_new"], stories["new_b"], _ago(days=1)),
    )
    conn.execute(
        "INSERT INTO feedback (msg_id, story_id, vote, ts) VALUES (9999, NULL, 'down', ?)",
        (_ago(days=1),),
    )

    conn.execute(
        "INSERT INTO dedup_log (signal_hash, source_id, created_at) VALUES ('old', 'src', ?)",
        (_ago(days=40),),
    )
    conn.execute(
        "INSERT INTO dedup_log (signal_hash, source_id, created_at) VALUES ('new', 'src', ?)",
        (_ago(days=1),),
    )

    conn.execute(
        "INSERT INTO message_steps (msg_id, step, run_id, completed_at) VALUES (?, 'dedup', 'r1', ?)",
        (messages["general_new"], _ago(days=40)),
    )
    conn.execute(
        "INSERT INTO message_steps (msg_id, step, run_id, completed_at) VALUES (?, 'score', 'r1', ?)",
        (messages["general_new"], _ago(days=1)),
    )
    conn.execute(
        "INSERT INTO message_steps (msg_id, step, run_id, completed_at) VALUES (9999, 'dedup', 'r1', ?)",
        (_ago(days=1),),
    )

    conn.execute(
        "INSERT INTO runs (run_id, step, status, cursor, created_at, updated_at) VALUES ('old-run', 'ingest', 'done', 0, ?, ?)",
        (_ago(days=40), _ago(days=40)),
    )
    conn.execute(
        "INSERT INTO runs (run_id, step, status, cursor, created_at, updated_at) VALUES ('new-run', 'ingest', 'done', 0, ?, ?)",
        (_ago(days=1), _ago(days=1)),
    )

    conn.execute(
        """
        INSERT INTO llm_usage (request_key, purpose, model, cost_usd, status, response_text, created_at, updated_at)
        VALUES ('old-usage', 'hfs', 'm', 0.01, 'completed', 'old', ?, ?)
        """,
        (_ago(days=40), _ago(days=40)),
    )
    conn.execute(
        """
        INSERT INTO llm_usage (request_key, purpose, model, cost_usd, status, response_text, created_at, updated_at)
        VALUES ('aged-response', 'hfs', 'm', 0.01, 'completed', 'aged', ?, ?)
        """,
        (_ago(hours=30), _ago(hours=30)),
    )
    conn.execute(
        """
        INSERT INTO llm_usage (request_key, purpose, model, cost_usd, status, response_text, created_at, updated_at)
        VALUES ('fresh-response', 'hfs', 'm', 0.01, 'completed', 'fresh', ?, ?)
        """,
        (_ago(hours=1), _ago(hours=1)),
    )
    conn.commit()
    return messages


def test_cleanup_deletes_old_rows_and_clears_aged_response_text():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    messages = _seed(conn)

    result = retention.run_cleanup(conn, now=NOW, config=RETENTION_CONFIG)
    assert result["messages_deleted"] == 3
    assert result["story_events_deleted"] == 2
    assert result["stories_deleted"] == 2
    assert result["feedback_deleted"] == 2
    assert result["dedup_log_deleted"] == 1
    assert result["message_steps_deleted"] == 2
    assert result["runs_deleted"] == 1
    assert result["llm_usage_response_text_cleared"] == 1
    assert result["llm_usage_deleted"] == 1

    remaining = conn.execute("SELECT source_id, group_name FROM messages ORDER BY id").fetchall()
    assert remaining == [("src", "general"), ("src", "research"), ("src", "other")]
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE id = ?", (messages["general_old"],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM dedup_log").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM message_steps").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1

    usage = dict(conn.execute("SELECT request_key, response_text FROM llm_usage").fetchall())
    assert usage == {"aged-response": None, "fresh-response": "fresh"}

    again = retention.run_cleanup(conn, now=NOW, config=RETENTION_CONFIG)
    assert all(value == 0 for value in again.values())


def test_retention_config_is_read_from_yaml(tmp_path):
    path = tmp_path / "groups.yaml"
    path.write_text(
        "retention:\n"
        "  messages_days: 9\n"
        "  cleanup_hour_utc: 4\n"
        "  message_days_by_group:\n"
        "    priority: 2\n"
    )
    loaded = retention.load_retention_config(path)
    assert loaded["messages_days"] == 9
    assert loaded["cleanup_hour_utc"] == 4
    assert loaded["message_days_by_group"] == {"priority": 2.0}
    assert loaded["stories_days"] == retention.DEFAULT_RETENTION["stories_days"]

    with pytest.raises(ValueError):
        retention.normalize_retention({"messages_days": 0})
    with pytest.raises(ValueError):
        retention.normalize_retention({"cleanup_hour_utc": 25})
