"""The "Now" rules, in shadow only.

Decides what would have been reported and why, and what was rejected, into
``alert_log``. This module has no way to send anything.
"""
from __future__ import annotations

import logging
import re
import statistics
from datetime import datetime, timedelta

import httpx

import hubconfig
import stories
import textmatch

log = logging.getLogger("intel-pipeline.now")

_EVENTS = {
    "unexpected rate decision": re.compile(
        r"\b(emergency|unscheduled|surprise|intermeeting)\b.{0,80}\brates?\b|"
        r"\brates?\b.{0,80}\b(emergency|unscheduled|surprise|intermeeting)\b", re.IGNORECASE),
    "market-wide halt": re.compile(
        r"circuit breaker|market[- ]wide( \w+)? halt|halts? all trad\w+", re.IGNORECASE),
    "new top model": re.compile(
        r"\b(introducing|announcing|launch(ing|es)?|releas(e|es|ing))\b.{0,60}"
        r"\b(claude|gpt|gemini|opus|sonnet|fable)[- ]?\d", re.IGNORECASE),
}
_HACK_RE = re.compile(r"\b(hack(ed)?|exploit(ed)?|breach(ed)?|drained)\b", re.IGNORECASE)
_AMOUNT_RE = re.compile(r"\$\s?(\d+(?:\.\d+)?)\s?(m\b|mn\b|million|b\b|bn\b|billion)", re.IGNORECASE)
# A headline that says nothing but that a price passed a level, with no cause.
_PRICE_LEVEL_RE = re.compile(
    r"^\W*(?:(?:breaking|just in|new|alert|update)\W+)?(?:[\w$.&/'-]+\s+){1,4}?"
    r"(?:falls?|drops?|dips?|slips?|sinks?|rises?|climbs?|surges?|jumps?|breaks?|tops?|"
    r"crosses|reclaims?|hits?|reaches|trad\w+)\s+"
    r"(?:(?:back\s+)?(?:below|above|under|over|past|through|to|at)\s+)?"
    r"\$\d[\d,]*(?:\.\d+)?k?(?![\w.,]*\s*(?:million|billion|trillion|mn|bn|m|b)\b)"
    r"(?:\s+(?:per|a|an)\s+\w+)?"
    r"(?:\s+for the first time\b[^,;:]{0,40}|\s+since [\w ]{3,25}|\s+again|\s+today)?\W*$",
    re.IGNORECASE)
_OUTAGE_RE = re.compile(r"\b(outage|elevated errors?|degraded|unavailable|down)\b", re.IGNORECASE)


def _words(text: str, words: list[str]) -> str | None:
    lowered = text.lower()
    return next(
        (w for w in words if re.search(
            rf"\b{re.escape(w.lower().rstrip('*'))}{chr(92) + 'w*' if w.endswith('*') else ''}\b",
            lowered)), None
    )


def fixed_event(story: dict, official: set[str], rules: dict, now: datetime) -> str | None:
    """Rule a: an official source reports one of the fixed events."""
    for message in story["messages"]:
        if message["source_id"] not in official:
            continue
        text = message["text"]
        for name, pattern in _EVENTS.items():
            if pattern.search(text):
                return name
        if _HACK_RE.search(text):
            amount = max(
                (float(v) * (1000 if u.lower().startswith("b") else 1)
                 for v, u in _AMOUNT_RE.findall(text)), default=0,
            )
            if _words(text, rules["platforms"]) or amount > 100:
                return "confirmed hack"
        if (
            _words(f"{message['source']} {text}", rules["outage_services"])
            and _OUTAGE_RE.search(text)
            and now - message["at"] >= timedelta(minutes=rules["outage_minutes"])
            and not any("resolved" in m["text"].lower() for m in story["messages"])
        ):
            return "long outage"
    return None


def cluster(story: dict, rules: dict, channels: int | None = None,
            enough: int | None = None) -> tuple[list[dict], int] | None:
    """Rule b: enough channels within the window. Returns them and their origins."""
    channels = channels or rules["cluster_channels"]
    enough = enough or rules["cluster_origins"]
    window = timedelta(minutes=rules["cluster_minutes"])
    messages = story["messages"]
    best = None
    for start, first in enumerate(messages):
        inside = [m for m in messages[start:] if m["at"] - first["at"] <= window]
        if len({m["source_id"] for m in inside}) < channels:
            continue
        origins = textmatch.count_origins(inside)
        if best is None or origins > best[1]:
            best = (inside, origins)
        if origins >= enough:
            break
    return best


