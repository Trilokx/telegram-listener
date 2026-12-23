"""One message per story in its topic, edited when the story changes."""
from __future__ import annotations

import hashlib
import logging
from datetime import timedelta

import hubconfig
import stories
import storage

log = logging.getLogger("intel-pipeline.publisher")

FRESH_HOURS = 12
MAX_POSTS_PER_RUN = 10


def keyboard(story_id: int, labels: dict) -> list[list[dict]]:
    return [[
        {"text": labels["useful"], "callback_data": f"u:{story_id}"},
        {"text": labels["noise"], "callback_data": f"n:{story_id}"},
        {"text": labels["mute"], "callback_data": f"m:{story_id}"},
        {"text": labels["investigate"], "callback_data": f"i:{story_id}"},
    ]]


def render(story: dict, hub: dict) -> str:
    """Plain text only: source text can never turn into formatting or commands."""
    labels = hub["labels"]
    first = story["messages"][0]
    lines = [story["headline"]]
    text = stories.textmatch.strip_residue(first["text"])
    body = " ".join(text.replace(story["headline"].rstrip("…"), "", 1).split())
    body = stories.textmatch.URL_RE.sub("", body)
    body = stories.textmatch.strip_residue(body).strip(" *_—–-|•")
    if len(body) > 40:
        lines += ["", body if len(body) <= 400 else body[:399].rstrip() + "…"]
    updates = [m for m in story["messages"][1:] if m["kind"] == "update"]
    if updates:
        at = hubconfig.to_local(updates[-1]["at"], hub)
        lines += ["", f"↻ {at:%H:%M} {stories.headline(updates[-1]['text'], 200)}"]
    shown = story["sources"][:6]
    more = f" +{len(story['sources']) - len(shown)}" if len(story["sources"]) > len(shown) else ""
    counted = labels["origin" if story["origins"] == 1 else "origins"]
    lines += ["", f"{story['origins']} {counted} · {', '.join(shown)}{more}"]
    lines += story["links"][:4]
    return "\n".join(lines)[:4000]


def eligible(story: dict, hub: dict, now, mutes: list[str]) -> bool:
    spec = hub["topics"].get(story["topic"])
    if spec is None or story["low_priority"]:
        return False
    if story["first_seen"] < now - timedelta(hours=FRESH_HOURS):
        return False
    if story["origins"] < spec["min_origins"] and not story["single_ok"]:
        return False
    return not stories.is_muted(story, mutes)


def publish(conn_factory, config: dict, delivery, now=None) -> dict:
    """Post new eligible stories and edit changed ones. Every message is silent."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    with storage.LOCK:
        conn = conn_factory()
        try:
            posted = {
                row[0]: row[1:]
                for row in conn.execute(
                    "SELECT story_id, topic, chat_message_id, content_hash FROM story_posts"
                ).fetchall()
            }
            today = dict(conn.execute(
                "SELECT topic, count(*) FROM story_posts WHERE posted_at >= ? GROUP BY topic",
                (hubconfig.day_start(now, hub),),
            ).fetchall())
            mutes = stories.muted(conn, now)
            current = stories.load(conn, config, now - timedelta(hours=24))
        finally:
            conn.close()

    result = {"posted": 0, "edited": 0}
    for story in current:  # best score first
        text = render(story, hub)
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        buttons = keyboard(story["id"], hub["labels"])
        if story["id"] in posted:
            topic, message_id, old = posted[story["id"]]
            if old == digest or not delivery.edit(message_id, text, buttons):
                continue
            result["edited"] += 1
        else:
            topic = story["topic"]
            if result["posted"] >= MAX_POSTS_PER_RUN or not eligible(story, hub, now, mutes):
                continue
            if today.get(topic, 0) >= hub["topics"][topic]["daily_cap"]:
                continue
            message_id = delivery.send(topic, text, buttons)
            if message_id is None:
                continue
            today[topic] = today.get(topic, 0) + 1
            result["posted"] += 1
        with storage.LOCK:
            conn = conn_factory()
            try:
                if story["id"] in posted:
                    conn.execute(
                        "UPDATE story_posts SET content_hash = ?, updated_at = ? WHERE story_id = ?",
                        (digest, now, story["id"]),
                    )
                else:
                    conn.execute(
                        "INSERT OR IGNORE INTO story_posts VALUES (?, ?, ?, ?, ?, ?)",
                        (story["id"], topic, message_id, digest, now, now),
                    )
            finally:
                conn.close()
    return result
