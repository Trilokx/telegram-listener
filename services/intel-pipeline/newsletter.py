"""Bulletins: a few points per edition, chosen and worded by an editor.

The editor is a model run on the host (``scripts/editor_host.py``). This module
hands it candidates, and accepts back only ids and links it handed out and
numbers that stand in the text they came from. Without a usable answer nothing
is sent. Each edition is sent once and covers what is new since the previous.
"""
from __future__ import annotations

import json
import re
import logging
from datetime import datetime, timedelta

import alpha
import brief
import hubconfig
import processor
import sources
import stories
import storage
import textmatch

log = logging.getLogger("intel-pipeline.newsletter")

VARIANT = "personal"
EDITIONS = ("ochtend", "middag", "avond")
ATTENTION = "attention:previous"
HANDED_OUT = "editor:job"  # when the editor got its candidates
FULL_CHARS = 20_000
IMPORTANCE = ("hoog", "normaal")
MAX_WHAT, MAX_WHY, MAX_SUMMARY, MAX_LINE = 160, 220, 240, 450
# The previous version also recorded bulletins it never delivered; those do not
# count. A "daily" row without a message id is one being sent right now.
DELIVERED = "(chat_message_id IS NOT NULL OR mode = 'daily')"


def edition_at(now: datetime, hub: dict) -> str:
    hour = hubconfig.to_local(now, hub).hour
    return EDITIONS[0] if hour < 11 else EDITIONS[1] if hour < 16 else EDITIONS[2]


def key_of(now: datetime, hub: dict, edition: str | None) -> str:
    """The name of one bulletin: local date and edition."""
    edition = edition or edition_at(now, hub)
    if edition not in EDITIONS:
        raise ValueError("unknown edition")
    return f"{hubconfig.to_local(now, hub).date().isoformat()}-{edition}"


def _period_start(conn, now: datetime) -> datetime:
    # Only editions count: another kind of letter did not cover the same ground.
    last = conn.execute(
        f"SELECT max(sent_at) FROM newsletters WHERE sent_at < ? AND {DELIVERED} "
        "AND day LIKE '____-__-__-%'", (now,)
    ).fetchone()[0]
    return max(last or now - timedelta(hours=24), now - timedelta(hours=36))


def _already_reported(conn, now: datetime) -> list[str]:
    rows = conn.execute(
        """SELECT points FROM editor_picks WHERE created_at > ? AND day IN
           (SELECT day FROM newsletters WHERE sent_at <= ?)""",
        (now - timedelta(hours=48), now),
    ).fetchall()
    found = []
    for (raw,) in rows:
        picks = json.loads(raw)
        if isinstance(picks, dict):
            found += [p["what"] for p in picks.get("points", [])]
    return found[-40:]


