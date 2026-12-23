"""Daily newsletter: at most five points, chosen by an editor.

The editor is a model run on the host (``scripts/editor_host.py``). This module
hands it candidate stories and accepts back only story ids and links that exist
in the database. Without a usable answer nothing is sent.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta


import alpha
import hubconfig
import processor
import sources
import stories
import storage
import textmatch

log = logging.getLogger("intel-pipeline.newsletter")

VARIANT = "personal"
IMPORTANCE = ("hoog", "normaal")
# The previous version also recorded bulletins it never delivered; those do not
# count. A "daily" row without a message id is one being sent right now.
DELIVERED = "(chat_message_id IS NOT NULL OR mode = 'daily')"
MAX_WHAT, MAX_WHY = 200, 240


def today(now: datetime, hub: dict) -> str:
    return hubconfig.to_local(now, hub).date().isoformat()


def _period_start(conn, now: datetime) -> datetime:
    last = conn.execute(
        f"SELECT max(sent_at) FROM newsletters WHERE sent_at < ? AND {DELIVERED}", (now,)
    ).fetchone()[0]
    return max(last or now - timedelta(hours=24), now - timedelta(hours=72))


def candidates(conn, config: dict, now: datetime, *, for_model: bool = False) -> list[dict]:
    """Best stories since the previous newsletter."""
    hub = hubconfig.settings(config)
    mutes = stories.muted(conn, now)
    found = [
        story for story in stories.load(conn, config, _period_start(conn, now), until=now)
        if not story["low_priority"]
        and (story["llm_allowed"] or not for_model)
        and not stories.is_muted(story, mutes)
    ]
    return found[: hub["newsletter"]["candidates"]]


def letters(conn, config: dict, now: datetime) -> list[dict]:
    """Newsletters since the previous selection, newest first, a few per source.

    Their ids are negative message ids, so they cannot collide with story ids.
    """
    spec = hubconfig.settings(config)["newsletter"]
    rows = conn.execute(
        """
        SELECT id, source_id, source_name, group_name, raw_text, url FROM messages
        WHERE type = 'newsletter' AND url IS NOT NULL AND received_at >= ? AND received_at <= ?
        ORDER BY published_at DESC, id DESC
        """,
        (_period_start(conn, now), now),
    ).fetchall()
    off = sources.disabled_ids(conn)
    used: dict[str, int] = {}
    found = []
    for msg_id, source_id, name, group, text, url in rows:
        if (source_id in off or used.get(source_id, 0) >= spec["letters_per_source"]
                or not processor._channel_allows_llm(config, source_id, group or "")):
            continue
        used[source_id] = used.get(source_id, 0) + 1
        found.append({"id": -msg_id, "source": name, "text": text, "links": [url],
                      "work": group in spec["work_groups"]})
    return found[: spec["letters"]]


def _picks(conn, day: str) -> list | None:
    row = conn.execute(
        "SELECT points FROM editor_picks WHERE day = ? AND variant = ?", (day, VARIANT)
    ).fetchone()
    return json.loads(row[0]) if row else None


def editor_job(conn, config: dict, now: datetime | None = None) -> dict | None:
    """What the host editor needs, or None when there is nothing to choose."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    day = today(now, hub)
    if conn.execute(f"SELECT 1 FROM newsletters WHERE day = ? AND {DELIVERED}",
                    (day,)).fetchone():
        return None
    pool = candidates(conn, config, now, for_model=True)
    mail = letters(conn, config, now)
    if _picks(conn, day) or not (pool or mail):
        return None
    feedback = {"useful": [], "noise": []}
    for vote, text in conn.execute(
        """
        SELECT f.vote, m.raw_text FROM feedback f
        JOIN story_events se ON se.story_id = f.story_id AND se.kind = 'new'
        JOIN messages m ON m.id = se.msg_id
        WHERE f.ts > ? ORDER BY f.ts DESC LIMIT 40
        """,
        (now - timedelta(days=30),),
    ).fetchall():
        feedback["useful" if vote == "up" else "noise"].append(stories.headline(text, 120))
    return {
        "day": day,
        "points": hub["newsletter"]["points"],
        "work_points": hub["newsletter"]["work_points"],
        "work_focus": hub["newsletter"]["work_focus"],
        "feedback": feedback,
        "candidates": [
            {
                "story_id": s["id"],
                "topic": s["topic"],
                "independent_origins": s["origins"],
                "official": s["official"],
                "sources": s["sources"][:5],
                "text": textmatch.strip_residue(s["messages"][0]["text"])[:600],
                "latest": s["messages"][-1]["text"][:300] if len(s["messages"]) > 1 else "",
                "links": s["links"][:4],
            }
            for s in pool
        ] + [
            {
                "story_id": item["id"],
                "newsletter": True,
                "work": item["work"],
                "sources": [item["source"]],
                "text": item["text"][: hub["newsletter"]["letter_chars"]],
                "links": item["links"],
            }
            for item in mail
        ],
    }


def _sentence(value, limit: int) -> str:
    # Links only come from the database, never from model text.
    return " ".join(textmatch.URL_RE.sub("", str(value or "")).split())[:limit]


