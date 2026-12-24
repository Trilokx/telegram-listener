"""Material and layout of a bulletin.

Everything with a number is either computed here from a configured source or
copied from a stored message; the editor only chooses and words.
"""
from __future__ import annotations

import csv
import html
import io
import logging
import os
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import httpx

import alpha
import hubconfig
import processor
import stories
import textmatch

log = logging.getLogger("intel-pipeline.brief")

ALPHA_ID = 10**12
MARKET_ID = 2 * 10**12
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_SYMBOL_RE = re.compile(r"\$([A-Z][A-Z0-9]{1,9})\b")


def numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUMBER_RE.findall(text or "")}


def supported(text: str, source: str) -> bool:
    """Every number in ``text`` occurs in ``source``."""
    return numbers(text) <= numbers(source)


def opinion_sources(config: dict) -> set[str]:
    """Channels of groups marked ``opinion``: views of people, never fact."""
    return {
        str(channel["channel_id"])
        for group in ((config or {}).get("groups") or {}).values() if (group or {}).get("opinion")
        for channel in group.get("channels") or []
    }


def domain_of(group: str, hub: dict) -> str | None:
    for key, spec in hub["brief"]["domains"].items():
        if group in spec["groups"]:
            return key
    return None


_SITES = {"bbc.co.uk": "BBC", "bbc.com": "BBC", "sec.gov": "SEC", "wsj.com": "WSJ",
          "nytimes.com": "NYT", "ft.com": "FT", "theguardian.com": "The Guardian",
          "france24.com": "France 24", "reuters.com": "Reuters", "bloomberg.com": "Bloomberg"}


def source_name(url: str, fallback: str) -> str:
    """What a link is called: the site, or the channel that shared a short link."""
    host = (urlsplit(url or "").hostname or "").removeprefix("www.")
    for domain, name in _SITES.items():
        if host == domain or host.endswith("." + domain):
            return name
    if not host or host in ("t.me", "x.com", "twitter.com") or len(host) <= 8:
        return fallback or host
    return host


def is_pointer(url: str) -> bool:
    """A chat or social post, as opposed to a page with the article itself."""
    host = (urlsplit(url or "").hostname or "").removeprefix("www.")
    return host in ("t.me", "t.co", "x.com", "twitter.com")


def voices(conn, config: dict, now: datetime, hours: int) -> list[dict]:
    """Messages of the opinion channels that could hold a line of thought."""
    ids = sorted(opinion_sources(config) - set(stories.unconfirmed_sources(config)))
    if not ids:
        return []
    rows = conn.execute(
        f"""SELECT source_id, source_name, message_hash, url, raw_text, published_at FROM messages
            WHERE source_id IN ({', '.join('?' * len(ids))})
              AND published_at > ? AND published_at <= ? ORDER BY published_at""",
        (*ids, now - timedelta(hours=hours), now),
    ).fetchall()
    hub = hubconfig.settings(config)
    used = " ".join(body or "" for body, in conn.execute(
        "SELECT body FROM newsletters WHERE chat_message_id IS NOT NULL AND sent_at > ?",
        (now - timedelta(hours=hours),)).fetchall())
    found = []
    for source_id, name, message_hash, url, text, published in rows:
        words = textmatch.URL_RE.sub("", text or "").strip()
        link = stories.public_link(stories.message_link(source_id, message_hash, url), config)
        # An insight that was already printed is not offered again.
        if (len(words) < 40 or not link or f'"{link}"' in used
                or not processor._channel_allows_llm(config, source_id, "")):
            continue
        day = hubconfig.to_local(published, hub)
        found.append({"id": len(found) + 1, "person": name, "text": words[:700], "link": link,
                      "date": f"{day.day} {hub['labels']['months'][day.month - 1]}"})
    return found[-60:]


