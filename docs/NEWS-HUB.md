# News hub

The listener and a few free sources are stored silently. One newsletter a day,
and only what is really urgent, reaches the owner's private chat with a bot.
Read the channels themselves in Telegram.

```text
Telegram channels ─┐                                  ┌─ newsletter, once a day
RSS / Atom         ├─ messages ─ stories (local match)─┼─ "Now" (off by default)
Hacker News        │   (all kept)                      └─ search, REST API, intel-mcp
Techmeme           │
Polymarket ────────┘
```

## Behaviour

- **Stories.** A message joins a story from the last 24 hours when it shares a
  link or its wording is close. Independent *origins* are counted, not channels:
  the same channel, link, named reporter or near-identical text is one origin.
- **Newsletter.** At most `newsletter.points` (5), today's agenda and at most
  `alpha.brief_lines` (3) signals that are hard or score at least
  `alpha.brief_min_score`. One command chooses, sends and keeps a copy (below).
  It is sent once a day, silently, without buttons. When the editor fails nothing
  is sent: there is no shortened version.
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

The daily newsletter, to run from any scheduler on the host:

```bash
INTEL_API_TOKEN=... python3 scripts/editor_host.py \
  --profile ~/private/profile.md --language English
```

It writes `<day>.json` (per point `what`, `why`, `link`, `belang` with `hoog` or
`normaal`, and `uitzoeken`, filled for at most one point) and `<day>.txt` to
`~/.local/state/telegram-listener/nieuwsbrief` (`--out`). Running it again the
same day sends nothing and rewrites the copy.

| Exit code | Meaning |
|---|---|
| 0 | Sent, now or earlier today. |
| 2 | API token or chat settings missing. |
| 3 | The editor failed or gave nothing usable; nothing sent. |
| 4 | Nothing to choose from. |
| 5 | Pipeline unreachable. |
| 6 | Sending failed; run again. |

Searching what came in, read only:

```bash
INTEL_API_TOKEN=... python3 scripts/search_news.py rate decision --dagen 7
INTEL_API_TOKEN=... python3 scripts/search_news.py --van 2026-01-01 --tot 2026-01-31 outage
```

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
