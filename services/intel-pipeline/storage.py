"""The only place that opens the DuckDB file.

``duckdb.connect`` silently creates an empty database. After data loss that
hides the problem, so a database is only created when a first install asked for
it with a one-shot marker (``scripts/init_runtime.sh --new-database``).
"""
from __future__ import annotations

import threading
from pathlib import Path

import duckdb

from schema import migrate

NEW_DATABASE_MARKER = ".init-new-database"
# Serialises the jobs that update rows, so two threads never update the same row at once.
LOCK = threading.RLock()


class DatabaseMissing(RuntimeError):
    """There is no initialised database at the configured path."""


def _has_schema(conn) -> bool:
    return conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'messages'"
    ).fetchone() is not None


def connect(path: Path):
    """Open an existing, initialised database; never create one."""
    path = Path(path)
    if not path.is_file():
        raise DatabaseMissing(f"database is missing: {path}")
    conn = duckdb.connect(str(path))
    if not _has_schema(conn):
        conn.close()
        raise DatabaseMissing(f"database has no schema: {path}")
    conn.execute("PRAGMA memory_limit='256MB'")
    return conn


def create_if_requested(path: Path) -> None:
    """Consume the first-install marker, creating the database if it is absent."""
    path = Path(path)
    marker = path.parent / NEW_DATABASE_MARKER
    if not marker.is_file():
        return
    conn = duckdb.connect(str(path))
    try:
        if not _has_schema(conn):
            migrate(conn)
    finally:
        conn.close()
    marker.unlink()
