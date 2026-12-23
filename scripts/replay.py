#!/usr/bin/env python3
"""Replay stored history through story grouping and the "Now" shadow rules.

Reads a history database read-only and writes a new working database, so the
original is never touched. Messages that arrived in a bulk backfill (their
stored time is not their real time) are left out.

    python3 scripts/replay.py history.db work.db --config groups.yaml \\
        --exclude-source "Some Channel" --report now.txt
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path

import duckdb
import httpx
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services" / "intel-pipeline"))

import alerts  # noqa: E402
import hubconfig  # noqa: E402
import processor  # noqa: E402
import publisher  # noqa: E402
import stories  # noqa: E402
from schema import migrate  # noqa: E402

BACKFILL_PER_MINUTE = 15


def import_history(history: str, work: str, config: dict, excluded: list[str],
                   skip_groups: list[str]) -> int:
    Path(work).unlink(missing_ok=True)
    conn = duckdb.connect(work)
    migrate(conn)
    conn.execute(f"ATTACH '{history}' AS history (READ_ONLY)")
    groups = {
        str(c["channel_id"]): name
        for name, group in (config.get("groups") or {}).items()
        for c in (group or {}).get("channels") or []
    }
    rows = conn.execute(
        """
        SELECT source_id, source_name, group_name, raw_text, message_hash, received_at
        FROM history.messages
        WHERE raw_text IS NOT NULL AND length(trim(raw_text)) > 0
        QUALIFY count(*) OVER (
            PARTITION BY source_id, date_trunc('minute', received_at)) <= ?
        ORDER BY received_at, id
        """,
        (BACKFILL_PER_MINUTE,),
    ).fetchall()
    keep = [
        (s, name, groups.get(str(s), "general"), "news", text, key, at, at)
        for s, name, group, text, key, at in rows
        if name not in excluded and group not in skip_groups
    ]
    conn.executemany(
        "INSERT INTO messages (source_id, source_name, group_name, type, raw_text, "
        "message_hash, received_at, published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", keep)
    conn.execute("DETACH history")
    conn.close()
    return len(keep)


def moments(found: list[dict], rules: dict) -> list[tuple]:
    """Every step at which a story grows to enough channels to be judged."""
    fewest = min(rules["cluster_channels"], rules["severe_channels"])
    result = []
    for story in found:
        messages = sorted(story["messages"], key=lambda m: m["at"])
        seen: set = set()
        for end, message in enumerate(messages, 1):
            new = message["source_id"] not in seen
            seen.add(message["source_id"])
            # Later repeats by known channels do not change the verdict.
            if new and len(seen) >= fewest:
                result.append((message["at"], {**story, "messages": messages[:end]}))
    return result


def shocks(config: dict, start, end) -> list[dict]:
    rules = hubconfig.settings(config)["now"]
    moves = []
    if not rules["price_url"]:
        return moves
    with httpx.Client(timeout=30) as client:
        for symbol, aliases in rules["price_symbols"].items():
            candles = alerts.fetch_candles(client, rules["price_url"], symbol,
                                           start - timedelta(days=1), end)
            moves += [{**s, "symbol": symbol, "aliases": aliases}
                      for s in alerts.price_shocks(candles, rules) if s["at"] >= start]
    return moves


def rejected(conn) -> list[tuple]:
    """Rejections that stayed rejections: the last verdict per story or price move."""
    return conn.execute(
        """
        SELECT max(at), arg_max(reason, at), arg_max(headline, at) FROM alert_log a
        WHERE decision = 'rejected' AND (story_id < 0 OR NOT EXISTS (
            SELECT 1 FROM alert_log b WHERE b.story_id = a.story_id
            AND b.decision = 'would_alert'))
        GROUP BY CASE WHEN story_id < 0 THEN headline ELSE story_id::VARCHAR END
        ORDER BY 2, 1
        """
    ).fetchall()


def replay(work: str, config: dict, with_prices: bool) -> dict:
    conn = duckdb.connect(work)
    processor.dedup_pending(conn, run_id="replay")
    start, end = conn.execute("SELECT min(published_at), max(published_at) FROM messages").fetchone()
    found = stories.load(conn, config, start)
    hub = hubconfig.settings(config)
    events = [(at, "story", story) for at, story in moments(found, hub["now"])]
    if with_prices:
        events += [(m["at"], "price", m) for m in shocks(config, start, end)]
    for at, kind, item in sorted(events, key=lambda e: e[0]):
        if kind == "story":
            alerts.evaluate(conn, config, [item], [], at)
        else:
            near = [s for s in found if abs((s["first_seen"] - at).total_seconds()) <= 1800]
            alerts.evaluate(conn, {**config, "sources": []}, near, [item], at)

    days = {r[0] for r in conn.execute("SELECT DISTINCT published_at::DATE FROM messages").fetchall()}
    posts = Counter()
    for story in found:
        # As posting would see it: origins known within twelve hours, not muted.
        if publisher.eligible(story, hub, story["first_seen"], []):
            posts[(story["first_seen"].date(), story["topic"])] += 1
    capped = Counter()
    for (_day, topic), number in posts.items():
        capped[topic] += min(number, hub["topics"][topic]["daily_cap"])
    summary = {
        "messages": conn.execute("SELECT count(*) FROM messages").fetchone()[0],
        "stories": len(found),
        "days": len(days),
        "posts_per_day": {t: round(n / len(days), 1) for t, n in capped.items()},
        "would_alert": conn.execute(
            "SELECT at, rule, reason, delivery, headline, story_id FROM alert_log "
            "WHERE decision = 'would_alert' ORDER BY at").fetchall(),
        "rejected": dict(Counter(row[1] for row in rejected(conn))),
        "rejected_list": rejected(conn),
        "span": (start, end),
    }
    conn.execute("CHECKPOINT")
    conn.close()
    return summary


def report(summary: dict, config: dict, excluded: list[str], last: int = 20) -> str:
    hub = hubconfig.settings(config)
    alerts_found = summary["would_alert"]
    per_rule = Counter(row[1] for row in alerts_found)
    lines = [
        f"Replayed {summary['messages']} messages, {summary['stories']} stories, "
        f"{summary['days']} days with data "
        f"({summary['span'][0]:%d-%m-%Y} to {summary['span'][1]:%d-%m-%Y}).",
        f"Left out: {', '.join(excluded) or 'nothing'}.",
        f"Would have alerted: {len(alerts_found)} "
        f"({len(alerts_found) / max(summary['days'], 1):.2f} per day with data), per rule "
        f"{dict(per_rule)}; delivery {dict(Counter(row[3] for row in alerts_found))}.",
        f"Rejected: {summary['rejected']}",
        f"Story messages per day and topic, daily caps applied: {summary['posts_per_day']}",
        "", f"Last {min(last, len(alerts_found))} (local time):",
    ]
    for at, rule, reason, delivery, headline, _story in alerts_found[-last:]:
        lines.append(f"{hubconfig.to_local(at, hub):%d-%m %H:%M}  rule {rule}  [{delivery}]  "
                     f"{headline}  ({reason})")
    lines += ["", "Rejected on content or origin (local time):"]
    for at, reason, headline in summary["rejected_list"]:
        if reason != "price shock without a news source":
            lines.append(f"{hubconfig.to_local(at, hub):%d-%m %H:%M}  {reason}  {headline}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("history")
    parser.add_argument("work")
    parser.add_argument("--config", required=True)
    parser.add_argument("--exclude-source", action="append", default=[])
    parser.add_argument("--skip-group", action="append", default=[])
    parser.add_argument("--no-prices", action="store_true")
    parser.add_argument("--report")
    args = parser.parse_args()
    if Path(args.work).resolve() == Path(args.history).resolve():
        parser.error("the working database must not be the history database")
    config = yaml.safe_load(Path(args.config).read_text()) or {}
    import_history(args.history, args.work, config, args.exclude_source, args.skip_group)
    text = report(replay(args.work, config, not args.no_prices), config, args.exclude_source)
    if args.report:
        Path(args.report).write_text(text)
    print(text)


if __name__ == "__main__":
    main()