def letters(conn, config: dict, now: datetime) -> list[dict]:
    """Newsletters since the previous bulletin, newest first, a few per source.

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


SLICES = 4  # parts of the period that each source is shared over


def _turns(items: list, key) -> list:
    """One of every group by turns; groups and their items keep the order given."""
    queues: dict = {}
    for item in items:
        queues.setdefault(key(item), []).append(item)
    return [queue[n] for n in range(max(map(len, queues.values()), default=0))
            for queue in queues.values() if n < len(queue)]


def _spread(found: list[dict]) -> list[dict]:
    """Take turns between sources, and within a source between the parts of the period,
    latest first, so neither a busy source nor the early hours crowd anything out."""
    if not found:
        return []
    newest = max(s["last_seen"] for s in found)
    width = (newest - min(s["last_seen"] for s in found)) / SLICES or timedelta(seconds=1)

    def age(story: dict) -> int:
        return min(int((newest - story["last_seen"]) / width), SLICES - 1)

    def source(story: dict) -> str:
        return story["sources"][0] if story["sources"] else ""

    best = sorted(found, key=lambda s: (s["official"], s["origins"], s["last_seen"]),
                  reverse=True)
    best.sort(key=age)  # stable: the best first within each part
    queues: dict[str, list[dict]] = {}
    for story in best:
        queues.setdefault(source(story), []).append(story)
    return _turns([s for queue in queues.values() for s in _turns(queue, age)], source)


def _unfollowed(story: dict, followed: set[str]) -> set[str]:
    return {m["source_id"] for m in story["messages"] if m["source_id"] not in followed}


def candidates(conn, config: dict, now: datetime, balanced: bool = False) -> dict[int, dict]:
    """Everything the editor may choose from, by id.

    ``balanced``, or the setting of that name: fill the caps by turns between sources
    and across the period instead of by score.
    """
    hub = hubconfig.settings(config)
    since = _period_start(conn, now)
    mutes = stories.muted(conn, now)
    opinion = brief.opinion_sources(config)
    followed = stories.followed_sources(config)
    found: dict[int, dict] = {}
    per_domain: dict[str | None, int] = {}
    per_source: dict[str, int] = {}
    marked = stories.unconfirmed_sources(config)
    loaded = [s for s in (
        stories.confirmed(story, marked, opinion | _unfollowed(story, followed))
        for story in stories.load(conn, config, since, until=now)) if s]
    setting = bool(hub["newsletter"]["balanced"])
    for story in _spread(loaded) if balanced or setting else loaded:
        # Views are never a fact, nor a second source for one.
        # Nor is anything taken or linked from a source that is no longer followed.
        story = stories.without_sources(story, opinion | _unfollowed(story, followed))
        # A channel that was just joined brings old messages; those are not news.
        if (story is None or story["last_seen"] < since
                or story["first_seen"] < now - timedelta(hours=36)
                or story["low_priority"] or not story["llm_allowed"]
                or not story["links"] or stories.is_muted(story, mutes)
                or all(m["source_id"] == "src:polymarket" for m in story["messages"])):
            continue
        domain = brief.domain_of(story["messages"][0]["group_name"], hub)
        first = story["sources"][0]
        if (per_domain.get(domain, 0) >= hub["newsletter"]["candidates_per_domain"]
                or per_source.get(first, 0) >= hub["newsletter"]["candidates_per_source"]):
            continue
        per_domain[domain] = per_domain.get(domain, 0) + 1
        per_source[first] = per_source.get(first, 0) + 1
        names = {stories.public_link(m["link"], config): m["source"]
                 for m in story["messages"] if m["link"]}
        # A chat link inside a message may lead anywhere; only our own messages count.
        links = [stories.public_link(link, config) for link in story["links"]]
        links = [link for link in links
                 if link in names or not link.startswith("https://t.me/")]
        if not links:
            continue
        text = textmatch.strip_residue(story["messages"][0]["text"])[:hub["newsletter"]["story_chars"]]
        if len(story["messages"]) > 1:
            text += "\nLATER: " + story["messages"][-1]["text"][:300]
        found[story["id"]] = {
            "id": story["id"], "domain": domain, "text": text, "links": sorted(links, key=brief.is_pointer)[:4],
            "name": story["sources"][0], "sources": story["sources"][:5],
            # Everything that was said, for the second check.
            "full": "\n---\n".join(m["text"] for m in story["messages"])[:FULL_CHARS],
            # A link to a message is named after the channel that posted it.
            "names": names,
            "origins": story["origins"], "official": story["official"],
        }
    if setting and not balanced:
        # Only the choice changes: the editor still reads them in the usual order.
        found = {s["id"]: found[s["id"]] for s in loaded if s["id"] in found}
    for item in letters(conn, config, now):
        found[item["id"]] = {
            "id": item["id"], "domain": None, "work": item["work"], "links": item["links"],
            "text": item["text"][: hub["newsletter"]["letter_chars"]],
            "name": item["source"], "sources": [item["source"]],
            "full": item["text"][:FULL_CHARS],
        }
    for item in brief.signals(conn, config, since, now) + brief.markets(conn, config, now):
        found[item["id"]] = item
    return found


def _picks(conn, key: str) -> dict | None:
    row = conn.execute(
        "SELECT points FROM editor_picks WHERE day = ? AND variant = ?", (key, VARIANT)
    ).fetchone()
    picks = json.loads(row[0]) if row else None
    return picks if isinstance(picks, dict) else None


def editor_job(conn, config: dict, edition: str | None = None,
               now: datetime | None = None) -> dict | None:
    """What the host editor needs, or None when there is nothing to choose."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    key = key_of(now, hub, edition)
    if conn.execute(f"SELECT 1 FROM newsletters WHERE day = ? AND {DELIVERED}",
                    (key,)).fetchone() or _picks(conn, key):
        return None
    pool = candidates(conn, config, now)
    if hub["newsletter"]["balanced"]:
        conn.execute("INSERT OR REPLACE INTO hub_state VALUES (?, ?)",
                     (HANDED_OUT, json.dumps({"day": key, "at": now.isoformat()})))
    voices = brief.voices(conn, config, now, hub["brief"]["voice_hours"])
    if not pool and not voices:
        return None
    return {
        "day": key,
        "points": hub["newsletter"]["points"],
        "alpha_points": hub["alpha"]["brief_lines"],
        "work_points": hub["newsletter"]["work_points"],
        "work_focus": hub["newsletter"]["work_focus"],
        "domains": {k: v["title"] for k, v in hub["brief"]["domains"].items()},
        "already_reported": _already_reported(conn, now),
        "candidates": [
            {key_: item[key_] for key_ in
             ("id", "domain", "text", "links", "sources", "origins", "official", "work", "full")
             if item.get(key_) not in (None, False)}
            for item in pool.values()
        ],
        "voices": [{k: v[k] for k in ("id", "person", "date", "text")} for v in voices],
    }