def attention(conn, config: dict, now: datetime, hours: int = 24, top: int = 4) -> list[tuple]:
    """(symbol, number of our channels) for symbols more than two channels mention.

    The configured price symbols are left out: they are always talked about.

    Forwarded copies count once. This is attention in the channels read here,
    nothing wider.
    """
    aliases = hubconfig.settings(config)["now"]["price_symbols"]
    rows = conn.execute(
        """SELECT source_id, raw_text FROM messages
           WHERE source_id NOT LIKE 'src:%' AND published_at > ? AND published_at <= ?""",
        (now - timedelta(hours=hours), now),
    ).fetchall()
    seen: dict[str, list[dict]] = {}
    followed = stories.followed_sources(config)
    for source_id, text in rows:
        if source_id not in followed:
            continue
        for symbol in set(_SYMBOL_RE.findall(text or "")) - set(aliases):
            seen.setdefault(symbol, []).append({"source_id": source_id, "text": text or ""})
    counted = []
    for symbol, messages in seen.items():
        channels = len({m["source_id"] for m in messages})
        if channels >= 3:
            channels = min(channels, textmatch.count_origins(messages[:40]))
        if channels >= 3:
            counted.append((symbol, channels))
    return sorted(counted, key=lambda x: (-x[1], x[0]))[:top]


def signals(conn, config: dict, since: datetime, now: datetime) -> list[dict]:
    """Signals that matter, as candidates for the editor."""
    hub = hubconfig.settings(config)
    if not hub["alpha"]["enabled"]:
        return []
    found = alpha._load(conn, "NOT backlog AND seen_at > ? AND seen_at <= ? AND (hard OR score >= ?)",
                        (since, now, hub["alpha"]["brief_min_score"]))
    result = []
    for item in alpha._pick(found, hub["alpha"]["brief_lines"] * 2):
        what, _why = alpha.wording(item, hub)
        if item["url"]:
            certainty = hub["alpha"]["texts"]["words"][item["certainty"]]
            result.append({"id": -(ALPHA_ID + item["id"]), "domain": "alpha", "links": [item["url"]],
                           "name": source_name(item["url"], item["source"]),
                           "text": f"{what} ({certainty})"})
    return result


def markets(conn, config: dict, now: datetime) -> list[dict]:
    """Prediction markets about real events that moved in the last day."""
    spec = hubconfig.settings(config)["brief"]
    skip = re.compile("|".join(spec["skip_markets"]), re.IGNORECASE) if spec["skip_markets"] else None
    rows = conn.execute(
        """SELECT COALESCE(question, title), category, price, change24h, url FROM polymarket_events
           WHERE NOT low_priority AND updated_at > ? AND abs(change24h) >= ? AND volume24h >= ?
           ORDER BY abs(change24h) DESC""",
        (now - timedelta(hours=2), spec["market_move"], spec["market_volume"]),
    ).fetchall()
    result = []
    for question, category, price, change, url in rows:
        # A market that is all but settled reports an event; that needs its own source.
        if (not url or price is None or not 0.03 < price < 0.97
                or (skip and skip.search(f"{question} {category}"))):
            continue
        result.append({
            "id": -(MARKET_ID + len(result)), "domain": "alpha", "links": [url], "name": "Polymarket",
            "text": f"Prediction market: {question} Probability now {round(price * 100)}%, "
                    f"24 hours ago {round((price - change) * 100)}%.",
        })
    return result[: spec["market_candidates"]]


def _get(url: str, body: dict | None = None):
    with httpx.Client(timeout=15) as client:
        response = client.post(url, json=body) if body else client.get(url)
        response.raise_for_status()
        return response.json()


def quotes(config: dict, fetch=_get) -> dict:
    """Prices of the configured symbols plus the largest mover, and trending themes.

    Each part is left out when its source is not configured or does not answer.
    """
    hub = hubconfig.settings(config)
    spec = hub["brief"]
    result = {"prices": [], "themes": [], "earnings": earnings(config)}
    if spec["prices_url"]:
        try:
            meta, contexts = fetch(spec["prices_url"], {"type": "metaAndAssetCtxs"})
            rows = {}
            for asset, context in zip(meta["universe"], contexts):
                before = float(context.get("prevDayPx") or 0)
                if before:
                    price = float(context["markPx"])
                    rows[asset["name"]] = (asset["name"], price, (price / before - 1) * 100,
                                           float(context.get("dayNtlVlm") or 0))
            wanted = [s for s in hub["now"]["price_symbols"] if s in rows]
            movers = [r for r in rows.values()
                      if r[0] not in wanted and r[3] >= spec["mover_volume"]]
            result["prices"] = [rows[s][:3] for s in wanted]
            if movers:
                result["prices"].append(max(movers, key=lambda r: abs(r[2]))[:3])
        except Exception as exc:
            log.warning("Prices not read (%s)", type(exc).__name__)
    if spec["themes_url"]:
        try:
            themes = sorted(fetch(spec["themes_url"]), key=lambda t: -float(t.get("volume") or 0))
            result["themes"] = [
                (t["name"], float(t["volume"]), float((t.get("marketCapChange") or {}).get("h24") or 0))
                for t in themes[:3]
            ]
        except Exception as exc:
            log.warning("Themes not read (%s)", type(exc).__name__)
    return result