def judge_cluster(story: dict, text: str, rules: dict) -> tuple[str, str] | None:
    """Rule b: ("would_alert" or "rejected", reason), or None when too few report it.

    Several channels count when enough independent origins stand behind them, or
    with fewer origins on an impact subject. A headline that names a grave event
    needs fewer channels. A bare price level never counts.
    """
    window = f"within {rules['cluster_minutes']} minutes"
    bare = _PRICE_LEVEL_RE.search(story["headline"]) is not None
    found = cluster(story, rules, enough=rules["strong_origins"])
    reason = None
    if found:
        inside, origins = found
        channels = len({m["source_id"] for m in inside})
        if bare:
            return "rejected", "bare price level"
        if origins >= rules["strong_origins"]:
            return "would_alert", f"{origins} origins, {channels} channels {window}"
        if origins < rules["cluster_origins"]:
            reason = "several channels but one origin"
        elif not _words(text, rules["impact_words"]):
            reason = "no impact subject"
        else:
            return "would_alert", f"{channels} channels {window}"
    if not bare and _words(story["headline"], rules["severe_words"]):
        grave = cluster(story, rules, rules["severe_channels"], rules["severe_origins"])
        if grave and grave[1] >= rules["severe_origins"]:
            channels = len({m["source_id"] for m in grave[0]})
            return "would_alert", f"grave event, {channels} channels {window}"
    return ("rejected", reason) if reason else None


def _subjects_of(headline: str, broad: list[str]) -> set[str]:
    return {
        token for token in textmatch.tokens(headline)
        if " " not in token and len(token) >= 3 and token[0].isalpha()
        and not _words(token, broad)
    }


def price_shocks(candles: list[dict], rules: dict) -> list[dict]:
    """Candles whose move is far outside the previous day's normal movement."""
    returns = [
        (datetime.utcfromtimestamp(c["T"] / 1000), (float(c["c"]) / float(c["o"]) - 1) * 100)
        for c in candles if float(c["o"])
    ]
    shocks = []
    for i in range(48, len(returns)):
        at, move = returns[i]
        sigma = statistics.pstdev(r for _, r in returns[max(0, i - 96):i]) or 1e-9
        if abs(move) >= rules["price_min_pct"] and abs(move) >= rules["price_sigma"] * sigma:
            shocks.append({"at": at, "pct": round(move, 2), "sigma": round(abs(move) / sigma, 1)})
    return shocks


def fetch_candles(client: httpx.Client, url: str, symbol: str, start: datetime,
                  end: datetime) -> list[dict]:
    epoch = datetime(1970, 1, 1)
    response = client.post(url, json={"type": "candleSnapshot", "req": {
        "coin": symbol, "interval": "15m",
        "startTime": int((start - epoch).total_seconds() * 1000),
        "endTime": int((end - epoch).total_seconds() * 1000),
    }})
    response.raise_for_status()
    # The last candle is still open.
    return [c for c in response.json() if datetime.utcfromtimestamp(c["T"] / 1000) <= end]


def price_moves(config: dict, now: datetime | None = None) -> list[dict]:
    """Shocks of the last half hour for the configured symbols."""
    now = now or hubconfig.utcnow()
    rules = hubconfig.settings(config)["now"]
    if not rules["price_url"] or not rules["price_symbols"]:
        return []
    moves = []
    with httpx.Client(timeout=10) as client:
        for symbol, aliases in rules["price_symbols"].items():
            try:
                candles = fetch_candles(client, rules["price_url"], symbol,
                                        now - timedelta(hours=30), now)
            except Exception as exc:
                log.warning("Price data for %s unavailable (%s)", symbol, type(exc).__name__)
                continue
            moves += [
                {**shock, "symbol": symbol, "aliases": aliases}
                for shock in price_shocks(candles, rules)
                if now - shock["at"] <= timedelta(minutes=30)
            ]
    return moves


def _delivery(at: datetime, crisis: bool, hub: dict) -> str:
    """How the message would have arrived."""
    rules = hub["now"]
    local = hubconfig.to_local(at, hub)
    now = (local.hour, local.minute)
    quiet = now >= hubconfig.clock(rules["quiet_from"]) or now < hubconfig.clock(rules["quiet_to"])
    if quiet:
        return "sound" if crisis else "suppressed"
    working = not hubconfig.is_free_day(local.date(), hub["newsletter"]["extra_free_days"]) and (
        hubconfig.clock(rules["work_from"]) <= now < hubconfig.clock(rules["work_to"]))
    return "silent" if working and not crisis else "sound"


