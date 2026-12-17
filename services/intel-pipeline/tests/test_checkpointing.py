import duckdb
import pytest

import durable
from schema import migrate


def test_restart_resumes_without_repeating_committed_work():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    paid = []
    fail_once = {"value": True}

    def no_work(_conn, cursor, _run_id):
        return cursor

    def score(conn, cursor, run_id):
        for msg_id in (1, 2):
            exists = conn.execute(
                "SELECT 1 FROM message_steps WHERE msg_id = ? AND step = 'score'",
                (msg_id,),
            ).fetchone()
            if exists:
                continue
            paid.append(msg_id)
            conn.execute(
                "INSERT INTO message_steps (msg_id, step, run_id) VALUES (?, 'score', ?)",
                (msg_id, run_id),
            )
            conn.commit()
            if msg_id == 1 and fail_once["value"]:
                fail_once["value"] = False
                raise RuntimeError("simulated restart")
            cursor = msg_id
        return cursor

    handlers = {"ingest": no_work, "dedup": no_work, "score": score}
    with pytest.raises(RuntimeError, match="simulated restart"):
        durable.run_pipeline(conn, handlers)

    run_id = conn.execute("SELECT DISTINCT run_id FROM runs").fetchone()[0]
    assert conn.execute(
        "SELECT status FROM runs WHERE run_id = ? AND step = 'score'", (run_id,)
    ).fetchone()[0] == "running"

    assert durable.run_pipeline(conn, handlers) == run_id
    assert paid == [1, 2]
    assert conn.execute(
        "SELECT COUNT(*) FROM runs WHERE run_id = ? AND status = 'done'", (run_id,)
    ).fetchone()[0] == 3
