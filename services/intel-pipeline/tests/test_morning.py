"""The fixed morning layout: figures from code, checked wording, one delivery."""
import copy
import importlib.util
import io
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import alpha_sources
import bot
import duckdb
import hubconfig
import morning
import newsletter
import pytest
from schema import migrate

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 24, 6, 30)  # 07:30 in Amsterdam
CONFIG = {
    "groups": {"views": {"opinion": True, "channels": [
        {"channel_id": -100, "name": "one"}, {"channel_id": -101, "name": "two"}]}},
    "hub": {
        "enabled": True,
        "brief": {
            "domains": {"world": {"title": "World", "groups": []},
                        "markets": {"title": "Markets", "groups": []},
                        "assets": {"title": "Assets", "groups": [], "prices": True},
                        "tech": {"title": "Tech", "groups": []}},
            "prices_url": "https://prices.example.org/info", "decimal_comma": True,
        },
        "morning": {"enabled": True, "order": ["world", "markets", "tech", "assets"],
                    "room": {"tech": 4}},
    },
}


def news(i, text, url=None):
    return {"id": str(i), "domain": "world", "link": url or f"https://example-news.org/{i}",
            "name": "Example News", "text": text, "full": text}


def job(**changes):
    found = {
        "day": "2026-12-24-ochtend", "dateline": "Thursday 24 December 2026 · 07:30 CET",
        "news": [news(1, "Harbour bridge closed after 3 ships collided"),
                 {**news(2, "Central bank keeps its rate"), "domain": "markets"},
                 {**news(3, "A new open model is out"), "domain": "tech"}],
        "required": ["world"], "builder_section": "tech", "trusted": ["example-lab.org"],
        "markets": [{"id": "p1", "question": "Will the bridge reopen in January?",
                     "shown": "until 31 December 80% (+6) · until 31 January 40%",
                     "url": "https://polymarket.com/event/bridge"}],
        "voices": {"count": 3, "high": False, "messages": [
            {"id": "v1", "person": "Desk A", "text": "I bought 2 lots",
             "link": "https://t.me/example/5"}]},
        "insider": None,
        "watch": [{"n": 1, "day": "Today", "text": "19:00 · NYSE closes early", "url": None,
                   "name": None}],
        "figures": {"macro": ["Index*         100  +1,0%"], "perp_note": True,
                    "assets": ["AAA      10  +2,0%"], "rotation": "alpha +3,0%"},
    }
    found.update(changes)
    return found


def written(**changes):
    found = {
        "desk": [{"text": "A calm day with a short session.", "refs": ["a1"]}],
        "bullets": [
            {"section": "world", "id": "1", "title": "Bridge", "text": "3 ships collided & it shut."},
            {"section": "markets", "id": "2", "title": "Rates", "text": "The rate stays."},
            {"section": "tech", "id": "3", "title": "Model", "text": "A new <open> model."},
        ],
        "polymarket": [{"section": "world", "id": "p1", "label": "Bridge reopens in January",
                        "meaning": "A quick repair is priced in a little more."}],
        "voices": {"summary": "Buying is the theme.",
                   "positions": [{"id": "v1", "text": "One trader bought 2 lots."}]},
        "watch": [{"n": 1, "note": "Volume is thin."}],
        "followup": {"id": "1", "text": "Watch for the harbour statement."},
    }
    found.update(changes)
    return found


def test_layout_is_sound_and_model_text_is_escaped():
    text, used = morning.compose(job(), written(), CONFIG)
    assert morning.check_html(text) == []
    assert "&lt;open&gt;" in text and "&amp; it shut" in text
    assert "<pre>Index*         100  +1,0%</pre>" in text
    assert "until 31 January 40%, 24h." in text
    assert "(<a href=\"https://example-news.org/1\">Example News</a>)." in text
    assert "it shut (" in text  # no period before the source
    assert "quiet · 3 messages" in text and "Buying is the theme" not in text
    assert 'One trader bought 2 lots (<a href="https://t.me/example/5">reported by Desk A</a>).' in text
    # The desk read speaks of the short day, so the agenda does not repeat the remark.
    assert "<b>19:00</b> — NYSE closes early" in text and "Volume is thin" not in text
    assert text.index("World") < text.index("Markets") < text.index("Tech") < text.index("Assets")
    assert [s["id"] for s in used] == ["1", "2", "3"]


def test_a_number_the_source_does_not_hold_is_refused():
    draft = written()
    draft["bullets"][0]["text"] = "4 ships collided."
    draft["voices"]["positions"][0]["text"] = "Somebody bought 7 lots."
    text, _ = morning.compose(job(), draft, CONFIG)
    assert "4 ships" not in text and "7 lots" not in text
    # The world keeps a point: the source's own headline.
    assert "Harbour bridge closed after 3 ships collided (" in text
    with pytest.raises(ValueError, match="three sound points"):
        morning.compose(job(required=[]), draft, CONFIG)
    with pytest.raises(ValueError, match="desk"):
        morning.compose(job(), written(desk=[{"text": "Stocks rose 12% overnight.",
                                              "refs": ["1"]}]), CONFIG)


