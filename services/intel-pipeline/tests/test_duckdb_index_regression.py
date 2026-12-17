"""Regression: DuckDB 1.1.x raises a false duplicate-key error when a column
with its own index is updated in a table that also has a primary key."""
import duckdb

import durable
from schema import migrate


def _noop(_conn, cursor, _run_id):
    return cursor


def test_run_pipeline_after_migrate_does_not_raise_dupkey():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    run_id = durable.run_pipeline(conn, {s: _noop for s in durable.STEPS})
    statuses = conn.execute(
        "SELECT status FROM runs WHERE run_id = ?", (run_id,)
    ).fetchall()
    assert [s for (s,) in statuses] == ["done"] * len(durable.STEPS)


def test_story_last_seen_update_after_migrate():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    conn.execute("INSERT INTO stories (last_seen) VALUES (CURRENT_TIMESTAMP)")
    conn.execute("UPDATE stories SET last_seen = CURRENT_TIMESTAMP")