def validate(conn, config: dict, points, now: datetime) -> list[dict]:
    """Keep only points about real, recent, model-visible stories with their own link."""
    hub = hubconfig.settings(config)
    ids = []
    for point in points if isinstance(points, list) else []:
        if isinstance(point, dict) and type(point.get("story_id")) is int:
            ids.append(point["story_id"])
    start = _period_start(conn, now)
    known = {
        s["id"]: s for s in stories.load(conn, config, start, story_ids=ids)
        if s["llm_allowed"] and s["last_seen"] >= start
    }
    known.update({item["id"]: item for item in letters(conn, config, now)})
    accepted, seen, work_left = [], set(), hub["newsletter"]["work_points"]
    investigate = ""
    for point in points if isinstance(points, list) else []:
        if not isinstance(point, dict):
            continue
        story = known.get(point.get("story_id"))
        what = _sentence(point.get("what"), MAX_WHAT)
        if story is None or story["id"] in seen or not what:
            continue
        # The source group or the editor may mark a point as being about work.
        if story.get("work") or point.get("work") is True:
            if work_left <= 0:
                continue
            work_left -= 1
        link = point.get("link")
        if link not in story["links"]:
            link = story["links"][0] if story["links"] else None
        seen.add(story["id"])
        # One point at most is worth a closer look.
        look = "" if investigate else _sentence(point.get("uitzoeken"), MAX_WHY)
        investigate = investigate or look
        accepted.append({
            "story_id": story["id"], "what": what, "why": _sentence(point.get("why"), MAX_WHY),
            "link": link, "uitzoeken": look,
            "belang": point.get("belang") if point.get("belang") in IMPORTANCE else "normaal",
        })
    return accepted[: hub["newsletter"]["points"]]


def accept(conn, config: dict, day: str, points, now: datetime | None = None) -> int:
    """Store a validated editor selection; returns the number of points kept."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    if day != today(now, hub):
        raise ValueError("unknown day")
    kept = validate(conn, config, points, now)
    if kept:
        conn.execute("INSERT OR REPLACE INTO editor_picks VALUES (?, ?, ?, ?)",
                     (day, VARIANT, json.dumps(kept), now))
    return len(kept)


def compose(conn, config: dict, points: list[dict], now: datetime) -> str:
    """The message: the chosen points, today's agenda and signals that matter."""
    hub = hubconfig.settings(config)
    labels = hub["labels"]
    lines = [f"{labels['newsletter']} · {hubconfig.to_local(now, hub):%d-%m-%Y}"]
    for number, point in enumerate(points, 1):
        lines += ["", f"{number}. {point['what']}"]
        if point["why"]:
            lines.append(point["why"])
        if point.get("uitzoeken"):
            lines.append(f"{labels['investigate']}: {point['uitzoeken']}")
        if point["link"]:
            lines.append(point["link"])
    lines += alpha.brief(conn, config, _period_start(conn, now), now)
    return "\n".join(lines)[:4000]


def current(conn, config: dict, now: datetime | None = None) -> dict:
    """Today's newsletter as far as it exists, with what is broken or quiet."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    day = today(now, hub)
    sent = conn.execute(
        f"SELECT body, sent_at FROM newsletters WHERE day = ? AND {DELIVERED}", (day,)).fetchone()
    state = sources.health(conn, config, now)
    return {
        "day": day, "sent": sent is not None, "text": sent[0] if sent else None,
        "sent_at": str(sent[1]) if sent else None, "points": _picks(conn, day) or [],
        "broken": [f"{i['name']} ({i['error']})" for i in
                   state["broken"] + alpha.broken(conn, config)],
        "quiet": [i["name"] for i in state["quiet"]],
    }


def send(conn_factory, config: dict, delivery, now: datetime | None = None) -> dict:
    """Send today's editor selection once. ``status`` says what happened."""
    now = now or hubconfig.utcnow()
    with storage.LOCK:
        conn = conn_factory()
        try:
            found = current(conn, config, now)
            if found["sent"]:
                return {**found, "status": "already_sent"}
            points = validate(conn, config, found["points"], now)
            if not points:
                return {**found, "status": "no_selection"}
            if delivery is None:
                return {**found, "status": "no_delivery"}
            body = compose(conn, config, points, now)
            # Claimed before sending, so a second run cannot send it again.
            conn.execute("INSERT OR REPLACE INTO newsletters VALUES (?, ?, NULL, 'daily', ?, ?)",
                         (found["day"], now, body,
                          json.dumps([p["story_id"] for p in points])))
        finally:
            conn.close()
    message_id = delivery.send(body, silent=True)
    with storage.LOCK:
        conn = conn_factory()
        try:
            if message_id is None:
                conn.execute("DELETE FROM newsletters WHERE day = ?", (found["day"],))
                return {**found, "status": "send_failed"}
            conn.execute("UPDATE newsletters SET chat_message_id = ? WHERE day = ?",
                         (message_id, found["day"]))
        finally:
            conn.close()
    return {**found, "status": "sent", "sent": True, "text": body, "points": points,
            "sent_at": str(now)}
