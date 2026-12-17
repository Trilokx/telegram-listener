"""Checkpointed ingest -> dedup -> score workflow."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable
from uuid import uuid4

import ingest
import processor
from schema import migrate

STEPS = ("ingest", "dedup", "score")
StepHandler = Callable[[object, int, str], int]


def _utcnow():
    return datetime.now(timezone.utc)


def _active_run(conn) -> str | None:
    row = conn.execute(
        """
        SELECT run_id
        FROM runs
        GROUP BY run_id, created_at
        HAVING COUNT(*) FILTER (WHERE status != 'done') > 0
        ORDER BY created_at
        LIMIT 1
        """
    ).fetchone()
    return row[0] if row else None


def _create_run(conn) -> str:
    run_id = str(uuid4())
    now = _utcnow()
    conn.executemany(
        """
        INSERT INTO runs (run_id, step, status, cursor, created_at, updated_at)
        VALUES (?, ?, 'pending', 0, ?, ?)
        """,
        [(run_id, step, now, now) for step in STEPS],
    )
    conn.commit()
    return run_id


def ingest_step(conn, cursor: int, run_id: str) -> int:
    ingest.run_ingest()
    rows = conn.execute(
        """
        SELECT id FROM messages
        WHERE id > ?
          AND NOT EXISTS (
              SELECT 1 FROM message_steps ms
              WHERE ms.msg_id = messages.id AND ms.step = 'ingest'
          )
        ORDER BY id
        """,
        (cursor,),
    ).fetchall()
    if rows:
        conn.executemany(
            "INSERT OR IGNORE INTO message_steps (msg_id, step, run_id) VALUES (?, 'ingest', ?)",
            [(row[0], run_id) for row in rows],
        )
        cursor = rows[-1][0]
    conn.commit()
    return cursor


def run_pipeline(
    conn,
    handlers: dict[str, StepHandler] | None = None,
) -> str:
    """Run or resume one workflow, marking steps done only after work commits."""
    migrate(conn)
    handlers = handlers or {
        "ingest": ingest_step,
        "dedup": processor.dedup_pending,
        "score": processor.score_pending,
    }
    run_id = _active_run(conn) or _create_run(conn)

    for step in STEPS:
        status, cursor = conn.execute(
            "SELECT status, cursor FROM runs WHERE run_id = ? AND step = ?",
            (run_id, step),
        ).fetchone()
        if status == "done":
            continue
        conn.execute(
            "UPDATE runs SET status = 'running', updated_at = ? WHERE run_id = ? AND step = ?",
            (_utcnow(), run_id, step),
        )
        conn.commit()
        new_cursor = handlers[step](conn, int(cursor or 0), run_id)
        conn.execute(
            """
            UPDATE runs SET status = 'done', cursor = ?, updated_at = ?
            WHERE run_id = ? AND step = ?
            """,
            (new_cursor, _utcnow(), run_id, step),
        )
        conn.commit()
    return run_id
