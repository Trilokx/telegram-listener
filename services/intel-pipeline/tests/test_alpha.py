"""Early signals: parsing, what is worth offering, wording and the measurement."""
import io
import json
from datetime import datetime, timedelta

import duckdb
import pypdf
import pytest
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import alpha
import alpha_sources
import newsletter
import pdftext
from schema import migrate

NOW = datetime(2026, 3, 4, 12, 0)  # a Wednesday; 13:00 in Amsterdam

CONFIG = {
    "hub": {
        "enabled": True,
        "alpha": {
            "enabled": True,
            "jumps": {"enabled": True},
            "sources": {"losses": {"adapter": "hacks", "enabled": True, "url": "u"},
                        "broken": {"adapter": "hacks", "enabled": True, "url": "bad"}},
            "prices": {"url": "p", "benchmark": "BASE", "share_benchmark": "xyz:INDEX"},
        },
    },
}


@pytest.fixture
def path(tmp_path):
    db = str(tmp_path / "alpha.duckdb")
    conn = duckdb.connect(db)
    migrate(conn)
    conn.close()
    return db


def factory(path):
    return lambda: duckdb.connect(path)


def serve(pages):
    def fetch(url, contact=False):
        return pages[url] if isinstance(pages[url], bytes) else json.dumps(pages[url]).encode()
    return fetch


def put(conn, *items, seen=NOW):
    alpha._store(conn, CONFIG, "test", {"signals": list(items)}, seen)


def hack(key, amount, **extra):
    return alpha_sources.signal(
        "hack", key, {"name": key, "amount": "$x", "technique": "unknown"}, "https://e.example",
        NOW, certainty="single", asset="BASE", score=amount, **extra)


FORM = """<SEC-DOCUMENT><XML><ownershipDocument>
<issuer><issuerName>Harbour Co</issuerName><issuerMarketSymbol>hbr</issuerMarketSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerCik>{cik}</rptOwnerCik>
<rptOwnerName>Buyer {cik}</rptOwnerName></reportingOwnerId></reportingOwner>
<nonDerivativeTable>
<nonDerivativeTransaction><transactionDate><value>2026-03-02</value></transactionDate>
<transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares>
<transactionPricePerShare><value>50</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
</transactionAmounts></nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument></XML></SEC-DOCUMENT>"""


def atom(*rows):
    entries = "".join(
        f"""<entry><title>{form} - Harbour Co (0000000007) (Issuer)</title>
        <link rel="alternate" href="https://e.example/{number}-index.htm"/>
        <summary type="html">{summary}</summary><updated>2026-03-04T06:00:00-05:00</updated>
        <category term="{form}"/><id>urn:x:accession-number={number}</id></entry>"""
        for form, number, summary in rows)
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


def test_three_different_buyers_make_a_cluster_and_only_open_market_buys_count():
    assert alpha_sources.parse_form4(FORM.format(cik=1, code="A")) is None
    pages = {"f&start=0": atom(*[("4", f"0-{n}", "") for n in range(1, 5)],
                               ("485B", "0-9", ""))}
    for n, code in enumerate("PPPA", 1):
        pages[f"https://e.example/0-{n}.txt"] = FORM.format(cik=n, code=code).encode()
    state = {}
    found = alpha_sources.insider_buys({"url": "f"}, state, NOW, serve(pages))["signals"]
    assert [(s["kind"], s["data"]["buyers"], s["asset"]) for s in found] == [("cluster", 3, "HBR")]
    assert alpha_sources.insider_buys({"url": "f"}, state, NOW, serve(pages))["signals"] == []


def test_filings_need_a_material_item_and_a_large_or_watched_company():
    companies = {"0": {"cik_str": 7, "symbol": "HBR", "title": "Harbour Co"}}
    pages = {"c": companies, "f": atom(("8-K", "1-1", "Item 8.01: Other"),
                                       ("8-K", "1-2", "Item 4.02: Non-Reliance"))}
    spec = {"url": "f", "companies_url": "c"}
    found = alpha_sources.filings_8k(spec, {}, NOW, serve(pages))["signals"]
    assert [s["data"]["items"] for s in found] == [["4.02"]]
    assert alpha_sources.filings_8k({**spec, "top_companies": 0}, {}, NOW,
                                    serve(pages))["signals"] == []


