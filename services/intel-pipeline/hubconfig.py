"""Settings of the news hub: the ``hub`` and ``sources`` blocks of groups.yaml."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

DEFAULTS = {
    "enabled": False,
    "timezone": "Europe/Amsterdam",
    "labels": {
        "now": "Now",
        "investigate": "Investigate",
        "alpha": "Signals and markets",
        "agenda": "Agenda",
        "summary": "In short",
        "message": "message",
        "footer": "No advice.",
        "earnings": "Results", "pre-market": "before the open", "post-market": "after the close",
        "based_on": "based on", "messages": "messages",
        "previous_bulletin": "previous bulletin", "new_here": "new",
        "attention": "Attention in our channels",
        "channels": "channels",
        "volume": "24-hour volume by theme",
        
        "columns": ["Name", "Price", "24 hours"],
        "editions": {"ochtend": "Morning brief", "middag": "Midday brief", "avond": "Evening brief"},
        "days": ["Today", "Tomorrow"],
        "weekdays": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        "months": ["January", "February", "March", "April", "May", "June", "July", "August",
                   "September", "October", "November", "December"],
    },
    # Layout and market data of the bulletin. No addresses are built in: a part
    # without its address is left out.
    "brief": {
        "domains": {
            "world": {"title": "World", "groups": ["world"]},
            "markets": {"title": "Markets", "groups": ["macro", "markets"]},
            "tech": {"title": "AI and tech", "groups": ["ai", "tech"]},
        },
        # The block with views from ``opinion`` groups follows this domain.
        "voices_after": "markets",
        "voices_title": "Voices",
        "voice_hours": 72,
        # A view or mood that assumes someone's gender is not printed.
        "pronouns": [r"\bhe\b", r"\bshe\b", r"\bhis\b", r"\bher\b", r"\bhim\b"],
        "decimal_comma": False,
        "prices_url": None,
        "prices_page": None,
        "prices_name": "prices",
        "mover_volume": 50_000_000,
        "themes_url": None,
        "themes_page": None,
        "themes_name": "themes",
        # Plain names for the themes of that source.
        "theme_names": {},
        "market_move": 0.05,
        "market_volume": 50_000,
        "market_candidates": 6,
        "skip_markets": [r"temperature", r"weather", r"box office", r"movie", r"tweets?\b",
                         r"posts? from", r"price of", r"above \$", r"below \$", r"up or down",
                         r"reach \$", r"hit \$", r"dip to", r"\bvs\.? "],
    },
    # What is coming: closures are entered by hand from the publisher's calendar.
    "agenda": {"closures": [], "words": {}, "pages": {}, "only": {},
               # Company results for the listed symbols, when a key is set.
               "earnings": {"url": None, "symbols": [], "name": "earnings calendar", "page": None}},
    # Story topics. A story gets the topic its message groups map to, else the one
    # whose keywords it mentions, else the first one; the editor and agents see it.
    "topics": {
        "world": {"name": "World", "keywords": ["election", "government", "minister", "military", "court"]},
        "tech": {"name": "Tech", "keywords": ["software", "chip", "model", "security", "release"]},
        "radar": {"name": "Radar", "keywords": []},
    },
    # Message group to topic; a group named like a topic maps to it by itself.
    "group_topics": {},
    "newsletter": {
        "extra_free_days": [],
        "points": 8,
        "candidates_per_domain": 22,
        "candidates_per_source": 6,
        # Fill those caps by turns between sources and across the period, instead of
        # by score. The morning layout always does.
        "balanced": False,
        # At most this many news points that name the same source.
        "points_per_source": 2,
        "story_chars": 500,
        # Newsletters offered to the editor, and how much of each.
        "letters": 15,
        "letters_per_source": 2,
        "letter_chars": 3000,
        # At most this many points about work and running a business. "work_groups"
        # are the source groups that are about it; "work_focus" tells the editor more.
        "work_points": 1,
        "work_groups": ["work"],
        "work_focus": "",
    },
    "now": {
        # Off: verdicts are only logged.
        "send": False,
        "daily_cap": 3,
        "quiet_from": "22:30",
        "quiet_to": "07:00",
        "work_from": "09:00",
        "work_to": "17:30",
        "cluster_minutes": 15,
        "cluster_channels": 3,
        "cluster_origins": 2,
        # This many independent origins count without an impact word.
        "strong_origins": 3,
        # A later cluster that names the same subject as an alert within these
        # hours is the same event. These words are too broad to be a subject.
        "follow_hours": 6,
        "broad_words": [
            "trump", "president", "china", "announce*", "report*", "say*", "market*",
            "price*", "stock*", "share*", "million", "billion", "first", "time", "since",
            "news", "today", "year*", "month*", "week*", "day*", "plan*", "source*",
            "update*", "amid", "official*", "bbg", "rtrs",
        ],
        # A trailing "*" matches any ending of the word. Grouped by kind of event.
        "impact_words": [
            # conflict and disaster
            "war", "attack*", "airstrike*", "strikes", "missile*", "invasion", "invade*",
            "nuclear", "ceasefire", "coup", "assassinat*", "explosion*", "earthquake*",
            "emergency",
            # death and departure of people in charge
            "dies", "died", "death of", "passing of", "passed away", "resign*",
            "steps down", "ousted", "arrested",
            # security
            "hack*", "breach*", "exploit*", "cyberattack*",
            # policy and prices
            "rate", "rates", "inflation", "cpi", "tariff*", "sanction*",
            # an institution in trouble
            "default*", "bankrupt*", "insolven*", "fraud", "restat*", "material weakness*",
            "bailout", "collapse*", "halt*", "crash*", "outage*",
        ],
        # Grave enough for fewer channels, when the headline itself says it.
        "severe_words": [
            "dies", "died", "passed away", "passing of", "assassinat*", "invasion", "invade*",
            "coup", "declares war", "nuclear strike*", "missile strike*", "hacked", "breach*",
            "cyberattack*", "bankrupt*", "earthquake*", "state of emergency",
        ],
        "severe_channels": 2,
        "severe_origins": 2,
        "crisis_words": [
            "invasion", "declares war", "nuclear strike", "missile strike",
            "systemic", "state of emergency",
        ],
        "platforms": [],
        "outage_services": [],
        "outage_minutes": 60,
        # Price shock: 15-minute candles from an API with a "candleSnapshot" request.
        "price_url": None,
        "price_symbols": {},
        "price_sigma": 5.0,
        "price_min_pct": 2.0,
    },
}


# Early, checkable signals. Off until sources with their addresses are configured;
# see docs/NEWS-HUB.md. Each template pair is (what happened, why it stands out).
DEFAULTS["alpha"] = {
    "enabled": False,
    "max_age_hours": 24,
    # Signals that were public for longer than this when first seen are only stored.
    "backlog_hours": 48,
    "brief_lines": 3,
    # Signals below this strength are not named in the newsletter (hard ones are).
    "brief_min_score": 2.5,
    "sources": {},
    # Jumps on the prediction markets that the sources block already follows.
    "jumps": {"enabled": False, "min_change": 0.10, "min_volume": 100_000},
    # "url" defaults to the price URL of the Now rules; shares carry a prefix there.
    "prices": {"url": None, "benchmark": None, "share_prefix": "xyz:", "share_benchmark": None},
    "texts": {
        "words": {"official": "official", "confirmed": "confirmed", "single": "one source",
                  "up": "up", "down": "down", "P": "bought", "S": "sold", "E": "swapped",
                  "BUY": "bought", "SELL": "sold",
                  "unknown": "unknown"},
        "items": {"1.01": "material agreement", "1.03": "bankruptcy or receivership",
                  "2.01": "acquisition or disposal", "4.02": "earlier accounts unreliable",
                  "5.02": "change of directors or officers"},
        "filing": ["{company} ({symbol}) filed a material event", "Reported: {items}"],
        "insider": ["{buyer} bought {amount} of {symbol}",
                    "Open-market purchase of {amount} by an insider, traded {traded}"],
        "cluster": ["{buyers} insiders bought {symbol}",
                    "{buyers} different buyers within 14 days, {amount} together"],
        "trades": ["{member} reported {count} trades, largest: {side} {symbol}",
                   "At least {amount}; reported {delay} days after the trade"],
        "report": ["{member} filed a transaction report",
                   "Filed {filed}; the document cannot be read automatically, delay unknown"],
        "hack": ["{name} lost {amount} in a hack", "Loss of {amount}, method: {technique}"],
        "supply": ["{coin} supply went {way} by {amount}",
                   "A one-day change above {limit} is rare for this coin"],
        "listing": ["New listing at {venue}: {title}", "First time on this venue's list"],
        "delisting": ["Removal at {venue}: {title}", "It will no longer be offered there"],
        "position": ["Large shift in speculative {market} positions",
                     "Net {change} contracts in a week (typical: {typical}), now {net}"],
        "bet": ["{amount} trade on: {title}", "{side} {outcome} at {price}"],
        "jump": ["Prediction market moved: {title}",
                 "{before} to {after} in 24 hours, {volume} traded"],
        "auction": ["Result of the {term} auction", "Yield {yield}, bid-to-cover {cover}"],
        "figure": ["{name} {period}: {value}", "Previous: {previous}"],
    },
}


def _merge(base: dict, override: dict) -> dict:
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        elif value is not None:
            base[key] = value
    return base


def settings(config: dict | None) -> dict:
    raw = (config or {}).get("hub") or {}
    result = _merge(deepcopy(DEFAULTS), raw)
    # A configured topic list replaces the example one instead of adding to it.
    if raw.get("topics"):
        result["topics"] = {
            key: {"name": key.title(), "keywords": [],
                  **(value or {})}
            for key, value in raw["topics"].items()
        }
    return result


def utcnow() -> datetime:
    """Naive UTC, the form every TIMESTAMP column in the database uses."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_local(value: datetime, hub: dict) -> datetime:
    return value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(hub["timezone"]))


def to_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def day_start(now: datetime, hub: dict) -> datetime:
    """Local midnight of ``now``, in naive UTC."""
    return to_utc(to_local(now, hub).replace(hour=0, minute=0, second=0, microsecond=0))


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * el) // 433
    month = (h + el - 7 * m + 90) // 25
    return date(year, month, (h + el - 7 * m + 33 * month + 19) % 32)


def is_free_day(day: date, extra: list | None = None) -> bool:
    """Weekend, Dutch public holiday or a configured extra day."""
    if day.weekday() >= 5 or day.isoformat() in {str(item) for item in extra or []}:
        return True
    easter = _easter(day.year)
    kings = date(day.year, 4, 27)
    if kings.weekday() == 6:
        kings = date(day.year, 4, 26)
    return day in {
        date(day.year, 1, 1), easter + timedelta(1), kings, date(day.year, 5, 5),
        easter + timedelta(39), easter + timedelta(50),
        date(day.year, 12, 25), date(day.year, 12, 26),
    }


def clock(text: str) -> tuple[int, int]:
    hour, minute = str(text).split(":")
    return int(hour), int(minute)