def _sentence(value, limit: int) -> str:
    # Links only come from the database, never from model text.
    text = " ".join(textmatch.URL_RE.sub("", str(value or "")).split())
    if len(text) <= limit:
        return text
    # Never half a sentence: it was checked whole and could now say something else.
    end = max(text.rfind(mark, 0, limit) for mark in (". ", "! ", "? "))
    return text[: end + 1] if end > 0 else ""


def validate(conn, config: dict, picks: dict, now: datetime) -> dict:
    """Keep what points at handed-out material and states no number of its own."""
    hub = hubconfig.settings(config)
    picks = picks if isinstance(picks, dict) else {}
    pool = candidates(conn, config, now)
    domains = set(hub["brief"]["domains"]) | {"alpha"}
    accepted, seen, used_text = [], set(), []
    counts = {"news": 0, "alpha": 0}
    work_left, investigate = hub["newsletter"]["work_points"], ""
    named: dict[str, int] = {}
    raw_points = picks.get("points")
    for point in raw_points if isinstance(raw_points, list) else []:
        if not isinstance(point, dict) or type(point.get("story_id")) is not int:
            continue
        item = pool.get(point["story_id"])
        what = _sentence(point.get("what"), MAX_WHAT)
        if item is None or item["id"] in seen or not what or not brief.supported(what, item["text"]):
            continue
        domain = "alpha" if item["domain"] == "alpha" else point.get("domain")
        if domain not in domains:
            domain = item["domain"] or next(iter(hub["brief"]["domains"]))
        kind = "alpha" if domain == "alpha" else "news"
        limit = hub["alpha"]["brief_lines"] if kind == "alpha" else hub["newsletter"]["points"]
        if counts[kind] >= limit:
            continue
        link = point.get("link")
        # A full article beats a short message that only points at it.
        best = item["links"][0]
        if link not in item["links"] or (brief.is_pointer(link) and not brief.is_pointer(best)):
            link = best
        name = brief.source_name(link, item.get("names", {}).get(link, item["name"]))
        if kind == "news" and named.get(name, 0) >= hub["newsletter"]["points_per_source"]:
            continue
        if item.get("work") or point.get("work") is True:
            if work_left <= 0:
                continue
            work_left -= 1
        counts[kind] += 1
        named[name] = named.get(name, 0) + 1
        seen.add(item["id"])
        used_text.append(item["text"])
        why = _sentence(point.get("why"), MAX_WHY)
        if hub["brief"]["decimal_comma"]:
            what, why = (re.sub(r"(\d)\.(\d+)%", r"\1,\2%", text) for text in (what, why))
        # One point at most is worth a closer look.
        look = "" if investigate else _sentence(point.get("uitzoeken"), MAX_WHY)
        look = look if brief.supported(look, item["text"]) else ""
        investigate = investigate or look
        accepted.append({
            "story_id": item["id"], "domain": domain, "what": what,
            "why": why if brief.supported(why, item["text"]) else "",
            "link": link, "name": name, "uitzoeken": look,
            "belang": point.get("belang") if point.get("belang") in IMPORTANCE else "normaal",
        })

    voices = {v["id"]: v for v in brief.voices(conn, config, now, hub["brief"]["voice_hours"])}
    everything = " ".join(v["text"] for v in voices.values())
    neutral = re.compile("|".join(hub["brief"]["pronouns"]), re.IGNORECASE)
    mood = _sentence(picks.get("mood"), MAX_LINE)
    # A mood is only printed with the voices it rests on.
    basis = picks.get("mood_voices")
    basis = [voices[i] for i in basis if type(i) is int and i in voices] \
        if isinstance(basis, list) else []
    if not basis or neutral.search(mood) or not brief.supported(mood, everything):
        mood = ""
    elif mood:
        people = list(dict.fromkeys(v["person"] for v in basis))
        channels = len({v["person"] for v in voices.values()})
        mood += (f" ({hub['labels']['based_on']}: {', '.join(people)}; {len(basis)} "
                 f"{hub['labels']['messages']}, {len(people)}/{channels} "
                 f"{hub['labels']['channels']})")
    insights = []
    raw = picks.get("insights")
    for insight in raw if isinstance(raw, list) else []:
        used = voices_of(insight, voices)
        text = _sentence(insight.get("text"), MAX_LINE) if used else ""
        if used and text.startswith(used[0]["person"] + " "):
            # The name is already printed in front.
            text = text.removeprefix(used[0]["person"]).strip()
        text = text[:1].upper() + text[1:]
        if (text and not neutral.search(text) and len(insights) < 2
                and brief.supported(text, " ".join(v["text"] for v in used))):
            insights.append({"person": f"{used[0]['person']} ({used[-1]['date']})", "text": text,
                             "url": used[0]["link"], "more": [v["link"] for v in used[1:]]})

    summary = _sentence(picks.get("summary"), MAX_SUMMARY)
    if hub["brief"]["decimal_comma"]:
        summary = re.sub(r"(\d)\.(\d+)%", r"\1,\2%", summary)
    if not accepted or not brief.supported(summary, " ".join(used_text)):
        summary = ""
    return {"summary": summary, "points": accepted, "mood": mood, "insights": insights}


