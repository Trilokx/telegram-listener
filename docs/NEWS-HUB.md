# News hub

The listener and a few free sources are stored silently. Up to three bulletins a day,
and only what is really urgent, reaches the owner's private chat with a bot.
Read the channels themselves in Telegram.

```text
Telegram channels ─┐                                  ┌─ bulletin, three editions
RSS / Atom         ├─ messages ─ stories (local match)─┼─ "Now" (off by default)
Hacker News        │   (all kept)                      └─ search, REST API, intel-mcp
Techmeme           │
Polymarket ────────┘
```

## Behaviour

- **Stories.** A message joins a story from the last 24 hours when it shares a
  link or its wording is close. Independent *origins* are counted, not channels:
  the same channel, link, named reporter or near-identical text is one origin.
- **Editions.** `ochtend`, `middag` and `avond`, each sent at most once a day,
  silently, without buttons. An edition covers what is new since the previous
  one (at most 36 hours). When the editor fails nothing is sent.
- **Contents.** At most `newsletter.points` (8) news points across the sections
  of `brief.domains`, at most `alpha.brief_lines` (3) signals or prediction
  markets, a price table, a short block with views from `opinion` groups and an
  agenda for today, tomorrow and known closures. Signals and agenda are folded.
- **Checks.** A point must name a candidate that was handed out; its numbers must
  stand in that source and its link comes from the database. `candidates_per_source`
  and `points_per_source` keep one channel from filling the bulletin.
- **Second reading.** Each point, view, mood line and the summary is read again
  on the host, by itself and with only its source (the whole messages, not a
  linked article that was never fetched). Anything not clearly supported is
  dropped. The verdicts are saved as `<day>-<edition>-check.json`.
- **Fresh and followed.** A story older than 36 hours is not news, even when a
  newly joined channel delivers it today. Nothing is taken or linked from a
  source that is no longer configured. A channel's `username` turns its message
  links into ones anyone can open.
- **Views.** A group with `opinion: true` is never news and never an origin. Its
  messages of the last `brief.voice_hours` (72) are offered for the views block,
  with the date; a printed one is not offered again.
- **Numbers from code.** Prices (`brief.prices_url`), trending themes
  (`brief.themes_url`), attention (symbols more than two channels mention, price
  symbols left out) and the agenda are not written by the model. Settled
  prediction markets are left out; `agenda.only` keeps a source to the lines that
  match a pattern.
- **Layout.** A Telegram rich message; plain HTML when the Bot API refuses it.
- **Newsletter sources.** `kind: newsletter` feeds are stored in full. They join
  no story, are never posted and count for nothing in "Now". The editor gets a
  shortened copy (`newsletter.letters`, `letters_per_source`, `letter_chars`),
  takes out the concrete point and links to the piece. `work_points` (default 1)
  caps points about work and running a business (`work_groups`, `work_focus`).
- **Now.** Official fixed events, several channels with independent origins, and
  price shocks confirmed by news are written to the `alert_log` table with what
  would happen (sound, silent, suppressed) and what was rejected. They are sent
  only with `now.send: true`. Several channels count from `strong_origins` (3)
  independent origins, or from `cluster_origins` (2) with an `impact_words` hit.
  A headline that only says a price passed a level never counts. Within
  `follow_hours` a later cluster naming the same subject is the same event, and
  at most `daily_cap` (3) a day are kept, crisis headlines excepted. Between
  `quiet_from` and `quiet_to` only crisis headlines go out; between `work_from`
  and `work_to` alerts arrive without sound (make them equal to switch that off).
  A channel or source with `now: false` neither raises nor confirms an alert.
- **Host feeds.** A source with `fetch: host` is for a publisher that refuses the
  container: the daily command requests it from the host, with an honest
  User-Agent, and hands it in. A publisher that refuses that too stays off.
- **The bot** only sends, to `TELEGRAM_OWNER_ID`. It reads nothing and has no
  commands or buttons.
- **Model use.** None in the pipeline unless `INTEL_LLM_ENABLED=true`. The
  editor is the Claude CLI on the host, on your subscription, with no tools;
  source text is passed as data and only existing story ids and links are
  accepted back. Keep paid "extra usage" off on the account.

## Commands

One edition, to run from any scheduler on the host:

```bash
INTEL_API_TOKEN=... python3 scripts/editor_host.py \
  --profile ~/private/profile.md --language English --uitgave avond
```

It writes `<day>-<edition>.json` (points, mood and views) and `.html` to
`~/.local/state/telegram-listener/nieuwsbrief` (`--out`). Running the same edition
again sends nothing and rewrites the copy.

| Exit code | Meaning |
|---|---|
| 0 | Sent, now or earlier. |
| 2 | API token or chat settings missing. |
| 3 | The editor failed or gave nothing usable; nothing sent. |
| 4 | Nothing to choose from. |
| 5 | Pipeline unreachable. |
| 6 | Sending failed and nothing arrived; run again. |
| 7 | Unknown whether it arrived; look in the chat. It is not sent again. |

Searching what came in, read only:

```bash
INTEL_API_TOKEN=... python3 scripts/search_news.py rate decision --dagen 7
INTEL_API_TOKEN=... python3 scripts/search_news.py --van 2026-01-01 --tot 2026-01-31 outage
```

## Daily note

Optional. Put the absolute path of a folder, such as a Markdown vault, in the
plain-text file `~/.local/state/telegram-listener/config/daily-note-dir` (next
to the `--out` folder). After a bulletin has gone out,
`scripts/daily_note.py` then keeps that day's editions in one note,
`YYYY-MM-DD--daily--nieuwsbrieven.md`: per point a heading, a short line and a
link. No model is involved and nothing is sent. Only the text between its own
marker comments is replaced; your own text stays. Source text is stripped of
links, tags and markup, and addresses of tracking parts. A note that cannot be
written is reported on stderr and changes nothing about sending.

