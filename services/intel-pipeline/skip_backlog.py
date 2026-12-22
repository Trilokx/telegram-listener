"""Mark every unprocessed message as handled, so it never reaches the LLM.

Deletes nothing. Without ``--apply`` it only counts. Stop the pipeline service
first: DuckDB allows one writing process.
"""
from __future__ import annotations

import argparse

import briefing


def skip_backlog(conn, apply: bool = False) -> int:
    """Return the number of unprocessed messages; mark them when ``apply``."""
    pending = conn.execute(
        "SELECT COUNT(*) FROM messages WHERE processed IS NOT TRUE"
    ).fetchone()[0]
    if not apply:
        return pending
    conn.execute("BEGIN")
    # Checkpoints too, so dedup never makes a same-story call for these.
    for step in ("dedup", "score"):
        conn.execute(
            "INSERT OR IGNORE INTO message_steps (msg_id, step, run_id) "
            "SELECT id, ?, 'skip-backlog' FROM messages WHERE processed IS NOT TRUE",
            (step,),
        )
    conn.execute(
        "UPDATE messages SET processed = TRUE, llm_verdict = 'SKIPPED_BACKLOG', "
        "llm_processed_at = CURRENT_TIMESTAMP WHERE processed IS NOT TRUE"
    )
    conn.execute("COMMIT")
    return pending


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="mark instead of only counting")
    args = parser.parse_args()
    conn = briefing.get_db()
    try:
        count = skip_backlog(conn, apply=args.apply)
    finally:
        conn.close()
    print(f"{'skipped' if args.apply else 'unprocessed'}: {count}")


if __name__ == "__main__":
    main()
