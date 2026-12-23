"""Scoring can stay off, and an old backlog can be skipped without paid calls."""
import duckdb
import pytest

import processor
import skip_backlog
from schema import migrate

OFF = 0.000001  # the documented "scoring disabled" budget


@pytest.fixture
def conn(monkeypatch, tmp_path):
    config = tmp_path / "groups.yaml"
    config.write_text("groups:\n  general:\n    channels: []\n")
    monkeypatch.setattr(processor, "CONFIG_PATH", config)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_JEV_MODEL", "test/model")

    def paid_call(*_args, **_kwargs):
        raise AssertionError("a paid model call was made")

    monkeypatch.setattr(processor.httpx, "post", paid_call)
    database = duckdb.connect(":memory:")
    migrate(database)
    subjects = ("harbour dredging approved", "library opening delayed", "tram line extended")
    for number, subject in enumerate(subjects):
        database.execute(
            "INSERT INTO messages (source_id, group_name, raw_text, message_hash) "
            "VALUES ('1', 'general', ?, ?)",
            (f"Town council says {subject}", str(number)),
        )
    return database


def _process(conn):
    processor.dedup_pending(conn)
    processor.score_pending(conn)


def test_disabled_budget_makes_no_paid_calls(conn, monkeypatch):
    monkeypatch.setattr(processor, "DAILY_BUDGET_USD", OFF)
    monkeypatch.setattr(processor, "SCORE_STOP_USD", OFF)
    _process(conn)
    assert conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0
    assert skip_backlog.skip_backlog(conn) == 3


def test_skipped_backlog_is_kept_and_never_sent(conn):
    assert skip_backlog.skip_backlog(conn) == 3  # counting changes nothing
    assert skip_backlog.skip_backlog(conn, apply=True) == 3
    assert skip_backlog.skip_backlog(conn) == 0
    _process(conn)  # budget is on again; paid_call would fail the test
    rows = conn.execute("SELECT DISTINCT llm_verdict FROM messages").fetchall()
    assert rows == [("SKIPPED_BACKLOG",)]
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
    # Still no calls after the checkpoints age out, once the messages are old.
    conn.execute("DELETE FROM message_steps")
    conn.execute("UPDATE messages SET received_at = received_at - INTERVAL '31 days'")
    _process(conn)