def test_a_missing_figure_drops_its_line_and_nothing_else():
    text, _ = morning.compose(job(figures={"macro": [], "perp_note": False, "assets": [],
                                           "rotation": ""}), written(), CONFIG)
    assert "<pre>" not in text and "Markets" in text


def test_the_label_counts_messages_and_a_signal_needs_agreement():
    flow = {"summary": "Longs build.", "positions": [{"id": "v1", "text": "Two agree."}]}
    voices = {**job()["voices"], "count": 9, "high": True}
    text, _ = morning.compose(job(voices=voices), written(voices=flow), CONFIG)
    assert "busy · 9 messages" in text and "Longs build." in text
    assert "<blockquote expandable>Two agree" in text
    text, _ = morning.compose(job(voices={**voices, "high": False}), written(voices=flow), CONFIG)
    assert "busy ·" in text and "Longs build" not in text and "Two agree" in text
    text, _ = morning.compose(job(voices={**voices, "count": 7}), written(voices=flow), CONFIG)
    assert "quiet ·" in text and "<blockquote expandable>" not in text


def test_too_long_drops_whole_items():
    stories_ = [news(i, "A long story") for i in range(1, 11)]
    sections_ = ["world"] * 2 + ["markets"] * 2 + ["tech"] * 4 + ["assets"] * 2
    draft = written(bullets=[
        {"section": s, "id": str(i), "title": "Title " * 14, "text": "word " * 50,
         "builder": i == 8} for i, s in enumerate(sections_, 1)], polymarket=[], followup={})
    text, used = morning.compose(job(news=stories_), draft, CONFIG)
    assert morning.size(text) <= morning.MAX_SIZE and 4 <= len(used) < 10
    assert morning.check_html(text) == []
    # The one thing a builder can use leads its section and survives the trimming.
    assert "8" in [s["id"] for s in used]
    assert [s["id"] for s in used if s["id"] in ("5", "6", "7", "8")][0] == "8"


def test_the_market_source_is_named_once_and_is_the_link():
    text, _ = morning.compose(job(), written(), CONFIG)
    assert ('<b><a href="https://polymarket.com/event/bridge">Polymarket</a>:</b> '
            "Bridge reopens in January") in text
    assert text.count("Polymarket") == 1


def test_the_builder_section_holds_two_builder_points_and_one_other():
    config = copy.deepcopy(CONFIG)
    config["hub"]["morning"]["room"] = {"tech": 3}
    stories_ = [{**news(i, "A release"), "domain": "tech"} for i in range(4, 9)]
    draft = written()
    draft["bullets"] = draft["bullets"][:2] + [
        {"section": "tech", "id": str(i), "title": "Point", "text": "Out now.",
         "builder": i in (6, 7, 8)} for i in range(4, 9)]
    _, used = morning.compose(job(news=[*job()["news"], *stories_]), draft, config)
    assert [s["id"] for s in used if s["id"] not in ("1", "2")] == ["6", "7", "4"]
    # Without a second builder point the place stays empty.
    for item in draft["bullets"]:
        item["builder"] = item["id"] == "6"
    _, used = morning.compose(job(news=[*job()["news"], *stories_]), draft, config)
    assert [s["id"] for s in used if s["id"] not in ("1", "2")] == ["6", "4"]


def test_a_shared_trader_source_is_named_once():
    voices = job()["voices"]
    second = {**voices["messages"][0], "id": "v2", "link": "https://t.me/example/6"}
    voices = {**voices, "messages": [voices["messages"][0], second]}
    flow = {"summary": "", "positions": [{"id": "v1", "text": "First bought 2 lots."},
                                         {"id": "v2", "text": "Second sold."}]}
    text, _ = morning.compose(job(voices=voices), written(voices=flow), CONFIG)
    assert "Via Desk A: First bought 2 lots" in text and text.count("Desk A") == 1
    assert 'href="https://t.me/example/5">post</a>' in text
    assert 'href="https://t.me/example/6">post</a>' in text
    voices["messages"][1] = {**second, "person": "Desk B"}
    text, _ = morning.compose(job(voices=voices), written(voices=flow), CONFIG)
    assert "Via " not in text and "reported by Desk B" in text


def test_asset_prices_carry_a_dollar_sign_in_line():
    config = copy.deepcopy(CONFIG)
    config["hub"]["morning"]["assets"] = ["AAA", "BBB"]

    def fetch(url, body=None):
        day = {"prevDayPx": "100", "dayNtlVlm": "5"}
        return {"universe": [{"name": "AAA"}, {"name": "BBB"}]}, [
            {**day, "markPx": "48288"}, {**day, "markPx": "60.5"}]

    lines = morning.figures(config, NOW, fetch)["assets"]
    assert "$48.288" in lines[0] and "$60,50" in lines[1]
    assert lines[0].index("48.288") + 6 == lines[1].index("60,50") + 5


