"""Send-only Telegram delivery into the private chat with the owner.

The bot reads nothing: no commands, buttons or menus.
"""
from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger("intel-pipeline.bot")


class BotApi:
    def __init__(self, token: str) -> None:
        self._base = f"https://api.telegram.org/bot{token}/"
        # True when the last message certainly did not arrive: Telegram turned it
        # down, or no connection was made. After any other failure nobody knows.
        self.refused = False

    def call(self, method: str, **payload):
        self.refused = False
        try:
            data = httpx.post(self._base + method, json=payload, timeout=20).json()
        except Exception as exc:
            self.refused = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
            log.warning("Bot API %s failed (%s)", method, type(exc).__name__)
            return None
        if not data.get("ok"):
            self.refused = True
            log.warning("Bot API %s refused (%s)", method, data.get("error_code"))
            return None
        return data.get("result")


class Delivery:
    def __init__(self, api: BotApi, chat_id: str) -> None:
        self.api, self.chat_id = api, chat_id

    def send(self, text: str, *, silent: bool) -> int | None:
        result = self.api.call(
            "sendMessage", chat_id=self.chat_id, text=text, disable_notification=silent,
            link_preview_options={"is_disabled": True},
        )
        return result.get("message_id") if result else None


    def send_html(self, text: str, *, silent: bool) -> int | None:
        """One message in ordinary Telegram HTML."""
        result = self.api.call(
            "sendMessage", chat_id=self.chat_id, text=text, parse_mode="HTML",
            disable_notification=silent, link_preview_options={"is_disabled": True},
        )
        return result.get("message_id") if result else None

    def send_rich(self, rich: str, plain: str, *, silent: bool) -> int | None:
        """A rich message; ordinary HTML when Telegram turns that down."""
        result = self.api.call(
            "sendRichMessage", chat_id=self.chat_id, disable_notification=silent,
            rich_message={"html": rich, "skip_entity_detection": True},
        )
        # Only after a refusal: after a time-out the first one may have arrived.
        if not result and getattr(self.api, "refused", False):
            result = self.api.call(
                "sendMessage", chat_id=self.chat_id, text=plain, parse_mode="HTML",
                disable_notification=silent, link_preview_options={"is_disabled": True},
            )
        return result.get("message_id") if result else None


def delivery_from_env() -> Delivery | None:
    """None until a bot token and the owner's user id are set."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    owner = os.getenv("TELEGRAM_OWNER_ID", "").strip()
    if not token or not owner.isdigit():
        return None
    return Delivery(BotApi(token), owner)