def test_transaction_report_gives_the_delay_between_trade_and_filing():
    text = ("SP Example Corp. - Common Stock\n(EXC) [ST]\nP 01/05/2026 02/01/2026 "
            "$100,001 -\n$250,000\nOther (OTH) [ST] S (partial) 02/10/202602/11/2026$1,001 -")
    trades = alpha_sources.parse_report(text)
    assert [(t["side"], t["symbol"], t["low"]) for t in trades] == [
        ("P", "EXC", 100001), ("S", "OTH", 1001)]
    assert (datetime(2026, 3, 1) - trades[0]["traded"]).days == 55
    assert alpha_sources.parse_report("") == []


def test_only_new_and_large_enough_hacks_are_signals():
    old, new = int(datetime(2025, 1, 1).timestamp()), int(datetime(2026, 3, 3).timestamp())
    rows = [{"date": old, "name": "Old", "amount": 5e8}, {"date": new, "name": "Big", "amount": 2e8},
            {"date": new, "name": "Small", "amount": 2e4}, {"date": new, "name": "Open",
                                                            "amount": None}]
    state = {}
    found = alpha_sources.hacks({"url": "u"}, state, NOW, serve({"u": rows}))["signals"]
    assert [(s["data"]["name"], s["hard"]) for s in found] == [("Big", True)]
    rows[-1]["amount"] = 3e6
    again = alpha_sources.hacks({"url": "u"}, state, NOW, serve({"u": rows}))["signals"]
    assert [s["data"]["name"] for s in again] == ["Open"]


def test_product_list_difference_ignores_new_pairs_of_known_assets():
    spec = {"url": "u", "venue": "Venue"}
    rows = [{"id": f"A{n}-USD", "base_currency": f"A{n}", "status": "online"} for n in range(10)]
    state = {}
    assert alpha_sources.products(spec, state, NOW, serve({"u": rows}))["signals"] == []
    rows = rows[1:] + [{"id": "NEW-USD", "base_currency": "NEW"},
                       {"id": "A1-EUR", "base_currency": "A1"}]
    found = alpha_sources.products(spec, state, NOW, serve({"u": rows}))["signals"]
    assert [(s["kind"], s["data"]["title"]) for s in found] == [("listing", "NEW"),
                                                                ("delisting", "A0")]
    with pytest.raises(ValueError):
        alpha_sources.products(spec, state, NOW, serve({"u": rows[:2]}))


def test_position_shift_must_be_rare_for_that_market():
    def rows(latest):
        nets = [latest] + [(n % 2) * 100 for n in range(120)]
        return [{"noncomm_positions_long_all": str(net), "noncomm_positions_short_all": "0",
                 "report_date_as_yyyy_mm_dd": "2026-02-24T00:00:00.000"} for net in nets]
    spec = {"url": "u", "markets": [{"code": "1", "name": "Index"}]}
    url = "u?cftc_contract_market_code=1&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=157"
    assert alpha_sources.positions(spec, {}, NOW, serve({url: rows(50)}))["signals"] == []
    found = alpha_sources.positions(spec, {}, NOW, serve({url: rows(5000)}))["signals"]
    assert found[0]["data"]["change"] == "+5,000"