def voices_of(insight, voices: dict) -> list[dict]:
    """The messages one view rests on, oldest first, all from the same person."""
    ids = insight.get("voice_ids") if isinstance(insight, dict) else None
    found = [voices[i] for i in sorted({i for i in ids if type(i) is int}) if i in voices] \
        if isinstance(ids, list) else []
    return [v for v in found if v["person"] == found[0]["person"]]


def accept(conn, config: dict, key: str, picks: dict, now: datetime | None = None) -> int:
    """Store a validated editor answer; returns the number of points and insights."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    date, _, edition = key.rpartition("-")
    if edition not in EDITIONS or key_of(now, hub, edition) != key:
        raise ValueError("unknown bulletin")
    at = now
    if hub["newsletter"]["balanced"]:
        # News that arrived while the editor was writing would shift the choice.
        row = conn.execute("SELECT value FROM hub_state WHERE key = ?", (HANDED_OUT,)).fetchone()
        stored = json.loads(row[0]) if row else {}
        if stored.get("day") == key:
            at = datetime.fromisoformat(stored["at"])
    kept = validate(conn, config, picks, at)
    count = len(kept["points"]) + len(kept["insights"])
    if count:
        conn.execute("INSERT OR REPLACE INTO editor_picks VALUES (?, ?, ?, ?)",
                     (key, VARIANT, json.dumps(kept), now))
    return count


def document(conn, config: dict, key: str, picks: dict, market: dict, now: datetime) -> dict:
    """The bulletin as data; ``brief.render`` lays it out."""
    hub = hubconfig.settings(config)
    labels, spec = hub["labels"], hub["brief"]
    comma = spec["decimal_comma"]
    edition = key.rpartition("-")[2]
    sections = []
    for domain, settings in spec["domains"].items():
        section = {"title": settings["title"],
                   "points": [p for p in picks["points"] if p["domain"] == domain]}
        if settings.get("prices") and market["prices"]:
            section["prices"] = [brief.price_row(*row, comma) for row in market["prices"]]
            if spec["prices_page"]:
                section["prices_source"] = (spec["prices_page"], spec["prices_name"])
        if section["points"] or section.get("prices"):
            sections.append(section)
        if domain == spec["voices_after"]:
            lines = []
            if picks["mood"]:
                lines.append({"text": picks["mood"]})
            row = conn.execute("SELECT value FROM hub_state WHERE key = ?", (ATTENTION,)).fetchone()
            attention = brief.attention_line(brief.attention(conn, config, now), market["themes"],
                                             hub, json.loads(row[0]) if row else None)
            if attention:
                lines.append({"text": attention, "url": spec["themes_page"] if market["themes"] else None,
                              "name": spec["themes_name"]})
            lines += picks["insights"]
            for line in picks["insights"]:
                line["name"] = labels["message"]
            if lines:
                sections.append({"title": spec["voices_title"], "lines": lines})
    return {
        "title": labels["editions"][edition], "date": brief.local_date(now, hub),
        "summary": picks["summary"], "summary_label": labels["summary"],
        "investigate": labels["investigate"], "columns": labels["columns"],
        "sections": sections, "alpha_title": labels["alpha"],
        "alpha": [p for p in picks["points"] if p["domain"] == "alpha"],
        "agenda_title": labels["agenda"], "agenda": brief.agenda(conn, config, now, market.get("earnings")),
        "footer": labels["footer"],
    }


def current(conn, config: dict, edition: str | None = None, now: datetime | None = None) -> dict:
    """One bulletin as far as it exists, with what is broken or quiet."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    key = key_of(now, hub, edition)
    sent = conn.execute(
        f"SELECT body, sent_at, chat_message_id FROM newsletters WHERE day = ? AND {DELIVERED}",
        (key,)).fetchone()
    picks = _picks(conn, key) or {"summary": "", "points": [], "mood": "", "insights": []}
    state = sources.health(conn, config, now)
    return {
        "day": key, "sent": sent is not None, "text": sent[0] if sent else None,
        "sent_at": str(sent[1]) if sent else None, "message_id": sent[2] if sent else None,
        **picks,
        "broken": [f"{i['name']} ({i['error']})" for i in
                   state["broken"] + alpha.broken(conn, config)],
        "quiet": [i["name"] for i in state["quiet"]],
    }


