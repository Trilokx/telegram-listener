"""Read side of stories: one view used by the topics, the newsletter, Now and the API."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import hubconfig
import processor
import textmatch


def message_link(source_id: str, message_hash: str | None, url: str | None) -> str | None:
    """Where a reader can open the message itself."""
    if url:
        return url
    source = str(source_id)
    if source.startswith("-100") and str(message_hash or "").isdigit():
        return f"https://t.me/c/{source[4:]}/{message_hash}"
    return None


def headline(text: str, limit: int = 180) -> str:
    """First meaningful line of a message, without links."""
    for line in textmatch.strip_residue(textmatch.URL_RE.sub("", text or "")).splitlines():
        line = line.strip(" *_#>-|•")
        if len(line) >= 8:
            return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"
    return (text or "").strip()[:limit]


def _weights(conn) -> dict[str, float]:
    return dict(conn.execute("SELECT source_id, weight FROM source_weights").fetchall())


def official_sources(config: dict) -> set[str]:
    return {
        f"src:{item['key']}"
        for item in (config or {}).get("sources") or []
        if item.get("official")
    } | {
        str(channel["channel_id"])
        for group in ((config or {}).get("groups") or {}).values()
        for channel in (group or {}).get("channels") or []
        if channel.get("official")
    }


def now_excluded(config: dict) -> set[str]:
    """Sources flagged ``now: false``: read and offered to the editor, but they
    neither raise nor confirm a "Now" verdict."""
    return {
        f"src:{item['key']}" for item in (config or {}).get("sources") or []
        if item.get("now") is False
    } | {
        str(channel["channel_id"])
        for group in ((config or {}).get("groups") or {}).values()
        for channel in (group or {}).get("channels") or []
        if channel.get("now") is False
    }


def links_of(messages: list[dict]) -> list[str]:
    """Every page and message a story can point to, in the order told."""
    links: list[str] = []
    for message in messages:
        for link in [*textmatch.external_links(message["text"]), message["link"]]:
            if link and link not in links:
                links.append(link)
    return links


def followed_sources(config: dict) -> set[str]:
    """Sources that are configured now; older messages can come from others."""
    return {
        f"src:{item['key']}" for item in (config or {}).get("sources") or []
    } | {
        str(channel["channel_id"])
        for group in ((config or {}).get("groups") or {}).values()
        for channel in (group or {}).get("channels") or []
    }


def public_link(link: str | None, config: dict) -> str | None:
    """A message link anyone can open, when the channel's ``username`` is configured."""
    for group in ((config or {}).get("groups") or {}).values():
        for channel in (group or {}).get("channels") or []:
            private = f"https://t.me/c/{str(channel['channel_id'])[4:]}/"
            if channel.get("username") and link and link.startswith(private):
                return f"https://t.me/{channel['username']}/{link.removeprefix(private)}"
    return link


def without_sources(story: dict, excluded: set[str]) -> dict | None:
    """The story as told by the other sources, or None when there are none."""
    messages = [m for m in story["messages"] if m["source_id"] not in excluded]
    if len(messages) == len(story["messages"]):
        return story
    return _told_by(story, messages) if messages else None


def _told_by(story: dict, messages: list[dict]) -> dict:
    return {
        **story, "messages": messages, "headline": headline(messages[0]["text"]),
        "links": links_of(messages),
        "sources": list(dict.fromkeys(m["source"] for m in messages)),
        "origins": textmatch.count_origins(messages[:40]) if len(messages) > 1 else 1,
        "first_seen": messages[0]["at"], "last_seen": messages[-1]["at"],
    }