def test_calendar_keeps_high_impact_and_auction_gives_agenda_and_result():
    calendar = [{"title": "CPI y/y", "country": "USD", "impact": "High", "forecast": "3.6%",
                 "previous": "3.7%", "date": "2026-03-04T08:30:00-05:00"},
                {"title": "Minor", "country": "USD", "impact": "Low", "date": "x"}]
    agenda = alpha_sources.calendar_json({"url": "u"}, {}, NOW, serve({"u": calendar}))["agenda"]
    assert [(a["at"], a["forecast"]) for a in agenda] == [(datetime(2026, 3, 4, 13, 30), "3.6%")]
    row = {"securityType": "Note", "securityTerm": "10-Year", "cusip": "C1",
           "competitiveAuctionCloseDate": "2026-03-04T00:00:00",
           "competitiveAuctionCloseTime": "01:00 PM", "offeringAmount": "39000000000"}
    pages = {"a": [row], "b": [{**row, "highYield": "4.1", "bidToCoverRatio": "2.5"}]}
    found = alpha_sources.auctions({"upcoming_url": "a", "results_url": "b"}, {}, NOW, serve(pages))
    assert found["agenda"][0]["title"] == "Treasury auction 10-Year Note ($39.0bn)"
    assert found["signals"][0]["data"]["cover"] == "2.50"


def test_a_failing_source_does_not_stop_the_others(path, monkeypatch):
    def adapter(spec, state, now, fetch):
        if spec["url"] == "bad":
            raise ValueError("nope")
        return {"signals": [hack("a", 2e6)]}
    monkeypatch.setitem(alpha_sources.ADAPTERS, "hacks", adapter)
    for minutes in (0, 120, 480):
        report = alpha.collect(factory(path), CONFIG, NOW + timedelta(minutes=minutes), force=True)
    assert report["broken"]["error"] == "nope" and report["losses"]["stored"] == 0
    conn = duckdb.connect(path)
    assert conn.execute("SELECT count(*) FROM alpha_signals").fetchone()[0] == 1
    assert alpha.broken(conn, CONFIG) == [{"name": "broken", "error": "nope"}]


def test_morning_brief_shows_agenda_and_only_signals_that_matter(path):
    conn = duckdb.connect(path)
    assert alpha.brief(conn, CONFIG, NOW - timedelta(days=1), NOW) == []
    alpha._store(conn, CONFIG, "cal", {"agenda": [{
        "key": "k", "at": datetime(2026, 3, 4, 13, 30), "title": "USD CPI", "forecast": "3.6%",
        "previous": "3.7%"}]}, NOW)
    put(conn, hack("one", 5), hack("two", 4), alpha_sources.signal(
        "auction", "x", {"term": "10-Year Note", "yield": "4%", "cover": "2"}, None, NOW))
    lines = alpha.brief(conn, CONFIG, NOW - timedelta(days=1), NOW)
    assert "14:30 USD CPI (forecast 3.6%, previous 3.7%)" in lines
    # One per kind, and a signal below the threshold stays in the database only.
    assert [line for line in lines if line.startswith("•") and "one lost" in line]
    assert sum(line.startswith("•") for line in lines) == 1
    body = newsletter.compose(conn, CONFIG, [], NOW)
    assert "one lost $x in a hack" in body


def test_hard_signal_reaches_the_now_shadow_log_once(path):
    conn = duckdb.connect(path)
    put(conn, hack("Harbour Bank", 9, hard=True), hack("small", 1))
    alpha.judge_hard(conn, CONFIG, NOW)
    alpha.judge_hard(conn, CONFIG, NOW + timedelta(minutes=2))
    rows = conn.execute("SELECT rule, decision FROM alert_log WHERE decision = 'would_alert'")
    assert rows.fetchall() == [("d", "would_alert")]