def test_a_trader_view_needs_a_link_and_goes_first_when_space_runs_short():
    voices = job()["voices"]
    voices["messages"].append({"id": "v2", "person": "Desk B", "text": "Rates drive this.",
                               "link": "https://t.me/example/7"})
    flow = {**written()["voices"], "take": {"id": "v2", "text": "Rates lead the market."}}
    text, _ = morning.compose(job(voices=voices), written(voices=flow), CONFIG)
    assert '<b>View Desk B:</b> Rates lead the market (<a href="https://t.me/example/7">' in text
    voices["messages"][1]["link"] = None
    assert "View Desk B" not in morning.compose(job(voices=voices), written(voices=flow), CONFIG)[0]
    voices["messages"][1]["link"] = "https://t.me/example/7"
    stories_ = [{**news(i, "A long story"), "domain": d} for i, d in
                enumerate(["world", "world", "markets", "markets", "tech", "tech", "tech"], 1)]
    draft = written(voices=flow, bullets=[
        {"section": n["domain"], "id": n["id"], "title": "Title " * 15, "text": "word " * 52,
         "builder": n["id"] in ("5", "6")} for n in stories_])
    config = copy.deepcopy(CONFIG)
    config["hub"]["morning"]["room"] = {"tech": 3}
    text, used = morning.compose(job(news=stories_, voices=voices), draft, config)
    assert morning.size(text) <= morning.MAX_SIZE and "View Desk B" not in text
    assert {"5", "6", "7"} <= {s["id"] for s in used}


def test_an_original_source_is_searched_before_the_posts():
    edit = script("morning_edit")
    asked = []

    class Fake:
        def search(self, query, on_x=True):
            asked.append((query, on_x))
            return [{"url": "https://example-lab.org/m", "text": "card"}] if not on_x else []

        def page(self, url):
            return "Model card"

    found = job(news=[{**news(1, "A model is out"), "link": None}])
    extra = edit.gather(found, {"queries": ["a", "b"], "pages": [],
                                "sources": [{"id": "1", "query": "card"}]}, Fake())
    assert asked[0] == ("card", False) and extra[0]["primary"] and "1" in edit.usable(found, extra)


def test_a_bulletin_far_too_long_keeps_the_world_and_the_builder_point():
    stories_ = [news(i, "A long story") for i in range(1, 11)]
    for i, section in enumerate(["world"] * 2 + ["markets"] * 2 + ["tech"] * 4 + ["assets"] * 2):
        stories_[i]["domain"] = section
    long = "word " * 52
    draft = written(
        desk=[{"text": "A calm day. " + long, "refs": ["a1"]}],
        bullets=[{"section": n["domain"], "id": n["id"], "title": "Title " * 15, "text": long,
                  "builder": n["id"] == "7"} for n in stories_],
        polymarket=[{"section": "world", "id": "p1", "label": "Bridge " * 11,
                     "meaning": "repair " * 22}],
        voices={"summary": "", "positions": [{"id": "v1", "text": "bought " * 28}]},
        followup={"id": "1", "text": "statement " * 16})
    watch = [{"n": i, "day": "Today", "text": "agenda " * 20, "url": None, "name": None}
             for i in range(1, 6)]
    text, used = morning.compose(job(news=stories_, watch=watch), draft, CONFIG)
    assert morning.size(text) <= morning.MAX_SIZE and morning.check_html(text) == []
    assert {"1", "7"} <= {s["id"] for s in used}


@pytest.mark.parametrize("text", [
    "a < b", "x & y", "<br>", "<b><i>x</b></i>", "<b>x", "<pre><b>x</b></pre>",
    "<blockquote><blockquote>x</blockquote></blockquote>", '<a href="javascript:x">y</a>',
    '<a href="https://example.org">example.org</a>', "**bold**", "x" * 3901,
])
def test_unsound_text_is_refused(text):
    assert morning.check_html(text)


def test_source_names_are_never_bare_domains():
    assert morning.source_name("https://www.aljazeera.com/a") == "Al Jazeera"
    assert morning.source_name("https://some-paper.co.uk/a") == "Some Paper"
    assert morning.source_name("https://x.com/someone/status/1") == "X @someone"
    assert morning.source_name("https://t.me/c/1/2", "🚨 News | Example.io") == "Example"


def test_market_days_and_hours_in_amsterdam():
    hub = hubconfig.settings(CONFIG)
    assert morning.nyse_day(date(2026, 12, 24)) == "early"
    assert morning.nyse_day(date(2026, 12, 25)) == "closed"
    assert morning.nyse_day(date(2026, 4, 3)) == "closed"      # Good Friday
    assert morning.nyse_day(date(2027, 12, 24)) == "closed"    # Christmas on a Saturday
    assert morning.nyse_day(date(2027, 12, 31)) == "open"      # New Year on a Saturday
    labels = morning.LABELS
    assert morning.session_line(date(2026, 12, 24), hub, labels).startswith("19:00")
    assert morning.session_line(date(2026, 12, 23), hub, labels).startswith("15:30")
    # The clocks change on different dates in the two cities.
    assert morning.session_line(date(2026, 3, 10), hub, labels).startswith("14:30")


