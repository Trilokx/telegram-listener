# News hub

One private Telegram group as the reading place, fed by the listener and a few
free sources. Everything is stored; only what passes a threshold is posted.

```text
Telegram channels ─┐                       ┌─ topics: one message per story, silent
RSS / Atom         ├─ messages ─ stories ──┼─ newsletter (at most five points)
Hacker News        │   (kept)    (local    ├─ "Now" rules: shadow log only
Techmeme           │              match)   └─ REST API and intel-mcp for agents
Polymarket ────────┘
```

## Behaviour

- **Stories.** A message joins a story from the last 24 hours when it shares a
  link or its wording is close. Independent *origins* are counted, not channels:
  the same channel, link, named reporter or near-identical text is one origin.
- **Topics.** A story gets a message once it has `min_origins` origins, or comes
  from a source marked `official` or `publish_single`. The message is edited
  when the story changes. `daily_cap` limits each topic. Stories older than
  twelve hours are not posted.
- **Newsletter.** Due at `newsletter.workday` (07:15) or `newsletter.free_day`
  (09:00; weekends, Dutch public holidays and `extra_free_days`). If the host
  editor has delivered a selection it is used, otherwise a rules version. Broken
  and unusually quiet sources are listed at the bottom.
- **Newsletter sources.** `kind: newsletter` feeds are stored in full. They join
  no story, are never posted and count for nothing in "Now". The editor gets a
  shortened copy (`newsletter.letters`, `letters_per_source`, `letter_chars`),
  takes out the concrete point and links to the piece. `work_points` (default 1)
  caps points about work and running a business (`work_groups`, `work_focus`).
- **Now.** Official fixed events, several channels with independent origins, and
  price shocks confirmed by news are written to the `alert_log` table with what
  would have happened (sound, silent, suppressed) and what was rejected. There
  is no code path from these rules to Telegram. Several channels count from
  `strong_origins` (3) independent origins, or from `cluster_origins` (2) with
  an `impact_words` hit. A headline that only says a price passed a level never
  counts. Within `follow_hours` a later cluster naming the same subject is the
  same event (`broad_words` are no subject; crisis headlines are exempt), and at
  most `daily_cap` a day are kept, crisis headlines excepted.
- **Bot.** Buttons Useful, Noise, Mute 7 days and Investigate (recorded only).
  `/sources` lists sources with on/off; forwarding a channel post or sending a
  `t.me` or feed link proposes adding it. Switching off only stops reading; the
  account never joins or leaves a chat. Updates from anyone but
  `TELEGRAM_OWNER_ID` are ignored.
- **Model use.** None in the pipeline unless `INTEL_LLM_ENABLED=true`. The
  newsletter editor is the Claude CLI on the host, on your subscription, with no
  tools; source text is passed as data and only existing story ids and links are
  accepted back. Keep paid "extra usage" off on the account.

## Signals

`hub.alpha` is off by default. Each entry under `hub.alpha.sources` names an
`adapter` (`alpha_sources.ADAPTERS`), `enabled`, `interval_minutes` and the
addresses it reads; no address is built into the code. Read each source's terms
before switching it on. Each signal is offered once, with the time it happened
and was seen, one sentence with the number, its source and its certainty, at
most `daily_cap` a day and silently. The newsletter adds today's agenda, at most
`brief_lines` signals and, once a week, how each kind has done; below twenty
observations no conclusion is drawn. No model is involved and nothing is advice.
Wording can be replaced under `hub.alpha.texts`. A signal that had already been
public for more than `backlog_hours` (48) when first seen is stored but never
offered, listed in the newsletter, passed to "Now" or measured.

## Configuration

`hub` and `sources` live in the runtime `groups.yaml`; see the comments there
and `services/intel-pipeline/hubconfig.py` for every key and its default.
`hub.topics` defines the topics (name, keywords, `min_origins`, `daily_cap`) and
`hub.group_topics` maps message groups to them. Set retention with the
`retention` block, for a year of history for example `messages_days: 365` and
`stories_days: 365`.

| Variable | Meaning |
|---|---|
| `TELEGRAM_BOT_TOKEN` | A bot of its own: it polls for button presses. |
| `TELEGRAM_HUB_CHAT_ID` | The private forum group. |
| `TELEGRAM_OWNER_ID` | The only user the bot obeys. |
| `SEC_CONTACT_EMAIL` | Contact address for sources that require one in the User-Agent. |

With `hub.enabled: true` the older scheduled briefings and alerts do not run.

## Set up

1. Create a bot with BotFather, and a private group with **Topics** enabled.
   Add the bot as administrator with permission to manage topics.
2. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_OWNER_ID`, restart, and send `/id` in
   the group. Put the chat id in `TELEGRAM_HUB_CHAT_ID`.
3. Set `hub.enabled: true`, restart, then create the topics once:

   ```bash
   curl -X POST -H "Authorization: Bearer $INTEL_API_TOKEN" \
     http://127.0.0.1:8005/run/setup-topics
   ```

4. Run the editor on the host every five minutes (cron or launchd):

   ```bash
   INTEL_API_TOKEN=... python3 scripts/editor_host.py \
     --profile ~/private/profile.md --language English
   ```

   It does nothing outside the 45 minutes before and three hours after the
   newsletter is due. The second selection it stores is made without a profile,
   as a check on the first.

## Roll back

Set `hub.enabled: false` and restart to return to the previous jobs, or check
out the previous version and rebuild. The schema changes only add tables and
columns, so older code reads the same database. Take a copy of the database
before the first start of the new version.

## Trying it on history

`scripts/replay.py` groups a copy of stored messages and applies the Now rules,
reading the original read-only.
