"""Source adapters next to Telegram: RSS/Atom, Hacker News, Techmeme, Polymarket.

The Hacker News, Techmeme and Polymarket field mappings follow the connectors of
omni-scraper-mcp (MIT), rewritten without its dependencies.

Every source has its own interval and time-out, backs off after errors and records
its last success. A failing source never stops the others. Items land in the same
``messages`` table as Telegram messages.
"""
from __future__ import annotations

import html
import ipaddress
import json
import logging
import re
import socket
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import httpx

import hubconfig
import processor
import storage

log = logging.getLogger("intel-pipeline.sources")

USER_AGENT = "news-listener/1.0 (personal feed reader)"
MAX_BYTES = 5_000_000
# A page of 50 Polymarket events carries every market of each event.
POLYMARKET_MAX_BYTES = 30_000_000
MAX_TEXT = 4096
# Newsletters are kept in full; the editor gets a shortened copy.
MAX_LETTER_TEXT = 60_000
MAX_BACKOFF_MINUTES = 360
KINDS = ("rss", "newsletter", "hackernews", "techmeme", "polymarket")

HACKER_NEWS_URL = "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=50"
TECHMEME_URL = "https://www.techmeme.com/feed.xml"
POLYMARKET_URL = "https://gamma-api.polymarket.com/events"
# The API answers 406 above this page size.
POLYMARKET_PAGE = 50
_SPORT_WEATHER_RE = re.compile(
    r"sport|soccer|football|nba|nfl|mlb|nhl|tennis|golf|esports|f1|ufc|cricket|weather|temperature",
    re.IGNORECASE,
)
_PRICE_LEVEL_RE = re.compile(
    r"\b(above|below|reach|hit|dip to|price of|up or down|between)\b.*(\$|\d)|up or down",
    re.IGNORECASE,
)
# Markets on how often someone posts or says something.
_COUNT_NOISE_RE = re.compile(
    r"\bnumber of (posts|tweets|times|mentions)\b|\b(how many|# of)\b|"
    r"\d\+?\s+(?:[\w']+\s+){0,3}(posts|tweets)\b|\b(posts|tweets)\b.{0,60}\bfrom\b.{0,40}\bto\b|"
    r"\b(say|mention)s?\b.{0,80}\b(during|in (his|her|their|the) )",
    re.IGNORECASE,
)
# Words that together say nothing about what a release changes.
_ROUTINE_WORDS = frozenset(
    "what s whats changed changes changelog bug bugs bugfix bugfixes fix fixes fixed and "
    "minor small various other general some reliability stability performance "
    "improvement improvements".split()
)
_ROUTINE_CORE = frozenset("bugfix bugfixes fix fixes fixed improvement improvements".split())
# Look-back pieces of an authority are not news.
_OVERVIEW_RE = re.compile(
    r"\b(annual report|year in review|accomplishments|jaarverslag|jaaroverzicht)\b|"
    r"\bhighlights\b.{0,20}\b20\d\d\b|\b20\d\d\b.{0,20}\bhighlights\b",
    re.IGNORECASE,
)


def is_filler(title: str, summary: str, official: bool) -> bool:
    """A release that only says "bug fixes", or an authority's look-back."""
    words = re.findall(r"[a-z]+", (summary or "").lower())
    if words and _ROUTINE_CORE.intersection(words) and set(words) <= _ROUTINE_WORDS:
        return True
    return official and bool(_OVERVIEW_RE.search(title or ""))


def configured(config: dict) -> list[dict]:
    """Validated source definitions from groups.yaml."""
    result = []
    for item in (config or {}).get("sources") or []:
        kind = item.get("kind", "rss")
        if kind not in KINDS or not re.fullmatch(r"[a-z0-9_-]{2,40}", str(item.get("key", ""))):
            log.warning("Ignoring invalid source definition %r", item.get("key"))
            continue
        result.append({
            "key": item["key"],
            "kind": kind,
            "name": item.get("name") or item["key"],
            "url": item.get("url"),
            "group": item.get("group", "general"),
            "interval": max(1, int(item.get("interval_minutes", 15))),
            "timeout": float(item.get("timeout_seconds", 15)),
            "enabled": item.get("enabled", True) is not False,
            "official": bool(item.get("official")),
            # "host": the publisher refuses the container, so the editor command
            # on the host fetches it and hands the bytes in.
            "fetch": item.get("fetch"),
            "quiet_hours": float(item.get("quiet_after_hours", 72)),
            # Polymarket only: when given, other subjects get low priority.
            "priority_tags": [str(t).lower() for t in item.get("priority_tags") or []],
        })
    return result