def test_markets_need_three_points_and_liquidity(tmp_path):
    conn = duckdb.connect(str(tmp_path / "m.duckdb"))
    migrate(conn)
    for i, (change, volume, price) in enumerate(
            [(0.03, 90_000, 0.50), (0.029, 90_000, 0.50), (0.20, 10_000, 0.50),
             (0.20, 90_000, 0.99)]):
        conn.execute(
            "INSERT INTO polymarket_events (event_id, title, category, volume24h, price, "
            "change24h, low_priority, url, updated_at, question) VALUES "
            "(?, ?, '', ?, ?, ?, false, 'https://polymarket.com/event/a', ?, ?)",
            (str(i), "t", volume, price, change, NOW, f"q{i}"))
    assert [m["question"] for m in morning.moved_markets(conn, CONFIG, NOW)] == ["q0"]


def test_old_yields_and_dead_markets_are_left_out():
    config = copy.deepcopy(CONFIG)
    config["hub"]["morning"].update(
        perps={"dex": "d", "symbols": {"AAA": "Index", "DEAD": "Gone"}},
        yield_url="https://example.org/{month}", assets=["AAA"])

    def fetch(url, body=None):
        prefix = "d:" if body.get("dex") else ""
        universe = [{"name": prefix + "AAA"}, {"name": prefix + "DEAD"}]
        live = {"prevDayPx": "100", "markPx": "101", "dayNtlVlm": "5"}
        return {"universe": universe}, [live, {**live, "dayNtlVlm": "0"}]

    def feed(day):
        return lambda url: (
            '<feed xmlns:m="urn:m" xmlns:d="urn:d"><entry><m:properties>'
            f"<d:NEW_DATE>{day}T00:00:00</d:NEW_DATE><d:BC_10YEAR>4.5</d:BC_10YEAR>"
            "</m:properties></entry></feed>")

    found = morning.figures(config, NOW, fetch, feed("2026-12-23"))
    assert len(found["macro"]) == 2 and "4,50%" in found["macro"][1]
    assert "Gone" not in " ".join(found["macro"]) and found["perp_note"]
    assert len(morning.figures(config, NOW, fetch, feed("2026-12-01"))["macro"]) == 1


def test_a_shift_shows_the_whole_event():
    hub, spec = hubconfig.settings(CONFIG), morning.settings(CONFIG)

    def outcome(label, price, change):
        return {"groupItemTitle": label, "question": f"{label}?", "outcomePrices": json.dumps([str(price)]),
                "oneDayPriceChange": change, "closed": False}

    market = {"question": "No change?", "from": 14, "to": 10}  # the one that moved
    category = morning.event_outcomes({"markets": [
        outcome("No change", 0.10, -0.04), outcome("25 bps increase", 0.87, 0.03)]})
    shown = morning.spread(market, category, hub, spec)
    assert shown.startswith("25 bps increase 87% (+3)") and "No change 10% (-4)" in shown
    dates = morning.event_outcomes({"markets": [
        outcome("December 31, 2026", 0.80, 0.06), outcome("January 15, 2027", 0.50, 0.0),
        outcome("January 31, 2027", 0.40, 0.0)]})
    shown = morning.spread({"question": "December 31, 2026?", "from": 74,
                            "to": 80}, dates, hub, spec)
    assert "80% (+6)" in shown and "40%" in shown


def test_the_market_line_says_what_it_means_not_the_figure_again():
    repeated = written(polymarket=[{"section": "world", "id": "p1", "label": "Bridge",
                                    "meaning": "The market gives it 80%."}])
    assert "Polymarket:" not in morning.compose(job(), repeated, CONFIG)[0]


def test_desk_and_follow_up_lean_only_on_what_is_shown_or_linked():
    draft = written(desk=[{"text": "A calm day.", "refs": ["1"]},
                          {"text": "A tanker was hit.", "refs": ["9"]}],
                    followup={"id": "9", "text": "Watch the tanker."})
    extra_news = {**news(9, "A tanker was hit"), "link": None}
    found = job(news=[*job()["news"], extra_news])
    text, _ = morning.compose(found, draft, CONFIG)
    assert "tanker" not in text.lower()
    found["news"][-1]["link"] = "https://example-news.org/9"
    text, _ = morning.compose(found, draft, CONFIG)
    assert "Watch the tanker (<a href=\"https://example-news.org/9\">" in text


def test_a_required_section_gets_a_headline_when_every_point_fails():
    draft = written()
    draft["bullets"] = [draft["bullets"][1], draft["bullets"][2],
                        {"section": "tech", "id": "1", "title": "x", "text": "7 ships."}]
    text, used = morning.compose(job(), draft, CONFIG)
    assert "Harbour bridge closed" in text and "1" in [s["id"] for s in used]


def test_links_are_clean_and_never_a_private_chat_or_a_bare_profile():
    assert morning.clean_url("https://example.org/a?utm_source=x&id=2&ref=y") == (
        "https://example.org/a?id=2")
    for link in ("https://t.me/c/123/4", "https://t.me/open/4", "https://x.com/someone", None):
        assert not morning.citable(link)
    assert morning.citable("https://x.com/someone/status/1")
    assert morning.best_link(["https://t.me/c/1/2", "https://x.com/someone"]) is None
    found = job()
    found["voices"]["messages"][0]["link"] = None
    text, _ = morning.compose(found, written(), CONFIG)
    assert "(reported by Desk A)" in text and "t.me" not in text
    assert morning.check_html('<a href="https://t.me/c/1/2">channel</a>')


