"""Adapters for early, checkable signals.

Every address comes from the local configuration; this module only knows the
formats. An adapter gets its settings, its own remembered ``state`` (a dict it
may change), the current time and a fetch function, and returns ``signals`` and
``agenda`` entries. It never touches the database.

A signal is a fact with a source and a time, never an opinion: ``data`` holds the
numbers, the wording is rendered later from templates.
"""
from __future__ import annotations

import html
import io
import json
import logging
import re
import statistics
import time
import zipfile
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import pdftext
import sources

log = logging.getLogger("intel-pipeline.alpha")

EASTERN = ZoneInfo("America/New_York")
MATERIAL_ITEMS = ("1.01", "1.03", "2.01", "4.02", "5.02")


def signal(kind: str, key: str, data: dict, url: str | None, happened_at: datetime | None,
           *, certainty: str = "official", asset: str | None = None, score: float = 1.0,
           hard: bool = False, public_at: datetime | None = None) -> dict:
    """``public_at`` is when it became known, if that is not when it happened."""
    return {"public_at": public_at, "kind": kind, "key": f"{kind}:{key}", "data": data, "url": url,
            "happened_at": happened_at, "certainty": certainty, "asset": asset,
            "score": score, "hard": hard}


def money(value: float) -> str:
    for size, suffix in ((1e9, "bn"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= size * 0.9995:
            return f"${value / size:.1f}{suffix}"
    return f"${value:.0f}"


def _utc(local: datetime) -> datetime:
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return _utc(parsed) if parsed.tzinfo else parsed


def _epoch(seconds: float) -> datetime:
    return datetime(1970, 1, 1) + timedelta(seconds=seconds)


def _remember(state: dict, field: str, keys: list, keep: int = 4000) -> None:
    state[field] = (state.get(field, []) + keys)[-keep:]


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))]


# ─── SEC filings ───────────────────────────────────────────────────────────

def _sizes(spec: dict, state: dict, now: datetime, fetch) -> dict[str, list]:
    """CIK to [rank, symbol]; the official symbol list is ordered by company size."""
    watch = {str(t).upper() for t in spec.get("watch") or []}
    top = spec.get("top_companies", 500)
    if state.get("sizes_day") != now.date().isoformat():
        listing = json.loads(fetch(spec["companies_url"], contact=True))
        field = spec.get("symbol_field", "symbol")
        state["sizes"] = {}
        for rank, row in enumerate(listing.values()):
            if rank < top or row[field] in watch:  # only what can be reported
                state["sizes"].setdefault(str(row["cik_str"]), [rank, row[field]])
        state["sizes_day"] = now.date().isoformat()
    return state["sizes"]


def _entries(body: bytes) -> list[dict]:
    """Entries of the "latest filings" Atom page."""
    ns = {"a": "http://www.w3.org/2005/Atom"}
    found = []
    for node in ET.fromstring(body).findall("a:entry", ns):
        title = node.findtext("a:title", "", ns)
        link = node.find("a:link", ns)
        category = node.find("a:category", ns)
        number = re.search(r"accession-number=([\d-]+)", node.findtext("a:id", "", ns))
        cik = re.search(r"\((\d{10})\)", title)
        if link is None or category is None or not number or not cik:
            continue
        found.append({
            "form": category.get("term"), "url": link.get("href"), "number": number[1],
            "cik": str(int(cik[1])),
            "company": re.sub(r"^\S+ - (.*) \(\d{10}\).*$", r"\1", title),
            "summary": html.unescape(node.findtext("a:summary", "", ns)),
            "at": _iso(node.findtext("a:updated", "", ns)),
        })
    return found


