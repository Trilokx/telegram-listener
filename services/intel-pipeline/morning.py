"""The morning edition in a fixed layout.

Every figure, date and link in it is produced here from stored or fetched data.
The editor (``scripts/morning_edit.py``) only writes the explaining text, and each
of its sentences is refused when it states a number its source does not hold.
Off unless ``hub.morning.enabled``; any problem leaves the ordinary bulletin.
"""
from __future__ import annotations

import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import brief
import hubconfig
import newsletter
import sources
import stories
import textmatch

log = logging.getLogger("intel-pipeline.morning")

# Lengths are counted as Telegram counts them: visible text, in UTF-16 units.
MAX_SIZE = 3200
VOICE_MIN = 8
# Points per section unless "room" says otherwise; one survives trimming.
ROOM = 2
MARKET_MOVE = 0.03
NEW_YORK = ZoneInfo("America/New_York")

SITES = {
    "aljazeera.com": "Al Jazeera", "apnews.com": "AP", "arstechnica.com": "Ars Technica",
    "arxiv.org": "arXiv", "bbc.co.uk": "BBC", "bbc.com": "BBC", "bloomberg.com": "Bloomberg",
    "cnbc.com": "CNBC", "coindesk.com": "CoinDesk",
    "ecb.europa.eu": "ECB", "federalreserve.gov": "Federal Reserve", "france24.com": "France 24",
    "ft.com": "FT", "github.com": "GitHub", "huggingface.co": "Hugging Face", "nos.nl": "NOS",
    "nytimes.com": "NYT", "openai.com": "OpenAI", "anthropic.com": "Anthropic",
    "polymarket.com": "Polymarket", "reuters.com": "Reuters", "sec.gov": "SEC",
    "techcrunch.com": "TechCrunch", "theguardian.com": "The Guardian",
    "thehackernews.com": "The Hacker News", "news.ycombinator.com": "Hacker News",
    "thenationalnews.com": "The National",
    "theverge.com": "The Verge", "tweakers.net": "Tweakers", "home.treasury.gov": "U.S. Treasury",
    "treasurydirect.gov": "TreasuryDirect", "wsj.com": "WSJ",
}

LABELS = {
    "title": "☀️ Morning brief", "desk": "Desk Read",
    "prices_note": "", "watch": "🎯 To watch today", "today": "Today",
    "footer": "No advice.", "polymarket": "Polymarket", "voices": "Voices",
    "quiet": "quiet", "busy": "busy", "messages": "messages", "rotation": "24h by theme",
    "perp_note": "* perpetual contract, not the official price", "yield_note": "close",
    "funding": "fund", "oi": "OI", "billion": "bn", "hours": "24h", "insiders": "Insiders",
    "bought": "{who} bought {amount} of {symbol} on {day}",
    "cluster": "{count} insiders bought {amount} of {symbol}, latest on {day}",
    "sold": "{who} sold {amount} of {symbol} on {day}{plan}",
    "planned": " under a 10b5-1 plan", "unplanned": " outside a 10b5-1 plan", "filed": "filed {day}",
    "million": "M", "thousand": "k", "billion_money": "bn", "reports": "reported by {who}",
    "until": "until {day}", "via": "Via {who}:", "source_link": "post", "take": "View",
    "according": "According to the Telegram channel {who}:",
    "close": "{time} · NYSE closes early", "open": "{time} · NYSE opens",
    "closed": "NYSE closed",
}


def settings(config: dict) -> dict:
    hub = ((config or {}).get("hub") or {})
    spec = {
        "enabled": False, "labels": {}, "home": None, "voice_groups": [],
        # Domain keys in the order shown; empty is the order of "brief.domains".
        "order": [], "room": {}, "guidance": {}, "reader": "",
        # The domain that gets the table of "perps" and the yield.
        "macro_section": "markets",
        # Sections that carry a news item whenever a usable one exists.
        "required": ["world"],
        # The section that leads with something a builder can use, when there is one.
        "builder_section": "tech",
        # Theme names that read differently here than in the other editions.
        "theme_names": {},
        # {"sources": [ids], "min_value": 100000, "min_traders": 2}: from these
        # channels only a large position's reasoning, or a coin several share, counts.
        "theses": {},
        # Lists of accounts on X that the two searches are limited to.
        "x_accounts": [],
        # English outcome names of prediction markets and what to print instead.
        "words": {},
        # Further domains accepted as a primary source.
        "trusted": [],
        # Symbols of the second table; empty is "now.price_symbols".
        "assets": [],
        # Perpetuals shown in the macro table: {"dex": "...", "symbols": {asset: name}}.
        "perps": {},
        # Daily 10-year yield as XML; "{month}" becomes YYYYMM.
        "yield_url": None, "yield_name": "10Y", "insider_min": 1_000_000,
        **(hub.get("morning") or {}),
    }
    spec["labels"] = {**LABELS, **(spec["labels"] or {})}
    return spec


def sections(config: dict) -> list[dict]:
    """The domains of the bulletin as configured, with their heading and room."""
    hub, spec = hubconfig.settings(config), settings(config)
    domains = hub["brief"]["domains"]
    order = [k for k in spec["order"] if k in domains]
    order += [k for k in domains if k not in order]
    return [{
        "key": key,
        "title": spec["labels"].get(key) or html.escape(domains[key]["title"]),
        "room": int(spec["room"].get(key, ROOM)),
        "guidance": spec["guidance"].get(key, ""),
        "prices": bool(domains[key].get("prices")),
    } for key in order]


def size(text: str) -> int:
    plain = html.unescape(re.sub(r"<[^<>]*>", "", text))
    return len(plain.encode("utf-16-le")) // 2


# ─── Market days ─────────────────────────────────────────────────────────

def _nth(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * el) // 433
    month = (h + el - 7 * m + 90) // 25
    return date(year, month, (h + el - 7 * m + 33 * month + 19) % 32)


def nyse_holidays(year: int) -> set[date]:
    def observed(day: date) -> date | None:
        if day.weekday() == 6:
            return day + timedelta(days=1)
        if day.weekday() == 5:
            # New Year on a Saturday is not moved into the old year.
            return None if (day.month, day.day) == (1, 1) else day - timedelta(days=1)
        return day

    last_may = date(year, 5, 31)
    fixed = [date(year, 1, 1), date(year, 6, 19), date(year, 7, 4), date(year, 12, 25)]
    return {d for d in map(observed, fixed) if d} | {
        _nth(year, 1, 0, 3), _nth(year, 2, 0, 3), _easter(year) - timedelta(days=2),
        last_may - timedelta(days=last_may.weekday()), _nth(year, 9, 0, 1), _nth(year, 11, 3, 4),
    }


