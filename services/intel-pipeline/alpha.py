"""Signals: collect, offer them quietly, and measure afterwards whether they mattered.

No model is involved. A signal is offered once with what, when it happened and was
seen, why it stands out, its source and how certain it is. For signals with a
price the pipeline stores the price when seen and 1 hour, 24 hours and 7 days
later, next to a plain benchmark.
"""
from __future__ import annotations

import json
import logging
import os
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import httpx

import alerts
import alpha_sources
import hubconfig
import storage

log = logging.getLogger("intel-pipeline.alpha")

HORIZONS = (("0", timedelta(0)), ("1h", timedelta(hours=1)), ("24h", timedelta(hours=24)),
            ("7d", timedelta(days=7)))
MIN_OBSERVATIONS = 20


def settings(config: dict) -> dict:
    return hubconfig.settings(config)["alpha"]


def contact_agent() -> str | None:
    email = os.getenv("SEC_CONTACT_EMAIL", "").strip()
    return f"news-listener/1.0 {email}" if email else None


def _store(conn, config: dict, name: str, result: dict, now: datetime) -> int:
    spec = settings(config)
    for item in result.get("agenda", []):
        conn.execute("INSERT OR REPLACE INTO agenda VALUES (?, ?, ?, ?, ?, ?)",
                     (item["key"], item["at"], item["title"], item.get("forecast"),
                      item.get("previous"), name))
    stored = 0
    for item in result.get("signals", []):
        if conn.execute("SELECT 1 FROM alpha_signals WHERE key = ?", (item["key"],)).fetchone():
            continue
        asset = _symbol(item, spec)
        conn.execute(
            """
            INSERT INTO alpha_signals (key, kind, data, url, happened_at, seen_at, certainty,
                                       asset, score, hard, source, backlog)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (item["key"], item["kind"], json.dumps(item["data"]), item["url"],
             item["happened_at"], now, item["certainty"], asset, item["score"], item["hard"], name,
             _backlog(item, spec, now)),
        )
        stored += 1
    return stored


def _backlog(item: dict, spec: dict, now: datetime) -> bool:
    """True when this was already public for long before it was first seen."""
    public = item["public_at"] or item["happened_at"] or now
    if public.hour == public.minute == public.second == 0:
        public += timedelta(days=1)  # only a day is known
    return public < now - timedelta(hours=spec["backlog_hours"])


def _symbol(item: dict, spec: dict) -> str | None:
    """Price symbol of a signal; shares are quoted under a prefix."""
    if not item["asset"]:
        return None
    if item["kind"] in ("filing", "insider", "cluster", "trades"):
        return spec["prices"]["share_prefix"] + item["asset"]
    return item["asset"]


def _subjects(config: dict) -> set[str]:
    """The subjects of interest set on the prediction market source, if any."""
    return {str(tag).lower() for source in (config or {}).get("sources") or []
            if source.get("kind") == "polymarket"
            for tag in source.get("priority_tags") or []}


def _wanted(category: str | None, subjects: set[str]) -> bool:
    return not subjects or bool(subjects & set((category or "").lower().split(", ")))


def _followed(conn, config: dict, items: list[dict]) -> list[dict]:
    """Large bets only on followed markets on a subject of interest."""
    subjects = _subjects(config)
    slugs = {
        url.rsplit("/", 1)[-1] for url, category in conn.execute(
            "SELECT url, category FROM polymarket_events WHERE NOT low_priority").fetchall()
        if url and _wanted(category, subjects)
    }
    return [i for i in items if i["kind"] != "bet" or i["data"]["slug"] in slugs]


def market_jumps(conn, config: dict, now: datetime) -> list[dict]:
    """Big 24-hour moves on followed prediction markets with enough volume."""
    spec = settings(config)["jumps"]
    if not spec["enabled"]:
        return []
    rows = conn.execute(
        """
        SELECT event_id, COALESCE(question, title), price, change24h, volume24h, url, category
        FROM polymarket_events
        WHERE updated_at > ? AND NOT low_priority AND abs(change24h) >= ? AND volume24h >= ?
        """,
        (now - timedelta(hours=1), spec["min_change"], spec["min_volume"]),
    ).fetchall()
    subjects = _subjects(config)
    return [
        alpha_sources.signal(
            "jump", f"{event_id}:{now.date()}",
            {"title": title, "before": f"{price - change:.0%}", "after": f"{price:.0%}",
             "volume": alpha_sources.money(volume)},
            url, now, score=1 + abs(change) * 5,
        )
        for event_id, title, price, change, volume, url, category in rows
        # A decided market (near 0 or 100%) holds nothing to act on.
        if price is not None and 0.03 < price < 0.97 and _wanted(category, subjects)
    ]


def collect(conn_factory, config: dict, now: datetime | None = None, force: bool = False,
            only: str | None = None) -> dict:
    """Run every due source; one that fails or is blocked never stops the others."""
    now = now or hubconfig.utcnow()
    spec = settings(config)
    if not spec["enabled"]:
        return {}
    with storage.LOCK:
        conn = conn_factory()
        try:
            known = {r[0]: r[1:] for r in conn.execute(
                "SELECT source, state, next_due, failures FROM alpha_state").fetchall()}
        finally:
            conn.close()
    due = []
    for name, source in spec["sources"].items():
        state, next_due, failures = known.get(name, ("{}", None, 0))
        if source.get("enabled") and (only in (None, name)) and (
                force or next_due is None or next_due <= now):
            due.append((name, source, json.loads(state or "{}"), failures or 0))

    def attempt(job):
        name, source, state, failures = job
        try:
            with httpx.Client(timeout=source.get("timeout_seconds", 30)) as client:
                fetch = alpha_sources.http(client, contact_agent())
                result = alpha_sources.ADAPTERS[source["adapter"]](source, state, now, fetch)
            return name, source, state, failures, result, None
        except Exception as exc:
            detail = type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                detail = f"HTTP {exc.response.status_code}"
            elif isinstance(exc, ValueError):
                detail = str(exc)[:120]
            return name, source, state, failures, {}, detail

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, due))

    report = {}
    with storage.LOCK:
        conn = conn_factory()
        try:
            for name, source, state, failures, result, error in results:
                failures = failures + 1 if error else 0
                interval = max(1, source.get("interval_minutes", 60))
                delay = min(interval * 2 ** min(failures, 8), max(1440, interval))
                stored = 0
                if not error:
                    result["signals"] = _followed(conn, config, result.get("signals", []))
                    stored = _store(conn, config, name, result, now)
                    conn.execute(
                        "INSERT OR REPLACE INTO alpha_state VALUES (?, ?, ?, ?, ?, ?)",
                        (name, json.dumps(state), now + timedelta(minutes=delay), 0, None, now))
                else:
                    log.warning("Signal source %s failed: %s", name, error)
                    conn.execute(
                        """
                        INSERT INTO alpha_state VALUES (?, '{}', ?, ?, ?, NULL)
                        ON CONFLICT (source) DO UPDATE SET next_due = excluded.next_due,
                            failures = excluded.failures, last_error = excluded.last_error
                        """,
                        (name, now + timedelta(minutes=delay), failures, error))
                report[name] = {"signals": len(result.get("signals", [])), "stored": stored,
                                "agenda": len(result.get("agenda", [])), "error": error}
            _store(conn, config, "Polymarket", {"signals": market_jumps(conn, config, now)}, now)
        finally:
            conn.close()
    return report


def broken(conn, config: dict) -> list[dict]:
    enabled = {n for n, s in settings(config)["sources"].items() if s.get("enabled")}
    return [
        {"name": name, "error": error}
        for name, failures, error in conn.execute(
            "SELECT source, failures, last_error FROM alpha_state").fetchall()
        if name in enabled and (failures or 0) >= 3
    ]


# ─── Wording ───────────────────────────────────────────────────────────────

def _load(conn, where: str, args: tuple) -> list[dict]:
    columns = ("id", "kind", "data", "url", "happened_at", "seen_at", "certainty", "asset",
               "score", "hard", "source", "posted_at")
    rows = conn.execute(f"SELECT {', '.join(columns)} FROM alpha_signals WHERE {where}",
                        args).fetchall()
    return [dict(zip(columns, row), data=json.loads(row[2])) for row in rows]


def wording(item: dict, hub: dict) -> tuple[str, str]:
    """(what, why) from the configured templates."""
    texts = hub["alpha"]["texts"]
    data = dict(item["data"])
    if "items" in data:
        data["items"] = ", ".join(f"{texts['items'].get(i, i)} ({i})" for i in data["items"])
    for field in ("side", "way", "technique"):
        if field in data:
            data[field] = texts["words"].get(data[field], data[field])
    what, why = texts[item["kind"]]
    return what.format(**data), why.format(**data)


def rank(item: dict) -> tuple:
    return (item["hard"], item["score"], item["certainty"] == "official", item["seen_at"])


def render(item: dict, hub: dict) -> str:
    labels = hub["labels"]
    what, why = wording(item, hub)
    seen = hubconfig.to_local(item["seen_at"], hub)
    times = f"{labels['seen']} {seen:%d-%m %H:%M}"
    if item["happened_at"]:
        at = item["happened_at"]
        # Sources that only give a day must not suggest a clock time.
        dated = at.hour == at.minute == at.second == 0
        shown = f"{at:%d-%m}" if dated else f"{hubconfig.to_local(at, hub):%d-%m %H:%M}"
        times = f"{labels['happened']} {shown} · {times}"
    lines = [what, why, "", times,
             f"{item['source']} · {hub['alpha']['texts']['words'][item['certainty']]}"]
    if item["url"]:
        lines.append(item["url"])
    return "\n".join(lines)[:4000]


def _pick(found: list[dict], room: int, per_kind: int, used: dict[str, int]) -> list[dict]:
    # A cluster already tells about the single purchases in that stock.
    clustered = {i["asset"] for i in found if i["kind"] == "cluster"}
    found = [i for i in found if i["kind"] != "insider" or i["asset"] not in clustered]
    chosen = []
    for item in sorted(found, key=rank, reverse=True):
        if len(chosen) >= room:
            break
        if used.get(item["kind"], 0) >= per_kind:
            continue
        used[item["kind"]] = used.get(item["kind"], 0) + 1
        chosen.append(item)
    return chosen


def publish(conn_factory, config: dict, delivery, now: datetime | None = None) -> int:
    """Post the strongest new signals, silently and within the daily cap."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    spec = hub["alpha"]
    if not spec["enabled"]:
        return 0
    with storage.LOCK:
        conn = conn_factory()
        try:
            today = _load(conn, "posted_at >= ?", (hubconfig.day_start(now, hub),))
            found = _load(conn, "posted_at IS NULL AND NOT backlog AND seen_at > ?",
                          (now - timedelta(hours=spec["max_age_hours"]),))
        finally:
            conn.close()
    used: dict[str, int] = {}
    for item in today:
        used[item["kind"]] = used.get(item["kind"], 0) + 1
    posted = 0
    for item in _pick(found, spec["daily_cap"] - len(today), spec["kind_cap"], used):
        if delivery.send("alpha", render(item, hub), []) is None:
            continue
        posted += 1
        with storage.LOCK:
            conn = conn_factory()
            try:
                conn.execute("UPDATE alpha_signals SET posted_at = ? WHERE id = ?",
                             (now, item["id"]))
            finally:
                conn.close()
    return posted


def judge_hard(conn, config: dict, now: datetime | None = None) -> None:
    """Hard cases are offered to the "Now" rules, which stay in shadow."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    for item in _load(conn, "hard AND NOT backlog AND seen_at > ?", (now - timedelta(hours=1),)):
        what, why = wording(item, hub)
        alerts._decide(conn, hub, -1, "d", f"hard signal: {item['kind']}", what,
                       f"{what} {why}", now)


# ─── Morning brief ─────────────────────────────────────────────────────────

def brief(conn, config: dict, since: datetime, now: datetime) -> list[str]:
    """Today's agenda, at most a few signals and, weekly, how they have done."""
    hub = hubconfig.settings(config)
    if not hub["alpha"]["enabled"]:
        return []
    labels = hub["labels"]
    lines: list[str] = []
    start = hubconfig.day_start(now, hub)
    agenda = conn.execute(
        "SELECT at, title, forecast, previous FROM agenda WHERE at >= ? AND at < ? ORDER BY at",
        (start, start + timedelta(days=1)),
    ).fetchall()
    if agenda:
        lines += ["", f"{labels['today']}:"]
        for at, title, forecast, previous in agenda[:8]:
            extra = [f"{labels[name]} {value}" for name, value in
                     (("forecast", forecast), ("previous", previous)) if value]
            suffix = f" ({', '.join(extra)})" if extra else ""
            lines.append(f"{hubconfig.to_local(at, hub):%H:%M} {title}{suffix}")
    found = _load(conn, "NOT backlog AND seen_at > ? AND seen_at <= ?", (since, now))
    chosen = _pick(found, hub["alpha"]["brief_lines"], 1, {})
    if chosen:
        lines += ["", f"{labels['alpha']}:"]
        for item in chosen:
            certainty = hub["alpha"]["texts"]["words"][item["certainty"]]
            link = f" {item['url']}" if item["url"] else ""
            lines.append(f"• {wording(item, hub)[0]} ({certainty}){link}")
    if hubconfig.to_local(now, hub).weekday() == hub["alpha"]["weekly_day"]:
        table = review(conn)
        if table:
            lines += ["", f"{labels['weekly']}:"]
            lines += [review_line(row, labels) for row in table]
    return lines


# ─── Did it matter? ────────────────────────────────────────────────────────

def price_at(client: httpx.Client, url: str, symbol: str, at: datetime) -> float | None:
    """Close of the last 15-minute candle that had ended at ``at``."""
    try:
        candles = alerts.fetch_candles(client, url, symbol, at - timedelta(hours=2), at)
    except Exception:
        return None
    return float(candles[-1]["c"]) if candles else None


def measure(conn_factory, config: dict, now: datetime | None = None, prices=price_at) -> int:
    """Fill prices that have become due; returns how many were stored."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    spec = hub["alpha"]["prices"]
    url = spec["url"] or hub["now"]["price_url"]
    if not hub["alpha"]["enabled"] or not url:
        return 0
    with storage.LOCK:
        conn = conn_factory()
        try:
            rows = conn.execute(
                """
                SELECT id, asset, seen_at, price_0, price_1h, price_24h, price_7d
                FROM alpha_signals WHERE asset IS NOT NULL AND NOT backlog AND seen_at > ?
                """,
                (now - timedelta(days=9),),
            ).fetchall()
        finally:
            conn.close()
    updates, cache = [], {}
    with httpx.Client(timeout=10) as client:
        def price(symbol: str, at: datetime):
            key = (symbol, at.replace(second=0, microsecond=0))
            if key not in cache:
                cache[key] = prices(client, url, symbol, at)
            return cache[key]

        for signal_id, asset, seen, *stored in rows:
            shared = asset.startswith(spec["share_prefix"])
            benchmark = spec["share_benchmark"] if shared else spec["benchmark"]
            for (label, offset), value in zip(HORIZONS, stored):
                at = seen + offset
                # Without a price when seen (unknown symbol) there is nothing to compare.
                if value is not None or at > now or (label != "0" and stored[0] is None):
                    continue
                found = price(asset, at)
                if found is not None:
                    updates.append((label, found, price(benchmark, at), signal_id))
                    if label == "0":
                        stored[0] = found
    if updates:
        with storage.LOCK:
            conn = conn_factory()
            try:
                for label, value, bench, signal_id in updates:
                    conn.execute(f"UPDATE alpha_signals SET price_{label} = ?, bench_{label} = ? "
                                 "WHERE id = ?", (value, bench, signal_id))
            finally:
                conn.close()
    return len(updates)


def review(conn) -> list[dict]:
    """Per kind and horizon: count, median move, median difference with the benchmark."""
    result = []
    for label in ("1h", "24h", "7d"):
        groups: dict[str, list] = {}
        for kind, start, end, b_start, b_end in conn.execute(
            f"SELECT kind, price_0, price_{label}, bench_0, bench_{label} FROM alpha_signals "
            f"WHERE price_0 > 0 AND price_{label} IS NOT NULL AND bench_0 > 0 "
            f"AND bench_{label} IS NOT NULL"
        ).fetchall():
            move = (end / start - 1) * 100
            groups.setdefault(kind, []).append((move, move - (b_end / b_start - 1) * 100))
        for kind, pairs in sorted(groups.items()):
            entry = {"kind": kind, "horizon": label, "count": len(pairs)}
            if len(pairs) >= MIN_OBSERVATIONS:
                entry.update({
                    "median": round(statistics.median(p[0] for p in pairs), 2),
                    "excess": round(statistics.median(p[1] for p in pairs), 2),
                })
            result.append(entry)
    return result


def review_line(row: dict, labels: dict) -> str:
    head = f"{row['kind']} {row['horizon']}: n={row['count']}"
    if "median" not in row:
        return f"{head}, {labels['too_few']}"
    verdict = labels["better"] if row["excess"] > 0 else labels["worse"]
    return f"{head}, median {row['median']:+.2f}%, {row['excess']:+.2f}% {verdict}"


def recent(conn, config: dict, hours: int = 48) -> list[dict]:
    """Signals for agents and the API, newest first."""
    hub = hubconfig.settings(config)
    found = _load(conn, "seen_at > ?", (hubconfig.utcnow() - timedelta(hours=hours),))
    result = []
    for item in sorted(found, key=lambda i: i["seen_at"], reverse=True)[:200]:
        what, why = wording(item, hub)
        result.append({"kind": item["kind"], "what": what, "why": why, "url": item["url"],
                       "happened_at": str(item["happened_at"]), "seen_at": str(item["seen_at"]),
                       "certainty": item["certainty"], "source": item["source"],
                       "asset": item["asset"]})
    return result
