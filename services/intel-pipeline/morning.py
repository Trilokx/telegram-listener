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
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import brief
import hubconfig
import newsletter
import stories
import textmatch

log = logging.getLogger("intel-pipeline.morning")

# Lengths are counted as Telegram counts them: visible text, in UTF-16 units.
TARGET_MAX, HARD_MAX = 3200, 3900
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
                line = f"{asset:<5}{_fmt(price, 0 if price >= 100 else 2, comma):>7} {_pct(change, comma):>6}"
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
        names = hub["brief"]["theme_names"]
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


def voices(conn, config: dict, now: datetime) -> dict:
    """What the opinion channels sent in the last day, and whether it is a signal."""
    spec = settings(config)
    ids = set(brief.opinion_sources(config))
    for group in spec["voice_groups"]:
        ids |= {str(c["channel_id"]) for c in
                ((config.get("groups") or {}).get(group) or {}).get("channels") or []}
    ids &= stories.followed_sources(config)
    rows = []
    if ids:
        rows = conn.execute(
            f"""SELECT source_id, source_name, raw_text, llm_confidence FROM messages
                WHERE source_id IN ({', '.join('?' * len(ids))})
                  AND published_at > ? AND published_at <= ? ORDER BY published_at""",
            (*sorted(ids), now - timedelta(hours=24), now),
        ).fetchall()
    seen, messages, symbols, high = set(), [], {}, False
    for source_id, name, text, confidence in rows:
        words = " ".join(textmatch.URL_RE.sub("", text or "").split())
        if not words or words.lower() in seen:
            continue
        seen.add(words.lower())
        high = high or confidence == "HIGH"
        for symbol in brief._SYMBOL_RE.findall(text or ""):
            symbols.setdefault(symbol, set()).add(source_id)
        if not brief.processor._channel_allows_llm(config, source_id, ""):
            continue
        messages.append({"person": name, "text": words[:500]})
    high = high or any(len(found) >= 2 for found in symbols.values())
    return {"count": len(seen), "high": high, "messages": messages[-60:]}


def _money(value: float) -> str:
    return f"${value / 1e6:.1f}M" if value >= 1e6 else f"${value / 1e3:.0f}k"


def _amount(text: str) -> float:
    found = re.match(r"\$([\d.]+)([MBk]?)", str(text))
    return float(found[1]) * {"M": 1e6, "B": 1e9, "k": 1e3, "": 1}[found[2]] if found else 0