```bash
python3 scripts/daily_note.py                   # every day that still has copies
python3 scripts/daily_note.py --dag 2026-01-31  # one day
```

Switch it off by removing the file.

## Fixed morning layout

Off unless `hub.morning.enabled`. The morning edition then has a fixed Telegram
HTML layout: a short lead, one section per domain with a price table where
configured, a block on what the opinion channels do, and what to watch today.

- **Figures come from code.** Prices and 24-hour changes, funding and open
  interest, the 10-year yield, prediction-market moves (at least 3 points on a
  liquid market), message counts, insider filings, market opening hours in the
  reader's time zone and the agenda. A figure that cannot be had is left out; a
  yield older than four days too.
- **The model only words.** Every number in its text has to stand in that
  sentence's own source, a second reading checks each sentence (a refused one is
  rewritten once and read again), and links come from the database.
- **Lookups are bounded.** At most three web searches of posts on X through
  ScrapeCreators (two are planned), counted against a shared limit of 40 a day,
  and at most three linked pages, read with an honest User-Agent and only when
  `robots.txt` allows it. The key is read from `~/.config/last30days/.env`.
- **Checked before sending.** Allowed tags and nesting, escaping, link names that
  are not bare domains, at most 3200 visible characters. A longer draft loses items, the least important first; the first point of a required section and the builder point stay.
- **Sources.** A point needs a web page or a single post; no chat channel, no
  bare profile. The `required` sections are refilled when every point fails, and
  `builder_section` holds points for builders (one less than its room) and at
  most one other story; those are trimmed last.
- **Voices.** Under eight messages, or without agreement between two channels,
  the block is one line. `voice_groups` adds groups to the opinion channels.
- **Fallback.** When anything fails before delivery (switched off, pipeline not
  updated, model, time, checks, Telegram refusing), the ordinary morning
  bulletin goes out, once. When delivery is unknown, nothing else is sent.
- **Time.** The attempt gets 240 seconds; the ordinary bulletin fits after it.

```yaml
hub:
  morning:
    enabled: true
    order: [world, markets, tech]   # domain keys of hub.brief.domains
    room: {tech: 4}                 # points per section, default 2
    guidance: {tech: "Releases that matter to builders."}
    reader: ""                      # one line about the reader
    home: {flag: "", name: ""}      # optional country filter
    labels: {}                      # see services/intel-pipeline/morning.py
    macro_section: markets
    required: [world]               # sections that always carry news
    builder_section: tech
    theme_names: {}                 # other theme names than in the other editions
    words: {}                       # prediction-market outcome names to reword
    perps: {dex: "", symbols: {}}   # perpetuals in the macro table
    assets: []                      # second table; default now.price_symbols
    yield_url: null                 # Treasury XML feed, "{month}" = YYYYMM
    insider_min: 1000000
    voice_groups: []
```

Try it without sending anything:

```bash
INTEL_API_TOKEN=... python3 scripts/editor_host.py --uitgave ochtend \
  --proef /tmp/preview.html
```

Switch it off with `enabled: false`; no restart or code change is needed.

## Signals

`hub.alpha` is off by default. Each entry under `hub.alpha.sources` names an
`adapter` (`alpha_sources.ADAPTERS`), `enabled`, `interval_minutes` and the
addresses it reads; no address is built into the code. Read each source's terms
before switching it on. Signals are stored and measured; only the ones that
matter reach the newsletter, and hard ones are also judged by "Now". How each
kind has done is at `/hub/signals`; below twenty observations no conclusion is
drawn. No model is involved and nothing is advice.
Wording can be replaced under `hub.alpha.texts`. A signal that had already been
public for more than `backlog_hours` (48) when first seen is stored but never
listed in the newsletter, passed to "Now" or measured.

## Configuration

`hub` and `sources` live in the runtime `groups.yaml`; see the comments there
and `services/intel-pipeline/hubconfig.py` for every key and its default.
`hub.topics` defines the topics a story can carry (name, keywords) and
`hub.group_topics` maps message groups to them. Set retention with the
`retention` block, for a year of history for example `messages_days: 365` and
`stories_days: 365`.

| Variable | Meaning |
|---|---|
| `TELEGRAM_BOT_TOKEN` | The bot that sends. |
| `TELEGRAM_OWNER_ID` | Your numeric user id; everything goes to this private chat. |
| `EARNINGS_API_KEY` | Optional key for company results in the agenda (`hub.agenda.earnings`: `url` with `{key}`, `symbols`, `name`, `page`). Check the provider's terms; a free Alpha Vantage key is for personal use. |
| `SEC_CONTACT_EMAIL` | Contact address for sources that require one in the User-Agent. |

With `hub.enabled: true` the older scheduled briefings and alerts do not run.

## Set up

1. Create a bot with BotFather and send it one message from your own account.
2. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_OWNER_ID` and `hub.enabled: true`, then
   restart.
3. Run the daily command once a day. Set `hub.now.send: true` for urgent news.

## Roll back

Set `hub.enabled: false` and restart to return to the previous jobs, or check
out the previous version and rebuild. The schema changes only add tables and
columns, so older code reads the same database. Take a copy of the database
before the first start of the new version.

## Trying it on history

`scripts/replay.py` groups a copy of stored messages and applies the Now rules,
reading the original read-only.