def test_a_primary_source_counts_only_from_a_trusted_site():
    found = job(news=[{**news(1, "A model is out"), "link": None}])
    item = {"id": "1", "primary": True, "text": "Model card"}
    refused = morning.items_of(found, [{**item, "url": "https://blog.example.net/m"}])
    assert refused["1"]["link"] is None
    taken = morning.items_of(found, [{**item, "url": "https://example-lab.org/m?utm_medium=a"}])
    assert taken["1"]["link"] == "https://example-lab.org/m" and taken["1"]["full"] == "Model card"


def test_only_a_recently_filed_sale_is_told_in_dutch_amounts(tmp_path):
    dutch = {"million": "mln", "billion_money": "mld", "thousand": "dzd"}
    assert morning._money(7_700_000, dutch, True) == "$7,7 mln"
    conn = duckdb.connect(str(tmp_path / "i.duckdb"))
    migrate(conn)
    sale = {"seller": "A Person", "role": "CFO", "value": 7_700_000, "planned": False,
            "traded": "2026-12-18", "filed": "2026-12-18", "symbol": "EXM",
            "url": "https://www.sec.gov/x"}
    conn.execute("INSERT INTO alpha_state (source, state) VALUES ('insider', ?)",
                 (json.dumps({"sales": [sale]}),))
    assert morning.insider_line(conn, CONFIG, NOW) is None  # filed last week
    conn.execute("UPDATE alpha_state SET state = ?",
                 (json.dumps({"sales": [{**sale, "filed": "2026-12-23T18:00:00"}]}),))
    text = morning.insider_line(conn, CONFIG, NOW)["text"]
    assert "$7,7 M of EXM" in text and "filed 23" in text


