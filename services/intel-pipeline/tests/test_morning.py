"""The fixed morning layout: figures from code, checked wording, one delivery."""
import copy
import importlib.util
import io
import json
from datetime import date, datetime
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
                 news(2, "Central bank keeps its rate"), news(3, "A new open model is out")],
        "markets": [{"id": "p1", "question": "Will the bridge reopen in January?", "from": 40,
                     "to": 46, "url": "https://polymarket.com/event/bridge"}],
        "voices": {"count": 3, "high": False, "messages": [{"person": "a", "text": "I bought 2 lots"}]},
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
        "desk": "A calm day with a short session.",
        "bullets": [
            {"section": "world", "id": "1", "title": "Bridge", "text": "3 ships collided & it shut."},
            {"section": "markets", "id": "2", "title": "Rates", "text": "The rate stays."},
            {"section": "tech", "id": "3", "title": "Model", "text": "A new <open> model."},
        ],
        "polymarket": [{"section": "world", "id": "p1", "label": "Bridge reopens in January",
                        "meaning": "A quick repair is priced in a little more."}],
        "voices": {"text": "One trader bought 2 lots.", "detail": ["hidden when quiet"]},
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
    assert "40% → 46% (24h)" in text
    assert "(<a href=\"https://example-news.org/1\">Example News</a>)." in text
    assert "it shut (" in text  # no period before the source
    assert "quiet · 3 messages" in text and "hidden when quiet" not in text
    assert "<b>19:00</b> — NYSE closes early. Volume is thin." in text
    assert text.index("World") < text.index("Markets") < text.index("Tech") < text.index("Assets")
    assert [s["id"] for s in used] == ["1", "2", "3"]


def test_a_number_the_source_does_not_hold_is_refused():
    draft = written()
    draft["bullets"][0]["text"] = "4 ships collided."
    draft["voices"]["text"] = "Somebody bought 7 lots."
    with pytest.raises(ValueError, match="three sound points"):
        morning.compose(job(), draft, CONFIG)
    draft["bullets"][0]["text"] = "3 ships collided."
    text, _ = morning.compose(job(), draft, CONFIG)
    assert "7 lots" not in text
    with pytest.raises(ValueError, match="desk"):
        morning.compose(job(), written(desk="Stocks rose 12% overnight."), CONFIG)


def test_a_missing_figure_drops_its_line_and_nothing_else():
    text, _ = morning.compose(job(figures={"macro": [], "perp_note": False, "assets": [],
                                           "rotation": ""}), written(), CONFIG)
    assert "<pre>" not in text and "Markets" in text


def test_a_signal_needs_eight_messages_and_agreement():
    voices = {"count": 9, "high": True, "messages": [{"person": "a", "text": "long"}]}
    text, _ = morning.compose(job(voices=voices),
                              written(voices={"text": "Longs build.", "detail": ["Two agree."]}),
                              CONFIG)
    assert "busy · 9 messages" in text and "<blockquote expandable>Two agree.</blockquote>" in text
    for quiet in ({**voices, "count": 7}, {**voices, "high": False}):
        text, _ = morning.compose(job(voices=quiet),
                                  written(voices={"text": "Longs build.", "detail": ["No."]}),
                                  CONFIG)
        assert "quiet ·" in text and "<blockquote expandable>" not in text


def test_too_long_drops_whole_items():
    stories_ = [news(i, "A long story") for i in range(1, 11)]
    sections_ = ["world"] * 2 + ["markets"] * 2 + ["tech"] * 4 + ["assets"] * 2
    draft = written(bullets=[
        {"section": s, "id": str(i), "title": "Title " * 14, "text": "word " * 50}
        for i, s in enumerate(sections_, 1)], polymarket=[], followup={})
    text, used = morning.compose(job(news=stories_), draft, CONFIG)
    assert morning.size(text) <= morning.TARGET_MAX and 4 <= len(used) < 10
    assert morning.check_html(text) == []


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


def test_searches_are_capped_per_bulletin_and_per_day(tmp_path):
    edit = script("morning_edit")
    key = tmp_path / "key"
    key.write_text("SCRAPECREATORS_API_KEY=synthetic\n")
    asked = []

    def opener(request, timeout):
        asked.append(request.full_url)
        return io.BytesIO(json.dumps({"credits_charged": 1, "results": [
            {"url": "https://x.com/a/status/1", "title": "t", "description": "d"},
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
    assert log[0]["rewritten"] == "Bridge: It shut."
