"""Telegram bot: delivery into the topics and control by one configured user."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta

import httpx

import hubconfig
import processor
import sources
import stories
import storage

log = logging.getLogger("intel-pipeline.bot")

_TME_RE = re.compile(r"^(?:https?://)?t\.me/([A-Za-z][A-Za-z0-9_]{3,})(?:/\d+)?/?$")


class BotApi:
    """Bot API calls. The token is part of the URL, so errors are never echoed."""

    def __init__(self, token: str) -> None:
        self._base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, http_timeout: float = 15, **payload):
        try:
            response = httpx.post(self._base + method, json=payload, timeout=http_timeout)
            data = response.json()
        except Exception as exc:
            log.warning("Bot API %s failed (%s)", method, type(exc).__name__)
            return None
        if not data.get("ok"):
            log.warning("Bot API %s refused (%s)", method, data.get("error_code"))
            return None
        return data.get("result")


class Delivery:
    """Silent sends into the topics of the private group."""

    def __init__(self, api: BotApi, chat_id: str, topic_ids: dict[str, int]) -> None:
        self.api, self.chat_id, self.topic_ids = api, chat_id, topic_ids

    def send(self, topic: str, text: str, buttons: list) -> int | None:
        thread = self.topic_ids.get(topic)
        if thread is None:
            return None  # never drop messages into the general thread
        result = self.api.call(
            "sendMessage", chat_id=self.chat_id, message_thread_id=thread, text=text,
            disable_notification=True, link_preview_options={"is_disabled": True},
            reply_markup={"inline_keyboard": buttons},
        )
        return result.get("message_id") if result else None

    def edit(self, message_id: int, text: str, buttons: list) -> bool:
        return self.api.call(
            "editMessageText", chat_id=self.chat_id, message_id=message_id, text=text,
            link_preview_options={"is_disabled": True},
            reply_markup={"inline_keyboard": buttons},
        ) is not None


def state_get(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM hub_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def state_set(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO hub_state VALUES (?, ?)", (key, str(value)))


def topic_names(hub: dict) -> dict[str, str]:
    return {**hub["fixed_topic_names"], **{k: v["name"] for k, v in hub["topics"].items()}}


def topic_ids(conn) -> dict[str, int]:
    return {
        key.split(":", 1)[1]: int(value)
        for key, value in conn.execute(
            "SELECT key, value FROM hub_state WHERE key LIKE 'topic:%'").fetchall()
    }


def setup_topics(conn_factory, config: dict, api: BotApi, chat_id: str) -> dict[str, int]:
    """Create the missing forum topics once and remember their ids."""
    hub = hubconfig.settings(config)
    with storage.LOCK:
        conn = conn_factory()
        try:
            known = topic_ids(conn)
            for key, name in topic_names(hub).items():
                if key in known:
                    continue
                result = api.call("createForumTopic", chat_id=chat_id, name=name)
                if result:
                    state_set(conn, f"topic:{key}", result["message_thread_id"])
                    known[key] = result["message_thread_id"]
        finally:
            conn.close()
    return known


def delivery_from_env(conn_factory) -> Delivery | None:
    """None until token, group and topics are all set up."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_HUB_CHAT_ID", "").strip()
    if not token or not chat_id:
        return None
    with storage.LOCK:
        conn = conn_factory()
        try:
            ids = topic_ids(conn)
        finally:
            conn.close()
    return Delivery(BotApi(token), chat_id, ids) if ids else None


