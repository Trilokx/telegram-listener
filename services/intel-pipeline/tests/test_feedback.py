import pytest
import duckdb

import processor
import scheduler
from schema import migrate


def test_source_weight_clamps_at_both_bounds():
    weight = 1.0
    for _ in range(30):
        weight = processor.adjusted_source_weight(weight, "up")
    assert weight == 3.0

    for _ in range(50):
        weight = processor.adjusted_source_weight(weight, "down")
    assert weight == 0.2

    with pytest.raises(ValueError):
        processor.adjusted_source_weight(1.0, "sideways")


def test_feedback_persists_vote_and_updates_source_weight(monkeypatch):
    conn = duckdb.connect(":memory:")
    migrate(conn)
    msg_id = conn.execute(
        """
        INSERT INTO messages (source_id, source_name, group_name, type, raw_text)
        VALUES ('source-a', 'A', 'intel', 'signal', '#PolicyUpdate summary published') RETURNING id
        """
    ).fetchone()[0]
    story_id = conn.execute(
        """
        INSERT INTO stories (key, first_seen, last_seen)
        VALUES ('tag:policyupdate', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id
        """
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO story_events (story_id, msg_id, kind) VALUES (?, ?, 'new')",
        (story_id, msg_id),
    )
    conn.commit()
    monkeypatch.setattr(scheduler.briefing, "get_db", lambda: conn.cursor())

    response = scheduler.submit_feedback(
        scheduler.FeedbackPayload(msg_id=msg_id, vote="up")
    )

    assert response["source_weight"] == pytest.approx(1.1)
    assert conn.execute("SELECT msg_id, story_id, vote FROM feedback").fetchone() == (
        msg_id,
        story_id,
        "up",
    )