def unconfirmed_sources(config: dict) -> dict[str, set[str]]:
    """Sources flagged ``needs_confirmation``, with the names others may cite them by."""
    found = {
        f"src:{item['key']}": {item.get("name")}
        for item in (config or {}).get("sources") or [] if item.get("needs_confirmation")
    } | {
        str(channel["channel_id"]): {channel.get("name"), channel.get("username")}
        for group in ((config or {}).get("groups") or {}).values()
        for channel in (group or {}).get("channels") or [] if channel.get("needs_confirmation")
    }
    return {key: {str(n).lower() for n in names if n} for key, names in found.items()}


def confirmed(story: dict, marked: dict[str, set[str]], ignored: set[str]) -> dict | None:
    """The story without what rests on a source that needs confirmation.

    A story such a source takes part in, or is named in, stays only when the fact
    does not rest on it alone; only the messages that show that are kept, while the
    story keeps its number of origins. Confirming are a message of another origin,
    one of the same origin that was there no later than the flagged source, and the
    item of a feed whose publisher the flagged source links to. A later copy, a
    message that names the flagged source and anything from ``ignored`` are not.
    """
    messages = story["messages"]
    names = set().union(*marked.values()) if marked else set()
    flagged = [m["source_id"] in marked or any(n in m["text"].lower() for n in names)
               for m in messages]
    if not any(flagged):
        return story
    groups = textmatch.origin_groups(messages)
    first: dict[int, datetime] = {}
    linked: dict[int, set[str]] = {}
    for message, group, of_theirs in zip(messages, groups, flagged):
        if of_theirs:
            first[group] = min(first.get(group, message["at"]), message["at"])
        if message["source_id"] in marked:
            linked.setdefault(group, set()).update(
                map(_publisher, textmatch.external_links(message["text"])))

    def stands(message: dict, group: int) -> bool:
        if group not in first or message["at"] <= first[group]:
            return True
        return (message["source_id"].startswith("src:") and bool(message["url"])
                and _publisher(message["url"]) in linked.get(group, ()))

    kept = [m for m, group, of_theirs in zip(messages, groups, flagged)
            if not of_theirs and m["source_id"] not in ignored and stands(m, group)]
    return {**_told_by(story, kept), "origins": story["origins"]} if kept else None


def _publisher(url: str) -> str:
    return (urlsplit(textmatch.canonical_url(url)).hostname or "").removeprefix("www.")


def single_sources(config: dict) -> set[str]:
    """Sources whose stories earn a message without a second origin."""
    flagged = {
        f"src:{item['key']}" for item in (config or {}).get("sources") or []
        if item.get("publish_single")
    } | {
        str(channel["channel_id"])
        for group in ((config or {}).get("groups") or {}).values()
        for channel in (group or {}).get("channels") or []
        if channel.get("publish_single")
    }
    refused = {
        f"src:{item['key']}" for item in (config or {}).get("sources") or []
        if item.get("publish_single") is False
    }
    return (flagged | official_sources(config)) - refused


def topic_of(messages: list[dict], hub: dict) -> str:
    """Topic with the most support from source groups and keywords."""
    score = dict.fromkeys(hub["topics"], 0.0)
    for message in messages:
        group = message["group_name"]
        mapped = hub["group_topics"].get(group, group)
        if mapped in score:
            score[mapped] += 2.0 / len(messages)
    words = set(textmatch.clean(" ".join(m["text"][:600] for m in messages[:5])).split())
    for topic, spec in hub["topics"].items():
        hits = len(words.intersection(str(k).lower() for k in spec["keywords"]))
        score[topic] += min(hits, 3) * 0.9
    # Signals that need confirmation stay together, whatever they are about.
    if score.get("radar"):
        return "radar"
    best = max(score, key=score.get)
    return best if score[best] else next(iter(score))