def test_sales_keep_their_plan_and_role():
    filing = """<ownershipDocument><aff10b5One>1</aff10b5One>
<issuer><issuerName>Example</issuerName><issuerSymbol>EXM</issuerSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>A Person</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><officerTitle>CFO</officerTitle></reportingOwnerRelationship>
</reportingOwner><nonDerivativeTable><nonDerivativeTransaction>
<transactionDate><value>2026-12-22</value></transactionDate>
<transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares>
<transactionPricePerShare><value>2000</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
</transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""
    sale = alpha_sources.parse_sales(filing)
    assert (sale["value"], sale["planned"], sale["role"], sale["traded"]) == (
        2_000_000, True, "CFO", "2026-12-22")
    assert alpha_sources.parse_form4(filing) is None  # a sale is no purchase


def stored(tmp_path, found=None):
    path = str(tmp_path / "send.duckdb")
    conn = duckdb.connect(path)
    migrate(conn)
    conn.execute("INSERT INTO hub_state VALUES ('morning:job', ?)", (json.dumps(found or job()),))
    conn.close()
    return lambda: duckdb.connect(path)


class Delivery:
    def __init__(self, result=7, refused=False):
        self.sent, self.result = [], result
        self.api = SimpleNamespace(refused=refused)

    def send_html(self, text, *, silent):
        self.sent.append(text)
        return self.result


def test_the_morning_layout_is_sent_once(tmp_path):
    factory, delivery = stored(tmp_path), Delivery()
    preview = morning.send(factory, CONFIG, delivery, written(), now=NOW, dry=True)
    assert preview["status"] == "preview" and delivery.sent == []
    assert morning.send(factory, CONFIG, delivery, written(), now=NOW)["status"] == "sent"
    again = morning.send(factory, CONFIG, delivery, written(), now=NOW)
    assert again["status"] == "already_sent" and len(delivery.sent) == 1
    conn = factory()
    found = newsletter.current(conn, CONFIG, "ochtend", now=NOW)
    conn.close()
    assert found["sent"] and len(found["points"]) == 3


def test_a_refusal_frees_the_day_and_an_unknown_outcome_does_not(tmp_path):
    factory = stored(tmp_path)
    refused = Delivery(result=None, refused=True)
    assert morning.send(factory, CONFIG, refused, written(), now=NOW)["status"] == "send_failed"
    unknown = Delivery(result=None)
    assert morning.send(factory, CONFIG, unknown, written(), now=NOW)["status"] == "send_unknown"
    other = Delivery()
    assert morning.send(factory, CONFIG, other, written(), now=NOW)["status"] == "send_unknown"
    assert other.sent == []


def test_unsound_wording_claims_nothing(tmp_path):
    factory, delivery = stored(tmp_path), Delivery()
    result = morning.send(factory, CONFIG, delivery, written(bullets=[]), now=NOW)
    assert result["status"] == "unsound" and delivery.sent == []
    conn = factory()
    assert conn.execute("SELECT count(*) FROM newsletters").fetchone()[0] == 0


def test_plain_html_is_sent_with_the_parse_mode(monkeypatch):
    calls = []
    api = SimpleNamespace(call=lambda method, **kw: calls.append((method, kw)) or {"message_id": 3})
    assert bot.Delivery(api, "1").send_html("<b>x</b>", silent=True) == 3
    assert calls[0][1]["parse_mode"] == "HTML"


# ─── The host command ──────────────────────────────────────────────────────

def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def host_job():
    return {**job(), "sections": morning.sections(CONFIG), "reader": "", "home": None,
            "already_reported": []}


def fake_model(argv, prompt, timeout):
    system = argv[argv.index("--system-prompt") + 1]
    if system.startswith("You prepare"):
        return {"queries": [], "pages": []}
    if system.startswith("You check"):
        return {"verdicts": [{"n": i, "supported": True, "rewrite": ""} for i in range(20)]}
    return written()


class HttpError(OSError):
    def __init__(self, code):
        self.code = code


def host(monkeypatch, tmp_path, *, job_answer=None, post=None, model=fake_model):
    """(exit code, number of ordinary sends, number of morning posts)."""
    editor = script("editor_host")
    sends, posts = [], []
    ordinary = {"day": "2026-12-24-ochtend", "sent": False, "points": [], "insights": [],
                "message_id": None, "text": None}
    done = {**ordinary, "sent": True, "message_id": 1, "text": "x", "points": [{}]}
    state = {"sent": False}

    def api(base, token, path, body=None, timeout=30):
        if path == "/newsletter/morning-job":
            if isinstance(job_answer, Exception):
                raise job_answer
            return {"job": job_answer if job_answer is not None else host_job()}
        if path == "/newsletter/morning":
            posts.append(body)
            if isinstance(post, Exception):
                raise post
            answer = post or {"status": "sent", "message_id": 1}
            state["sent"] = answer["status"] == "sent"
            return answer
        if path.startswith("/newsletter/current"):
            return done if state["sent"] else ordinary
        if path.startswith("/newsletter/send"):
            sends.append(path)
            return {**done, "status": "sent"}
        raise AssertionError(path)

    monkeypatch.setattr(editor, "api", api)
    monkeypatch.setattr(editor, "host_feeds", lambda *a: {})
    monkeypatch.setattr(editor, "choose", lambda *a: 0)
    monkeypatch.setattr(editor, "run_claude", model)
    monkeypatch.setenv("INTEL_API_TOKEN", "t")
    code = editor.main(["--uitgave", "ochtend", "--out", str(tmp_path), "--claude", "claude"])
    return code, len(sends), len(posts)


def test_the_morning_layout_replaces_the_ordinary_bulletin(monkeypatch, tmp_path):
    assert host(monkeypatch, tmp_path) == (0, 0, 1)


def broken_model(argv, prompt, timeout):
    raise RuntimeError("model down")


@pytest.mark.parametrize("case", [
    {"job_answer": HttpError(404)},                      # pipeline not yet rebuilt
    {"model": broken_model},
    {"post": {"status": "unsound", "problems": ["x"]}},
    {"post": {"status": "send_failed"}},
    {"post": HttpError(422)},
])
def test_every_failure_sends_the_ordinary_bulletin_once(monkeypatch, tmp_path, case):
    code, sends, _posts = host(monkeypatch, tmp_path, **case)
    assert (code, sends) == (0, 1)


@pytest.mark.parametrize("post", [HttpError(500), OSError("timed out"),
                                  {"status": "send_unknown"}])
def test_a_morning_that_may_have_arrived_is_not_followed(monkeypatch, tmp_path, post):
    code, sends, _posts = host(monkeypatch, tmp_path, post=post)
    assert (code, sends) == (7, 0)


def test_the_preview_never_sends(monkeypatch, tmp_path):
    editor = script("editor_host")
    paths = []

    def api(base, token, path, body=None, timeout=30):
        paths.append((path, (body or {}).get("dry")))
        if path == "/newsletter/morning-job":
            raise HttpError(404)
        return {"feeds": []}

    monkeypatch.setattr(editor, "api", api)
    monkeypatch.setenv("INTEL_API_TOKEN", "t")
    code = editor.main(["--uitgave", "ochtend", "--proef", str(tmp_path / "p.html"),
                        "--out", str(tmp_path)])
    assert code == 3 and not any("send" in p for p, _ in paths)


def post(hours_ago):
    """A post number that says it was sent this long ago."""
    millis = int((__import__("time").time() - hours_ago * 3600) * 1000)
    return (millis - 1_288_834_974_657) << 22


def test_searches_are_capped_per_bulletin_and_per_day(tmp_path):
    edit = script("morning_edit")
    key = tmp_path / "key"
    key.write_text("SCRAPECREATORS_API_KEY=synthetic\n")
    asked = []

    def opener(request, timeout):
        asked.append(request.full_url)
        return io.BytesIO(json.dumps({"credits_charged": 1, "results": [
            {"url": f"https://x.com/a/status/{post(1)}", "title": "t", "description": "d"},
            {"url": "https://example.org/", "title": "t", "description": "d"}]}).encode())

    lookups = edit.Lookups(str(key), str(tmp_path / "count.json"), opener)
    results = [lookups.search("site:evil.example news") for _ in range(6)]
    assert len(asked) == 3 and lookups.credits == 3 and results[0][0]["url"].startswith("https://x.com/")
    assert len(results[0]) == 1 and "evil" not in asked[0]
    spent = edit.Lookups(str(key), str(tmp_path / "count.json"), opener)
    (tmp_path / "count.json").write_text(json.dumps({__import__("time").strftime("%F"): 40}))
    assert spent.search("news") == [] and len(asked) == 3


def test_a_refused_sentence_is_rewritten_and_read_again():
    edit = script("morning_edit")
    draft = written()
    calls = []

    def ask(system, prompt, schema):
        calls.append(prompt)
        first = len(calls) == 1
        total = prompt.count("\nSENTENCE:")
        return {"verdicts": [{"n": i, "supported": not (first and i == 0),
                              "rewrite": "Bridge: It shut." if first and i == 0 else ""}
                             for i in range(total)]}

    checked, log = edit.second_reading(job(), [], draft, ask)
    assert len(calls) == 2 and checked["bullets"][0]["text"] == "It shut."
    assert "Desk A wrote: I bought 2 lots" in calls[0]
    assert log[0]["rewritten"] == "Bridge: It shut."


def test_a_section_without_its_point_gets_the_next_candidate():
    edit = script("morning_edit")
    release = {**news(4, "A new repository is out"), "domain": "tech"}
    found = job(news=[*job()["news"], release])
    draft = written()
    draft["bullets"] = [{**draft["bullets"][2], "builder": False}]  # security news only
    asked = []

    def ask(system, prompt, schema):
        if system == edit.CHECK:
            return {"verdicts": [{"n": i, "supported": True, "rewrite": ""} for i in range(9)]}
        asked.append(prompt)
        return {"bullets": [
            {"section": "world", "id": "1", "title": "Bridge", "text": "It shut."},
            {"section": "tech", "id": "4", "title": "Repo", "text": "Out now.", "builder": True}]}

    filled, _log = edit.refill(found, [], draft, "system", ask)
    assert [b["id"] for b in filled["bullets"]] == ["3", "1", "4"]
    assert "\"builder\" true" in asked[0]
    text, _ = morning.compose(found, {**written(), "bullets": filled["bullets"]}, CONFIG)
    assert text.index("Repo") < text.index("Model")


def test_a_busy_source_takes_turns_with_the_others():
    at = datetime(2026, 3, 4, 12)
    stories_ = [{"sources": ["busy"], "official": False, "origins": 1, "n": i,
                 "last_seen": at + timedelta(minutes=i)} for i in range(10)]
    stories_ += [{"sources": ["calm"], "official": False, "origins": 1, "n": 99, "last_seen": at}]
    order = [s["n"] for s in newsletter._spread(stories_)]
    # The newest of the busy source, then the other source, then an earlier part of the period.
    assert order[:3] == [9, 99, 6]
    messages = [{"person": "busy", "n": i} for i in range(50)] + [{"person": "calm", "n": 99}]
    assert [m["n"] for m in morning._fair(messages, 3)] == [48, 49, 99]


def test_only_large_or_shared_theses_count_and_say_how_they_stand():
    spec = {**morning.settings(CONFIG), "theses": {"sources": ["-9"]}}

    def thesis(coin, handle, value, pct="-23.31"):
        return ("-9", "Board", f"${coin} thesis Name ({'@' + handle}) Strong story Position: "
                f"${value} Unrealized PnL: -$1.00 ({pct}%) Market cap: $1M", None, "1", None)

    rows = [thesis("BIG", "a", "229,000.00", "12.4"), thesis("SMALL", "b", "900.00"),
            thesis("PAIR", "c", "500.00"), thesis("PAIR", "d", "700.00"),
            thesis("SOLO", "e", "500.00"), thesis("SOLO", "e", "600.00"),
            ("-9", "Board", "$BIG buy somebody Cost: $5", None, "2", None),
            ("-8", "Other", "An ordinary message", None, "3", None)]
    kept = [row[2] for row in morning.theses(rows, spec, True)]
    assert [t.split()[0] for t in kept] == ["$BIG", "$PAIR", "$PAIR", "An"]
    assert "position $229 k, +12% open" in kept[0] and "-23% open" in kept[1]


def test_searches_on_x_keep_to_the_accounts_and_to_the_last_day(tmp_path):
    edit = script("morning_edit")
    key = tmp_path / "key"
    key.write_text("SCRAPECREATORS_API_KEY=synthetic\n")
    asked = []

    def opener(request, timeout):
        asked.append(request.full_url)
        links = [f"https://x.com/alpha/status/{post(2)}", f"https://x.com/alpha/status/{post(30)}",
                 f"https://x.com/other/status/{post(1)}", "https://x.com/alpha"]
        return io.BytesIO(json.dumps({"results": [{"url": u} for u in links]}).encode())

    lookups = edit.Lookups(str(key), str(tmp_path / "count.json"), opener)
    found = job(x_accounts=[["alpha", "beta"]])
    extra = edit.gather(found, {"queries": ["ignored", "also"], "pages": [], "sources": []},
                        lookups)
    assert len(asked) == 1 and "site%3Ax.com%2Falpha+OR+site%3Ax.com%2Fbeta" in asked[0]
    assert [e["url"].split("/")[3] for e in extra] == ["alpha"]


def test_a_headline_is_only_printed_in_the_readers_script():
    assert morning.latin("Harbour bridge closed") and not morning.latin("新加坡居民资料疑遭访问")


def test_the_tally_counts_sources_of_points_and_linked_messages():
    import hub
    conn = duckdb.connect()
    migrate(conn)
    config = {"groups": {"g": {"channels": [{"channel_id": -1, "name": "One", "username": "one"},
                                            {"channel_id": -2, "name": "Two"}]}}}
    conn.execute("INSERT INTO newsletters VALUES (?, ?, 5, 'daily', ?, '[]')",
                 (f"{hubconfig.utcnow():%Y-%m-%d}-ochtend", hubconfig.utcnow(),
                  '<a href="https://t.me/one/4">post</a>'))
    found = hub.source_tally(conn, config, 7)
    assert found["bulletins"] == 1
    assert [(s["name"], s["bulletins"]) for s in found["sources"]] == [("One", 1), ("Two", 0)]


def test_trimming_keeps_what_the_desk_read_leans_on():
    stories_ = [{**news(i, "A long story"), "domain": d} for i, d in
                enumerate(["world", "world", "world", "markets", "tech"], 1)]
    config = copy.deepcopy(CONFIG)
    config["hub"]["morning"]["room"] = {"world": 3, "tech": 3}
    draft = written(
        desk=[{"text": "A calm day.", "refs": ["2"]}],
        bullets=[{"section": n["domain"], "id": n["id"], "title": "Title " * 15,
                  "text": "word " * 52, "builder": False} for n in stories_],
        polymarket=[], followup={})
    watch = [{"n": i, "day": "Today", "text": "agenda " * 40, "url": None, "name": None}
             for i in range(1, 7)]
    text, used = morning.compose(job(news=stories_, watch=watch), draft, config)
    ids = [s["id"] for s in used]
    assert "A calm day." in text and "1" in ids and "2" in ids and "3" not in ids


def test_a_public_channel_of_the_list_is_a_source_of_last_resort():
    config = {"groups": {"a": {"channels": [{"channel_id": -1001, "username": "openwire"},
                                            {"channel_id": -1002}]}}}
    post = "https://t.me/openwire/7"
    assert morning.channel_post({post: "Open Wire"}, config) == (post, "Open Wire")
    for closed in ("https://t.me/c/1002/7", "https://t.me/stranger/7", "https://t.me/openwire"):
        assert morning.channel_post({closed: "x"}, config) is None


def test_a_channel_point_says_who_reports_it_and_a_web_source_wins():
    relayed = {**news(1, "A claim"), "domain": "world", "link": "https://t.me/openwire/7",
               "says": "Open Wire", "name": "Open Wire"}
    others = [{**news(i, "Other"), "domain": d} for i, d in ((2, "markets"), (3, "tech"))]
    draft = written(
        desk=[{"text": "A calm day.", "refs": ["1"]}],
        bullets=[{"section": n["domain"], "id": n["id"], "title": "Title", "text": "Something",
                  "builder": False} for n in [relayed, *others]],
        polymarket=[], followup={"id": "1", "text": "Watch this"})
    text, _ = morning.compose(job(news=[relayed, *others]), draft, CONFIG)
    who = "According to the Telegram channel Open Wire: "
    assert f"{who}Something" in text and f"{who}Watch this" in text
    assert '<a href="https://t.me/openwire/7">post</a>' in text
    found = morning.items_of({"news": [relayed], "trusted": ["reuters.com"]}, [
        {"id": "1", "url": "https://www.reuters.com/a", "primary": True, "text": "Original"}])
    assert "says" not in found["1"] and found["1"]["link"] == "https://www.reuters.com/a"


def test_a_summary_never_stands_without_positions():
    trench = {"count": 40, "high": True,
              "messages": [{"id": "v1", "person": "Desk", "text": "Long coins", "link": None}]}
    flow = {"summary": "Signals differ.", "positions": []}
    text, _ = morning.compose(job(voices=trench), written(voices=flow), CONFIG)
    assert "Signals differ" not in text


def test_a_follow_line_on_printed_news_goes_before_any_point():
    stories_ = [{**news(i, "A long story"), "domain": d} for i, d in
                enumerate(["world", "world", "markets", "tech", "tech", "tech"], 1)]
    config = copy.deepcopy(CONFIG)
    config["hub"]["morning"]["room"] = {"world": 2, "tech": 3}
    draft = written(
        desk=[{"text": "A calm day.", "refs": ["1"]}],
        bullets=[{"section": n["domain"], "id": n["id"], "title": "Title " * 12,
                  "text": "word " * 45, "builder": n["id"] in ("4", "5")} for n in stories_],
        polymarket=[], followup={"id": "1", "text": "Watch this " * 14})

    def made(length):
        watch = [{"n": 1, "day": "Today", "text": "a" * length, "url": None, "name": None}]
        return morning.compose(job(news=stories_, watch=watch), draft, config)

    # The longest agenda line with which everything but the follow line still fits.
    length = next(n for n in range(2000, 0, -10) if len(made(n)[1]) == 6)
    text, used = made(length)
    assert "Watch this" not in text
    assert {"1", "2", "3", "4", "5", "6"} == {s["id"] for s in used}
