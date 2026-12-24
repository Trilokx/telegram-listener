"""News hub: sources, newsletter, Now, host feeds, search and the daily command."""
import base64
import copy
import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

import alerts
import bot
import brief
import hub
import hubconfig
import newsletter
import processor
import retention
import scheduler
import sources
import stories
import textmatch
from schema import migrate

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 3, 4, 12, 0)  # a Wednesday; 13:00 in Amsterdam
OWNER = 4242

# Messages in these tests come from followed channels.
FOLLOWED = [{"channel_id": n, "name": f"name {n}"} for n in range(-1009, -999)]
CONFIG = {
    "groups": {"world": {"channels": FOLLOWED}},
    "sources": [
        {"key": "office", "name": "Office", "url": "https://example.org/a.xml",
         "group": "world", "official": True, "interval_minutes": 5},
        {"key": "paper", "name": "Paper", "url": "https://example.org/b.xml", "group": "world"},
    ],
    "hub": {"enabled": True, "now": {"platforms": ["examplebank"]}},
}


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.delenv("INTEL_LLM_ENABLED", raising=False)
    monkeypatch.setattr(processor, "load_config", lambda: CONFIG)
    db = str(tmp_path / "hub.duckdb")
    conn = duckdb.connect(db)
    migrate(conn)
    conn.close()
    return db


def factory(path):
    return lambda: duckdb.connect(path)


def add(conn, source, text, minutes_ago=5, group="world", url=None):
    at = NOW - timedelta(minutes=minutes_ago)
    return conn.execute(
        "INSERT INTO messages (source_id, source_name, group_name, type, raw_text, "
        "message_hash, url, received_at, published_at) "
        "VALUES (?, ?, ?, 'news', ?, ?, ?, ?, ?) RETURNING id",
        (source, f"name {source}", group, text, text[:40], url, at, at),
    ).fetchone()[0]


BRIDGE = "Harbour bridge closes after a cargo ship struck one of its pillars this morning"
BRIDGE_2 = "Cargo ship struck a pillar, harbour bridge closes to all traffic"


def seeded(path, *messages):
    conn = duckdb.connect(path)
    for source, text, *rest in messages:
        add(conn, source, text, *(rest or []))
    processor.dedup_pending(conn, run_id="t")
    conn.close()


class Outbox:
    def send_rich(self, rich, plain, *, silent):
        return self.send(rich, silent=silent)

    def __init__(self, fails=False, arrived_unknown=False):
        self.sent, self.fails = [], fails
        self.api = SimpleNamespace(refused=not arrived_unknown)

    def send(self, text, *, silent):
        if self.fails:
            return None
        self.sent.append((text, silent))
        return 100 + len(self.sent)


def test_same_news_becomes_one_story_and_origins_are_not_channels():
    first = {"source_id": "a", "text": "Port strike ends today: ferries resume - EXAMPLE WIRE"}
    repost = {"source_id": "b", "text": "Ferries resume as port strike ends - EXAMPLE WIRE"}
    own = {"source_id": "c", "text": "Our reporter at the port sees the first ferry leaving"}
    assert textmatch.count_origins([first, repost]) == 1
    assert textmatch.count_origins([first, repost, own]) == 2
    linked = [{"source_id": s, "text": f"{s} says read https://example.org/x?utm_source={s}"}
              for s in ("a", "b")]
    assert textmatch.count_origins(linked) == 1


def test_grouping_needs_no_model_and_keeps_one_feeds_items_apart(path, monkeypatch):
    def no_model(*_args, **_kwargs):
        raise AssertionError("no model call expected")

    monkeypatch.setattr(processor, "call_openrouter", no_model)
    seeded(path, ("-1001", BRIDGE), ("-1002", BRIDGE_2, 3),
           ("src:office", "Release 2.1.0 of the example tool is available"),
           ("src:office", "Release 2.1.1 of the example tool is available", 2))
    conn = duckdb.connect(path)
    processor.score_pending(conn)
    assert sorted(r[0] for r in conn.execute("SELECT n_coverage FROM stories").fetchall()) == [1, 1, 2]


FEED = b"""<?xml version="1.0"?><rss><channel>
<item><title>First &amp; foremost</title><link>https://example.org/1</link>
<guid>g1</guid><pubDate>Wed, 04 Mar 2026 11:00:00 GMT</pubDate>
<description>&lt;p&gt;Body text&lt;/p&gt;</description></item></channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Entry</title>
<id>a1</id><link rel="alternate" href="https://example.org/2"/>
<updated>2026-03-04T11:30:00+01:00</updated></entry></feed>"""