def _log(conn, story_id: int, rule: str, decision: str, reason: str, delivery: str,
         headline: str, at: datetime) -> None:
    if conn.execute(
        "SELECT 1 FROM alert_log WHERE story_id = ? AND rule = ? AND decision = ? AND reason = ?"
        + (" AND headline = ?" if story_id < 0 else " AND ? IS NOT NULL"),
        (story_id, rule, decision, reason, headline),
    ).fetchone():
        return
    conn.execute("INSERT INTO alert_log VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (story_id, rule, decision, reason, delivery, headline, at))
    log.info("Now shadow: %s rule %s story %s (%s)", decision, rule, story_id, reason)


def _decide(conn, hub: dict, story_id: int, rule: str, reason: str, headline: str,
            text: str, at: datetime) -> None:
    """Apply one-message-per-event and the daily cap, then log."""
    if story_id >= 0 and conn.execute(
        "SELECT 1 FROM alert_log WHERE story_id = ? AND decision = 'would_alert'", (story_id,)
    ).fetchone():
        return
    crisis = _words(text, hub["now"]["crisis_words"]) is not None
    recent = [r[0] for r in conn.execute(
        "SELECT headline FROM alert_log WHERE decision = 'would_alert' AND at > ? AND at <= ?",
        (at - timedelta(hours=24), at),
    ).fetchall()]
    # Follow-ups about the same platform within a day are the same event.
    platforms = [p for p in hub["now"]["platforms"] if _words(headline, [p])]
    followed: set[str] = set()
    if rule == "b" and not crisis:
        for (other,) in conn.execute(
            "SELECT headline FROM alert_log WHERE decision = 'would_alert' AND at > ? "
            "AND at <= ?", (at - timedelta(hours=hub["now"]["follow_hours"]), at),
        ).fetchall():
            followed |= _subjects_of(other, hub["now"]["broad_words"])
    if stories.is_muted({"headline": headline}, recent) or any(
        _words(other, platforms) for other in recent
    ) or followed & _subjects_of(headline, hub["now"]["broad_words"]):
        _log(conn, story_id, rule, "rejected", "same event already reported", "none", headline, at)
        return
    delivery = _delivery(at, crisis, hub)
    today = conn.execute(
        "SELECT count(*) FROM alert_log WHERE decision = 'would_alert' AND at >= ? AND at <= ?",
        (hubconfig.day_start(at, hub), at),
    ).fetchone()[0]
    if today >= hub["now"]["daily_cap"] and not crisis:
        _log(conn, story_id, rule, "rejected", "daily cap reached", "none", headline, at)
        return
    _log(conn, story_id, rule, "would_alert", reason + (" (crisis)" if crisis else ""),
         delivery, headline, at)


def evaluate(conn, config: dict, current: list[dict], moves: list[dict],
             now: datetime | None = None) -> None:
    """Judge stories (and price moves) as they look at ``now``."""
    now = now or hubconfig.utcnow()
    hub = hubconfig.settings(config)
    rules = hub["now"]
    official = stories.official_sources(config)
    excluded = stories.now_excluded(config)
    current = [kept for kept in (stories.without_sources(s, excluded) for s in current) if kept]
    for story in sorted(current, key=lambda s: s["first_seen"]):
        text = " ".join(m["text"][:500] for m in story["messages"][:8])
        event = fixed_event(story, official, rules, now)
        if event:
            _decide(conn, hub, story["id"], "a", event, story["headline"], text, now)
            continue
        if len(story["messages"]) < min(rules["cluster_channels"], rules["severe_channels"]):
            continue
        judged = judge_cluster(story, text, rules)
        if judged is None:
            continue
        if judged[0] == "rejected":
            _log(conn, story["id"], "b", "rejected", judged[1], "none", story["headline"], now)
        else:
            _decide(conn, hub, story["id"], "b", judged[1], story["headline"], text, now)
    for move in moves:
        label = f"{move['symbol']} {move['pct']:+.1f}% in 15 minutes ({move['at']:%d-%m %H:%M} UTC)"
        news = next(
            (s for s in current
             if abs((s["first_seen"] - move["at"]).total_seconds()) <= 1800
             # A news source is an official one, or two origins that confirm each other.
             and (s["official"] or s["origins"] >= rules["cluster_origins"])
             and _words(s["headline"], move["aliases"])),
            None,
        )
        if conn.execute(
            "SELECT 1 FROM alert_log WHERE rule = 'c' AND decision = 'would_alert' "
            "AND at > ? AND at <= ?", (now - timedelta(hours=1), now),
        ).fetchone():
            _log(conn, -1, "c", "rejected", "same market move already reported", "none", label, now)
        elif news:
            _decide(conn, hub, news["id"], "c", f"price shock: {label}", news["headline"],
                    news["headline"], now)
        else:
            _log(conn, -1, "c", "rejected", "price shock without a news source", "none", label, now)