def insider_line(conn, config: dict, now: datetime) -> dict | None:
    """At most one notable open-market trade by insiders, taken from the filings."""
    hub, spec = hubconfig.settings(config), settings(config)
    labels, floor = spec["labels"], spec["insider_min"]
    since = now - timedelta(hours=36)
    found = []

    def day(text: str) -> str:
        return _day_name(date.fromisoformat(text[:10]), hub)

    def add(rank: tuple, template: str, data: dict, url: str, filed: datetime | None) -> None:
        symbol = str(data.get("symbol") or "").upper()
        if not url or symbol in ("", "NONE", "N/A"):
            return
        text = labels[template].format(**{**data, "symbol": symbol})
        if filed and data.get("traded") and filed.date().isoformat() != data["traded"]:
            text += f" ({labels['filed'].format(day=_day_name(filed.date(), hub))})"
        found.append((rank, {"text": text, "url": url}))

    rows = conn.execute(
        "SELECT kind, data, url, happened_at FROM alpha_signals "
        "WHERE kind IN ('insider', 'cluster') AND seen_at > ? AND seen_at <= ?", (since, now),
    ).fetchall()
    for kind, raw, url, happened in rows:
        data = json.loads(raw)
        amount = data.get("amount", "")
        traded = data.get("traded") or happened.date().isoformat()
        filed = datetime.fromisoformat(data["filed"]) if data.get("filed") else None
        value = _amount(amount)
        if value < floor:
            continue
        who = data.get("buyer", "")
        if data.get("role"):
            who += f" ({data['role']})"
        add((kind == "cluster", value), "cluster" if kind == "cluster" else "bought",
            {"who": who, "amount": amount, "symbol": data.get("symbol"), "traded": traded,
             "day": day(traded), "count": data.get("buyers")}, url, filed)

    for (state,) in conn.execute("SELECT state FROM alpha_state").fetchall():
        for sale in json.loads(state or "{}").get("sales", []):
            filed = datetime.fromisoformat(sale["filed"])
            if sale["value"] < floor or not since < filed <= now:
                continue
            who = sale["seller"] + (f" ({sale['role']})" if sale.get("role") else "")
            # A sale under a plan was decided long before, so it ranks below a purchase.
            add((False, sale["value"] * (0.1 if sale.get("planned") else 0.5)), "sold",
                {**sale, "who": who, "amount": _money(sale["value"]), "day": day(sale["traded"]),
                 "plan": labels["planned" if sale.get("planned") else "unplanned"]},
                sale["url"], filed)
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
        fetch_text=brief._get_text, market: dict | None = None) -> dict | None:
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
    for item in newsletter.candidates(conn, config, now).values():
        if item["domain"] == "alpha":
            continue
        link = min(item["links"], key=brief.is_pointer)
        news.append({
            "id": str(item["id"]), "domain": item["domain"], "link": link,
            "name": source_name(link, item.get("names", {}).get(link, item["name"])),
            "text": item["text"][:700], "full": item.get("full", item["text"])[:4000],
            "origins": item.get("origins"), "official": bool(item.get("official")),
        })
    found = {
        "day": key, "dateline": dateline(now, hub), "news": news,
        "markets": moved_markets(conn, config, now),
        "voices": voices(conn, config, now),
        "sections": sections(config), "reader": spec["reader"],
        "insider": insider_line(conn, config, now),
        "watch": watch_lines(conn, config, now, brief.earnings(config)),
        "figures": figures(config, now, fetch, fetch_text) if market is None else market,
        "home": spec["home"],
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
    """News by id, with the text of a fetched page added to its source."""
    found = {item["id"]: dict(item) for item in job_["news"]}
    found.update(extra_sources(extra))
    for item in extra if isinstance(extra, list) else []:
        key = str(item.get("id", "")) if isinstance(item, dict) else ""
        if key in found and not key.startswith("x"):
            found[key]["full"] += "\n---\n" + str(item.get("text", ""))[:8000]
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

    def listed(name: str) -> list:
        value = written.get(name)
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []

    layout = sections(config)
    room = {s["key"]: s["room"] for s in layout}
    bullets = {key: [] for key in room}
    used = []
    for item in listed("bullets"):
        section, source = item.get("section"), pool.get(str(item.get("id")))
        title, text = _clean(item.get("title"), 90), _sentence_body(item.get("text"), 260)
        if (section not in bullets or source is None or source in used or not title or not text
                or len(bullets[section]) >= room[section]
                or not numbers(f"{title} {text}") <= numbers(source["full"])):
            continue
        used.append(source)
        flag = f"{spec['home']['flag']} " if item.get("home") and spec["home"] else ""
        bullets[section].append(f"• {flag}<b>{esc(title)}</b> — {esc(text)} "
                                f"({_link(source['link'], source['name'])}).")
    if len(used) < 3:
        raise ValueError("fewer than three sound points")

    markets = {m["id"]: m for m in job_["markets"]}
    predictions: dict[str, str] = {}
    for item in listed("polymarket"):
        section, market = item.get("section"), markets.get(str(item.get("id")))
        if section not in bullets or market is None or section in predictions:
            continue
        label, meaning = _clean(item.get("label"), 110), _sentence_body(item.get("meaning"), 160)
        basis = numbers(market["question"]) | numbers(f"{market['from']} {market['to']}")
        if not label or not meaning or not numbers(f"{label} {meaning}") <= basis:
            continue
        del markets[market["id"]]
        predictions[section] = (
            f"• <b>{labels['polymarket']}:</b> {esc(label)} {market['from']}% → {market['to']}% "
            f"({labels['hours']}): {esc(meaning)} ({_link(market['url'], 'Polymarket')}).")

    trench = job_["voices"]
    flow = written.get("voices") if isinstance(written.get("voices"), dict) else {}
    basis = numbers(" ".join(m["text"] for m in trench["messages"]))
    signal = trench["count"] >= VOICE_MIN and trench["high"]
    said = _clean(flow.get("text"), 320 if signal else 160)
    said = said if said and numbers(said) <= basis else ""
    head = (f"• <b>{labels['voices']} ({labels['busy' if signal else 'quiet']} · "
            f"{trench['count']} {labels['messages']}):</b>")
    rotation = f"{labels['rotation']}: {figure['rotation']}." if figure.get("rotation") else ""
    trench_line = " ".join(p for p in (head, esc(said), esc(rotation)) if p)
    details = []
    if signal and isinstance(flow.get("detail"), list):
        for line in flow["detail"][:4]:
            line = _clean(line, 160)
            if line and numbers(line) <= basis:
                details.append(esc(line))

    watch_source = " ".join(w["text"] for w in job_["watch"])
    notes = {}
    for item in listed("watch"):
        note = _clean(item.get("note"), 130)
        if note and numbers(note) <= numbers(watch_source):
            notes[item.get("n")] = note[:1].upper() + note[1:]
    watch = []
    for line in job_["watch"]:
        text = line["text"]
        clock, sep, rest = text.partition(" · ")
        timed = sep and re.fullmatch(r"\d\d:\d\d", clock)
        row = f"• <b>{esc(clock if timed else line['day'])}</b> — {esc(rest if timed else text)}"
        if timed and line["day"] != hub["labels"]["days"][0]:
            row = f"• <b>{esc(line['day'])} {clock}</b> — {esc(rest)}"
        if line["n"] in notes:
            row += f". {esc(notes[line['n']])}"
        if line.get("url"):
            row += f" ({_link(line['url'], line.get('name'))})"
        watch.append(row)
    follow = written.get("followup") if isinstance(written.get("followup"), dict) else {}
    source = pool.get(str(follow.get("id")))
    text = _clean(follow.get("text"), 160)
    if source and text and numbers(text) <= numbers(source["full"]):
        watch.append(f"• <b>{esc(hub['labels']['days'][0])}</b> — {esc(text)}")

    seen_figures = " ".join(figure["macro"] + figure["assets"])
    desk = _clean(written.get("desk"), 480)
    allowed = numbers(seen_figures + " " + watch_source + " " + " ".join(s["full"] for s in used))
    if not desk or not numbers(desk) <= allowed:
        raise ValueError("no sound desk read")

    insider = job_.get("insider")
    insider_row = (f"• <b>{labels['insiders']}:</b> {esc(insider['text'])} "
                   f"({_link(insider['url'], 'SEC filing')})." if insider else "")

    def build() -> str:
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
            body += bullets[section]
            if section == macro_at and insider_row:
                body.append(insider_row)
            if section == prices_at:
                body.append(trench_line)
                if details:
                    body.append("<blockquote expandable>" + "\n".join(details) + "</blockquote>")
            if section in predictions:
                body.append(predictions[section])
            if body:
                heading = f"<b>{entry['title']}</b>"
                if section == prices_at and figure["assets"] and labels["prices_note"]:
                    heading += f" <i>{esc(labels['prices_note'])}</i>"
                out += ["", heading, *body]
        if watch:
            out += ["", f"<blockquote><b>{labels['watch']}</b>\n" + "\n".join(watch) + "</blockquote>"]
        out += ["", f"<i>{esc(labels['footer'])}</i>"]
        return "\n".join(out)

    text = build()
    # Too long: drop whole items, the least important first.
    while size(text) > TARGET_MAX:
        # The fullest section gives way first, the later one of two equals.
        longest = max(reversed([s["key"] for s in layout]), key=lambda k: len(bullets[k]))
        if len(bullets[longest]) > 1:
            bullets[longest].pop()
        else:
            if details:
                details.pop()
            elif len(watch) > 3:
                watch.pop()
            else:
                break
        text = build()
    problems = check_html(text)
    if problems:
        raise ValueError("; ".join(problems))
    shown = [s for s in used if html.escape(s["link"], quote=True) in text]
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
    if size(text) > HARD_MAX:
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
    story_ids = [int(s["id"]) for s in used if not s["id"].startswith("x")]
    status, message_id = newsletter.deliver(
        conn_factory, key, now, text, story_ids, delivery,
        lambda: delivery.send_html(text, silent=True))
    if status == "sent":
        picks = {"summary": "", "mood": "", "insights": [], "points": [
            {"story_id": int(s["id"]) if not s["id"].startswith("x") else 0, "domain": "",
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
