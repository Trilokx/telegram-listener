import json

import duckdb
import pytest

import processor
from schema import migrate


def test_parse_hfs_response_accepts_fenced_json_and_validates_ids():
    result = processor.parse_hfs_response(
        """```json
        [{"id": 7, "hype": 91, "facts": 42, "signal": 13}]
        ```""",
        {7},
    )
    assert result == {7: {"hype": 91, "facts": 42, "signal": 13}}

    with pytest.raises(ValueError, match="omitted"):
        processor.parse_hfs_response(
            json.dumps([{"id": 7, "hype": 1, "facts": 2, "signal": 3}]),
            {7, 8},
        )


def test_daily_budget_combines_models_and_blocks_before_call(monkeypatch):
    conn = duckdb.connect(":memory:")
    migrate(conn)
    conn.executemany(
        """
        INSERT INTO llm_usage
            (request_key, purpose, model, cost_usd, status)
        VALUES (?, 'legacy', ?, ?, 'completed')
        """,
        [
            ("minimax-paid", "minimax/minimax-m2.5", 0.020),
            ("jev-paid", "jev/model", 0.024),
        ],
    )
    conn.commit()
    monkeypatch.setenv("OPENROUTER_JEV_MODEL", "jev/model")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only")

    with pytest.raises(processor.BudgetExceeded):
        processor.call_openrouter(
            conn,
            "x" * 1000,
            purpose="hfs",
            max_tokens=1000,
            budget_limit=0.045,
        )

    assert conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 2


def test_openrouter_request_always_sets_provider_max_price(monkeypatch):
    conn = duckdb.connect(":memory:")
    migrate(conn)
    monkeypatch.setenv("OPENROUTER_JEV_MODEL", "jev/model")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only")
    captured = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{"message": {"content": "[]"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.0000045},
            }

    def fake_post(_url, **kwargs):
        captured.update(kwargs["json"])
        return Response()

    monkeypatch.setattr("httpx.post", fake_post)
    assert processor.call_openrouter(
        conn, "score", purpose="hfs", max_tokens=10, budget_limit=0.045
    ) == "[]"
    assert captured["provider"] == {"max_price": {"prompt": 0.5, "completion": 1}}


def test_scores_only_first_message_in_story_in_one_batch(monkeypatch):
    from datetime import datetime, timezone

    conn = duckdb.connect(":memory:")
    migrate(conn)
    now = datetime.now(timezone.utc)
    first_id = conn.execute(
        """
        INSERT INTO messages (source_id, source_name, group_name, type, raw_text, received_at)
        VALUES ('a', 'A', 'intel', 'signal', '#ProjectX launch announced today', ?) RETURNING id
        """,
        (now,),
    ).fetchone()[0]
    second_id = conn.execute(
        """
        INSERT INTO messages (source_id, source_name, group_name, type, raw_text, received_at)
        VALUES ('b', 'B', 'intel', 'signal', 'Another #ProjectX report today', ?) RETURNING id
        """,
        (now,),
    ).fetchone()[0]
    processor.dedup_pending(conn, run_id="score-test")
    calls = []

    def fake_call(_conn, prompt, **_kwargs):
        calls.append(prompt)
        return json.dumps([{"id": first_id, "hype": 20, "facts": 80, "signal": 75}])

    monkeypatch.setattr(processor, "load_config", lambda: {})
    monkeypatch.setattr(processor, "call_openrouter", fake_call)
    processor.score_pending(conn, run_id="score-test")

    assert len(calls) == 1
    assert conn.execute(
        "SELECT hype, facts, signal FROM messages WHERE id = ?", (first_id,)
    ).fetchone() == (20, 80, 75)
    assert conn.execute(
        "SELECT llm_verdict FROM messages WHERE id = ?", (second_id,)
    ).fetchone()[0] == "SAME_STORY_COVERAGE"
