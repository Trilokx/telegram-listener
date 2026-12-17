"""Resilience of same-story dedup and call_openrouter against OpenRouter errors."""
from datetime import datetime, timedelta, timezone

import duckdb
import httpx
import pytest

import processor
from schema import migrate


def _resp(status, payload=None):
    return httpx.Response(
        status,
        json=payload if payload is not None else {"error": {"message": "x"}},
        request=httpx.Request("POST", processor.OPENROUTER_URL),
    )


OK = {
    "choices": [{"message": {"content": '{"story_id": null, "kind": "new"}'}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.00001},
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_JEV_MODEL", "test/model")
    monkeypatch.setattr(processor.time, "sleep", lambda _s: None)
    monkeypatch.setattr(processor, "_llm_cooldown_until", 0.0)


def _conn():
    conn = duckdb.connect(":memory:")
    migrate(conn)
    return conn


def _insert(conn, source, text, received_at):
    return conn.execute(
        "INSERT INTO messages (source_id, source_name, group_name, type, raw_text, received_at) "
        "VALUES (?, ?, 'intel', 'signal', ?, ?) RETURNING id",
        (source, f"s{source}", text, received_at),
    ).fetchone()[0]


def _statuses(conn):
    return [r[0] for r in conn.execute("SELECT status FROM llm_usage").fetchall()]


def test_429_is_retried_then_succeeds(monkeypatch):
    conn = _conn()
    calls = iter([_resp(429), _resp(200, OK)])
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: next(calls))
    assert processor.call_openrouter(conn, "hi", purpose="t", max_tokens=10)
    assert _statuses(conn) == ["completed"]


def test_persistent_429_marks_failed_cost_zero_and_not_spend(monkeypatch):
    conn = _conn()
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: _resp(429))
    with pytest.raises(httpx.HTTPStatusError):
        processor.call_openrouter(conn, "hi", purpose="t", max_tokens=10)
    assert conn.execute("SELECT status, cost_usd FROM llm_usage").fetchone() == ("failed", 0)
    assert processor.daily_spend(conn) == 0


def test_4xx_marks_failed_and_can_be_replayed(monkeypatch):
    conn = _conn()
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: _resp(400))
    with pytest.raises(httpx.HTTPStatusError):
        processor.call_openrouter(conn, "hi", purpose="t", max_tokens=10)
    assert _statuses(conn) == ["failed"]
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: _resp(200, OK))
    assert processor.call_openrouter(conn, "hi", purpose="t", max_tokens=10)
    assert _statuses(conn) == ["completed"]


def test_timeout_and_5xx_stay_uncertain(monkeypatch):
    conn = _conn()

    def boom(*a, **k):
        raise httpx.ReadTimeout("t")

    monkeypatch.setattr(processor.httpx, "post", boom)
    with pytest.raises(httpx.ReadTimeout):
        processor.call_openrouter(conn, "a", purpose="t", max_tokens=10)
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: _resp(502))
    with pytest.raises(httpx.HTTPStatusError):
        processor.call_openrouter(conn, "b", purpose="t", max_tokens=10)
    assert _statuses(conn) == ["uncertain", "uncertain"]
    assert processor.daily_spend(conn) > 0


def _two_messages(conn, age_hours):
    ts = datetime.now(timezone.utc) - timedelta(hours=age_hours)
    _insert(conn, "a", "Some market news about rates one", ts)
    _insert(conn, "b", "Different text about rates two", ts + timedelta(minutes=1))


def test_dedup_429_falls_back_to_new_story(monkeypatch):
    conn = _conn()
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: _resp(429))
    _two_messages(conn, 1)
    processor.dedup_pending(conn, run_id="t")
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM message_steps WHERE step='dedup'").fetchone()[0] == 2


def test_dedup_timeout_falls_back_to_new_story(monkeypatch):
    conn = _conn()

    def boom(*a, **k):
        raise httpx.ConnectTimeout("t")

    monkeypatch.setattr(processor.httpx, "post", boom)
    _two_messages(conn, 1)
    processor.dedup_pending(conn, run_id="t")
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 2


@pytest.mark.parametrize("code", [401, 403])
def test_auth_error_still_fails_hard(monkeypatch, code):
    conn = _conn()
    monkeypatch.setattr(processor.httpx, "post", lambda *a, **k: _resp(code))
    _two_messages(conn, 1)
    with pytest.raises(httpx.HTTPStatusError):
        processor.dedup_pending(conn, run_id="t")


def test_old_messages_skip_the_llm(monkeypatch):
    conn = _conn()

    def fail(*a, **k):
        raise AssertionError("LLM must not be called for old messages")

    monkeypatch.setattr(processor.httpx, "post", fail)
    _two_messages(conn, 100)
    processor.dedup_pending(conn, run_id="t")
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0


def test_recent_messages_use_the_llm(monkeypatch):
    conn = _conn()
    seen = []

    def ok(*a, **k):
        seen.append(1)
        return _resp(200, OK)

    monkeypatch.setattr(processor.httpx, "post", ok)
    _two_messages(conn, 1)
    processor.dedup_pending(conn, run_id="t")
    assert seen