def _get_text(url: str) -> str:
    with httpx.Client(timeout=20) as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text


def earnings(config: dict, fetch=_get_text) -> dict[str, list[str]]:
    """Report date → "company (when)" for the configured symbols; empty without a key."""
    hub = hubconfig.settings(config)
    spec, labels = hub["agenda"]["earnings"], hub["labels"]
    key = os.getenv("EARNINGS_API_KEY", "").strip()
    if not key or not spec.get("url") or not spec.get("symbols"):
        return {}
    wanted = set(spec["symbols"])
    found: dict[str, list[str]] = {}
    try:
        for row in csv.DictReader(io.StringIO(fetch(spec["url"].replace("{key}", key)))):
            if row.get("symbol") in wanted:
                when = labels.get(row.get("timeOfTheDay") or "")
                found.setdefault(row["reportDate"], []).append(
                    f"{row['name']} ({when})" if when else row["name"])
    except Exception as exc:
        # The address holds the key, so only the kind of error is logged.
        log.warning("Earnings not read (%s)", type(exc).__name__)
    return found


def agenda(conn, config: dict, now: datetime,
           results: dict[str, list[str]] | None = None) -> list[tuple[str, list[dict]]]:
    """(day label, lines) for what is still to come: today, tomorrow, the day after."""
    hub = hubconfig.settings(config)
    spec, labels = hub["agenda"], hub["labels"]
    start = hubconfig.day_start(now, hub)
    days = []
    for offset in range(3):
        begin, end = start + timedelta(days=offset), start + timedelta(days=offset + 1)
        date = hubconfig.to_local(begin + timedelta(hours=12), hub).date()
        lines = [
            {"text": c["text"], "url": c.get("url"), "name": c.get("name")}
            for c in spec["closures"] if str(c["date"]) == date.isoformat()
        ]
        if offset < 2:
            rows = conn.execute(
                "SELECT at, title, source FROM agenda WHERE at >= ? AND at < ? AND at > ? ORDER BY at",
                (begin, end, now),
            ).fetchall()
            timed: dict[str, dict] = {}
            for at, title, source in rows:
                wanted = spec["only"].get(source)
                if wanted and not re.search(wanted, title):
                    continue
                for old, new in spec["words"].items():
                    title = title.replace(old, new)
                if hub["brief"]["decimal_comma"]:
                    title = re.sub(r"(?<=\d)\.(?=\d)", ",", title)
                page = spec["pages"].get(source) or {}
                line = timed.setdefault(f"{hubconfig.to_local(at, hub):%H:%M}|{source}", {
                    "titles": [], "url": page.get("url"), "name": page.get("name", source)})
                line["titles"].append(title)
            lines += [{"text": f"{key.split('|')[0]} · {', '.join(line['titles'])}",
                       "url": line["url"], "name": line["name"]} for key, line in timed.items()]
        if offset < 2 and (results or {}).get(date.isoformat()):
            source = spec["earnings"]
            lines.append({"text": f"{labels['earnings']}: {', '.join(results[date.isoformat()])}",
                          "url": source["page"], "name": source["name"]})
        if lines:
            label = labels["days"][offset] if offset < 2 else labels["weekdays"][date.weekday()]
            days.append((label, lines))
    return days


# ─── Layout ────────────────────────────────────────────────────────────────

def _decimal(value: float, places: int, comma: bool) -> str:
    text = f"{value:,.{places}f}"
    return text.translate(str.maketrans(",.", ".,")) if comma else text


def price_row(name: str, price: float, change: float, comma: bool) -> tuple[str, str, str]:
    places = 0 if price >= 100 else 2
    sign = "+" if change >= 0 else ""
    return name, "$" + _decimal(price, places, comma), sign + _decimal(change, 1, comma) + "%"


