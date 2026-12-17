from datetime import datetime, timezone

import duckdb

import processor
from schema import migrate


def _insert_message(conn, source_id, text, received_at):
    return conn.execute(
        """
        INSERT INTO messages (source_id, source_name, group_name, type, raw_text, received_at)
        VALUES (?, ?, 'intel', 'signal', ?, ?) RETURNING id
        """,
        (source_id, f"source-{source_id}", text, received_at),
    ).fetchone()[0]


def test_story_topic_identity_folds_coverage():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    now = datetime.now(timezone.utc)
    first_id = _insert_message(conn, "one", "#RiverDredging project begins in the north", now)
    second_id = _insert_message(conn, "two", "Another #RiverDredging report today", now)

    processor.dedup_pending(conn, run_id="dedup-test")

    events = conn.execute(
        "SELECT story_id, msg_id, kind FROM story_events ORDER BY msg_id"
    ).fetchall()
    assert events == [
        (events[0][0], first_id, "new"),
        (events[0][0], second_id, "coverage"),
    ]
    assert conn.execute("SELECT key, n_coverage FROM stories").fetchone() == (
        "tag:riverdredging",
        2,
    )


def test_dedup_is_idempotent_for_a_completed_message():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    msg_id = _insert_message(conn, "one", "#Topic review published", datetime.now(timezone.utc))
    processor.dedup_pending(conn, run_id="first")
    processor.dedup_pending(conn, run_id="second")

    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM story_events WHERE msg_id = ?", (msg_id,)).fetchone()[0] == 1