class Gateway:
    """The two gateway calls needed to add a channel the account already joined."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.headers = url, {"Authorization": f"Bearer {token}"}

    def dialogs(self) -> list[dict]:
        response = httpx.get(f"{self.url}/dialogs", headers=self.headers,
                             params={"limit": 500}, timeout=30)
        response.raise_for_status()
        return response.json().get("dialogs", [])

    def add_channel(self, channel_id: int, name: str) -> None:
        httpx.post(f"{self.url}/channels", headers=self.headers, timeout=15,
                   json={"channel_id": channel_id, "name": name}).raise_for_status()


def _source_list(conn, config: dict, labels: dict) -> list[list[dict]]:
    sources.sync(conn, config)
    disabled = sources.disabled_ids(conn)
    entries = conn.execute(
        "SELECT source_id, name FROM source_state WHERE source_id LIKE 'src:%'").fetchall()
    entries += conn.execute("SELECT CAST(channel_id AS VARCHAR), name FROM channels").fetchall()
    buttons = [
        {"text": f"{name} · {labels['off' if source_id in disabled else 'on']}",
         "callback_data": f"s:{source_id}"}
        for source_id, name in sorted(entries, key=lambda e: e[1].casefold())
    ]
    return [buttons[i:i + 2] for i in range(0, min(len(buttons), 98), 2)]


def toggle(conn, source_id: str) -> bool:
    """Switch reading on or off. Never leaves a channel. Returns the new state."""
    row = conn.execute(
        "SELECT enabled FROM source_state WHERE source_id = ?", (source_id,)).fetchone()
    if row:
        conn.execute(
            "UPDATE source_state SET enabled = ?, "
            "added_by = CASE WHEN added_by = 'config' THEN 'choice' ELSE added_by END "
            "WHERE source_id = ?", (not row[0], source_id))
        return not row[0]
    channel = conn.execute(
        "SELECT name FROM channels WHERE CAST(channel_id AS VARCHAR) = ?", (source_id,)
    ).fetchone()
    if not channel:
        raise ValueError("unknown source")
    conn.execute(
        "INSERT INTO source_state (source_id, name, kind, enabled, added_by) "
        "VALUES (?, ?, 'telegram', FALSE, 'bot')", (source_id, channel[0]))
    return False


def _story_action(conn, config: dict, code: str, story_id: int, now) -> bool:
    found = stories.load(conn, config, now, story_ids=[story_id])
    if not found:
        return False
    story = found[0]
    if code in "un":
        vote = "up" if code == "u" else "down"
        if conn.execute("SELECT 1 FROM feedback WHERE story_id = ? AND vote = ?",
                        (story_id, vote)).fetchone():
            return True
        first = story["messages"][0]
        current = conn.execute("SELECT weight FROM source_weights WHERE source_id = ?",
                               (first["source_id"],)).fetchone()
        weight = processor.adjusted_source_weight(current[0] if current else 1.0, vote)
        conn.execute("INSERT INTO feedback (msg_id, story_id, vote) VALUES (?, ?, ?)",
                     (first["id"], story_id, vote))
        conn.execute("INSERT OR REPLACE INTO source_weights VALUES (?, ?, ?)",
                     (first["source_id"], weight, now))
    elif code == "m":
        conn.execute("INSERT OR REPLACE INTO mutes VALUES (?, ?, ?)",
                     (story_id, story["headline"], now + timedelta(days=7)))
    else:
        conn.execute("INSERT OR IGNORE INTO investigations VALUES (?, ?)", (story_id, now))
    return True


def _proposal(message: dict) -> dict | None:
    """What the owner asks to add, from a forwarded post or a link."""
    chat = (message.get("forward_origin") or {}).get("chat") or message.get("forward_from_chat")
    if chat and chat.get("type") == "channel":
        return {"type": "channel", "id": chat["id"], "name": chat.get("title") or str(chat["id"])}
    text = (message.get("text") or "").strip()
    match = _TME_RE.match(text)
    if match:
        return {"type": "username", "name": match.group(1)}
    if re.fullmatch(r"https?://\S+", text):
        return {"type": "feed", "url": text, "name": text.split("/")[2]}
    return None


def _confirm(conn_factory, config: dict, proposal: dict, gateway, labels: dict) -> str:
    if proposal["type"] == "feed":
        key = "bot-" + processor.extract_signal_hash(proposal["url"])[:10]
        spec = {"key": key, "kind": "rss", "name": proposal["name"], "url": proposal["url"],
                "group": "general", "interval": 15, "timeout": 15.0, "enabled": True,
                "official": False, "quiet_hours": 168.0}
        try:
            if not sources.fetch(spec):
                return labels["bad_link"]
        except Exception:
            return labels["bad_link"]
        with storage.LOCK:
            conn = conn_factory()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO source_state (source_id, name, kind, url, "
                    "group_name, enabled, added_by, spec) VALUES (?, ?, 'rss', ?, 'general', "
                    "TRUE, 'bot', ?)",
                    (f"src:{key}", spec["name"], spec["url"], json.dumps(spec)))
            finally:
                conn.close()
        return f"{labels['added']}: {spec['name']}"
    try:
        wanted = str(proposal.get("id", "")).removeprefix("-100")
        dialog = next(
            (d for d in gateway.dialogs()
             if str(d["id"]).removeprefix("-100") == wanted
             or (proposal["type"] == "username"
                 and str(d.get("username") or "").lower() == proposal["name"].lower())),
            None,
        )
        if dialog is None:
            return labels["not_joined"]
        channel_id = int(dialog["id"])
        gateway.add_channel(channel_id, dialog["name"])
    except Exception as exc:
        log.warning("Adding a channel failed (%s)", type(exc).__name__)
        return labels["bad_link"]
    with storage.LOCK:
        conn = conn_factory()
        try:
            conn.execute("UPDATE source_state SET enabled = TRUE WHERE source_id = ?",
                         (str(channel_id),))
        finally:
            conn.close()
    return f"{labels['added']}: {dialog['name']}"


def handle_update(conn_factory, config: dict, api, update: dict, owner_id: int,
                  gateway=None, now=None) -> None:
    """Act on one update. Anyone but the configured user is ignored without a reply."""
    now = now or hubconfig.utcnow()
    labels = hubconfig.settings(config)["labels"]
    callback = update.get("callback_query")
    message = update.get("message")
    sender = ((callback or message or {}).get("from") or {}).get("id")
    if sender != owner_id:
        return
    if callback:
        code, _, value = str(callback.get("data", "")).partition(":")
        answer, markup, edit_text = labels["recorded"], None, None
        where = callback.get("message") or {}
        if code in {"a", "c"}:
            with storage.LOCK:
                conn = conn_factory()
                try:
                    raw = state_get(conn, f"pending:{value}")
                    conn.execute("DELETE FROM hub_state WHERE key = ?", (f"pending:{value}",))
                finally:
                    conn.close()
            if raw:
                edit_text = (_confirm(conn_factory, config, json.loads(raw), gateway, labels)
                             if code == "a" else labels["cancelled"])
        else:
            with storage.LOCK:
                conn = conn_factory()
                try:
                    if code == "s":
                        answer = labels["on" if toggle(conn, value) else "off"]
                        markup = _source_list(conn, config, labels)
                    elif code not in {"u", "n", "m", "i"} or not value.isdigit() or not (
                        _story_action(conn, config, code, int(value), now)
                    ):
                        answer = "?"
                except ValueError:
                    answer = "?"
                finally:
                    conn.close()
        api.call("answerCallbackQuery", callback_query_id=callback["id"], text=answer)
        target = {"chat_id": (where.get("chat") or {}).get("id"),
                  "message_id": where.get("message_id")}
        if markup is not None:
            api.call("editMessageReplyMarkup", reply_markup={"inline_keyboard": markup}, **target)
        if edit_text:
            api.call("editMessageText", text=edit_text, **target)
        return
    if not message:
        return
    reply = {"chat_id": message["chat"]["id"], "disable_notification": True}
    if message.get("message_thread_id") and message.get("is_topic_message"):
        reply["message_thread_id"] = message["message_thread_id"]
    text = (message.get("text") or "").strip()
    command = text.split()[0].split("@")[0] if text.startswith("/") else None
    if command in {"/sources", "/bronnen"}:
        with storage.LOCK:
            conn = conn_factory()
            try:
                markup = _source_list(conn, config, labels)
            finally:
                conn.close()
        api.call("sendMessage", text=labels["sources"],
                 reply_markup={"inline_keyboard": markup}, **reply)
        return
    if command == "/id":
        api.call("sendMessage", text=f"chat {message['chat']['id']} · user {sender}", **reply)
        return
    proposal = _proposal(message)
    if proposal is None:
        private = message["chat"].get("type") == "private"
        if private or command:
            api.call("sendMessage", text=labels["unknown_source"], **reply)
        return
    token = processor.extract_signal_hash(json.dumps(proposal, sort_keys=True))[:12]
    with storage.LOCK:
        conn = conn_factory()
        try:
            state_set(conn, f"pending:{token}", json.dumps(proposal))
        finally:
            conn.close()
    api.call("sendMessage", text=f"{labels['add']}: {proposal['name']}?", reply_markup={
        "inline_keyboard": [[{"text": labels["add"], "callback_data": f"a:{token}"},
                             {"text": labels["cancel"], "callback_data": f"c:{token}"}]]},
        **reply)


def poll_once(conn_factory, config: dict, api, owner_id: int, gateway) -> None:
    """One long poll; the offset survives restarts."""
    with storage.LOCK:
        conn = conn_factory()
        try:
            offset = int(state_get(conn, "offset") or 0)
        finally:
            conn.close()
    updates = api.call("getUpdates", http_timeout=40, timeout=25, offset=offset, limit=20,
                       allowed_updates=["message", "callback_query"])
    if updates is None:
        raise ConnectionError("getUpdates failed")
    for update in updates:
        try:
            handle_update(conn_factory, config, api, update, owner_id, gateway)
        except Exception as exc:
            log.warning("Bot update failed (%s)", type(exc).__name__)
        with storage.LOCK:
            conn = conn_factory()
            try:
                state_set(conn, "offset", update["update_id"] + 1)
            finally:
                conn.close()