def sync(conn, config: dict) -> None:
    """Mirror the definitions into ``source_state``.

    The config decides until the reader switches a source in the bot
    (``added_by`` then becomes "choice").
    """
    for source in configured(config):
        conn.execute(
            """
            INSERT OR IGNORE INTO source_state
                (source_id, name, kind, url, group_name, enabled, added_by, spec)
            VALUES (?, ?, ?, ?, ?, ?, 'config', NULL)
            """,
            (f"src:{source['key']}", source["name"], source["kind"], source["url"],
             source["group"], source["enabled"]),
        )
        conn.execute(
            "UPDATE source_state SET enabled = ?, name = ?, url = ? "
            "WHERE source_id = ? AND added_by = 'config'",
            (source["enabled"], source["name"], source["url"], f"src:{source['key']}"),
        )
    conn.commit()


def active(conn, config: dict) -> list[dict]:
    """Enabled sources: configured ones plus those added through the bot."""
    state = {
        row[0]: row[1:]
        for row in conn.execute(
            "SELECT source_id, enabled, next_due, added_by, spec FROM source_state"
        ).fetchall()
    }
    specs = {f"src:{s['key']}": s for s in configured(config)}
    for source_id, (_enabled, _due, added_by, spec) in state.items():
        if added_by == "bot" and spec:
            specs[source_id] = json.loads(spec)
    result = []
    for source_id, source in specs.items():
        enabled, next_due = state.get(source_id, (source["enabled"], None, None, None))[:2]
        if enabled:
            result.append({**source, "id": source_id, "next_due": next_due})
    return result


def disabled_ids(conn) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT source_id FROM source_state WHERE NOT enabled").fetchall()
    }


