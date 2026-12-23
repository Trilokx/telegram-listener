"""Daily newsletter: at most five points, chosen by an editor or by rules.

The editor is a model run on the host (``scripts/editor_host.py``). This module
hands it candidate stories and accepts back only story ids and links that exist
in the database. Without a usable answer the rules version is sent.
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

VARIANTS = ("personal", "neutral")
SEND_GRACE = timedelta(hours=3)
MAX_WHAT, MAX_WHY = 200, 240


def due(now: datetime, hub: dict) -> tuple[str, datetime]:
    """Today's local date and the moment (naive UTC) the newsletter is due."""
    local = hubconfig.to_local(now, hub)
    spec = hub["newsletter"]
    free = hubconfig.is_free_day(local.date(), spec["extra_free_days"])
    hour, minute = hubconfig.clock(spec["free_day" if free else "workday"])
    return local.date().isoformat(), hubconfig.to_utc(
        local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    )


def _period_start(conn, now: datetime) -> datetime:
    last = conn.execute(
        "SELECT max(sent_at) FROM newsletters WHERE sent_at < ?", (now,)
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


def editor_job(conn, config: dict, now: datetime | None = None) -> dict | None:
    """What the host editor needs, or None when there is nothing to do now."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    day, send_at = due(now, hub)
    lead = timedelta(minutes=hub["newsletter"]["editor_lead_minutes"])
    if not send_at - lead <= now < send_at + SEND_GRACE:
        return None
    if conn.execute("SELECT 1 FROM newsletters WHERE day = ?", (day,)).fetchone():
        return None
    done = {r[0] for r in conn.execute(
        "SELECT variant FROM editor_picks WHERE day = ?", (day,)).fetchall()}
    missing = [v for v in VARIANTS if v not in done]
    pool = candidates(conn, config, now, for_model=True)
    mail = letters(conn, config, now)
    if not missing or not (pool or mail):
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
        "variants": missing,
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
        accepted.append({"story_id": story["id"], "what": what,
                         "why": _sentence(point.get("why"), MAX_WHY), "link": link})
    return accepted[: hub["newsletter"]["points"]]


def accept(conn, config: dict, day: str, variant: str, points,
           now: datetime | None = None) -> int:
    """Store a validated editor selection; returns the number of points kept."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    if variant not in VARIANTS or day != due(now, hub)[0]:
        raise ValueError("unknown variant or day")
    kept = validate(conn, config, points, now)
    if kept:
        conn.execute(
            "INSERT OR IGNORE INTO editor_picks VALUES (?, ?, ?, ?)",
            (day, variant, json.dumps(kept), now),
        )
    return len(kept)


def rules_points(pool: list[dict], count: int) -> list[dict]:
    """Highest scores, at most two per topic."""
    chosen, per_topic = [], {}
    for story in pool:
        if per_topic.get(story["topic"], 0) >= 2:
            continue
        per_topic[story["topic"]] = per_topic.get(story["topic"], 0) + 1
        chosen.append({"story_id": story["id"], "what": story["headline"], "why": "",
                       "link": story["links"][0] if story["links"] else None,
                       "origins": story["origins"]})
        if len(chosen) == count:
            break
    return chosen


def compose(conn, config: dict, now: datetime | None = None) -> tuple[str, list[int], str]:
    """Text, story ids and mode ("editor" or "rules") of the newsletter for ``now``."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    labels = hub["labels"]
    day = due(now, hub)[0]
    row = conn.execute(
        "SELECT points FROM editor_picks WHERE day = ? AND variant = 'personal'", (day,)
    ).fetchone()
    points = validate(conn, config, json.loads(row[0]), now) if row else []
    mode = "editor" if points else "rules"
    pool = candidates(conn, config, now)
    if not points:
        points = rules_points(pool, hub["newsletter"]["points"])

    lines = [f"{labels['newsletter']} · {hubconfig.to_local(now, hub):%d-%m-%Y}"]
    if mode == "rules":
        lines.append(labels["rules_version"])
    if not points:
        lines += ["", labels["no_news"]]
    for number, point in enumerate(points, 1):
        lines += ["", f"{number}. {point['what']}"]
        if point["why"]:
            lines.append(point["why"])
        elif point.get("origins"):
            lines.append(f"{point['origins']} {labels['origins']}")
        if point["link"]:
            lines.append(point["link"])
    used = {p["story_id"] for p in points}
    radar = next((s for s in pool if s["topic"] == "radar" and s["id"] not in used), None)
    if radar:
        link = f" {radar['links'][0]}" if radar["links"] else ""
        lines += ["", f"{labels['radar']}: {radar['headline']}{link}"]
    lines += alpha.brief(conn, config, _period_start(conn, now), now)
    state = sources.health(conn, config, now)
    state["broken"] += alpha.broken(conn, config)
    if state["broken"]:
        lines += ["", f"{labels['sources_broken']}: " + ", ".join(
            f"{item['name']} ({item['error']})" for item in state["broken"])]
    if state["quiet"]:
        lines += ["", f"{labels['sources_quiet']}: " + ", ".join(
            item["name"] for item in state["quiet"])]
    return "\n".join(lines)[:4000], [p["story_id"] for p in points], mode


def keyboard(story_ids: list[int]) -> list[list[dict]]:
    return [
        [{"text": f"{number} {icon}", "callback_data": f"{code}:{story_id}"}
         for code, icon in (("u", "👍"), ("n", "👎"), ("m", "🔕"), ("i", "🔍"))]
        for number, story_id in enumerate(story_ids, 1)
        if story_id > 0  # a newsletter point has no story to vote on
    ]


def run(conn_factory, config: dict, delivery=None, now: datetime | None = None) -> str | None:
    """Send today's newsletter once, when it is due. Returns the mode used."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    day, send_at = due(now, hub)
    if not send_at <= now < send_at + SEND_GRACE:
        return None
    with storage.LOCK:
        conn = conn_factory()
        try:
            if conn.execute("SELECT 1 FROM newsletters WHERE day = ?", (day,)).fetchone():
                return None
            body, story_ids, mode = compose(conn, config, now)
            picks = dict(conn.execute(
                "SELECT variant, points FROM editor_picks WHERE day = ?", (day,)).fetchall())
        finally:
            conn.close()
    message_id = None
    if delivery is not None:
        message_id = delivery.send("newsletter", body, keyboard(story_ids))
        if message_id is None:
            return None  # retried on the next run within the grace period
    with storage.LOCK:
        conn = conn_factory()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO newsletters VALUES (?, ?, ?, ?, ?, ?)",
                (day, now, message_id, mode, body, json.dumps(story_ids)),
            )
        finally:
            conn.close()
    if len(picks) == 2:
        first, second = ({p["story_id"] for p in json.loads(picks[v])} for v in VARIANTS)
        log.info("Editor comparison %s: %d of %d points also chosen without a profile",
                 day, len(first & second), len(first))
    return mode
