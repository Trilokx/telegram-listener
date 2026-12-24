"""Jobs of the news hub: collect, group into stories, judge "Now" and send.

Everything is stored silently. Only the daily newsletter and, when switched on,
"Now" alerts reach the owner.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta

import alerts
import alpha
import bot
import briefing
import hubconfig
import morning
import newsletter
import processor
import sources
import storage
import stories

log = logging.getLogger("intel-pipeline.hub")

# An alert that could not be sent is retried this long, then it is old news.
ALERT_RETRY = timedelta(minutes=30)


def config() -> dict:
    return briefing.load_config()


def enabled() -> bool:
    try:
        return hubconfig.settings(config())["enabled"]
    except Exception:
        return False


def collect() -> dict:
    return sources.collect(briefing.get_db, config())


def signals() -> dict:
    """Collect signals, measure what has become due and judge the hard cases."""
    current_config = config()
    report = alpha.collect(briefing.get_db, current_config)
    alpha.measure(briefing.get_db, current_config)
    with storage.LOCK:
        conn = briefing.get_db()
        try:
            alpha.judge_hard(conn, current_config)
        finally:
            conn.close()
    return {"sources": report}


def process() -> dict:
    """Group new messages into stories and apply the "Now" rules."""
    current_config = config()
    now = hubconfig.utcnow()
    moves = alerts.price_moves(current_config, now)
    with storage.LOCK:
        conn = briefing.get_db()
        try:
            processor.dedup_pending(conn, run_id="hub")
            alerts.evaluate(
                conn, current_config,
                stories.load(conn, current_config, now - timedelta(hours=2)), moves, now,
            )
        finally:
            conn.close()
    return {"alerts": send_alerts(briefing.get_db, current_config, bot.delivery_from_env(), now)}


def send_alerts(conn_factory, config: dict, delivery, now: datetime) -> int:
    """Send new "Now" verdicts once; off unless ``hub.now.send`` is set."""
    hub = hubconfig.settings(config)
    if delivery is None or not hub["now"]["send"]:
        return 0
    with storage.LOCK:
        conn = conn_factory()
        try:
            rows = conn.execute(
                """
                SELECT story_id, rule, headline, delivery, at FROM alert_log
                WHERE decision = 'would_alert' AND delivery != 'suppressed' AND at > ?
                ORDER BY at
                """,
                (now - ALERT_RETRY,),
            ).fetchall()
            todo = []
            for story_id, rule, headline, how, at in rows:
                key = f"sent:{story_id}:{rule}:{at.isoformat()}"
                if conn.execute("SELECT 1 FROM hub_state WHERE key = ?", (key,)).fetchone():
                    continue
                found = stories.load(conn, config, now, story_ids=[story_id]) if story_id > 0 else []
                link = found[0]["links"][0] if found and found[0]["links"] else None
                todo.append((key, "\n".join(filter(None, [
                    f"{hub['labels']['now']}: {headline}", link])), how == "silent"))
        finally:
            conn.close()
    sent = 0
    for key, text, silent in todo:
        if delivery.send(text, silent=silent) is None:
            continue
        sent += 1
        with storage.LOCK:
            conn = conn_factory()
            try:
                conn.execute("INSERT OR REPLACE INTO hub_state VALUES (?, ?)",
                             (key, now.isoformat()))
            finally:
                conn.close()
    return sent


def morning_job() -> dict | None:
    """The material of the morning edition; fetches its figures before taking the lock."""
    market = morning.figures(config(), hubconfig.utcnow()) \
        if morning.settings(config())["enabled"] else None
    events = None
    if market is not None:
        # The outcomes of moved events are fetched without holding the database.
        with storage.LOCK:
            conn = briefing.get_db()
            try:
                moved = morning.moved_markets(conn, config(), hubconfig.utcnow())
            finally:
                conn.close()
        events = morning.read_events(moved)
    with storage.LOCK:
        conn = briefing.get_db()
        try:
            return morning.job(conn, config(), market=market, events=events)
        finally:
            conn.close()


def send_morning(written: dict, extra: list, dry: bool) -> dict:
    return morning.send(briefing.get_db, config(), bot.delivery_from_env(), written, extra,
                        dry=dry)


def source_tally(conn, config: dict, days: int) -> dict:
    """In how many sent bulletins each source was used: by a point or by a linked message."""
    channels = {str(c["channel_id"]): c for g in (config.get("groups") or {}).values()
                for c in (g or {}).get("channels") or []}
    usernames = {str(c["username"]).lower(): cid for cid, c in channels.items() if c.get("username")}
    names = {cid: c.get("name") or cid for cid, c in channels.items()}
    names |= {f"src:{s['key']}": s.get("name") or s["key"] for s in config.get("sources") or []}
    since = (hubconfig.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    used: dict[str, int] = {}
    bulletins = conn.execute(
        "SELECT story_ids, body FROM newsletters WHERE day >= ? AND chat_message_id IS NOT NULL",
        (since,)).fetchall()
    for raw, body in bulletins:
        ids = [int(i) for i in json.loads(raw or "[]") if int(i) > 0]
        seen = set()
        if ids:
            seen = {str(row[0]) for row in conn.execute(
                f"""SELECT DISTINCT m.source_id FROM story_events se
                    JOIN messages m ON m.id = se.msg_id
                    WHERE se.story_id IN ({', '.join('?' * len(ids))})""", ids).fetchall()}
        seen |= {usernames[u.lower()] for u in re.findall(r"https://t\.me/(\w+)/\d+", body or "")
                 if u.lower() in usernames}
        for source in seen:
            used[source] = used.get(source, 0) + 1
    return {"days": days, "bulletins": len(bulletins),
            "sources": [{"source_id": key, "name": name, "bulletins": used.get(key, 0)}
                        for key, name in sorted(names.items(),
                                                key=lambda x: (-used.get(x[0], 0), x[1]))]}


def send_newsletter(edition: str | None = None) -> dict:
    return newsletter.send(briefing.get_db, config(), bot.delivery_from_env(), edition)
