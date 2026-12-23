"""Groups with ``digest: false`` are stored but never reach digest output."""
import logging
from datetime import datetime, timedelta, timezone

import duckdb
import pytest

import briefing
import ingest
import processor
import scheduler
from schema import migrate

CONFIG = {
    "groups": {
        "news": {"channels": [{"channel_id": -1001, "name": "News"}]},
        "trial": {"digest": False, "channels": [{"channel_id": -1002, "name": "Trial"}]},
    }
}


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = str(tmp_path / "test.duckdb")
    conn = duckdb.connect(path)
    migrate(conn)
    conn.close()
    for module in (processor, briefing, ingest):
        monkeypatch.setattr(module, "load_config", lambda: CONFIG)
    monkeypatch.setattr(briefing, "get_db", lambda: duckdb.connect(path))

    def no_llm(*_args, **_kwargs):
        raise AssertionError("no model call expected")

    monkeypatch.setattr(processor, "call_openrouter", no_llm)
    return path


def _add(conn, source_id, group, text, minutes_ago=1):
    return conn.execute(
        """
        INSERT INTO messages (source_id, source_name, group_name, type, raw_text, received_at)
        VALUES (?, ?, ?, 'news', ?, ?) RETURNING id
        """,
        (str(source_id), f"source {source_id}", group, text,
         _now() - timedelta(minutes=minutes_ago)),
    ).fetchone()[0]


def _story(conn, *events):
    """A story as earlier code would have built it, apart messages included."""
    story_id = conn.execute(
        "INSERT INTO stories (key, first_seen, last_seen, n_coverage) VALUES ('k', ?, ?, ?) RETURNING id",
        (_now() - timedelta(minutes=30), _now(), len(events)),
    ).fetchone()[0]
    for index, msg_id in enumerate(events):
        conn.execute(
            "INSERT INTO story_events (story_id, msg_id, kind) VALUES (?, ?, ?)",
            (story_id, msg_id, "new" if index == 0 else "coverage"),
        )
    return story_id


def _score(conn, msg_id):
    conn.execute(
        "UPDATE messages SET processed = TRUE, signal = 90, llm_confidence = 'HIGH', "
        "llm_verdict = ? WHERE id = ?",
        (f"HFS {msg_id}", msg_id),
    )


def test_excluded_messages_get_no_story_and_no_model_call(db):
    conn = duckdb.connect(db)
    by_group = _add(conn, -1002, "trial", "#Alpha trial channel says something")
    moved = _add(conn, -1002, "general", "#Beta stored before the channel moved to trial")
    kept = _add(conn, -1001, "news", "#Gamma ordinary news item")

    processor.dedup_pending(conn, run_id="t")

    verdicts = dict(conn.execute("SELECT id, llm_verdict FROM messages").fetchall())
    assert verdicts[by_group] == verdicts[moved] == "APART"
    assert verdicts[kept] is None
    assert conn.execute("SELECT msg_id FROM story_events").fetchall() == [(kept,)]
    steps = conn.execute(
        "SELECT COUNT(*) FROM message_steps WHERE msg_id IN (?, ?)", (by_group, moved)
    ).fetchone()[0]
    assert steps == 4


def test_digest_message_is_not_folded_into_an_excluded_story(db):
    conn = duckdb.connect(db)
    earlier = _add(conn, -1002, "trial", "#Merger reported first by the trial channel", 10)
    _story(conn, earlier)
    later = _add(conn, -1001, "news", "#Merger confirmed by the news channel")
    conn.execute(
        "INSERT INTO message_steps (msg_id, step, run_id) VALUES (?, 'dedup', 'old'), (?, 'score', 'old')",
        (earlier, earlier),
    )

    processor.dedup_pending(conn, run_id="t")

    assert conn.execute("SELECT kind FROM story_events WHERE msg_id = ?", (later,)).fetchone() == ("new",)


def test_already_deduped_excluded_message_is_not_scored(db):
    conn = duckdb.connect(db)
    msg_id = _add(conn, -1002, "trial", "#Delta deduplicated before the upgrade")
    _story(conn, msg_id)
    conn.execute("INSERT INTO message_steps (msg_id, step, run_id) VALUES (?, 'dedup', 'old')", (msg_id,))

    processor.score_pending(conn, run_id="t")

    assert conn.execute("SELECT llm_verdict FROM messages").fetchone() == ("APART",)


def test_stories_and_signals_leave_out_excluded_events(db):
    conn = duckdb.connect(db)
    only_trial = _add(conn, -1002, "trial", "#Only trial")
    trial_first = _add(conn, -1002, "trial", "#Mixed seen by trial", 20)
    news_second = _add(conn, -1001, "news", "#Mixed seen by news")
    hidden_story = _story(conn, only_trial)
    mixed_story = _story(conn, trial_first, news_second)
    for msg_id in (only_trial, news_second):
        _score(conn, msg_id)
    conn.close()

    since = _now() - timedelta(hours=1)
    stories = scheduler.stories(since=since, limit=100)["stories"]
    assert [story["id"] for story in stories] == [mixed_story]
    assert hidden_story != mixed_story
    assert stories[0]["n_coverage"] == 1
    assert [event["msg_id"] for event in stories[0]["events"]] == [news_second]
    # LIMIT counts visible stories, not hidden ones.
    assert scheduler.stories(since=since, limit=1)["count"] == 1

    signals = scheduler.signals(group=None, confidence=None, min_signal=0, since_hours=24, limit=50)
    assert [row["id"] for row in signals["signals"]] == [news_second]


def test_briefings_and_alerts_skip_excluded_messages(db, monkeypatch):
    conn = duckdb.connect(db)
    _score(conn, _add(conn, -1002, "trial", "trial item with a high score"))
    _score(conn, _add(conn, -1002, "news", "moved channel, old row in a digest group"))
    kept = _add(conn, -1001, "news", "news item with a high score")
    _score(conn, kept)
    conn.close()
    sent = []
    monkeypatch.setattr(briefing, "send_telegram", lambda text: sent.append(text) or True)

    assert briefing.generate_group_briefing("trial", hours=1) is None
    text = briefing.generate_group_briefing("news", hours=1)
    assert f"HFS {kept}" in text and "-1002" not in text
    assert briefing.send_high_confidence_alert() == 1
    assert f"HFS {kept}" in sent[0]


def test_evening_briefing_without_chat_id_is_skipped_with_a_clear_warning(db, monkeypatch, caplog):
    monkeypatch.delenv("TELEGRAM_BRIEFING_CHAT_ID", raising=False)

    def no_post(*_args, **_kwargs):
        raise AssertionError("nothing may be sent")

    monkeypatch.setattr(briefing.httpx, "post", no_post)

    with caplog.at_level(logging.WARNING):
        assert briefing.run_evening_briefing() is False

    assert "TELEGRAM_BRIEFING_CHAT_ID is not set; briefing not sent" in caplog.text