def test_price_is_measured_later_and_no_verdict_below_twenty(path):
    conn = duckdb.connect(path)
    put(conn, *[hack(f"h{n}", n) for n in range(19)])
    share = alpha_sources.signal("filing", "s", {"company": "C", "symbol": "HBR", "items": []},
                                 None, NOW, asset="HBR")
    put(conn, share)
    conn.close()
    asked = set()

    def price(_client, _url, symbol, at):
        asked.add(symbol)
        move = {"BASE": 0.10, "xyz:HBR": 0.05, "xyz:INDEX": 0.0}[symbol]
        return 100 * (1 + move) if at > NOW else 100.0

    assert alpha.measure(factory(path), CONFIG, NOW, price) == 20
    assert alpha.measure(factory(path), CONFIG, NOW + timedelta(hours=25), price) == 40
    assert asked == {"BASE", "xyz:HBR", "xyz:INDEX"}
    conn = duckdb.connect(path)
    table = {(r["kind"], r["horizon"]): r for r in alpha.review(conn)}
    assert table[("hack", "24h")] == {"kind": "hack", "horizon": "24h", "count": 19}
    put(conn, hack("h19", 1))
    conn.close()
    alpha.measure(factory(path), CONFIG, NOW, price)
    alpha.measure(factory(path), CONFIG, NOW + timedelta(hours=25), price)
    conn = duckdb.connect(path)
    row = {(r["kind"], r["horizon"]): r for r in alpha.review(conn)}[("hack", "24h")]
    assert (row["count"], row["median"], row["excess"]) == (20, 10.0, 0.0)


def test_jumps_need_volume_and_large_trades_need_a_followed_market(path):
    conn = duckdb.connect(path)
    for event, volume, low in (("big", 5e5, False), ("thin", 1e3, False), ("sport", 9e5, True)):
        conn.execute("INSERT INTO polymarket_events VALUES (?, ?, '', ?, 0.8, 0.2, ?, ?, ?, NULL)",
                     (event, event, volume, low, f"https://e.example/event/{event}", NOW))
    assert [j["data"]["title"] for j in alpha.market_jumps(conn, CONFIG, NOW)] == ["big"]
    bets = [{"kind": "bet", "data": {"slug": slug}} for slug in ("big", "sport", "other")]
    assert [b["data"]["slug"] for b in alpha._followed(conn, CONFIG, bets)] == ["big"]


def test_old_signals_are_only_stored_unless_they_just_became_public(path):
    old = NOW - timedelta(days=20)

    def bet(key, happened, **extra):
        return alpha_sources.signal(
            "hack", key, {"name": key, "amount": "$x", "technique": "unknown"}, None, happened,
            certainty="single", asset="BASE", score=5, **extra)

    conn = duckdb.connect(path)
    put(conn, bet("stale", old, hard=True), bet("filed", old, public_at=NOW - timedelta(hours=3)),
        bet("day", (NOW - timedelta(days=2)).replace(hour=0, minute=0)))
    rows = dict(conn.execute("SELECT key, backlog FROM alpha_signals").fetchall())
    assert rows == {"hack:stale": True, "hack:filed": False, "hack:day": False}
    alpha.judge_hard(conn, CONFIG, NOW)
    assert conn.execute("SELECT count(*) FROM alert_log").fetchone()[0] == 0
    brief = " ".join(alpha.brief(conn, CONFIG, NOW - timedelta(days=1), NOW))
    assert "stale" not in brief


def _pdf(pages: int, text: str = "") -> bytes:
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        page = writer.add_blank_page(width=300, height=300)
        if text:
            font = writer._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica")}))
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode())
            page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_report_is_read_within_size_page_and_time_limits(monkeypatch):
    assert "P 01/02/2026" in pdftext.read(_pdf(1, "P 01/02/2026 01/05/2026 $1,001"))
    with pytest.raises(ValueError, match="pages"):
        pdftext.read(_pdf(pdftext.MAX_PAGES + 1))
    with pytest.raises(ValueError):
        pdftext.read(b"not a pdf")
    monkeypatch.setattr(pdftext, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="larger"):
        pdftext.read(_pdf(1))
    assert alpha_sources._read_pdf(_pdf(1)) == ""
    monkeypatch.setattr(pdftext, "MAX_BYTES", 5_000_000)
    monkeypatch.setattr(pdftext, "MAX_SECONDS", 0.001)
    with pytest.raises(ValueError, match="seconds"):
        pdftext.read(_pdf(1))