def attention_line(counted: list, themes: list, hub: dict,
                   before: dict | None = None) -> str:
    """``before`` is what the previous bulletin counted; without it no change is stated."""
    labels, comma = hub["labels"], hub["brief"]["decimal_comma"]
    parts = []
    if counted:
        def change_since(symbol: str) -> str:
            if before is None:
                return ""
            if symbol not in before:
                return f", {labels['new_here']}"
            return f", {labels['previous_bulletin']} {before[symbol]}"

        parts.append(labels["attention"] + ": " + ", ".join(
            f"{symbol} ({count} {labels['channels']}{change_since(symbol)})"
            for symbol, count in counted) + ".")
    if themes:
        # Ranked by trade, but a total says nothing to a reader; the change does.
        names = hub["brief"]["theme_names"]
        parts.append(labels["volume"] + ": " + ", ".join(
            f"{names.get(name, name)} ({'+' if change >= 0 else ''}{_decimal(change, 1, comma)}%)"
            for name, _volume, change in themes) + ".")
    return " ".join(parts)


def _anchor(url: str | None, name: str | None) -> str:
    if not url:
        return ""
    return f' <a href="{html.escape(url, quote=True)}">{html.escape(name or "link")}</a>'


def render(doc: dict, *, rich: bool) -> str:
    """The same bulletin as rich-message HTML, or as plain Telegram HTML."""
    esc = html.escape

    def heading(text: str, level: int = 3) -> str:
        return f"<h{level}>{esc(text)}</h{level}>" if rich else f"\n<b>{esc(text)}</b>"

    def paragraph(text: str) -> str:
        return f"<p>{text}</p>" if rich else text

    def folded(title: str, body: list[str]) -> str:
        if rich:
            return f"<details><summary><b>{esc(title)}</b></summary>\n" + "\n".join(body) + "\n</details>"
        return "\n<blockquote expandable><b>" + esc(title) + "</b>\n" + "\n".join(body) + "</blockquote>"

    def point(item: dict) -> str:
        parts = [f"<b>{esc(item['what'])}</b>"]
        if item.get("why"):
            parts.append(esc(item["why"]))
        if item.get("uitzoeken"):
            parts.append(f"<i>{esc(doc['investigate'])}: {esc(item['uitzoeken'])}</i>")
        return paragraph(" ".join(parts) + _anchor(item["link"], item["name"]))

    lines = [heading(doc["title"], 2), paragraph(f"<i>{esc(doc['date'])}</i>")]
    if doc["summary"]:
        lines.append(paragraph(f"<b>{esc(doc['summary_label'])}:</b> {esc(doc['summary'])}"))
    if rich:
        lines.append("<hr/>")
    for section in doc["sections"]:
        lines.append(heading(section["title"]))
        if section.get("prices"):
            if rich:
                rows = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>"
                               for row in section["prices"])
                head = "".join(f"<th>{esc(c)}</th>" for c in doc["columns"])
                lines.append(f"<table><tr>{head}</tr>{rows}</table>")
            else:
                lines.append("\n".join(esc("  ".join(row)) for row in section["prices"]))
            if section.get("prices_source"):
                lines.append(paragraph("<i>" + _anchor(*section["prices_source"]).strip() + "</i>"))
        lines += [point(item) for item in section.get("points", [])]
        for line in section.get("lines", []):
            text = esc(line["text"])
            if line.get("person"):
                text = f"<b>{esc(line['person'])}:</b> {text}"
            links = [line.get("url"), *line.get("more", [])]
            lines.append(paragraph(text + "".join(_anchor(url, line.get("name")) for url in links)))
    if doc["alpha"] or doc["agenda"]:
        if rich:
            lines.append("<hr/>")
        if doc["alpha"]:
            lines.append(folded(doc["alpha_title"], [point(item) for item in doc["alpha"]]))
        if doc["agenda"]:
            body = []
            for label, entries in doc["agenda"]:
                rows = [esc(e["text"]) + _anchor(e["url"], e["name"]) for e in entries]
                body.append(f"<p><b>{esc(label)}</b><br/>" + "<br/>".join(rows) + "</p>" if rich
                            else f"<b>{esc(label)}</b>\n" + "\n".join(rows))
            lines.append(folded(doc["agenda_title"], body))
    lines.append(paragraph(f"<i>{esc(doc['footer'])}</i>"))
    return "\n".join(lines).strip()


def local_date(now: datetime, hub: dict) -> str:
    local = hubconfig.to_local(now, hub)
    labels = hub["labels"]
    return f"{labels['weekdays'][local.weekday()]} {local.day} {labels['months'][local.month - 1]}"