def nyse_day(day: date) -> str:
    """"closed", "early" (13:00 New York) or "open"."""
    if day.weekday() >= 5 or day in nyse_holidays(day.year):
        return "closed"
    early = {_nth(day.year, 11, 3, 4) + timedelta(days=1), date(day.year, 7, 3),
             date(day.year, 12, 24)}
    return "early" if day in early else "open"


def session_line(day: date, hub: dict, labels: dict) -> str:
    state = nyse_day(day)
    if state == "closed":
        return "" if day.weekday() >= 5 else labels["closed"]
    clock = (13, 0) if state == "early" else (9, 30)
    local = datetime(day.year, day.month, day.day, *clock, tzinfo=NEW_YORK)
    shown = local.astimezone(ZoneInfo(hub["timezone"]))
    return labels["close" if state == "early" else "open"].format(time=f"{shown:%H:%M}")


# ─── Figures ───────────────────────────────────────────────────────────────

def _fmt(value: float, places: int, comma: bool) -> str:
    return brief._decimal(value, places, comma)


def _pct(change: float, comma: bool) -> str:
    return ("+" if change >= 0 else "") + _fmt(change, 1, comma) + "%"


def _contexts(url: str, dex: str | None, fetch) -> dict[str, dict]:
    body = {"type": "metaAndAssetCtxs", **({"dex": dex} if dex else {})}
    meta, contexts = fetch(url, body)
    return {a["name"]: c for a, c in zip(meta["universe"], contexts) if not a.get("isDelisted")}


def _move(context: dict) -> tuple[float, float] | None:
    """(price, 24h change in percent); nothing when the market does not trade."""
    before, price = float(context.get("prevDayPx") or 0), float(context.get("markPx") or 0)
    if not before or not price or not float(context.get("dayNtlVlm") or 0):
        return None
    return price, (price / before - 1) * 100


def parse_yield(body: str) -> tuple[date, float] | None:
    """The newest 10-year rate of a Treasury par yield feed."""
    if "<!ENTITY" in body:
        return None
    found = []
    for node in ET.fromstring(body.encode()).iter():
        if not node.tag.endswith("properties"):
            continue
        values = {child.tag.rsplit("}", 1)[-1]: child.text for child in node}
        if values.get("NEW_DATE") and values.get("BC_10YEAR"):
            found.append((date.fromisoformat(values["NEW_DATE"][:10]), float(values["BC_10YEAR"])))
    return max(found) if found else None


def figures(config: dict, now: datetime, fetch=brief._get, fetch_text=brief._get_text) -> dict:
    """Both price tables and the theme rotation. A figure that cannot be had is left out."""
    hub, spec = hubconfig.settings(config), settings(config)
    labels, comma = spec["labels"], hub["brief"]["decimal_comma"]
    url = hub["brief"]["prices_url"]
    macro, assets, perps = [], [], False

    if url and spec["perps"].get("symbols"):
        try:
            found = _contexts(url, spec["perps"].get("dex"), fetch)
            prefix = f"{spec['perps']['dex']}:" if spec["perps"].get("dex") else ""
            for asset, name in spec["perps"]["symbols"].items():
                move = _move(found.get(prefix + asset, {}))
                if move:
                    perps = True
                    macro.append(f"{name + '*':<12}{_fmt(move[0], 0 if move[0] >= 100 else 2, comma):>8}"
                                 f"  {_pct(move[1], comma)}")
        except Exception as exc:
            log.warning("Perpetuals not read (%s)", type(exc).__name__)

    yield_line = ""
    if spec["yield_url"]:
        today = hubconfig.to_local(now, hub).date()
        for month in (today, today.replace(day=1) - timedelta(days=1)):
            try:
                found = parse_yield(fetch_text(spec["yield_url"].format(month=f"{month:%Y%m}")))
            except Exception as exc:
                log.warning("Yield not read (%s)", type(exc).__name__)
                break
            if found:
                day, value = found
                # An old close is not shown as if it were current.
                if (today - day).days <= 4:
                    yield_line = (f"{spec['yield_name']:<12}{_fmt(value, 2, comma) + '%':>8}"
                                  f"  {labels['yield_note']} {day.day}-{day.month}")
                    macro.append(yield_line)
                break

    if url:
        try:
            found = _contexts(url, None, fetch)
            for asset in spec["assets"] or hub["now"]["price_symbols"]:
                context = found.get(asset, {})
                move = _move(context)
                if not move:
                    continue
                price, change = move
                amount = "$" + _fmt(price, 0 if price >= 100 else 2, comma)
                line = f"{asset:<5}{amount:>8} {_pct(change, comma):>6}"
                extra = []
                # Funding and open interest only for the first, to keep lines short.
                if not assets:
                    if context.get("funding") not in (None, ""):
                        extra.append(f"{labels['funding']} "
                                     f"{_fmt(float(context['funding']) * 100, 4, comma)}%")
                    if context.get("openInterest") not in (None, ""):
                        value = float(context["openInterest"]) * price / 1e9
                        extra.append(f"{labels['oi']} ${_fmt(value, 1, comma)} {labels['billion']}")
                assets.append(line + ("  " + " ".join(extra) if extra else ""))
        except Exception as exc:
            log.warning("Prices not read (%s)", type(exc).__name__)

    rotation = ""
    if hub["brief"]["themes_url"]:
        themes = brief.quotes({"hub": {"brief": {**hub["brief"], "prices_url": None}}}, fetch)["themes"]
        names = {**hub["brief"]["theme_names"], **(spec["theme_names"] or {})}
        rotation = ", ".join(f"{names.get(n, n)} {_pct(c, comma)}" for n, _volume, c in themes)
    return {"macro": macro, "perp_note": perps, "assets": assets, "rotation": rotation}


# ─── Material ──────────────────────────────────────────────────────────────

def _day_name(day: date, hub: dict) -> str:
    return f"{day.day} {hub['labels']['months'][day.month - 1]}"


def dateline(now: datetime, hub: dict) -> str:
    local = hubconfig.to_local(now, hub)
    return (f"{hub['labels']['weekdays'][local.weekday()]} {_day_name(local.date(), hub)} "
            f"{local.year} · {local:%H:%M} {local.tzname()}")