def filings_8k(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Material events at large or watched companies."""
    sizes = _sizes(spec, state, now, fetch)
    seen = set(state.get("seen", []))
    signals = []
    for entry in _entries(fetch(spec["url"], contact=True)):
        if entry["number"] in seen or entry["form"] != "8-K":
            continue
        seen.add(entry["number"])
        _remember(state, "seen", [entry["number"]])
        _rank, symbol = sizes.get(entry["cik"], (None, None))
        items = [i for i in re.findall(r"Item (\d\.\d\d)", entry["summary"]) if i in MATERIAL_ITEMS]
        if not items or symbol is None:
            continue
        signals.append(signal(
            "filing", entry["number"],
            {"company": entry["company"], "symbol": symbol, "items": items}, entry["url"],
            entry["at"], asset=symbol, score=3 if {"1.03", "4.02"} & set(items) else 1.5,
        ))
    return {"signals": signals}


def parse_form4(document: str) -> dict | None:
    """Open-market purchases (code P) of one ownership filing."""
    match = re.search(r"<ownershipDocument>.*?</ownershipDocument>", document, re.DOTALL)
    if not match or "<!ENTITY" in match[0]:
        return None
    root = ET.fromstring(match[0])
    buys = []
    for row in root.findall("./nonDerivativeTable/nonDerivativeTransaction"):
        code = row.findtext("./transactionCoding/transactionCode")
        way = row.findtext("./transactionAmounts/transactionAcquiredDisposedCode/value")
        if code != "P" or way != "A":
            continue
        shares = float(row.findtext("./transactionAmounts/transactionShares/value") or 0)
        price = float(row.findtext("./transactionAmounts/transactionPricePerShare/value") or 0)
        buys.append((row.findtext("./transactionDate/value"), shares * price))
    if not buys:
        return None
    # The issuer block names its market symbol in a tag ending in "Symbol".
    issuer = root.find("./issuer")
    symbol = next(((c.text or "").strip().upper() for c in ([] if issuer is None else issuer)
                   if c.tag.endswith("Symbol")), "")
    owner = root.find("./reportingOwner/reportingOwnerId")
    return {
        "company": root.findtext("./issuer/issuerName"), "symbol": symbol,
        "buyer": owner.findtext("rptOwnerName"), "buyer_id": owner.findtext("rptOwnerCik"),
        "value": sum(value for _, value in buys),
        "traded": max(day for day, _ in buys if day)[:10],
    }


def parse_sales(document: str) -> dict | None:
    """Open-market sales (code S) of one ownership filing, and the filer's role."""
    match = re.search(r"<ownershipDocument>.*?</ownershipDocument>", document, re.DOTALL)
    if not match or "<!ENTITY" in match[0]:
        return None
    root = ET.fromstring(match[0])
    relation = root.find("./reportingOwner/reportingOwnerRelationship")
    role = ""
    if relation is not None:
        role = (relation.findtext("officerTitle") or "").strip()
        if not role and relation.findtext("isDirector") in ("1", "true"):
            role = "director"
        if not role and relation.findtext("isTenPercentOwner") in ("1", "true"):
            role = "10% owner"
    sales = []
    for row in root.findall("./nonDerivativeTable/nonDerivativeTransaction"):
        if (row.findtext("./transactionCoding/transactionCode") != "S"
                or row.findtext("./transactionAmounts/transactionAcquiredDisposedCode/value") != "D"):
            continue
        shares = float(row.findtext("./transactionAmounts/transactionShares/value") or 0)
        price = float(row.findtext("./transactionAmounts/transactionPricePerShare/value") or 0)
        sales.append((row.findtext("./transactionDate/value"), shares * price))
    issuer = root.find("./issuer")
    symbol = next(((c.text or "").strip().upper() for c in ([] if issuer is None else issuer)
                   if c.tag.endswith("Symbol")), "")
    return {
        "symbol": symbol, "role": role[:60],
        "seller": root.findtext("./reportingOwner/reportingOwnerId/rptOwnerName"),
        "value": sum(value for _, value in sales),
        "traded": max((day for day, _ in sales if day), default="")[:10],
        # The filing marks a trade under a pre-arranged plan.
        "planned": (root.findtext("./aff10b5One") or "") in ("1", "true"),
    }


def insider_buys(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Large purchases by insiders, and three or more buyers in one stock in 14 days."""
    seen = set(state.get("seen", []))
    todo = []
    for page in range(spec.get("pages", 4)):
        entries = _entries(fetch(f"{spec['url']}&start={page * 100}", contact=True))
        fresh = {e["number"]: e for e in entries
                 if e["form"] == "4" and e["number"] not in seen}
        todo += fresh.values()
        seen.update(fresh)
        if not fresh or len(entries) < 100:
            break
    horizon = (now - timedelta(days=14)).date().isoformat()
    book = [b for b in state.get("buys", []) if b["traded"] >= horizon]
    signals = []
    recent = (now - timedelta(days=3)).isoformat()
    sales = [s for s in state.get("sales", []) if s["filed"] >= recent]
    for entry in todo:
        try:
            text = fetch(entry["url"].replace("-index.htm", ".txt"), contact=True)
            filing = parse_form4(text.decode("latin-1"))
            sale = parse_sales(text.decode("latin-1"))
        except Exception:
            continue  # not marked as seen: tried again next round
        _remember(state, "seen", [entry["number"]])
        # Large sales are kept beside the signals; only the morning edition names one.
        if sale and sale["symbol"] and sale["value"] >= spec.get("large_sale", 1_000_000):
            sales.append({**sale, "url": entry["url"], "filed": entry["at"].isoformat()})
        if filing and sale:
            filing = {**filing, "role": sale["role"], "filed": entry["at"].isoformat()}
        if not filing or not filing["symbol"] or filing["value"] < spec.get("min_buy", 10_000):
            continue
        if filing["traded"] < horizon:
            continue
        book.append(filing)
        happened = datetime.fromisoformat(filing["traded"])
        data = {**filing, "amount": money(filing["value"])}
        buyers = {b["buyer_id"]: b for b in book if b["symbol"] == filing["symbol"]}
        if len(buyers) >= 3:
            total = sum(b["value"] for b in book if b["symbol"] == filing["symbol"])
            signals.append(signal(
                "cluster", f"{filing['symbol']}:{len(buyers)}",
                {**data, "buyers": len(buyers), "amount": money(total)}, entry["url"],
                happened, asset=filing["symbol"], public_at=entry["at"],
                score=4 if total >= spec.get("large_buy", 500_000) else 2,
            ))
        elif filing["value"] >= spec.get("large_buy", 500_000):
            signals.append(signal(
                "insider", entry["number"], data, entry["url"], happened,
                asset=filing["symbol"], score=3, public_at=entry["at"],
            ))
    state["buys"] = book
    state["sales"] = sales[-200:]
    return {"signals": signals}


# ─── Transaction reports of representatives ────────────────────────────────

_TRADE_RE = re.compile(
    r"\b([PSE])(?: \(partial\))?\s+(\d\d/\d\d/\d{4})\s*(\d\d/\d\d/\d{4})\s*\$([\d,]+)")


def parse_report(text: str) -> list[dict]:
    """Transactions of a text-based report; scanned reports give nothing."""
    text = re.sub(r"[^\S\n]+", " ", text.replace("\x00", ""))
    trades, start = [], 0
    for match in _TRADE_RE.finditer(text):
        symbol = re.findall(r"\(([A-Z][A-Z.]{0,5})\)", text[start:match.start()])
        start = match.end()
        trades.append({
            "side": match[1], "symbol": symbol[-1] if symbol else None,
            "traded": datetime.strptime(match[2], "%m/%d/%Y"),
            "low": int(match[4].replace(",", "")),
        })
    return trades


def _read_pdf(body: bytes) -> str:
    """Empty for a report that cannot be read; its link is still reported."""
    try:
        return pdftext.read(body)
    except ValueError as exc:
        log.warning("Report not read: %s", exc)
        return ""


def house_reports(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Newly filed transaction reports, always with the delay since the trade."""
    archive = zipfile.ZipFile(io.BytesIO(fetch(spec["index_url"])))
    name = next(n for n in archive.namelist() if n.lower().endswith(".txt"))
    if archive.getinfo(name).file_size > 20_000_000:
        raise ValueError("index too large")
    lines = archive.read(name).decode("utf-8-sig").splitlines()
    header = lines[0].split("\t")
    rows = [dict(zip(header, line.split("\t"))) for line in lines[1:]]
    seen = set(state.get("seen", []))
    horizon = now - timedelta(days=spec.get("first_days", 4))
    new = []
    for row in rows:
        if row.get("FilingType") != "P" or row["DocID"] in seen:
            continue
        filed = datetime.strptime(row["FilingDate"], "%m/%d/%Y")
        if filed >= horizon:
            new.append((filed, row))
        else:
            seen.add(row["DocID"])
            _remember(state, "seen", [row["DocID"]])
    signals = []
    for filed, row in sorted(new, key=lambda x: x[0], reverse=True)[: spec.get("max_reports", 25)]:
        url = spec["report_url"].format(doc=row["DocID"], year=row["Year"])
        try:
            trades = parse_report(_read_pdf(fetch(url)))
        except Exception:
            trades = []
        _remember(state, "seen", [row["DocID"]])
        member = f"{row['First']} {row['Last']} ({row['StateDst']})"
        data = {"member": member, "filed": filed.date().isoformat()}
        if not trades:
            signals.append(signal("report", row["DocID"], data, url, filed, score=0.5,
                                  public_at=filed))
            continue
        largest = max(trades, key=lambda t: t["low"])
        data.update({
            "count": len(trades),
            "buys": sum(t["side"] == "P" for t in trades),
            "sells": sum(t["side"] == "S" for t in trades),
            "symbol": largest["symbol"] or "?",
            "side": largest["side"],
            "amount": money(largest["low"]),
            "delay": (filed - largest["traded"]).days,
        })
        signals.append(signal(
            "trades", row["DocID"], data, url, largest["traded"], asset=largest["symbol"],
            score=2 if largest["low"] >= 100_000 else 1, public_at=filed,
        ))
    return {"signals": signals}


# ─── Hacks and stable money ────────────────────────────────────────────────

def hacks(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Newly listed hacks."""
    seen = set(state.get("seen", []))
    first = not seen
    signals = []
    for item in sorted(json.loads(fetch(spec["url"])), key=lambda x: x.get("date") or 0)[-200:]:
        key = f"{item.get('date')}:{item.get('name')}"
        amount = item.get("amount")
        if key in seen:
            continue
        happened = _epoch(item.get("date") or 0)
        if first and happened < now - timedelta(days=7):
            _remember(state, "seen", [key])
            continue
        if amount is None:
            continue  # asked again until the amount is known
        _remember(state, "seen", [key])
        if amount < spec.get("min_amount", 1_000_000):
            continue
        signals.append(signal(
            "hack", key, {"name": item["name"], "amount": money(amount),
                          "technique": item.get("technique") or "unknown"},
            item.get("source") or spec.get("page_url"), happened, certainty="single",
            asset=spec.get("asset"), score=4 if amount >= 100e6 else 2,
            hard=amount >= spec.get("hard_amount", 100e6),
            # Listed since the previous round, so only now public.
            public_at=None if first else now,
        ))
    return {"signals": signals}


def supply(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """A daily supply change that is rare for that coin, measured on its last year."""
    signals = []
    for coin in spec["coins"]:
        rows = json.loads(fetch(f"{spec['url']}?stablecoin={coin['id']}"))[-366:]
        values = [float(r["totalCirculatingUSD"]["peggedUSD"]) for r in rows]
        changes = [b - a for a, b in zip(values, values[1:])]
        if len(changes) < 90:
            continue
        latest = changes[-1]
        limit = max(_percentile([abs(c) for c in changes[:-1]], spec.get("share", 0.98)),
                    spec.get("min_change", 250e6))
        if abs(latest) < limit:
            continue
        day = _epoch(int(rows[-1]["date"]))
        signals.append(signal(
            "supply", f"{coin['name']}:{day.date()}",
            {"coin": coin["name"], "way": "up" if latest > 0 else "down",
             "amount": money(abs(latest)), "limit": money(limit)},
            spec.get("page_url"), day, certainty="single", asset=spec.get("asset"), score=2.5,
        ))
    return {"signals": signals}


# ─── Listings ──────────────────────────────────────────────────────────────

def _dig(value, path: str):
    for part in filter(None, path.split(".")):
        value = value[int(part)] if part.isdigit() else value[part]
    return value


def announcements(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """New listing and delisting notices from a venue's own JSON list."""
    include = re.compile(spec.get("include", r"\b(list|delist)"), re.IGNORECASE)
    exclude = re.compile(spec.get("exclude", r"$^"), re.IGNORECASE)
    seen = set(state.get("seen", []))
    signals = []
    for url in spec["urls"]:
        for item in _dig(json.loads(fetch(url)), spec["items"]):
            title, link = str(item[spec["title"]]).strip(), item[spec["link"]]
            if link in seen:
                continue
            seen.add(link)
            _remember(state, "seen", [link])
            at = _epoch(int(item[spec["time"]]) / 1000)
            if at < now - timedelta(days=2) or not include.search(title) or exclude.search(title):
                continue
            symbol = re.search(r"\b([A-Z0-9]{2,10}?)[/-]?(?:USDT|USDC|USD)\b|\(([A-Z0-9]{2,10})\)",
                               title)
            signals.append(signal(
                "delisting" if re.search("delist", title, re.IGNORECASE) else "listing", link,
                {"venue": spec["venue"], "title": title}, link, at,
                asset=(symbol[1] or symbol[2]) if symbol else None, score=1.5,
            ))
    return {"signals": signals}


def products(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Listings and removals seen as a difference with the previous product list."""
    items = json.loads(fetch(spec["url"]))
    live = {
        str(i[spec.get("id", "id")]): str(i.get(spec.get("base", "base_currency"), ""))
        for i in items
        if str(i.get("status", "online")) not in spec.get("gone", ["delisted"])
    }
    before = state.get("live")
    if before is not None and len(live) < len(before) * 0.8:
        raise ValueError("product list suddenly much shorter")
    state["live"] = live
    if before is None:
        return {"signals": []}
    known_before, known_now = set(before.values()), set(live.values())
    signals = []
    for kind, changed, names, others in (
            ("listing", set(live) - set(before), live, known_before),
            ("delisting", set(before) - set(live), before, known_now)):
        # A new currency pair of a known asset is no news.
        for base in sorted({names[i] for i in changed} - others):
            signals.append(signal(
                kind, f"{spec['venue']}:{base}:{now.date()}",
                {"venue": spec["venue"], "title": base}, spec.get("page_url"), now,
                asset=base, score=2,
            ))
    return {"signals": signals}


# ─── Positions and large trades ────────────────────────────────────────────

def positions(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Weekly shift of speculative net position that is rare in three years."""
    signals = []
    for market in spec["markets"]:
        rows = json.loads(fetch(
            f"{spec['url']}?cftc_contract_market_code={market['code']}"
            "&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=157"))
        nets = [int(r["noncomm_positions_long_all"]) - int(r["noncomm_positions_short_all"])
                for r in rows]
        changes = [a - b for a, b in zip(nets, nets[1:])]
        if len(changes) < 52:
            continue
        limit = _percentile([abs(c) for c in changes[1:]], spec.get("share", 0.95))
        day = _iso(rows[0]["report_date_as_yyyy_mm_dd"])
        before = state.setdefault("latest", {}).get(market["name"])
        state["latest"][market["name"]] = day.date().isoformat()
        if abs(changes[0]) < limit or day < now - timedelta(days=11):
            continue
        # A week that was not there last round is new; otherwise it came out on Friday.
        public = now if before and before != day.date().isoformat() else (
            day + timedelta(days=3, hours=20))
        signals.append(signal(
            "position", f"{market['name']}:{day.date()}",
            {"market": market["name"], "change": f"{changes[0]:+,}", "net": f"{nets[0]:+,}",
             "typical": f"{statistics.median(abs(c) for c in changes[1:]):,.0f}"},
            spec.get("page_url"), day, asset=market.get("asset"), score=2, public_at=public,
        ))
    return {"signals": signals}


def large_trades(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Very large cash trades; the caller keeps only markets it follows."""
    size = spec.get("min_cash", 100_000)
    rows = json.loads(fetch(f"{spec['url']}?limit=200&filter_type=CASH&filter_amount={size}"))["data"]
    since = max(state.get("since", 0), int((now - datetime(1970, 1, 1)).total_seconds()) - 86400)
    signals = []
    for row in rows:
        cash = float(row["size"]) * float(row["price"])
        if row["timestamp"] <= since or cash < size or not 0.05 <= float(row["price"]) <= 0.95:
            continue
        signals.append(signal(
            "bet", row["transaction_hash"],
            {"title": row["title"], "amount": money(cash), "side": row["side"],
             "outcome": row["outcome"], "price": f"{float(row['price']):.0%}",
             "slug": row["event_slug"]},
            spec["event_url"].format(slug=row["event_slug"]), _epoch(row["timestamp"]),
            score=min(3, cash / size),
        ))
    state["since"] = max([since] + [r["timestamp"] for r in rows])
    return {"signals": signals}


# ─── Agenda and results ────────────────────────────────────────────────────

def calendar_json(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Weekly calendar export with impact, forecast and previous value."""
    agenda = []
    for item in json.loads(fetch(spec["url"])):
        if item.get("impact") != "High" or item.get("country") not in ("USD", "EUR"):
            continue
        agenda.append({
            "key": f"cal:{item['country']}:{item['title']}:{item['date']}",
            "at": _iso(item["date"]), "title": f"{item['country']} {item['title']}",
            "forecast": item.get("forecast") or None, "previous": item.get("previous") or None,
        })
    return {"agenda": agenda}


def calendar_ics(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Release times from an agency's own calendar file."""
    text = fetch(spec["url"], contact=bool(spec.get("contact"))).decode("utf-8", "replace")
    wanted = re.compile(spec["include"], re.IGNORECASE)
    agenda = []
    for block in text.split("BEGIN:VEVENT")[1:]:
        start = re.search(r"DTSTART[^:]*:(\d{8}T\d{6})", block)
        title = re.search(r"SUMMARY:(.*)", block)
        if not start or not title or not wanted.search(title[1]):
            continue
        at = _utc(datetime.strptime(start[1], "%Y%m%dT%H%M%S").replace(tzinfo=EASTERN))
        if now - timedelta(days=1) <= at <= now + timedelta(days=30):
            name = title[1].strip()
            agenda.append({"key": f"ics:{name}:{start[1]}", "at": at, "title": name})
    return {"agenda": agenda}


def release_dates(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Release times published as {"name": {"release_dates": [...]}}."""
    data = json.loads(fetch(spec["url"]))
    agenda = []
    for name in spec["names"]:
        for value in data.get(name, {}).get("release_dates", []):
            at = _iso(value)
            if now - timedelta(days=1) <= at <= now + timedelta(days=30):
                agenda.append({"key": f"rel:{name}:{value}", "at": at, "title": name})
    return {"agenda": agenda}


def auctions(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """Coming debt auctions, and the result of notes and bonds."""
    def when(row: dict) -> datetime:
        clock = row.get("competitiveAuctionCloseTime") or "01:00 PM"
        day = row["competitiveAuctionCloseDate"][:10]
        local = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %I:%M %p")
        return _utc(local.replace(tzinfo=EASTERN))

    agenda, signals = [], []
    for row in json.loads(fetch(spec["upcoming_url"])):
        if row.get("securityType") not in ("Note", "Bond") or not row.get(
                "competitiveAuctionCloseDate"):
            continue
        agenda.append({
            "key": f"auction:{row['cusip']}:{row['competitiveAuctionCloseDate'][:10]}",
            "at": when(row),
            "title": f"Treasury auction {row['securityTerm']} {row['securityType']}"
                     + (f" ({money(float(row['offeringAmount']))})"
                        if row.get("offeringAmount") else ""),
        })
    for row in json.loads(fetch(spec["results_url"])):
        if row.get("securityType") not in ("Note", "Bond") or not row.get("bidToCoverRatio"):
            continue
        at = when(row)
        rate = row.get("highYield") or row.get("highDiscountMargin")
        if at < now - timedelta(days=2) or not rate:
            continue
        signals.append(signal(
            "auction", f"{row['cusip']}:{at.date()}",
            {"term": f"{row['securityTerm']} {row['securityType']}",
             "yield": f"{float(rate):.3f}%", "cover": f"{float(row['bidToCoverRatio']):.2f}"},
            spec.get("page_url"), at, score=1,
        ))
    return {"agenda": agenda, "signals": signals}


def figures(spec: dict, state: dict, now: datetime, fetch) -> dict:
    """A newly published value of an official statistics series."""
    signals = []
    known = state.setdefault("latest", {})
    for series in spec["series"]:
        payload = json.loads(fetch(f"{spec['url']}/{series['id']}"))
        rows = []
        for row in payload["Results"]["series"][0]["data"]:
            try:  # a month that was never published holds "-"
                rows.append({**row, "value": float(row["value"])})
            except ValueError:
                continue
        by_period = {(int(r["year"]), r["period"]): r["value"] for r in rows}
        period = f"{rows[0]['year']}-{rows[0]['period']}"

        def reading(i: int) -> float:
            row = rows[i]
            if series.get("show") == "yoy":
                year_ago = by_period[(int(row["year"]) - 1, row["period"])]
                return (row["value"] / year_ago - 1) * 100
            if series.get("show") == "change":
                return row["value"] - rows[i + 1]["value"]
            return row["value"]

        before, known[series["id"]] = known.get(series["id"]), period
        if before is None or before == period:
            continue
        unit = series.get("unit", "")
        signals.append(signal(
            "figure", f"{series['id']}:{period}",
            {"name": series["name"], "value": f"{reading(0):.1f}{unit}",
             "previous": f"{reading(1):.1f}{unit}",
             "period": f"{rows[0]['periodName']} {rows[0]['year']}"},
            series.get("page_url"), now, score=5,
        ))
        time.sleep(0.2)
    return {"signals": signals}


ADAPTERS = {
    "filings_8k": filings_8k, "insider_buys": insider_buys, "house_reports": house_reports,
    "hacks": hacks, "supply": supply, "announcements": announcements, "products": products,
    "positions": positions, "large_trades": large_trades, "calendar_json": calendar_json,
    "calendar_ics": calendar_ics, "release_dates": release_dates, "auctions": auctions,
    "figures": figures,
}


def http(client, contact_agent: str | None):
    """Fetch function for the adapters; a contact address goes only where asked."""
    def fetch(url: str, contact: bool = False) -> bytes:
        headers = {"User-Agent": sources.USER_AGENT}
        if contact:
            if not contact_agent:
                raise ValueError("SEC_CONTACT_EMAIL is not set")
            headers = {"User-Agent": contact_agent}
            time.sleep(0.25)  # far below the published limit of ten a second
        client.headers.update(headers)
        return sources.fetch_bytes(client, url, sources.POLYMARKET_MAX_BYTES)
    return fetch