def send(conn_factory, config: dict, delivery, edition: str | None = None,
         now: datetime | None = None, fetch_market=brief.quotes) -> dict:
    """Send one edition once. ``status`` says what happened."""
    now = now or hubconfig.utcnow()
    with storage.LOCK:
        conn = conn_factory()
        try:
            found = current(conn, config, edition, now)
        finally:
            conn.close()
    if found["sent"]:
        # Without a message id it is being sent now, or nobody knows whether it arrived.
        status = "already_sent" if found["message_id"] is not None else "send_unknown"
        return {**found, "status": status}
    if not found["points"] and not found["insights"]:
        return {**found, "status": "no_selection"}
    if delivery is None:
        return {**found, "status": "no_delivery"}
    market = fetch_market(config)
    key = found["day"]
    with storage.LOCK:
        conn = conn_factory()
        try:
            doc = document(conn, config, key, {k: found[k] for k in
                           ("summary", "points", "mood", "insights")}, market, now)
            rich, plain = brief.render(doc, rich=True), brief.render(doc, rich=False)
        finally:
            conn.close()
    status, message_id = deliver(conn_factory, key, now, rich,
                                 [p["story_id"] for p in found["points"]], delivery,
                                 lambda: delivery.send_rich(rich, plain, silent=False))
    if status != "sent":
        return {**found, "status": status}
    with storage.LOCK:
        conn = conn_factory()
        try:
            conn.execute("INSERT OR REPLACE INTO hub_state VALUES (?, ?)",
                         (ATTENTION, json.dumps(dict(brief.attention(conn, config, now)))))
        finally:
            conn.close()
    return {**found, "status": "sent", "sent": True, "text": rich, "sent_at": str(now),
            "message_id": message_id}


def deliver(conn_factory, key: str, now: datetime, body: str, story_ids: list, delivery,
            transmit) -> tuple[str, int | None]:
    """Claim the edition, send it once; (status, message id)."""
    with storage.LOCK:
        conn = conn_factory()
        try:
            claimed = conn.execute(
                f"SELECT chat_message_id FROM newsletters WHERE day = ? AND {DELIVERED}",
                (key,)).fetchone()
            if claimed:
                return ("already_sent" if claimed[0] is not None else "send_unknown"), claimed[0]
            # Claimed before sending, so a second run cannot send it again.
            conn.execute("INSERT OR REPLACE INTO newsletters VALUES (?, ?, NULL, 'daily', ?, ?)",
                         (key, now, body, json.dumps(story_ids)))
        finally:
            conn.close()
    message_id = transmit()
    with storage.LOCK:
        conn = conn_factory()
        try:
            if message_id is None:
                # The claim goes only when the message certainly did not arrive; a second
                # send after a time-out could deliver the same bulletin twice.
                if not getattr(getattr(delivery, "api", None), "refused", False):
                    return "send_unknown", None
                conn.execute("DELETE FROM newsletters WHERE day = ?", (key,))
                return "send_failed", None
            conn.execute("UPDATE newsletters SET chat_message_id = ? WHERE day = ?",
                         (message_id, key))
        finally:
            conn.close()
    return "sent", message_id