def source_name(url: str, fallback: str = "") -> str:
    """A readable name for a link; never a bare domain."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").removeprefix("www.")
    if host in ("x.com", "twitter.com"):
        handle = parts.path.strip("/").split("/")[0]
        return f"X @{handle}" if handle else "X"
    for domain, name in SITES.items():
        if host == domain or host.endswith("." + domain):
            return name
    if host == "t.me" or not host:
        # Channel names carry decoration and taglines.
        name = re.sub(r"[^\w\s.&'+-]", " ", (fallback or "").split("|")[-1])
        name = " ".join(name.split()) or "Telegram"
    else:
        labels = host.split(".")
        core = labels[-3] if len(labels) > 2 and len(labels[-2]) <= 3 else labels[-2]
        name = core.replace("-", " ").title()
    # A channel may call itself after a site.
    return re.sub(r"\.(com|net|org|io|nl|co|ai)\b", "", name, flags=re.IGNORECASE).strip() or "Link"


TRACKING = re.compile(r"^(utm_|at_|mc_|fbclid$|gclid$|igshid$|traffic_source$|ref$|ref_src$|cmp$)")


def clean_url(url: str | None) -> str | None:
    """The address without what only tells the publisher where the reader came from."""
    if not url:
        return url
    parts = urlsplit(url)
    query = "&".join(p for p in parts.query.split("&") if p and not TRACKING.match(p.split("=")[0]))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def host_of(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").removeprefix("www.")


def citable(url: str | None) -> bool:
    """A link a point may rest on: a web page or one post by its author.

    Not a chat channel, and not a bare profile, which shows no particular claim.
    """
    if not url or not url.startswith(("https://", "http://")) or host_of(url) == "t.me":
        return False
    return host_of(url) not in ("x.com", "twitter.com") or "/status/" in urlsplit(url).path


def private(url: str | None) -> bool:
    return bool(url) and host_of(url) == "t.me" and urlsplit(url).path.startswith("/c/")


def channel_post(names: dict, config: dict) -> tuple[str, str] | None:
    """(link, channel) of a post in a followed public channel; never a closed one.

    Public means the channel has a ``username`` in the configuration.
    """
    public = {str(c["username"]).lower()
              for group in (config.get("groups") or {}).values()
              for c in (group or {}).get("channels") or [] if c.get("username")}
    for link, who in names.items():
        handle, _, post = urlsplit(link or "").path.strip("/").partition("/")
        if host_of(link) == "t.me" and handle.lower() in public and post.isdigit():
            return link, source_name("", who)
    return None


def usable(source: dict) -> bool:
    """A point may rest on a web source, or else on a channel that is named in it."""
    return citable(source["link"]) or bool(source.get("says"))


def best_link(links: list[str]) -> str | None:
    found = sorted((u for u in links if citable(u)), key=brief.is_pointer)
    return clean_url(found[0]) if found else None


def home_news(conn, config: dict, now: datetime, seen: set, limit: int = 40) -> list[dict]:
    """Recent items of the configured home sources, which the per-source cap would cut."""
    spec = settings(config)
    ids = [i for i in (spec["home"] or {}).get("sources") or []
           if i not in stories.unconfirmed_sources(config)]
    if not ids:
        return []
    rows = conn.execute(
        f"""SELECT id, source_name, raw_text, url FROM messages
            WHERE source_id IN ({', '.join('?' * len(ids))}) AND NOT low_priority
              AND published_at > ? AND published_at <= ? AND url IS NOT NULL
            ORDER BY published_at DESC""",
        (*ids, now - timedelta(hours=24), now),
    ).fetchall()
    found = []
    for msg_id, name, text, url in rows:
        link = clean_url(url)
        if link in seen or not citable(link) or len(found) >= limit:
            continue
        seen.add(link)
        found.append({"id": f"h{msg_id}", "domain": None, "home": True, "link": link,
                      "name": source_name(link, name), "text": (text or "")[:400],
                      "full": (text or "")[:4000]})
    return found


def _day_of(title: str) -> date | None:
    try:
        return datetime.strptime(title.strip(), "%B %d, %Y").date()
    except ValueError:
        return None


def event_outcomes(event: dict) -> list[dict]:
    """The open markets of one event with their odds and day move."""
    found = []
    for market in event.get("markets") or []:
        try:
            price = float(json.loads(market.get("outcomePrices") or "[]")[0])
        except (ValueError, IndexError, TypeError):
            continue
        if market.get("closed"):
            continue
        found.append({"name": str(market.get("groupItemTitle") or "").strip(),
                      "question": str(market.get("question") or ""), "price": price,
                      "move": float(market.get("oneDayPriceChange") or 0)})
    return found


def spread(market: dict, outcomes: list[dict], hub: dict, spec: dict) -> str:
    """What the whole event says: the leading outcome and the one that moved, or,
    for a row of dates, the moved date and the ones after it."""
    labels = spec["labels"]

    def odds(name: str, price: float, move: float) -> str:
        shift = round(move * 100)
        return f"{name} {round(price * 100)}%" + (f" ({shift:+d})" if shift else "")

    def worded(name: str) -> str:
        for old, new in spec["words"].items():
            name = name.replace(old, new)
        return name

    moved = next((o for o in outcomes if o["question"] == market["question"]), None)
    if moved is None or len(outcomes) < 2 or not all(o["name"] for o in outcomes):
        shift = market["to"] - market["from"]
        return f"{market['to']}% ({shift:+d})"
    days = [_day_of(o["name"]) for o in outcomes]
    if all(days):
        rows = sorted(zip(days, outcomes), key=lambda row: row[0])
        start = next(i for i, (_d, o) in enumerate(rows) if o is moved)
        return " · ".join(odds(labels["until"].format(day=_day_name(d, hub)), o["price"], o["move"])
                          for d, o in rows[start:start + 4])
    top = max(outcomes, key=lambda o: o["price"])
    shown = [top] if top is moved else [top, moved]
    return " · ".join(odds(worded(o["name"]), o["price"], o["move"]) for o in shown)


def read_events(markets: list[dict], fetch=brief._get) -> dict[str, list[dict]]:
    """Every outcome of the events that moved, by link; a failure leaves one out."""
    found = {}
    for market in markets:
        slug = urlsplit(market["url"]).path.rstrip("/").rsplit("/", 1)[-1]
        try:
            events = fetch(f"{sources.POLYMARKET_URL}?slug={slug}")
            if events:
                found[market["url"]] = event_outcomes(events[0])
        except Exception as exc:
            log.warning("Event not read (%s)", type(exc).__name__)
    return found


def moved_markets(conn, config: dict, now: datetime, limit: int = 12) -> list[dict]:
    """Liquid prediction markets that moved at least three points in a day."""
    spec = hubconfig.settings(config)["brief"]
    skip = re.compile("|".join(spec["skip_markets"]), re.IGNORECASE) if spec["skip_markets"] else None
    rows = conn.execute(
        """SELECT COALESCE(question, title), category, price, change24h, url FROM polymarket_events
           WHERE NOT low_priority AND updated_at > ? AND volume24h >= ?
           ORDER BY abs(change24h) DESC, volume24h DESC""",
        (now - timedelta(hours=2), spec["market_volume"]),
    ).fetchall()
    found = []
    for question, category, price, change, url in rows:
        if (not url or price is None or change is None or not 0.03 < price < 0.97
                or (skip and skip.search(f"{question} {category}"))):
            continue
        after, before = round(price * 100), round((price - change) * 100)
        if abs(change) < MARKET_MOVE - 1e-9 or abs(after - before) < 3:
            continue
        found.append({"id": f"p{len(found) + 1}", "question": question, "from": before,
                      "to": after, "url": url})
    return found[:limit]


THESIS = re.compile(
    r"\$(?P<coin>\S+) thesis\s+(?P<trader>.+?) \(@(?P<handle>[^)\s]+)\)\s*(?P<text>.*?)\s*"
    r"Position: \$(?P<value>[\d,.]+)\s*(?:Unrealized PnL: (?P<pnl>\S+) \((?P<pct>[^)]*)%\))?",
    re.S)


def theses(rows: list, spec: dict, comma: bool) -> list:
    """``rows`` with the reasoning channels reduced to what passes the threshold.

    Buys and sells without reasoning go; a kept post is retold with its position in
    short figures, so a sentence can state them.
    """
    rule = spec["theses"] or {}
    ids = {str(i) for i in rule.get("sources") or []}
    found, coins = {}, {}
    for n, row in enumerate(rows):
        match = str(row[0]) in ids and THESIS.search(row[2] or "")
        if match:
            found[n] = match
            coins.setdefault(match["coin"].upper(), set()).add(match["handle"])
    kept = []
    for n, row in enumerate(rows):
        if str(row[0]) not in ids:
            kept.append(row)
            continue
        match = found.get(n)
        if not match:
            continue
        value = float(match["value"].replace(",", ""))
        if (value < rule.get("min_value", 100_000)
                and len(coins[match["coin"].upper()]) < rule.get("min_traders", 2)):
            continue
        stand = ""
        if match["pct"]:
            stand = f", {'+' if float(match['pct'].replace(',', '')) > 0 else ''}" + _fmt(
                float(match["pct"].replace(",", "")), 0, comma) + "% open"
        text = (f"${match['coin']} thesis by {match['trader']} (position "
                f"{_money(value, spec['labels'], comma)}{stand}): {match['text']}")
        kept.append((row[0], row[1], text, *row[3:]))
    return kept


def _fair(messages: list[dict], limit: int) -> list[dict]:
    """At most ``limit``, the newest of each sender by turns, in the order sent."""
    queues: dict[str, list[int]] = {}
    for n in range(len(messages) - 1, -1, -1):
        queues.setdefault(messages[n]["person"], []).append(n)
    turns = [queue[i] for i in range(max(map(len, queues.values()), default=0))
             for queue in queues.values() if i < len(queue)]
    return [messages[n] for n in sorted(turns[:limit])]


def voices(conn, config: dict, now: datetime) -> dict:
    """What the opinion channels sent in the last day, and whether it is a signal."""
    spec = settings(config)
    ids = set(brief.opinion_sources(config))
    for group in spec["voice_groups"]:
        ids |= {str(c["channel_id"]) for c in
                ((config.get("groups") or {}).get(group) or {}).get("channels") or []}
    ids &= stories.followed_sources(config)
    ids -= set(stories.unconfirmed_sources(config))
    rows = []
    if ids:
        rows = conn.execute(
            f"""SELECT source_id, source_name, raw_text, llm_confidence, message_hash, url FROM messages
                WHERE source_id IN ({', '.join('?' * len(ids))})
                  AND published_at > ? AND published_at <= ? ORDER BY published_at""",
            (*sorted(ids), now - timedelta(hours=24), now),
        ).fetchall()
    rows = theses(rows, spec, hubconfig.settings(config)["brief"]["decimal_comma"])
    seen, messages, symbols, high = set(), [], {}, False
    for source_id, name, text, confidence, message_hash, url in rows:
        words = " ".join(textmatch.URL_RE.sub("", text or "").split())
        if not words or words.lower() in seen:
            continue
        seen.add(words.lower())
        high = high or confidence == "HIGH"
        for symbol in brief._SYMBOL_RE.findall(text or ""):
            symbols.setdefault(symbol, set()).add(source_id)
        if not brief.processor._channel_allows_llm(config, source_id, ""):
            continue
        link = stories.public_link(stories.message_link(source_id, message_hash, url), config)
        messages.append({"person": name, "text": words[:500],
                         "link": None if private(link) else link})
    high = high or any(len(found) >= 2 for found in symbols.values())
    messages = [{"id": f"v{n}", **m} for n, m in enumerate(_fair(messages, 60), 1)]
    return {"count": len(seen), "high": high, "messages": messages}


def _money(value: float, labels: dict, comma: bool) -> str:
    if value >= 1e9:
        return f"${_fmt(value / 1e9, 1, comma)} {labels['billion_money']}"
    if value >= 1e6:
        return f"${_fmt(value / 1e6, 1, comma)} {labels['million']}"
    return f"${_fmt(value / 1e3, 0, comma)} {labels['thousand']}"


def _amount(text: str) -> float:
    found = re.match(r"\$([\d.]+)(bn|M|k)?", str(text))
    return float(found[1]) * {"bn": 1e9, "M": 1e6, "k": 1e3, None: 1}[found[2]] if found else 0


def last_market_day(today: date) -> date:
    day = today - timedelta(days=1)
    while nyse_day(day) == "closed":
        day -= timedelta(days=1)
    return day


def insider_line(conn, config: dict, now: datetime) -> dict | None:
    """At most one open-market trade by insiders, filed since the last market day."""
    hub, spec = hubconfig.settings(config), settings(config)
    labels, floor, comma = spec["labels"], spec["insider_min"], hub["brief"]["decimal_comma"]
    since = last_market_day(hubconfig.to_local(now, hub).date())
    found = []

    def day(text: str) -> str:
        return _day_name(date.fromisoformat(text[:10]), hub)

    def add(rank: tuple, template: str, data: dict, url: str, filed: str | None) -> None:
        symbol = str(data.get("symbol") or "").upper()
        # Without a filing date nothing shows that this is new.
        if not url or symbol in ("", "NONE", "N/A") or not filed:
            return
        # Stored in UTC; the filing day is that of the market in New York.
        stamp = datetime.fromisoformat(filed)
        filed_day = (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(
            NEW_YORK).date()
        if filed_day < since:
            return
        text = labels[template].format(**{**data, "symbol": symbol})
        found.append((rank, {"text": f"{text}, {labels['filed'].format(day=_day_name(filed_day, hub))}",
                             "url": url}))

    rows = conn.execute(
        "SELECT kind, data, url, happened_at FROM alpha_signals "
        "WHERE kind IN ('insider', 'cluster') AND seen_at > ? AND seen_at <= ?",
        (now - timedelta(days=5), now),
    ).fetchall()
    for kind, raw, url, happened in rows:
        data = json.loads(raw)
        value = _amount(data.get("amount", ""))
        traded = data.get("traded") or happened.date().isoformat()
        if value < floor:
            continue
        who = data.get("buyer", "")
        if data.get("role"):
            who += f" ({data['role']})"
        add((kind == "cluster", value), "cluster" if kind == "cluster" else "bought",
            {"who": who, "amount": _money(value, labels, comma), "symbol": data.get("symbol"),
             "day": day(traded), "count": data.get("buyers")}, url, data.get("filed"))

    for (state,) in conn.execute("SELECT state FROM alpha_state").fetchall():
        for sale in json.loads(state or "{}").get("sales", []):
            if sale["value"] < floor:
                continue
            who = sale["seller"] + (f" ({sale['role']})" if sale.get("role") else "")
            # A sale under a plan was decided long before, so it ranks below a purchase.
            add((False, sale["value"] * (0.1 if sale.get("planned") else 0.5)), "sold",
                {**sale, "who": who, "amount": _money(sale["value"], labels, comma),
                 "day": day(sale["traded"]),
                 "plan": labels["planned" if sale.get("planned") else "unplanned"]},
                sale["url"], sale["filed"])
    return max(found, key=lambda x: x[0])[1] if found else None


def watch_lines(conn, config: dict, now: datetime, results: dict | None = None) -> list[dict]:
    """Today's and tomorrow's agenda, with the market hours worked out here."""
    hub, spec = hubconfig.settings(config), settings(config)
    today = hubconfig.to_local(now, hub).date()
    entries = dict(brief.agenda(conn, config, now, results))
    found = []
    for offset, label in enumerate(hub["labels"]["days"][:2]):
        day = today + timedelta(days=offset)
        lines = list(entries.get(label) or [])
        session = session_line(day, hub, spec["labels"])
        # A closure entered by hand already says it.
        if session and nyse_day(day) != "open" and any("NYSE" in line["text"] for line in lines):
            session = ""
        if session:
            lines.insert(0, {"text": session, "url": None, "name": None})
        # Only the first day is detailed; tomorrow counts when it is not an ordinary day.
        if offset and nyse_day(day) == "open":
            lines = [line for line in lines if line["text"] != session]
        for line in lines[: 5 if not offset else 2]:
            found.append({"n": len(found) + 1, "day": label, "text": line["text"],
                          "url": line.get("url"), "name": line.get("name")})
    return found


def job(conn, config: dict, now: datetime | None = None, fetch=brief._get,
        fetch_text=brief._get_text, market: dict | None = None,
        events: dict | None = None) -> dict | None:
    """Everything the editor may use; None when switched off or already sent."""
    now = now or hubconfig.utcnow()
    hub, spec = hubconfig.settings(config), settings(config)
    if not spec["enabled"]:
        return None
    key = newsletter.key_of(now, hub, "ochtend")
    if conn.execute(f"SELECT 1 FROM newsletters WHERE day = ? AND {newsletter.DELIVERED}",
                    (key,)).fetchone():
        return None
    news = []
    for item in newsletter.candidates(conn, config, now, balanced=True).values():
        if item["domain"] == "alpha":
            continue
        link, says = best_link(item["links"]), None
        if not link and (post := channel_post(item.get("names") or {}, config)):
            link, says = post
        news.append({
            **({"says": says} if says else {}),
            "id": str(item["id"]), "domain": item["domain"], "link": link,
            "name": says or (source_name(link, item["name"]) if link else item["name"]),
            "text": item["text"][:700], "full": item.get("full", item["text"])[:4000],
            "origins": item.get("origins"), "official": bool(item.get("official")),
        })
    news += home_news(conn, config, now, {n["link"] for n in news})
    markets = moved_markets(conn, config, now)
    events = read_events(markets, fetch) if events is None else events
    for found_market in markets:
        found_market["shown"] = spread(found_market, events.get(found_market["url"], []), hub, spec)
    found = {
        "day": key, "dateline": dateline(now, hub), "news": news,
        "markets": markets, "required": spec["required"],
        "builder_section": spec["builder_section"],
        "trusted": sorted({*SITES, *spec["trusted"]}),
        "voices": voices(conn, config, now),
        "sections": sections(config), "reader": spec["reader"],
        "insider": insider_line(conn, config, now),
        "watch": watch_lines(conn, config, now, brief.earnings(config)),
        "figures": figures(config, now, fetch, fetch_text) if market is None else market,
        "home": spec["home"], "x_accounts": spec["x_accounts"],
        "already_reported": newsletter._already_reported(conn, now),
    }
    conn.execute("INSERT OR REPLACE INTO hub_state VALUES (?, ?)",
                 ("morning:job", json.dumps(found)))
    return found


def stored_job(conn, key: str) -> dict | None:
    row = conn.execute("SELECT value FROM hub_state WHERE key = 'morning:job'").fetchone()
    found = json.loads(row[0]) if row else None
    return found if found and found["day"] == key else None


# ─── Checking and layout ───────────────────────────────────────────────────

def _clean(value, limit: int) -> str:
    """Model text: no links, no markup, never cut in the middle of a sentence."""
    text = newsletter._sentence(value, limit)
    return text.replace("**", "").replace("`", "")


def _sentence_body(value, limit: int) -> str:
    """Model text that a source link follows, so without its closing period."""
    return _clean(value, limit).rstrip(" .")


def latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c < "\u0250" for c in letters) >= 0.7 * len(letters)


def extra_sources(extra) -> dict[str, dict]:
    """What the host looked up itself: search results and pages behind a link."""
    found = {}
    for item in extra if isinstance(extra, list) else []:
        if not isinstance(item, dict):
            continue
        url, key, text = str(item.get("url", "")), str(item.get("id", "")), str(item.get("text", ""))
        if key.startswith("x") and url.startswith("https://x.com/") and text:
            found[key] = {"id": key, "link": url, "name": source_name(url), "text": text[:1500],
                          "full": text[:1500]}
    return found


def items_of(job_: dict, extra=None) -> dict[str, dict]:
    """News by id. A page read adds to the source; a primary source replaces it."""
    found = {item["id"]: dict(item) for item in job_["news"]}
    found.update(extra_sources(extra))
    for item in extra if isinstance(extra, list) else []:
        key = str(item.get("id", "")) if isinstance(item, dict) else ""
        if key not in found or key.startswith("x"):
            continue
        url, text = clean_url(str(item.get("url", ""))), str(item.get("text", ""))[:8000]
        if item.get("primary"):
            host = host_of(url)
            trusted = any(host == d or host.endswith("." + d) for d in job_.get("trusted", []))
            if trusted and citable(url) and text:
                found[key].update(link=url, name=source_name(url), full=text)
                found[key].pop("says", None)
        else:
            found[key]["full"] += "\n---\n" + text
    return found


def _link(url: str | None, name: str | None) -> str:
    if not url or not url.startswith(("https://", "http://")):
        return ""
    return f'<a href="{html.escape(url, quote=True)}">{html.escape(name or source_name(url))}</a>'


def compose(job_: dict, written: dict, config: dict, extra=None) -> tuple[str, list[dict]]:
    """(text, used news items). Raises ValueError when no sound bulletin results."""
    hub, spec = hubconfig.settings(config), settings(config)
    labels = spec["labels"]
    esc = html.escape
    written = written if isinstance(written, dict) else {}
    pool = items_of(job_, extra)
    numbers = brief.numbers
    figure = job_["figures"]

    def says(source: dict) -> str:
        """Who reports it, in front of a point that only a channel carries."""
        who = source.get("says")
        return f"{esc(labels['according'].format(who=who))} " if who else ""

    def cite(source: dict) -> str:
        return _link(source["link"], labels["source_link"] if source.get("says")
                     else source["name"])

    def listed(name: str) -> list:
        value = written.get(name)
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []

    layout = sections(config)
    room = {s["key"]: s["room"] for s in layout}
    bullets: dict[str, list[tuple[str, str]]] = {key: [] for key in room}
    used: list[dict] = []
    # The builder section holds points for builders and at most one large other story.
    taken = {True: 0, False: 0}

    def full(section: str, builder: bool) -> bool:
        return taken[builder] >= (room[section] - 1 if builder else 1)

    # More points than there is room for are reserves for refused or unusable ones.
    # What a builder can use goes first in its section, so trimming never takes it first.
    ordered = sorted(listed("bullets"), key=lambda item: not (
        item.get("builder") is True and item.get("section") == spec["builder_section"]))
    for item in ordered:
        section, source = item.get("section"), pool.get(str(item.get("id")))
        title, text = _clean(item.get("title"), 90), _sentence_body(item.get("text"), 260)
        if (section not in bullets or source is None or not usable(source)
                or source["id"] in [s["id"] for s in used] or not title or not text
                or len(bullets[section]) >= room[section]
                or (section == spec["builder_section"] and room[section] > 1
                    and full(section, item.get("builder") is True))
                or not numbers(f"{title} {text}") <= numbers(source["full"])):
            continue
        used.append(source)
        if section == spec["builder_section"]:
            taken[item.get("builder") is True] += 1
        flag = f"{spec['home']['flag']} " if item.get("home") and spec["home"] else ""
        bullets[section].append((source["id"], (
            f"• {flag}<b>{esc(title)}</b> — {says(source)}{esc(text)} ({cite(source)}).")))
    # A required section without a point shows the best source's own headline.
    for section in job_.get("required", []):
        if section in bullets and not bullets[section]:
            # Its own words are printed, so only text in the reader's script.
            spare = [n for n in job_["news"] if n["domain"] == section and usable(n)
                     and latin(n["text"])]
            if spare:
                source = max(spare, key=lambda n: (n.get("official", False), n.get("origins") or 0))
                used.append(source)
                bullets[section].append((source["id"], (
                    f"• {says(source)}{esc(stories.headline(source['text'], 160))} "
                    f"({cite(source)}).")))
    if len(used) < 3:
        raise ValueError("fewer than three sound points")

    markets = {m["id"]: m for m in job_["markets"]}
    predictions: dict[str, tuple[str, str]] = {}
    for item in listed("polymarket"):
        section, market = item.get("section"), markets.get(str(item.get("id")))
        if section not in bullets or market is None or section in predictions:
            continue
        label, meaning = _clean(item.get("label"), 80), _sentence_body(item.get("meaning"), 160)
        basis = numbers(f"{market['question']} {market['shown']}")
        # The figures are printed once, by code; the sentence says what they mean.
        if not label or not meaning or "%" in meaning or not numbers(f"{label} {meaning}") <= basis:
            continue
        del markets[market["id"]]
        predictions[section] = (market["id"], (
            f"• <b>{_link(market['url'], labels['polymarket'])}:</b> {esc(label)} — "
            f"{esc(meaning)}. {esc(market['shown'])}, {labels['hours']}."))

    trench = job_["voices"]
    flow = written.get("voices") if isinstance(written.get("voices"), dict) else {}
    messages = {m["id"]: m for m in trench["messages"]}
    busy = trench["count"] >= VOICE_MIN
    signal = busy and trench["high"]
    positions, told = [], set()
    for item in flow.get("positions") if isinstance(flow.get("positions"), list) else []:
        source = messages.get(str(item.get("id"))) if isinstance(item, dict) else None
        if source is None or source["id"] in told or len(positions) >= (4 if signal else 2):
            continue
        text = _sentence_body(item.get("text"), 200)
        if not text or not numbers(text) <= numbers(source["text"]):
            continue
        told.add(source["id"])
        positions.append((source["person"], source.get("link"), text))

    def sourced(rows: list) -> list[str]:
        """Each position with its source; a shared source is named once, in front."""
        shared = len(rows) > 1 and len({who for who, _link_, _text in rows}) == 1
        lines = []
        for who, link, text in rows:
            name = labels["source_link"] if shared else labels["reports"].format(who=who)
            cited = _link(link, name) if link and not private(link) else ""
            cited = cited or ("" if shared else esc(name))
            lines.append(f"{esc(text)} ({cited})." if cited else f"{esc(text)}.")
        if shared:
            lines[0] = f"{esc(labels['via'].format(who=rows[0][0]))} {lines[0]}"
        return lines

    # One trader's reasoning, only with a link and only while there is room.
    view = flow.get("take") if isinstance(flow.get("take"), dict) else {}
    source = messages.get(str(view.get("id")))
    text = _sentence_body(view.get("text"), 200)
    take = None
    if (source and source["id"] not in told and text and source.get("link")
            and not private(source["link"]) and numbers(text) <= numbers(source["text"])):
        take = (source["id"], (
            f"• <b>{esc(labels['take'])} {esc(source['person'])}:</b> {esc(text)} "
            f"({_link(source['link'], labels['source_link'])})."))
    everything = numbers(" ".join(m["text"] for m in trench["messages"]))
    said = _clean(flow.get("summary"), 240) if signal else ""
    said = said if said and numbers(said) <= everything else ""
    head = (f"• <b>{labels['voices']} ({labels['busy' if busy else 'quiet']} · "
            f"{trench['count']} {labels['messages']}):</b>")
    rotation = f"{labels['rotation']}: {figure['rotation']}." if figure.get("rotation") else ""
    inline = [] if signal else list(positions)
    details = list(positions) if signal else []
    spare = {"said": said, "rotation": rotation}

    watch_source = " ".join(w["text"] for w in job_["watch"])
    notes = {}
    for item in listed("watch"):
        note = _clean(item.get("note"), 130)
        if note and numbers(note) <= numbers(watch_source):
            notes[item.get("n")] = note[:1].upper() + note[1:]
    # One remark about the market's hours is enough.
    hours = [w["n"] for w in job_["watch"] if "NYSE" in w["text"] and w["n"] in notes]
    for n in hours[1:]:
        del notes[n]
    watch: list[tuple[str, str]] = []
    bare: dict[str, str] = {}
    later: set[str] = set()
    for line in job_["watch"]:
        text = line["text"]
        clock, sep, rest = text.partition(" · ")
        timed = sep and re.fullmatch(r"\d\d:\d\d", clock)
        row = f"• <b>{esc(clock if timed else line['day'])}</b> — {esc(rest if timed else text)}"
        if timed and line["day"] != hub["labels"]["days"][0]:
            row = f"• <b>{esc(line['day'])} {clock}</b> — {esc(rest)}"
        key = f"a{line['n']}"
        source = f" ({_link(line['url'], line.get('name'))})" if line.get("url") else ""
        bare[key] = row + source
        if line["n"] in notes:
            row += f". {esc(notes[line['n']])}"
        if line["day"] != hub["labels"]["days"][0]:
            later.add(key)
        watch.append((key, row + source))

    seen_figures = " ".join(figure["macro"] + figure["assets"])
    watch_ids = {key for key, _row in watch}
    sentences = [s for s in listed("desk") if s.get("text")]
    follow = written.get("followup") if isinstance(written.get("followup"), dict) else {}
    follow_source = pool.get(str(follow.get("id")))
    follow_text = _sentence_body(follow.get("text"), 160)
    if (follow_source is None or not follow_text
            or not numbers(follow_text) <= numbers(follow_source["full"])):
        follow_text = ""

    insider = job_.get("insider")
    insider_row = (f"• <b>{labels['insiders']}:</b> {esc(insider['text'])} "
                   f"({_link(insider['url'], 'SEC filing')})." if insider else "")

    def printed() -> set[str]:
        """The ids of everything a reader can see, which desk and follow-up may lean on."""
        ids = {key for rows in bullets.values() for key, _row in rows}
        ids |= {key for key, _row in predictions.values()} | watch_ids
        ids |= told | ({"insider"} if insider_row else set()) | ({take[0]} if take else set())
        return ids | ({"figures"} if seen_figures else set())

    spoken: set[str] = set()  # agenda lines the desk read already speaks about

    def lead() -> str:
        shown, kept = printed(), []
        spoken.clear()
        for sentence in sentences:
            refs = [str(r) for r in sentence.get("refs") or []]
            if not refs or not set(refs) <= shown:
                continue
            basis = " ".join(
                [pool[r]["full"] for r in refs if r in pool]
                + [m["shown"] + " " + m["question"] for m in job_["markets"] if m["id"] in refs]
                + [messages[r]["text"] for r in refs if r in messages]
                + [watch_source, seen_figures])
            text = _clean(sentence["text"], 260)
            if text and numbers(text) <= numbers(basis):
                kept.append((text, refs))
        spoken.update(r for _text, refs in kept[:3] for r in refs if r in watch_ids)
        return " ".join(text for text, _refs in kept[:3])

    def follow_row() -> str:
        if not follow_text:
            return ""
        row = (f"• <b>{esc(hub['labels']['days'][0])}</b> — "
               f"{says(follow_source)}{esc(follow_text)}")
        if usable(follow_source):
            return f"{row} ({cite(follow_source)})"
        # Without a link of its own it may only follow something the bulletin shows.
        return row if follow_source["id"] in printed() else ""

    def build() -> str:
        desk = lead()
        if not desk:
            raise ValueError("no sound desk read")
        out = [f"<b>{labels['title']}</b>", f"<i>{esc(job_['dateline'])}</i>", "",
               f"<blockquote><b>{labels['desk']}:</b> {esc(desk)}</blockquote>"]
        macro_at = spec["macro_section"] if spec["macro_section"] in room else layout[0]["key"]
        prices_at = next((s["key"] for s in layout if s["prices"]), layout[-1]["key"])
        for entry in layout:
            section = entry["key"]
            body = []
            if section == macro_at and figure["macro"]:
                body.append("<pre>" + esc("\n".join(figure["macro"])) + "</pre>")
                if figure.get("perp_note"):
                    body.append(f"<i>{esc(labels['perp_note'])}</i>")
            if section == prices_at and figure["assets"]:
                body.append("<pre>" + esc("\n".join(figure["assets"])) + "</pre>")
            body += [row for _key, row in bullets[section]]
            if section == macro_at and insider_row:
                body.append(insider_row)
            if section == prices_at:
                said_ = spare["said"] if inline or details else ""
                if said_ or inline or details or spare["rotation"]:
                    body.append(" ".join(p for p in (head, esc(said_), *sourced(inline),
                                                     esc(spare["rotation"])) if p))
                if details:
                    body.append("<blockquote expandable>" + "\n".join(sourced(details))
                                + "</blockquote>")
                if take:
                    body.append(take[1])
            if section in predictions:
                body.append(predictions[section][1])
            if body:
                heading = f"<b>{entry['title']}</b>"
                if section == prices_at and figure["assets"] and labels["prices_note"]:
                    heading += f" <i>{esc(labels['prices_note'])}</i>"
                out += ["", heading, *body]
        # A remark the desk read already makes is not repeated under the agenda.
        market_hours = {f"a{w['n']}" for w in job_["watch"] if "NYSE" in w["text"]}
        hush = spoken | (market_hours if spoken & market_hours else set())
        rows = [bare[key] if key in hush else row for key, row in watch]
        today_rows = sum(key not in later for key, _row in watch)
        if follow := follow_row():
            rows.insert(today_rows, follow)
        if rows:
            out += ["", f"<blockquote><b>{labels['watch']}</b>\n" + "\n".join(rows) + "</blockquote>"]
        out += ["", f"<i>{esc(labels['footer'])}</i>"]
        return "\n".join(out)

    # The only news of the world and the points of the builder section stay longest.
    keys = [s["key"] for s in layout]
    builder = spec["builder_section"]
    kept_ids = {bullets[key][0][0] for key in job_.get("required", []) if bullets.get(key)}
    kept_ids |= {key for key, _row in bullets.get(builder) or []}

    def shorten() -> bool:
        """Leave out one item, the least important first; False when nothing can go."""
        nonlocal follow_text, take
        # The fullest section gives way first, the later one of two equals.
        others = [k for k in reversed(keys) if k != builder and len(bullets[k]) > 1]
        # A point the desk read does not lean on goes before one it does.
        leaned = {str(r) for s in sentences for r in s.get("refs") or []}
        free = {k: [n for n, (key, _row) in enumerate(bullets[k]) if n and key not in leaned]
                for k in others}
        spare_in = [k for k in others if free[k]]
        if take:
            take = None
        elif spare["said"]:
            spare["said"] = ""
        # A follow line about news the bulletin already prints adds the least.
        elif follow_text and follow_source["id"] in {
                key for rows in bullets.values() for key, _row in rows}:
            follow_text = ""
        elif len(details) > 3:
            details.pop()
        elif spare_in:
            key = max(spare_in, key=lambda k: len(bullets[k]))
            bullets[key].pop(free[key][-1])
        elif len(watch) > 3:
            watch.pop()
        elif follow_text:
            follow_text = ""
        elif predictions:
            del predictions[[k for k in keys if k in predictions][-1]]
        elif details:
            details.pop()
        elif len(inline) > 1:
            inline.pop()
        elif others:
            bullets[max(others, key=lambda k: len(bullets[k]))].pop()
        elif spare["rotation"]:
            spare["rotation"] = ""
        elif loose := [k for k in keys if bullets[k] and bullets[k][0][0] not in kept_ids]:
            bullets[loose[-1]].clear()
        elif len(watch) > 1:
            watch.pop()
        elif len(bullets.get(builder) or []) > 1:
            bullets[builder].pop()
        else:
            return False
        return True

    text = build()
    while size(text) > MAX_SIZE and shorten():
        text = build()
    problems = check_html(text)
    if problems:
        raise ValueError("; ".join(problems))
    ids = {key for rows in bullets.values() for key, _row in rows}
    shown = [s for s in used if s["id"] in ids]
    return text, shown


def check_html(text: str) -> list[str]:
    """Why Telegram, or the layout rules, would refuse this text; empty when sound."""
    problems, stack = [], []
    for part in re.split(r"(<[^<>]*>)", text):
        if not part.startswith("<") or not part.endswith(">"):
            if "<" in part or ">" in part:
                problems.append("unescaped angle bracket")
            if re.search(r"&(?!(amp|lt|gt|quot|#\d+|#x[0-9a-fA-F]+);)", part):
                problems.append("unescaped ampersand")
            if "**" in part or "```" in part or re.search(r"(?m)^#{1,6} ", part):
                problems.append("markdown")
            continue
        closing = re.fullmatch(r"</(b|i|a|blockquote|pre|code)>", part)
        if closing:
            if not stack or stack.pop() != closing[1]:
                problems.append("tags not nested")
            continue
        opening = (re.fullmatch(r"<(b|i|pre|code|blockquote)>", part)
                   or re.fullmatch(r"<(blockquote) expandable>", part)
                   or re.fullmatch(r'<(a) href="https?://[^"<>\s]+">', part))
        if not opening:
            problems.append(f"tag not allowed: {part[:30]}")
            continue
        tag = opening[1]
        if "pre" in stack or "code" in stack:
            problems.append("tag inside pre or code")
        if tag == "blockquote" and "blockquote" in stack:
            problems.append("nested blockquote")
        stack.append(tag)
    if stack:
        problems.append("tag not closed")
    for name in re.findall(r"<a [^<>]*>([^<>]*)</a>", text):
        if re.search(r"\b[\w-]+\.(com|net|org|io|nl|co|ai|gov|eu|uk)\b", name, re.IGNORECASE):
            problems.append("bare domain as link name")
    if re.search(r'href="https?://(www\.)?t\.me/c/', text):
        problems.append("link to a private channel")
    if size(text) > MAX_SIZE:
        problems.append("too long")
    return list(dict.fromkeys(problems))


def send(conn_factory, config: dict, delivery, written: dict, extra=None,
         now: datetime | None = None, dry: bool = False) -> dict:
    """Compose from the job handed out earlier and send it once.

    ``status``: sent, already_sent, send_unknown, send_failed, no_delivery,
    unsound (nothing was claimed or sent) or preview (``dry``).
    """
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    key = newsletter.key_of(now, hub, "ochtend")
    with newsletter.storage.LOCK:
        conn = conn_factory()
        try:
            found = stored_job(conn, key)
        finally:
            conn.close()
    if not settings(config)["enabled"] or not found:
        return {"status": "unsound", "problems": ["no job for today"]}
    try:
        text, used = compose(found, written, config, extra)
    except (ValueError, KeyError, TypeError) as exc:
        return {"status": "unsound", "problems": [str(exc)]}
    if dry:
        return {"status": "preview", "text": text, "size": size(text)}
    if delivery is None:
        return {"status": "no_delivery"}
    story_ids = [int(s["id"]) for s in used if s["id"].lstrip("-").isdigit()]
    status, message_id = newsletter.deliver(
        conn_factory, key, now, text, story_ids, delivery,
        lambda: delivery.send_html(text, silent=False))
    if status == "sent":
        picks = {"summary": "", "mood": "", "insights": [], "points": [
            {"story_id": int(s["id"]) if s["id"].lstrip("-").isdigit() else 0, "domain": "",
             "what": stories.headline(s["text"], 160), "why": "", "link": s["link"],
             "name": s["name"]} for s in used]}
        with newsletter.storage.LOCK:
            conn = conn_factory()
            try:
                conn.execute("INSERT OR REPLACE INTO editor_picks VALUES (?, ?, ?, ?)",
                             (key, newsletter.VARIANT, json.dumps(picks), now))
                # The next edition compares channel attention with this moment.
                conn.execute("INSERT OR REPLACE INTO hub_state VALUES (?, ?)",
                             (newsletter.ATTENTION,
                              json.dumps(dict(brief.attention(conn, config, now)))))
            finally:
                conn.close()
    return {"status": status, "message_id": message_id, "size": size(text)}