def check_public_url(url: str) -> None:
    """Only public http(s) hosts may be fetched."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("only http(s) links can be read")
    for info in socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("link does not point to a public host")


def fetch_bytes(client: httpx.Client, url: str, max_bytes: int = MAX_BYTES) -> bytes:
    """GET with a size limit, checking every redirect target."""
    for _ in range(5):
        check_public_url(url)
        with client.stream("GET", url) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > max_bytes:
                    raise ValueError("response too large")
            return bytes(body)
    raise ValueError("too many redirects")


def _plain(value: str | None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", text).strip()


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def parse_feed(body: bytes, *, techmeme: bool = False, full: bool = False) -> list[dict]:
    """Entries of an RSS 2.0, RSS 1.0 or Atom document."""
    if b"<!ENTITY" in body[:4000]:
        raise ValueError("feed declares XML entities")
    root = ET.fromstring(body.lstrip())
    items = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in {"item", "entry"}:
            continue
        fields: dict[str, str] = {}
        link = ""
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "link":
                href = child.get("href")
                if href and child.get("rel", "alternate") == "alternate":
                    link = link or href
                elif child.text:
                    link = link or child.text.strip()
            elif child.text:
                fields.setdefault(tag, child.text.strip())
        raw = fields.get("description") or fields.get("summary") or fields.get("content") or ""
        if techmeme:
            # Techmeme puts its own permalink in <link>; the article is the first href.
            match = re.search(r'href="(https?://(?!www\.techmeme\.com)[^"]+)"', raw, re.IGNORECASE)
            link = html.unescape(match.group(1)) if match else link
        title = _plain(fields.get("title"))
        if not title:
            continue
        if full:
            # "encoded" is RSS content:encoded, the whole article.
            raw = fields.get("encoded") or fields.get("content") or raw
            raw = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", " ", raw)
        items.append({
            "guid": fields.get("guid") or fields.get("id") or link or title,
            "title": title,
            "summary": _plain(raw)[:MAX_LETTER_TEXT if full else 1000],
            "url": link if link.startswith(("http://", "https://")) else None,
            "at": _when(fields.get("pubDate") or fields.get("updated")
                        or fields.get("published") or fields.get("date")),
        })
    return items


def parse_hacker_news(payload: dict) -> list[dict]:
    items = []
    for hit in payload.get("hits", []):
        object_id, title = str(hit.get("objectID") or ""), hit.get("title")
        if not object_id or not title:
            continue
        discussion = f"https://news.ycombinator.com/item?id={object_id}"
        items.append({
            "guid": object_id,
            "title": _plain(title),
            "summary": f"{hit.get('points') or 0} points, discussion: {discussion}",
            "url": hit.get("url") or discussion,
            "at": _when(hit.get("created_at")),
        })
    return items


def _json_list(value) -> list:
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def parse_polymarket(events: list) -> list[dict]:
    """One row per event: its market with the largest 24-hour move."""
    rows = []
    for event in events:
        if not isinstance(event, dict) or not event.get("id"):
            continue
        tags = [str(t.get("label") or t.get("slug") or "") for t in event.get("tags") or []]
        best, change = None, 0.0
        for market in event.get("markets") or []:
            if market.get("closed"):
                continue
            moved = float(market.get("oneDayPriceChange") or 0)
            if best is None or abs(moved) > abs(change):
                best, change = market, moved
        if best is None:
            continue
        prices = _json_list(best.get("outcomePrices"))
        question = str(best.get("question") or event.get("title") or "")
        rows.append({
            "id": str(event["id"]),
            "title": str(event.get("title") or question),
            "question": question,
            "category": ", ".join(tags[:4]),
            "volume24h": float(event.get("volume24hr") or 0),
            "price": float(prices[0]) if prices else None,
            "change": change,
            "tags": tags,
            "url": f"https://polymarket.com/event/{event.get('slug') or event['id']}",
            "low_priority": bool(
                _SPORT_WEATHER_RE.search(" ".join(tags)) or _PRICE_LEVEL_RE.search(question)
                or _COUNT_NOISE_RE.search(question)
            ),
        })
    return rows


def fetch_polymarket(client: httpx.Client, events: int = 500) -> list[dict]:
    rows: list[dict] = []
    for offset in range(0, events, POLYMARKET_PAGE):
        page = json.loads(fetch_bytes(
            client,
            f"{POLYMARKET_URL}?active=true&closed=false&order=volume24hr&ascending=false"
            f"&limit={POLYMARKET_PAGE}&offset={offset}",
            POLYMARKET_MAX_BYTES,
        ))
        rows.extend(parse_polymarket(page))
        if len(page) < POLYMARKET_PAGE:
            break
    return rows


def parse(source: dict, body: bytes) -> list[dict]:
    """Items of a feed; raises when it is not one."""
    return parse_feed(body, techmeme=source["kind"] == "techmeme",
                      full=source["kind"] == "newsletter")


def fetch(source: dict) -> list[dict]:
    """Fetch one source; raises on failure. No database access."""
    with httpx.Client(timeout=source["timeout"], headers={"User-Agent": USER_AGENT}) as client:
        kind = source["kind"]
        if kind == "polymarket":
            return fetch_polymarket(client)
        if kind == "hackernews":
            return parse_hacker_news(json.loads(fetch_bytes(client, source["url"] or HACKER_NEWS_URL)))
        url = source["url"] or (TECHMEME_URL if kind == "techmeme" else None)
        if not url:
            raise ValueError("source has no url")
        return parse(source, fetch_bytes(client, url))


def _insert(conn, source: dict, guid: str, text: str, url: str | None, at: datetime | None,
            now: datetime, low: bool = False, letter: bool = False) -> bool:
    key = processor.extract_signal_hash(guid)
    if conn.execute(
        "SELECT 1 FROM messages WHERE source_id = ? AND message_hash = ?", (source["id"], key)
    ).fetchone():
        return False
    conn.execute(
        """
        INSERT INTO messages (source_id, source_name, group_name, type, raw_text,
                              message_hash, url, published_at, received_at, low_priority)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (source["id"], source["name"], source["group"], "newsletter" if letter else "news",
         text[:MAX_LETTER_TEXT if letter else MAX_TEXT], key, url, min(at or now, now), now, low),
    )
    return True