def load(conn, config: dict, since: datetime, until: datetime | None = None,
         story_ids: list[int] | None = None) -> list[dict]:
    """Stories touched since ``since``, without ``digest: false`` material.

    ``llm_allowed`` says whether every message may be shown to a model.
    """
    hub = hubconfig.settings(config)
    hidden, params = processor.digest_filter_sql(processor.digest_exclusions(config))
    where = "s.last_seen >= ?"
    args: list = [since]
    if until is not None:
        where += " AND s.first_seen <= ?"
        args.append(until)
    if story_ids is not None:
        if not story_ids:
            return []
        where = f"s.id IN ({', '.join('?' * len(story_ids))})"
        args = list(story_ids)
    rows = conn.execute(
        f"""
        SELECT s.id, se.kind, m.id, m.source_id, m.source_name, m.group_name,
               m.raw_text, m.url, m.message_hash, COALESCE(m.published_at, m.received_at),
               m.low_priority
        FROM stories s
        JOIN story_events se ON se.story_id = s.id
        JOIN messages m ON m.id = se.msg_id
        WHERE {where}{hidden}
        ORDER BY s.id, COALESCE(m.published_at, m.received_at), m.id
        """,
        (*args, *params),
    ).fetchall()
    grouped: dict[int, list[dict]] = {}
    for (story_id, kind, msg_id, source_id, source_name, group_name,
         text, url, message_hash, when, low) in rows:
        if until is not None and when > until:
            continue
        grouped.setdefault(story_id, []).append({
            "id": msg_id, "kind": kind, "source_id": source_id, "source": source_name,
            "group_name": group_name, "text": text or "", "url": url,
            "link": message_link(source_id, message_hash, url), "at": when,
            "low_priority": bool(low),
        })
    weights = _weights(conn)
    official = official_sources(config)
    single = single_sources(config)
    result = []
    for story_id, messages in grouped.items():
        links = links_of(messages)
        sources = list(dict.fromkeys(m["source"] for m in messages))
        origins = textmatch.count_origins(messages[:40]) if len(messages) > 1 else 1
        is_official = any(m["source_id"] in official for m in messages)
        low = all(m["low_priority"] for m in messages)
        weight = max(weights.get(m["source_id"], 1.0) for m in messages)
        score = origins * 3 + min(len(sources), 10) + (3 if is_official else 0)
        score *= weight * (0.3 if low else 1.0)
        result.append({
            "id": story_id,
            "topic": topic_of(messages, hub),
            "headline": headline(messages[0]["text"]),
            "messages": messages,
            "sources": sources,
            "origins": origins,
            "official": is_official,
            "single_ok": any(m["source_id"] in single for m in messages),
            "low_priority": low,
            "links": links,
            "first_seen": messages[0]["at"],
            "last_seen": messages[-1]["at"],
            "score": round(score, 2),
            "llm_allowed": all(
                processor._channel_allows_llm(config, m["source_id"], m["group_name"] or "")
                for m in messages
            ),
        })
    result.sort(key=lambda s: (-s["score"], -s["id"]))
    return result


def muted(conn, now: datetime) -> list[str]:
    """Headlines of subjects the reader muted and that are still muted."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT subject FROM mutes WHERE until > ?", (now,)
        ).fetchall()
    ]


def is_muted(story: dict, subjects: list[str]) -> bool:
    if not subjects:
        return False
    index = textmatch.Index()
    mine = textmatch.tokens(story["headline"])
    return any(index.similarity(mine, textmatch.tokens(s)) >= 0.25 for s in subjects)


def search(conn, config: dict, *, since_hours: int = 24, topic: str | None = None,
           query: str | None = None, limit: int = 50) -> list[dict]:
    """Stories for agents, highest score first, optionally filtered.

    Agents are models, so ``llm_enabled: false`` material is left out.
    """
    now = hubconfig.utcnow()
    found = [s for s in load(conn, config, now - timedelta(hours=since_hours)) if s["llm_allowed"]]
    if topic:
        found = [s for s in found if s["topic"] == topic]
    if query:
        needle = query.casefold()
        found = [s for s in found if any(needle in m["text"].casefold() for m in s["messages"])]
    return json.loads(json.dumps(found[:limit], default=str))