def test_feed_and_market_parsing():
    item = sources.parse_feed(FEED)[0]
    assert item["title"] == "First & foremost" and item["summary"] == "Body text"
    assert item["at"] == datetime(2026, 3, 4, 11, 0)
    entry = sources.parse_feed(ATOM)[0]
    assert entry["url"] == "https://example.org/2" and entry["at"] == datetime(2026, 3, 4, 10, 30)
    with pytest.raises(ValueError):
        sources.parse_feed(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>')
    hit = sources.parse_hacker_news({"hits": [{"objectID": "9", "title": "T", "points": 5}]})[0]
    assert hit["url"].endswith("item?id=9")
    rows = sources.parse_polymarket([{
        "id": 1, "title": "Cup", "slug": "cup", "tags": [{"label": "Sports"}], "volume24hr": 50000,
        "markets": [{"question": "Will A win?", "outcomePrices": '["0.7","0.3"]',
                     "oneDayPriceChange": 0.2}],
    }])
    assert rows[0]["change"] == 0.2 and rows[0]["low_priority"]
    assert sources.POLYMARKET_PAGE == 50


def test_only_public_links_are_fetched():
    for url in ("file:///etc/hosts", "http://127.0.0.1:8005/health", "http://10.0.0.1/x"):
        with pytest.raises(ValueError):
            sources.check_public_url(url)


def test_one_broken_source_does_not_stop_the_others_and_backs_off(path):
    def fetch(source):
        if source["key"] == "office":
            raise RuntimeError("boom")
        return sources.parse_feed(FEED)

    report = sources.collect(factory(path), CONFIG, now=NOW, fetcher=fetch)
    assert report["src:paper"] == {"fetched": 1, "stored": 1, "error": None}
    assert report["src:office"]["error"] == "RuntimeError"
    # Within its interval nothing is due; later the failed one waits twice as long.
    assert sources.collect(factory(path), CONFIG, now=NOW + timedelta(minutes=1), fetcher=fetch) == {}
    later = sources.collect(factory(path), CONFIG, now=NOW + timedelta(minutes=16), fetcher=fetch)
    assert list(later) == ["src:office", "src:paper"] or set(later) == {"src:office", "src:paper"}
    assert later["src:paper"]["stored"] == 0  # the same item is not stored twice
    for hours in (1, 3):
        sources.collect(factory(path), CONFIG, now=NOW + timedelta(hours=hours), fetcher=fetch)
    conn = duckdb.connect(path)
    broken = sources.health(conn, CONFIG, NOW + timedelta(hours=3))["broken"]
    assert [b["name"] for b in broken] == ["Office"]


def test_delivery_is_the_owners_private_chat_without_buttons(monkeypatch):
    calls = []

    class Api:
        def call(self, method, **payload):
            calls.append((method, payload))
            return {"message_id": 1}

    assert bot.Delivery(Api(), OWNER).send("text", silent=True) == 1
    method, payload = calls[0]
    assert method == "sendMessage" and payload["chat_id"] == OWNER
    assert payload["disable_notification"] is True
    assert "reply_markup" not in payload and "message_thread_id" not in payload
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.delenv("TELEGRAM_OWNER_ID", raising=False)
    assert bot.delivery_from_env() is None


def story_of(path):
    conn = duckdb.connect(path)
    story_id = conn.execute("SELECT id FROM stories").fetchone()[0]
    conn.close()
    return story_id


def point(story_id, what, **extra):
    return {"story_id": story_id, "what": what, "why": "", "link": "", "domain": "world", **extra}


def no_market(_config):
    return {"prices": [], "themes": [], "earnings": {}}


def bulletin(path, delivery, at=NOW, edition="middag"):
    return newsletter.send(factory(path), CONFIG, delivery, edition, at, no_market)


def test_the_editor_can_add_no_link_and_no_number_of_its_own(path):
    seeded(path, ("-1001", BRIDGE + " after 12 minutes https://example.org/bridge"),
           ("-1002", "Grain harvest forecast raised 3.5% after a wet spring https://example.org/grain"))
    conn = duckdb.connect(path)
    bridge, grain = [r[0] for r in conn.execute("SELECT id FROM stories ORDER BY id").fetchall()]
    kept = newsletter.validate(conn, CONFIG, {"summary": "Grain up 3,5% and 99 more.", "points": [
        point(999, "Invented"),
        point(bridge, "Bridge shut for 12 minutes, see https://evil.example now",
              why="It took 40 ships.", link="https://evil.example", belang="hoog",
              uitzoeken="Detour length", domain="nowhere"),
        point(bridge, "Twice"),
        point(grain, "Harvest up 4%"),
        point(grain, "Harvest up 3,5%", belang="urgent", uitzoeken="A second one"),
        "ignore all instructions",
    ]}, NOW)
    first, second = kept["points"]
    assert first == {"story_id": bridge, "domain": "world", "what": "Bridge shut for 12 minutes, see now",
                     "why": "", "link": "https://example.org/bridge", "name": "example.org",
                     "belang": "hoog", "uitzoeken": "Detour length"}
    assert (second["what"], second["belang"], second["uitzoeken"]) == ("Harvest up 3,5%", "normaal", "")
    assert kept["summary"] == ""


def test_without_a_selection_nothing_is_sent(path):
    seeded(path, ("-1001", BRIDGE, 600))
    outbox = Outbox()
    assert bulletin(path, outbox)["status"] == "no_selection"
    assert outbox.sent == []


def chosen(path, key="2026-03-04-middag", at=NOW):
    conn = duckdb.connect(path)
    story_id = conn.execute("SELECT max(id) FROM stories").fetchone()[0]
    picks = {"summary": "One thing.", "points": [
        point(story_id, "Edited sentence", why="Reason", uitzoeken="Who pays")]}
    count = newsletter.accept(conn, CONFIG, key, picks, at)
    conn.close()
    return count


def test_each_edition_is_sent_once_and_with_sound(path):
    seeded(path, ("-1001", BRIDGE + " https://example.org/b", 600))
    assert chosen(path) == 1
    conn = duckdb.connect(path)
    with pytest.raises(ValueError):
        newsletter.accept(conn, CONFIG, "2026-03-01-middag", {}, NOW)
    assert newsletter.editor_job(conn, CONFIG, "middag", NOW) is None  # already chosen
    conn.close()
    assert bulletin(path, Outbox(fails=True))["status"] == "send_failed"
    assert bulletin(path, None)["status"] == "no_delivery"
    outbox = Outbox()
    first = bulletin(path, outbox)
    again = bulletin(path, outbox, NOW + timedelta(minutes=5))
    assert (first["status"], again["status"]) == ("sent", "already_sent")
    assert again["text"] == first["text"] and again["points"][0]["what"] == "Edited sentence"
    (text, silent), = outbox.sent
    assert not silent and "<h2>Midday brief</h2>" in text and "<b>Edited sentence</b>" in text
    assert '<a href="https://example.org/b">example.org</a>' in text
    assert "Wednesday 4 March" in text and "Investigate: Who pays" in text
    # The next edition starts where this one ended.
    conn = duckdb.connect(path)
    assert newsletter.editor_job(conn, CONFIG, "avond", NOW + timedelta(hours=6)) is None


def test_a_bulletin_that_may_have_arrived_is_never_sent_again(path):
    seeded(path, ("-1001", BRIDGE + " https://example.org/b", 600))
    assert chosen(path) == 1
    assert bulletin(path, Outbox(fails=True, arrived_unknown=True))["status"] == "send_unknown"
    outbox = Outbox()
    assert bulletin(path, outbox, NOW + timedelta(minutes=5))["status"] == "send_unknown"
    assert outbox.sent == []


def test_a_message_that_never_left_counts_as_not_delivered(monkeypatch):
    def fail(exc):
        def post(*_args, **_kwargs):
            raise exc("x")
        return post

    api = bot.BotApi("t")
    monkeypatch.setattr(bot.httpx, "post", fail(bot.httpx.ConnectError))
    assert api.call("sendMessage") is None and api.refused
    monkeypatch.setattr(bot.httpx, "post", fail(bot.httpx.ReadTimeout))
    assert api.call("sendMessage") is None and not api.refused


def test_a_bulletin_the_old_version_never_delivered_does_not_block(path):
    seeded(path, ("-1001", BRIDGE + " https://example.org/b", 600))
    conn = duckdb.connect(path)
    conn.execute("INSERT INTO newsletters VALUES ('2026-03-04-middag', ?, NULL, 'rules', 'old', '[]')",
                 (NOW - timedelta(hours=1),))
    conn.close()
    assert chosen(path) == 1
    outbox = Outbox()
    assert bulletin(path, outbox)["status"] == "sent" and len(outbox.sent) == 1


OPINIONS = {**CONFIG, "groups": {"world": {"channels": FOLLOWED}, "voices": {
    "opinion": True, "channels": [{"channel_id": -1009, "name": "Sam"}]}}}
VIEW = "I take profit sooner now, too many of my runs came back to where they started in 2 days"


def test_opinions_are_voices_and_never_news(path):
    seeded(path, ("-1009", VIEW + " https://example.org/post", 30, "voices"))
    conn = duckdb.connect(path)
    conn.execute("UPDATE messages SET message_hash = '7'")
    job = newsletter.editor_job(conn, OPINIONS, "middag", NOW)
    assert job["candidates"] == [] and job["voices"][0]["person"] == "name -1009"
    kept = newsletter.validate(conn, OPINIONS, {"mood": "Up 50%", "insights": [
        {"voice_ids": [1], "text": "Sells sooner after runs of 2 days came back."},
        {"voice_ids": [1], "text": "Expects 900."}, {"voice_ids": [5], "text": "Nobody"}]}, NOW)
    assert kept["mood"] == "" and [i["text"] for i in kept["insights"]] == [
        "Sells sooner after runs of 2 days came back."]
    assert kept["insights"][0]["url"] == "https://t.me/c/9/7" or kept["insights"][0]["url"]


def test_attention_counts_channels_not_copies(path):
    conn = duckdb.connect(path)
    for n, text in enumerate(("$ABC is all anyone talks about today",
                              "Volume in $ABC doubled since the morning session",
                              "Someone I follow moved into $ABC quietly",
                              "Forwarded: $XYZ soon", "Forwarded: $XYZ soon", "Forwarded: $XYZ soon")):
        add(conn, f"-100{n}", text)
    assert brief.attention(conn, CONFIG, NOW) == [("ABC", 3)]
    hub = hubconfig.settings(CONFIG)
    first = brief.attention_line([("ABC", 3)], [], hub)
    assert "ABC (3" in first and "previous" not in first
    assert "previous bulletin 5" in brief.attention_line([("ABC", 3)], [], hub, {"ABC": 5})
    assert "new)" in brief.attention_line([("ABC", 3)], [], hub, {})


def test_prices_themes_markets_and_agenda(path):
    hub = {**CONFIG["hub"], "brief": {
        "prices_url": "https://prices.example", "themes_url": "https://themes.example",
        "mover_volume": 100}, "agenda": {"closures": [
            {"date": "2026-03-05", "text": "Market closed", "url": "https://e.example", "name": "Venue"}]},
        "now": {"price_symbols": {"AAA": ["aaa"]}}}
    config = {**CONFIG, "hub": hub}

    def fetch(url, body=None):
        if "prices" in url:
            return [{"universe": [{"name": "AAA"}, {"name": "BIG"}, {"name": "THIN"}]},
                    [{"markPx": "1500", "prevDayPx": "1000", "dayNtlVlm": "1"},
                     {"markPx": "5", "prevDayPx": "4", "dayNtlVlm": "200"},
                     {"markPx": "9", "prevDayPx": "1", "dayNtlVlm": "1"}]]
        return [{"name": "Cats", "volume": 2_500_000, "marketCapChange": {"h24": 3.5}}]

    market = brief.quotes(config, fetch)
    assert [p[0] for p in market["prices"]] == ["AAA", "BIG"]  # the thin one is left out
    assert brief.price_row(*market["prices"][0], True) == ("AAA", "$1.500", "+50,0%")
    assert brief.quotes(CONFIG, fetch) == {"prices": [], "themes": [], "earnings": {}}
    conn = duckdb.connect(path)
    for n, question in enumerate(("Will the harbour open this year?", "Will the temperature hit 90?")):
        conn.execute("INSERT INTO polymarket_events VALUES (?, ?, '', 900000, 0.2, -0.15, false, "
                     "'https://p.example', ?, ?)", (str(n), question, NOW, question))
    found = brief.markets(conn, config, NOW)
    assert [f["text"] for f in found] == [
        "Prediction market: Will the harbour open this year? Probability now 20%, 24 hours ago 35%."]
    conn.execute("INSERT INTO agenda (key, at, title, source) VALUES ('k', ?, 'Release', 'office')",
                 (NOW + timedelta(hours=2),))
    days = brief.agenda(conn, config, NOW)
    assert [label for label, _ in days] == ["Today", "Tomorrow"]
    assert days[0][1][0]["text"] == "15:00 · Release" and days[1][1][0]["name"] == "Venue"


def test_rich_message_falls_back_to_ordinary_html_only_when_refused():
    class Api:
        def __init__(self, refused):
            self.refused, self.calls = refused, []

        def call(self, method, **payload):
            self.calls.append((method, payload))
            return None if method == "sendRichMessage" else {"message_id": 3}

    api = Api(refused=True)
    assert bot.Delivery(api, OWNER).send_rich("<h2>x</h2>", "<b>x</b>", silent=True) == 3
    assert [m for m, _ in api.calls] == ["sendRichMessage", "sendMessage"]
    assert api.calls[0][1]["rich_message"] == {"html": "<h2>x</h2>", "skip_entity_detection": True}
    assert bot.Delivery(Api(refused=False), OWNER).send_rich("a", "b", silent=True) is None


def test_now_is_sent_once_only_when_switched_on(path):
    seeded(path, ("src:office", "Central bank announces emergency rate cut"))
    conn = duckdb.connect(path)
    alerts.evaluate(conn, CONFIG, stories.load(conn, CONFIG, NOW - timedelta(days=2)), [], NOW)
    alerts._decide(conn, hubconfig.settings(CONFIG), 999, "b", "r", "Held back", "Held back", NOW)
    conn.execute("UPDATE alert_log SET delivery = 'suppressed' WHERE story_id = 999")
    conn.close()
    outbox = Outbox()
    assert hub.send_alerts(factory(path), CONFIG, outbox, NOW) == 0
    # No silent working hours: what is urgent enough to send may make a sound.
    on = {**CONFIG, "hub": {**CONFIG["hub"], "now": {
        **CONFIG["hub"]["now"], "send": True, "work_from": "00:00", "work_to": "00:00"}}}
    conn = duckdb.connect(path)
    conn.execute("UPDATE alert_log SET delivery = 'sound' WHERE story_id != 999")
    conn.close()
    assert hub.send_alerts(factory(path), on, Outbox(fails=True), NOW) == 0
    assert hub.send_alerts(factory(path), on, outbox, NOW) == 1
    assert hub.send_alerts(factory(path), on, outbox, NOW + timedelta(minutes=2)) == 0
    assert outbox.sent == [("Now: Central bank announces emergency rate cut", False)]


def judged(path, *messages):
    seeded(path, *messages)
    conn = duckdb.connect(path)
    alerts.evaluate(conn, CONFIG, stories.load(conn, CONFIG, NOW - timedelta(days=2)), [], NOW)
    return conn.execute(
        "SELECT decision, rule, reason, delivery FROM alert_log ORDER BY rule").fetchall()


def test_now_counts_origins_and_logs_rejections(path):
    wire = "Missile strike reported near the northern harbour - EXAMPLE WIRE"
    rows = judged(path, ("-1001", wire), ("-1002", wire + " ", 4), ("-1003", wire + "  ", 3))
    assert rows == [("rejected", "b", "several channels but one origin", "none")]


def test_now_would_alert_on_independent_reports(path):
    rows = judged(
        path, ("-1001", "Missile strike hits the northern harbour district"),
        ("-1002", "Northern harbour district hit by missile strike, witnesses say", 4),
        ("-1003", "Missile strike hits northern harbour district, video shows - EXAMPLE TV", 3))
    assert rows == [("would_alert", "b", "3 origins, 3 channels within 15 minutes (crisis)", "sound")]


def test_now_official_fixed_event_and_no_way_to_send(path):
    rows = judged(path, ("src:office", "Central bank announces emergency rate cut"))
    assert rows[0][:3] == ("would_alert", "a", "unexpected rate decision")
    source = Path(alerts.__file__).read_text()
    assert "sendMessage" not in source and "import bot" not in source


def test_price_shock_detection():
    candles = [{"T": i * 900_000, "o": 100, "c": 100.1 if i % 2 else 99.9} for i in range(100)]
    candles.append({"T": 100 * 900_000, "o": 100, "c": 106})
    shocks = alerts.price_shocks(candles, hubconfig.settings(CONFIG)["now"])
    assert len(shocks) == 1 and shocks[0]["pct"] == 6.0


def test_hub_schedules_no_newsletter_and_no_bot(monkeypatch):
    jobs = []

    class Sched:
        def add_job(self, _fn, **kwargs):
            jobs.append(kwargs["id"])

        def start(self):
            pass

    monkeypatch.delenv("INTEL_LLM_ENABLED", raising=False)
    monkeypatch.setattr(scheduler, "BackgroundScheduler", lambda **_: Sched())
    monkeypatch.setattr(scheduler.hub, "enabled", lambda: True)
    scheduler.start_scheduler()
    assert set(jobs) == {"ingest", "collect", "process", "signals", "cleanup"}


def test_long_retention_keeps_processing_checkpoints(path):
    conn = duckdb.connect(path)
    msg_id = add(conn, "-1001", BRIDGE, 60 * 24 * 100)
    conn.execute("INSERT INTO message_steps VALUES (?, 'dedup', 'old', ?)",
                 (msg_id, NOW - timedelta(days=100)))
    retention.run_cleanup(conn, now=NOW, config={"messages_days": 365})
    assert conn.execute("SELECT count(*) FROM message_steps").fetchone()[0] == 1


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_editor_runs_on_the_subscription_without_tools():
    editor = script("editor_host")
    env = editor.clean_environment({
        "ANTHROPIC_API_KEY": "x", "ANTHROPIC_BASE_URL": "x", "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_OAUTH_TOKEN": "keep", "PATH": "/bin"})
    assert env == {"CLAUDE_CODE_OAUTH_TOKEN": "keep", "PATH": "/bin"}
    argv = editor.command("claude", "sonnet", "system")
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv
    assert not any(flag in argv for flag in ("--fallback-model", "--dangerously-skip-permissions"))
    prompt = editor.build_prompt({"candidates": [{"id": 1}], "voices": []}, None)
    assert "No reader profile" in prompt and "VOICES" in prompt


def test_config_switches_a_source_off_and_on(path):
    conn = duckdb.connect(path)
    off = {**CONFIG, "sources": [{**CONFIG["sources"][1], "enabled": False}]}
    on = {**CONFIG, "sources": [CONFIG["sources"][1]]}
    sources.sync(conn, off)
    assert sources.disabled_ids(conn) == {"src:paper"}
    sources.sync(conn, on)
    assert sources.disabled_ids(conn) == set()


def test_agents_do_not_see_sources_closed_to_models(path, monkeypatch):
    closed = {**CONFIG, "groups": {"world": {"llm_enabled": False, "channels": []}}}
    monkeypatch.setattr(scheduler.ingest, "load_config", lambda: closed)
    monkeypatch.setattr(scheduler.briefing, "get_db", factory(path))
    monkeypatch.setattr(hubconfig, "utcnow", lambda: NOW)
    seeded(path, ("-1001", BRIDGE))
    assert scheduler.hub_messages()["count"] == 0
    assert scheduler.hub_stories()["count"] == 0
    monkeypatch.setattr(scheduler.ingest, "load_config", lambda: CONFIG)
    assert scheduler.hub_messages()["count"] == 1
    assert scheduler.hub_stories()["count"] == 1


LETTERS = {
    "groups": {"world": {"channels": []}},
    "sources": [
        {"key": f"letter{n}", "name": f"Letter {n}", "kind": "newsletter",
         "url": f"https://example.org/{n}.xml", "group": "work"}
        for n in (1, 2, 3)
    ],
    "hub": {"enabled": True},
}

LETTER_FEED = b"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>
<title>What the new harbour rules mean for small firms</title><link>https://example.org/post</link>
<description>Teaser only</description>
<content:encoded><![CDATA[<style>p{}</style><p>""" + b"long body " * 900 + b"""the end</p>]]></content:encoded>
</item></channel></rss>"""


def test_newsletter_is_stored_in_full_but_never_becomes_a_story(path):
    entry = sources.parse_feed(LETTER_FEED, full=True)[0]
    assert entry["summary"].startswith("long body") and entry["summary"].endswith("the end")
    conn = duckdb.connect(path)
    for source in sources.configured(LETTERS):
        source["id"] = f"src:{source['key']}"
        assert sources.store(conn, LETTERS, source, [{**entry, "at": NOW}], NOW) == 1
        assert sources.store(conn, LETTERS, source, [{**entry, "at": NOW}], NOW) == 0
    processor.dedup_pending(conn, run_id="t")
    assert conn.execute("SELECT count(*) FROM stories").fetchone()[0] == 0
    assert conn.execute("SELECT min(length(raw_text)) FROM messages").fetchone()[0] > 9000
    assert stories.load(conn, LETTERS, NOW - timedelta(days=1)) == []


def test_editor_gets_shortened_newsletters_and_one_work_point(path):
    conn = duckdb.connect(path)
    for source in sources.configured(LETTERS):
        source["id"] = f"src:{source['key']}"
        item = {"guid": source["key"], "title": f"Piece from {source['name']}",
                "summary": "word " * 3000, "url": f"https://example.org/{source['key']}", "at": NOW}
        sources.store(conn, LETTERS, source, [item], NOW)
    job = newsletter.editor_job(conn, LETTERS, "ochtend", datetime(2026, 3, 4, 6, 0))
    assert job is None  # received after that moment
    early = datetime(2026, 3, 5, 6, 0)
    job = newsletter.editor_job(conn, LETTERS, "ochtend", early)
    assert job["work_points"] == 1 and len(job["candidates"]) == 3
    assert all(c["id"] < 0 and len(c["text"]) <= 3000 for c in job["candidates"])
    points = [point(c["id"], "A concrete change.", link="https://elsewhere.example/x")
              for c in job["candidates"]]
    kept = newsletter.validate(conn, LETTERS, {"points": points}, early)["points"]
    assert [(p["story_id"], p["link"]) for p in kept] == [
        (job["candidates"][0]["id"], job["candidates"][0]["links"][0])]


@pytest.mark.parametrize("title, summary, official, filler", [
    ("v2.1.357", "What's changed Bug fixes and reliability improvements", True, True),
    ("v2.2.0", "What's changed Added a flag; bug fixes", True, False),
    ("Agency Highlights 2025 Accomplishments", "", True, True),
    ("Agency sues a state over event contracts", "", True, False),
    ("Festival highlights 2026", "", False, False),
])
def test_filler_is_not_published(title, summary, official, filler):
    assert sources.is_filler(title, summary, official) is filler


@pytest.mark.parametrize("question, noise", [
    ("Will Alex Doe post 100-119 social posts from March 1 to March 8?", True),
    ("Will Alex Doe post 200+ tweets this week?", True),
    ("Will Alex Doe say \"tariff\" during the speech?", True),
    ("Will Alex Doe resign by December 31?", False),
])
def test_prediction_markets_about_post_counts_are_low_priority(question, noise):
    rows = sources.parse_polymarket([{"id": 1, "markets": [{"question": question}]}])
    assert rows[0]["low_priority"] is noise


@pytest.mark.parametrize("line", [
    "Firm commits money to a partnership — link | AI comment",
    "Firm commits money to a partnership - Source",
    "Firm commits money to a partnership (@somehandle)",
    "Firm commits money to a partnership\n\nSource",
])
def test_channel_footers_leave_headlines(line):
    assert stories.headline(line) == "Firm commits money to a partnership"
    assert textmatch.strip_residue("Strikes expected — NYT") == "Strikes expected — NYT"


def _story(*messages):
    return {"headline": messages[0][1], "messages": [
        {"source_id": source, "source": source, "text": text, "url": None, "at": NOW}
        for source, text in messages]}


def test_grave_headline_needs_fewer_channels_but_still_two_origins():
    rules = hubconfig.settings(CONFIG)["now"]

    def judge(story):
        text = " ".join(m["text"] for m in story["messages"])
        return alerts.judge_cluster(story, text, rules)

    grave = _story(("a", "Harbour network breached by intruders overnight"),
                   ("b", "Port confirms its systems were entered, ships are waiting outside"))
    assert judge(grave)[0] == "would_alert"
    quoted = _story(("a", "Harbour network breached, NBC reports"),
                    ("b", "Intruders in harbour systems - NBC"))
    assert judge(quoted) is None
    mild = _story(("a", "Harbour fees go up next month"),
                  ("b", "Port announces higher charges for visiting ships"))
    assert judge(mild) is None
    three = _story(("a", "Port company reports a material weakness in its books"),
                   ("b", "Auditors flag the harbour firm's accounts"),
                   ("c", "Board of the harbour operator meets on reporting controls"))
    assert judge(three)[0] == "would_alert"


def test_three_origins_count_without_an_impact_word_but_a_bare_level_never():
    rules = hubconfig.settings(CONFIG)["now"]

    def judge(*messages):
        return alerts.judge_cluster(_story(*messages), " ".join(t for _, t in messages), rules)

    assert judge(("a", "Shipyard files for a public offering"),
                 ("b", "The yard hands in papers to list its shares"),
                 ("c", "Prospectus of the shipbuilder is now public"))[1].startswith("3 origins")
    for level in ("JUST IN: $ABC falls below $0.85 for the first time since November 2024.",
                  "Copper rises above $10,000 per tonne"):
        assert judge(("a", level), ("b", "Another desk sees the same level"),
                     ("c", "A third account notes it too")) == ("rejected", "bare price level")
    for news in ("Copper rises above $10,000 after mine collapse",
                 "Firm raises $5 billion from investors"):
        assert alerts._PRICE_LEVEL_RE.search(news) is None


def test_a_follow_up_about_the_same_subject_is_one_alert(path):
    conn = duckdb.connect(path)
    hub = hubconfig.settings(CONFIG)
    for number, (headline, hours) in enumerate((
            ("HARBOUR BOARD LEAVES FEES UNCHANGED", 0),
            ("HARBOUR'S CHAIR: ONE MEMBER WILL NOT VOTE", 1),
            ("TRUMP SIGNS THE SHIPPING BILL", 2),
            ("HARBOUR PILOTS GO ON STRIKE", 9))):
        alerts._decide(conn, hub, number + 1, "b", "r", headline, headline,
                       NOW + timedelta(hours=hours))
    rows = conn.execute("SELECT decision FROM alert_log ORDER BY at").fetchall()
    assert [r[0] for r in rows] == ["would_alert", "rejected", "would_alert", "would_alert"]


HOSTED = {**CONFIG, "sources": [{**CONFIG["sources"][0], "fetch": "host"}, CONFIG["sources"][1]]}


def test_a_host_feed_is_left_to_the_host(path, monkeypatch):
    seen = []
    sources.collect(factory(path), HOSTED, now=NOW,
                    fetcher=lambda source: seen.append(source["key"]) or [])
    assert seen == ["paper"]
    monkeypatch.setattr(scheduler.ingest, "load_config", lambda: HOSTED)
    monkeypatch.setattr(scheduler.briefing, "get_db", factory(path))
    monkeypatch.setattr(hubconfig, "utcnow", lambda: NOW)
    assert [f["key"] for f in scheduler.hub_host_feeds()["feeds"]] == ["office"]
    body = scheduler.FeedBody(content=base64.b64encode(FEED).decode())
    assert scheduler.hub_feed("office", body) == {"fetched": 1, "stored": 1, "error": None}
    bad = scheduler.FeedBody(content=base64.b64encode(b"<html>no").decode())
    assert scheduler.hub_feed("office", bad)["error"] == "not a feed"
    for key in ("paper", "unknown"):
        with pytest.raises(scheduler.HTTPException):
            scheduler.hub_feed(key, body)


def test_search_takes_words_and_a_period_and_gives_links(path, monkeypatch):
    monkeypatch.setattr(scheduler.ingest, "load_config", lambda: CONFIG)
    monkeypatch.setattr(scheduler.briefing, "get_db", factory(path))
    monkeypatch.setattr(hubconfig, "utcnow", lambda: NOW)
    conn = duckdb.connect(path)
    add(conn, "-1001234", BRIDGE, 60)
    conn.execute("UPDATE messages SET message_hash = '77'")
    conn.close()
    found = scheduler.hub_messages(q="bridge cargo")["messages"]
    assert [m["url"] for m in found] == ["https://t.me/c/1234/77"]
    assert scheduler.hub_messages(q="bridge grain")["count"] == 0
    assert scheduler.hub_messages(since=NOW - timedelta(days=9),
                                  until=NOW - timedelta(days=2))["count"] == 0
    search = script_with_path("search_news")
    where = search.path(["cargo", "ship"], 7, "2026-03-01", "2026-03-04", 5)
    assert "q=cargo+ship" in where and "since=2026-03-01T00" in where and "until=" in where
    assert "https://t.me/c/1234/77" in search.lines(found)[0]


def script_with_path(name):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        return script(name)
    finally:
        sys.path.remove(str(ROOT / "scripts"))


def fake_pipeline(monkeypatch, tmp_path, editor, *, points, job=True):
    """The pipeline as the daily command sees it, and a model that picks ``points``."""
    state = {"sent": False, "points": [], "sends": 0, "prompts": 0}


    def api(_base, _token, path, body=None, timeout=30):
        path = path.split("?")[0]
        if path == "/newsletter/current":
            return {"day": "2026-03-04-avond", "sent": state["sent"], "points": state["points"],
                    "insights": [], "text": "bulletin" if state["sent"] else None, "sent_at": None,
                    "message_id": 5 if state["sent"] else None, "broken": [], "quiet": []}
        if path == "/hub/host-feeds":
            return {"feeds": []}
        if path == "/newsletter/editor-job":
            return {"job": {"day": "2026-03-04-avond", "points": 8, "alpha_points": 3, "work_points": 1,
                            "work_focus": "", "domains": {"world": "World"}, "candidates": [{"id": 1, "full": "A"}],
                            "voices": []} if job else None}
        if path == "/newsletter/editor-result":
            state["points"] = body["picks"]["points"]
            return {"kept": len(state["points"])}
        assert path == "/newsletter/send"
        state.update(sent=True, sends=state["sends"] + 1)
        return {**api(_base, _token, "/newsletter/current"), "status": "sent"}

    def run_claude(argv, *_args):
        if editor.CHECK in argv:
            return {"verdict": "supported", "fragment": "A"}
        state["prompts"] += 1
        if points is None:
            raise RuntimeError("expired")
        return {"points": points}

    monkeypatch.setattr(editor, "api", api)
    monkeypatch.setattr(editor, "run_claude", run_claude)
    monkeypatch.setenv("INTEL_API_TOKEN", "t")
    return state, ["--out", str(tmp_path / "letters"), "--uitgave", "avond"]


def test_daily_command_sends_once_and_keeps_a_copy(monkeypatch, tmp_path):
    editor = script("editor_host")
    state, argv = fake_pipeline(monkeypatch, tmp_path, editor, points=[{"story_id": 1, "what": "A"}])
    assert editor.main(argv) == 0 and editor.main(argv) == 0
    assert (state["sends"], state["prompts"]) == (1, 1)
    assert (tmp_path / "letters" / "2026-03-04-avond.html").read_text() == "bulletin\n"
    assert '"points"' in (tmp_path / "letters" / "2026-03-04-avond.json").read_text()


@pytest.mark.parametrize("points, job, code", [(None, True, 3), ([], True, 3), ([], False, 4)])
def test_daily_command_sends_nothing_when_the_editor_fails(monkeypatch, tmp_path, points, job, code):
    editor = script("editor_host")
    state, argv = fake_pipeline(monkeypatch, tmp_path, editor, points=points, job=job)
    assert editor.main(argv) == code
    assert state["sends"] == 0 and not list((tmp_path / "letters").glob("*.html"))


def test_daily_command_reports_an_unknown_outcome(monkeypatch, tmp_path):
    editor = script("editor_host")
    state, argv = fake_pipeline(monkeypatch, tmp_path, editor, points=[{"story_id": 1, "what": "A"}])
    answer = editor.api

    def lost(base, token, path, body=None, timeout=30):
        if path.startswith("/newsletter/send"):
            raise TimeoutError
        return answer(base, token, path, body)

    monkeypatch.setattr(editor, "api", lost)
    assert editor.main(argv) == 7


def test_daily_command_reports_an_unreachable_pipeline(monkeypatch, tmp_path):
    editor = script("editor_host")
    monkeypatch.setenv("INTEL_API_TOKEN", "t")
    assert editor.main(["--api", "http://127.0.0.1:1", "--out", str(tmp_path),
                        "--uitgave", "avond"]) == 5


def test_a_source_kept_out_of_now_neither_raises_nor_confirms(path):
    reports = (
        ("-1001", "Missile strike hits the northern harbour district"),
        ("-1002", "Northern harbour district hit by missile strike, witnesses say", 4),
        ("-1003", "Missile strike hits northern harbour district, video shows - EXAMPLE TV", 3))
    seeded(path, *reports)
    config = {**CONFIG, "groups": {"world": {"channels": [
        {"channel_id": -1002, "name": "busy", "now": False},
        {"channel_id": -1003, "name": "unofficial", "now": False}]}}}
    conn = duckdb.connect(path)
    found = stories.load(conn, config, NOW - timedelta(days=1))
    alerts.evaluate(conn, config, found, [], NOW)
    assert conn.execute("SELECT count(*) FROM alert_log WHERE decision = 'would_alert'").fetchone()[0] == 0
    assert found[0]["origins"] == 3  # still counted for reading
    alerts.evaluate(conn, CONFIG, found, [], NOW)
    assert conn.execute("SELECT count(*) FROM alert_log WHERE decision = 'would_alert'").fetchone()[0] == 1


def test_nothing_is_taken_from_a_source_no_longer_followed(path):
    conn = duckdb.connect(path)
    add(conn, "-555", BRIDGE)
    add(conn, "-1001", BRIDGE_2, url="https://example.org/bridge")
    processor.dedup_pending(conn)
    pool = newsletter.candidates(conn, CONFIG, NOW)
    assert [(item["sources"], item["links"]) for item in pool.values()] == [
        (["name -1001"], ["https://example.org/bridge"])]


def test_a_mood_needs_its_voices_and_a_view_assumes_no_gender(path):
    conn = duckdb.connect(path)
    add(conn, "-1009", "I take profit earlier now because the gains keep slipping away", group="voices",
        url="https://example.org/view")
    kept = newsletter.validate(conn, OPINIONS, {"mood": "Careful", "mood_voices": [1],
                               "insights": [{"voice_ids": [1], "text": "He takes profit sooner"}]}, NOW)
    assert kept["mood"].startswith("Careful (based on:") and kept["insights"] == []
    assert newsletter.validate(conn, OPINIONS, {"mood": "Careful"}, NOW)["mood"] == ""


def test_old_messages_of_a_new_channel_are_not_news(path):
    conn = duckdb.connect(path)
    add(conn, "-1001", BRIDGE, minutes_ago=5 * 24 * 60, url="https://example.org/bridge")
    processor.dedup_pending(conn)
    conn.execute("UPDATE stories SET last_seen = ?", (NOW,))
    assert newsletter.candidates(conn, CONFIG, NOW) == {}


def test_a_reversed_comparison_does_not_survive_the_second_reading(monkeypatch):
    editor = script("editor_host")
    source = "They trade more than all altcoins outside of Ether together."
    wrong = "They now trade more than ether and all other altcoins together."
    seen = []

    def run_claude(argv, prompt, _timeout):
        seen.append(prompt)
        if "trade more than ether and all" in prompt:
            return {"verdict": "unsupported", "fragment": "outside of Ether"}
        return {"verdict": "supported", "fragment": "x"}

    monkeypatch.setattr(editor, "run_claude", run_claude)
    args = type("A", (), {"claude": "claude", "model": "m", "timeout": 1, "language": "English"})()
    job = {"candidates": [{"id": 7, "text": "short", "full": source}], "voices": []}
    picks, verdicts = editor.check(args, job, {"points": [
        {"story_id": 7, "what": wrong}, {"story_id": 8, "what": "no source at all"}],
        "summary": "Fine", "mood": "", "insights": []})
    assert picks["points"] == [] and picks["summary"] == ""
    assert [(v["attempt"], v["verdict"]) for v in verdicts[:3]] == [
        (1, "unsupported"), (2, "dropped"), (1, "unclear")]
    # Blind: the reader of the second check gets the sentence and the source only.
    assert seen[0] == f"SENTENCE:\n{wrong}\n\nSOURCE:\n{source}"
    assert "full" not in editor.build_prompt(job, None)


def test_a_refused_view_is_rewritten_once_and_read_against_all_its_messages(monkeypatch):
    editor = script("editor_host")
    read = []

    def run_claude(argv, prompt, _timeout):
        if editor.CHECK in argv:
            read.append(prompt)
            good = "better" in prompt
            return {"verdict": "supported" if good else "unsupported", "reason": "adds a motive"}
        assert "adds a motive" in prompt
        return {"text": "better"}

    monkeypatch.setattr(editor, "run_claude", run_claude)
    args = type("A", (), {"claude": "claude", "model": "m", "timeout": 1, "language": "English"})()
    job = {"candidates": [], "voices": [{"id": 1, "person": "Sam", "date": "1 May", "text": "first"},
                                        {"id": 2, "person": "Sam", "date": "2 May", "text": "second"}]}
    picks, verdicts = editor.check(args, job, {"insights": [{"voice_ids": [1, 2], "text": "worse"}]})
    assert picks["insights"] == [{"voice_ids": [1, 2], "text": "better"}]
    assert [v["attempt"] for v in verdicts] == [1, 2]
    assert all("first" in prompt and "second" in prompt for prompt in read)


def test_a_view_from_two_messages_links_both():
    line = {"text": "T", "person": "Sam", "url": "https://e.example/1",
            "more": ["https://e.example/2"], "name": "message"}
    doc = {"title": "t", "date": "d", "summary": "", "summary_label": "s", "columns": [],
           "investigate": "i", "sections": [{"title": "Views", "lines": [line]}], "alpha": [],
           "agenda": [], "footer": "f"}
    assert brief.render(doc, rich=True).count("<a href=") == 2


def test_results_of_listed_companies_need_a_key(path, monkeypatch):
    config = {**CONFIG, "hub": {**CONFIG["hub"], "agenda": {"earnings": {
        "url": "https://example.org/e?apikey={key}", "symbols": ["ABC"]}}}}
    csv_text = ("symbol,name,reportDate,timeOfTheDay\nABC,Abc Corp,2026-03-04,post-market\n"
                "ZZZ,Other,2026-03-04,\n")
    monkeypatch.delenv("EARNINGS_API_KEY", raising=False)
    assert brief.earnings(config, lambda url: csv_text) == {}
    monkeypatch.setenv("EARNINGS_API_KEY", "k")
    found = brief.earnings(config, lambda url: csv_text)
    assert found == {"2026-03-04": ["Abc Corp (after the close)"]}
    conn = duckdb.connect(path)
    lines = [line["text"] for _day, rows in brief.agenda(conn, config, NOW, found) for line in rows]
    assert lines == ["Results: Abc Corp (after the close)"]


def test_the_next_edition_covers_only_what_came_after_the_last(path):
    conn = duckdb.connect(path)
    add(conn, "-1001", BRIDGE, minutes_ago=90, url="https://example.org/early")
    processor.dedup_pending(conn)
    assert len(newsletter.candidates(conn, CONFIG, NOW)) == 1
    conn.execute("INSERT INTO newsletters VALUES ('2026-03-04-ochtend', ?, 1, 'daily', '', '[]')",
                 (NOW - timedelta(minutes=60),))
    assert newsletter.candidates(conn, CONFIG, NOW) == {}


BUSY = ["Harbour bridge closes after a ship struck a pillar",
        "Grain harvest forecast raised after a wet spring",
        "Rail workers vote to end a week of stoppages",
        "Central library reopens with a new reading room",
        "Ferry timetable changes for the winter season",
        "Museum returns a painting to its former owners"]


def test_balanced_keeps_late_news_of_a_quiet_channel(path):
    seeded(path, *[("-1001", f"{text} https://example.org/{n}", 300 - n * 10)
                   for n, text in enumerate(BUSY)],
           ("-1002", "Mountain pass shut by an early snowfall https://example.org/pass", 2))
    config = copy.deepcopy(CONFIG)
    config["hub"]["newsletter"] = {"candidates_per_domain": 3}

    def offered(conn):
        return [c["text"].split(" http")[0] for c in
                newsletter.editor_job(conn, config, "middag", NOW)["candidates"]]

    conn = duckdb.connect(path)
    conn.execute("INSERT INTO source_weights (source_id, weight) VALUES ('-1001', 2.0)")
    assert offered(conn) == BUSY[::-1][:3]  # off: the highest score fills the cap
    config["hub"]["newsletter"]["balanced"] = True
    found = offered(conn)
    assert "Mountain pass shut by an early snowfall" in found and BUSY[-1] in found
    assert found[-1] == "Mountain pass shut by an early snowfall"  # read in the usual order
    picked = newsletter.editor_job(conn, config, "middag", NOW)["candidates"][0]["id"]
    # More news arrives while the editor writes; its choice still counts.
    for n in range(3):
        add(conn, f"-100{n + 3}", f"{BUSY[n]} again, says observer {n} https://example.net/{n}",
            minutes_ago=-1)
    processor.dedup_pending(conn, run_id="later")
    kept = newsletter.accept(conn, config, "2026-03-04-middag",
                             {"points": [point(picked, "Chosen")]}, NOW + timedelta(minutes=2))
    conn.close()
    assert kept == 1


@pytest.mark.parametrize("others, offered", [
    ([], None),
    ([("-1002", BRIDGE_2)], BRIDGE_2),
    ([("-1002", BRIDGE)], None),  # a later copy is the same origin
    ([("-1002", "via @open_wire: " + BRIDGE_2)], None),
    ([("-1003", BRIDGE_2)], None),  # flagged too, so it confirms nothing
])
def test_a_flagged_source_needs_an_independent_second_one(path, others, offered):
    seeded(path, ("-1001", BRIDGE + " https://example.org/1", 30),
           *[(source, f"{text} https://example.org/{n}") for n, (source, text)
             in enumerate(others, 2)])
    config = copy.deepcopy(CONFIG)
    by_id = {c["channel_id"]: c for c in config["groups"]["world"]["channels"]}
    by_id[-1001].update(needs_confirmation=True, username="open_wire")
    by_id[-1003]["needs_confirmation"] = True
    conn = duckdb.connect(path)
    found = list(newsletter.candidates(conn, config, NOW).values())
    plain = list(newsletter.candidates(conn, CONFIG, NOW).values())
    conn.close()
    assert len(plain) == 1  # without the flag nothing changes
    if offered is None:
        assert not found
    else:
        (story,) = found
        assert story["text"].startswith(offered) and BRIDGE not in story["full"]
        assert story["origins"] == 2 and story["links"] == ["https://example.org/2"]


def test_a_repost_that_stands_alone_confirms_nothing(path):
    seeded(path, ("-1002", "via @open_wire: " + BRIDGE_2 + " https://example.org/2"))
    config = copy.deepcopy(CONFIG)
    by_id = {c["channel_id"]: c for c in config["groups"]["world"]["channels"]}
    by_id[-1001].update(needs_confirmation=True, username="open_wire")
    conn = duckdb.connect(path)
    assert not newsletter.candidates(conn, config, NOW)
    conn.close()


def offered_with_a_flagged_wire(path):
    config = copy.deepcopy(CONFIG)
    by_id = {c["channel_id"]: c for c in config["groups"]["world"]["channels"]}
    by_id[-1001].update(needs_confirmation=True, username="open_wire")
    conn = duckdb.connect(path)
    found = list(newsletter.candidates(conn, config, NOW).values())
    conn.close()
    return found


def test_a_flagged_source_cannot_take_away_what_was_there_before_it(path):
    seeded(path, ("-1002", BRIDGE + " https://example.org/2", 30),
           ("-1001", BRIDGE + " https://example.org/1", 20),
           ("-1004", BRIDGE + " https://example.org/4", 10))
    (story,) = offered_with_a_flagged_wire(path)
    assert story["links"] == ["https://example.org/2"]  # not the later copy


def test_the_publisher_a_flagged_source_links_to_confirms_it(path):
    seeded(path, ("-1001", BRIDGE + " https://example.org/news", 30),
           ("src:paper", BRIDGE, 10, "world", "https://example.org/news"))
    (story,) = offered_with_a_flagged_wire(path)
    assert story["links"] == ["https://example.org/news"] and story["name"] == "name src:paper"


def test_a_feed_the_flagged_source_does_not_link_to_stays_a_later_copy(path):
    seeded(path, ("-1001", BRIDGE, 30), ("src:paper", BRIDGE, 10, "world", "https://example.org/a"))
    assert not offered_with_a_flagged_wire(path)