def _off_list(row: dict, source: dict) -> bool:
    wanted = source.get("priority_tags")
    tags = {t.lower() for t in row["tags"]}
    return bool(wanted) and not tags.intersection(wanted)


def store(conn, config: dict, source: dict, items: list[dict], now: datetime,
          max_age_days: int = 3) -> int:
    """Store new items; entries older than ``max_age_days`` are history, not news."""
    banned = [str(w).lower() for w in
              (((config or {}).get("defaults") or {}).get("filter") or {}).get("keywords_banned") or []]
    stored = 0
    if source["kind"] == "polymarket":
        for row in items:
            conn.execute(
                """
                INSERT OR REPLACE INTO polymarket_events
                    (event_id, title, category, volume24h, price, change24h, low_priority,
                     url, updated_at, question)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row["id"], row["title"], row["category"], row["volume24h"], row["price"],
                 row["change"], row["low_priority"], row["url"], now, row["question"]),
            )
            # A jump is a reason to look for the cause, stored once per day and direction.
            if abs(row["change"]) >= 0.10 and row["price"] is not None and row["volume24h"] >= 10_000:
                before = row["price"] - row["change"]
                text = (f"Polymarket: {row['question']} "
                        f"{before:.0%} → {row['price']:.0%} (24h)")
                guid = f"{row['id']}:{now.date()}:{'up' if row['change'] > 0 else 'down'}"
                stored += _insert(conn, source, guid, text, row["url"], now, now,
                                  low=row["low_priority"] or _off_list(row, source))
        conn.commit()
        return stored
    for item in items:
        if item["at"] and item["at"] < now - timedelta(days=max_age_days):
            continue
        text = item["title"]
        # A bare version number says nothing without the name of its feed.
        if len(text) < 25:
            text = f"{source['name']}: {text}"
        if item["summary"] and item["summary"] != item["title"]:
            text += "\n" + item["summary"]
        if any(word in text.lower() for word in banned):
            continue
        guid = item["guid"]
        # Status pages rewrite an incident in place; its resolution is stored too.
        if "resolved" in text.lower():
            guid += "#resolved"
        stored += _insert(
            conn, source, guid, text, item["url"], item["at"], now,
            low=is_filler(item["title"], item["summary"], source.get("official", False)),
            letter=source["kind"] == "newsletter",
        )
    conn.commit()
    return stored


def _record(conn, source: dict, now: datetime, *, error: str | None, count: int) -> None:
    row = conn.execute(
        "SELECT failures FROM source_state WHERE source_id = ?", (source["id"],)
    ).fetchone()
    failures = 0 if error is None else (row[0] if row and row[0] else 0) + 1
    delay = min(source["interval"] * 2 ** min(failures, 8), max(MAX_BACKOFF_MINUTES, source["interval"]))
    conn.execute(
        """
        UPDATE source_state SET last_attempt = ?, failures = ?, last_error = ?,
            next_due = ?, last_success = COALESCE(?, last_success),
            last_item = COALESCE(?, last_item) WHERE source_id = ?
        """,
        (now, failures, error, now + timedelta(minutes=delay),
         None if error else now, now if count else None, source["id"]),
    )
    conn.commit()


def collect(conn_factory, config: dict, now: datetime | None = None, force: bool = False,
            fetcher=fetch) -> dict[str, dict]:
    """Fetch every due source in parallel, then store the results one by one."""
    now = now or hubconfig.utcnow()
    with storage.LOCK:
        conn = conn_factory()
        try:
            sync(conn, config)
            due = [
                s for s in active(conn, config)
                if s.get("fetch") != "host"
                and (force or s["next_due"] is None or s["next_due"] <= now)
            ]
        finally:
            conn.close()
    if not due:
        return {}

    def attempt(source: dict):
        try:
            return source, fetcher(source), None
        except Exception as exc:
            detail = type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                detail = f"HTTP {exc.response.status_code}"
            elif isinstance(exc, ValueError):
                detail = str(exc)[:120]
            return source, [], detail

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, due))

    report: dict[str, dict] = {}
    with storage.LOCK:
        conn = conn_factory()
        try:
            for source, items, error in results:
                stored = 0
                if error is None:
                    try:
                        stored = store(conn, config, source, items, now)
                    except Exception as exc:
                        error = f"store failed: {type(exc).__name__}"
                _record(conn, source, now, error=error, count=len(items))
                if error:
                    log.warning("Source %s failed: %s", source["id"], error)
                report[source["id"]] = {"fetched": len(items), "stored": stored, "error": error}
        finally:
            conn.close()
    return report


def host_feeds(conn, config: dict) -> list[dict]:
    """Enabled feeds that have to be fetched from the host."""
    sync(conn, config)
    return [{"key": s["key"], "url": s["url"], "timeout": s["timeout"]}
            for s in active(conn, config)
            if s.get("fetch") == "host" and s["kind"] in ("rss", "newsletter") and s["url"]]


def ingest_feed(conn, config: dict, key: str, body: bytes, now: datetime | None = None) -> dict:
    """Store a feed fetched on the host; raises ``KeyError`` for any other source."""
    now = now or hubconfig.utcnow()
    if key not in {s["key"] for s in host_feeds(conn, config)}:
        raise KeyError(key)
    source = next(s for s in active(conn, config) if s["id"] == f"src:{key}")
    items, stored, error = [], 0, None
    try:
        items = parse(source, body)
        stored = store(conn, config, source, items, now)
    except ValueError as exc:
        error = str(exc)[:120]
    except ET.ParseError:
        error = "not a feed"
    _record(conn, source, now, error=error, count=len(items))
    return {"fetched": len(items), "stored": stored, "error": error}


def health(conn, config: dict, now: datetime | None = None) -> dict:
    """Broken and unusually quiet sources, Telegram channels included."""
    now = now or hubconfig.utcnow()
    disabled = disabled_ids(conn)
    quiet_hours = {f"src:{s['key']}": s["quiet_hours"] for s in configured(config)}
    broken, quiet = [], []
    for source_id, name, failures, last_success, last_item, error in conn.execute(
        "SELECT source_id, name, failures, last_success, last_item, last_error "
        "FROM source_state WHERE enabled AND source_id LIKE 'src:%'"
    ).fetchall():
        if (failures or 0) >= 3:
            broken.append({"name": name, "error": error,
                           "last_success": str(last_success) if last_success else None})
        elif last_success and (
            last_item is None
            or last_item < now - timedelta(hours=quiet_hours.get(source_id, 72))
        ):
            quiet.append({"name": name, "since": str(last_item) if last_item else None})
    # A channel is quiet when its silence is three times its own 95th-percentile gap.
    rows = conn.execute(
        """
        WITH gaps AS (
            SELECT source_id, source_name, COALESCE(published_at, received_at) AS at,
                   date_diff('minute', lag(COALESCE(published_at, received_at)) OVER (
                       PARTITION BY source_id ORDER BY COALESCE(published_at, received_at)),
                       COALESCE(published_at, received_at)) AS gap
            FROM messages
            WHERE received_at > ? AND source_id NOT LIKE 'src:%'
        )
        SELECT source_id, any_value(source_name), max(at), quantile_cont(gap, 0.95), count(*)
        FROM gaps GROUP BY source_id HAVING count(*) >= 20
        """,
        (now - timedelta(days=30),),
    ).fetchall()
    for source_id, name, last, p95, _count in rows:
        if source_id in disabled:
            continue
        limit = max(24 * 60, 3 * float(p95 or 0))
        if (now - last).total_seconds() / 60 > limit:
            quiet.append({"name": name, "since": str(last)})
    return {"broken": broken, "quiet": quiet}
