"""Jobs of the news hub: group into stories, publish, judge Now, newsletter, bot."""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import timedelta

import alerts
import alpha
import bot
import briefing
import hubconfig
import newsletter
import processor
import publisher
import sources
import storage

log = logging.getLogger("intel-pipeline.hub")


def config() -> dict:
    return briefing.load_config()


def enabled() -> bool:
    try:
        return hubconfig.settings(config())["enabled"]
    except Exception:
        return False


def _delivery():
    return bot.delivery_from_env(briefing.get_db)


def collect() -> dict:
    return sources.collect(briefing.get_db, config())


def signals() -> dict:
    """Collect signals, measure what has become due and offer the strongest."""
    current_config = config()
    report = alpha.collect(briefing.get_db, current_config)
    alpha.measure(briefing.get_db, current_config)
    with storage.LOCK:
        conn = briefing.get_db()
        try:
            alpha.judge_hard(conn, current_config)
        finally:
            conn.close()
    delivery = _delivery()
    posted = alpha.publish(briefing.get_db, current_config, delivery) if delivery else 0
    return {"sources": report, "posted": posted}


def process() -> dict:
    """Group new messages, update the topics and judge the Now rules in shadow."""
    current_config = config()
    now = hubconfig.utcnow()
    moves = alerts.price_moves(current_config, now)
    with storage.LOCK:
        conn = briefing.get_db()
        try:
            processor.dedup_pending(conn, run_id="hub")
            alerts.evaluate(
                conn, current_config,
                publisher.stories.load(conn, current_config, now - timedelta(hours=2)),
                moves, now,
            )
        finally:
            conn.close()
    delivery = _delivery()
    if delivery is None:
        return {"posted": 0, "edited": 0, "delivery": "off"}
    return publisher.publish(briefing.get_db, current_config, delivery, now)


def send_newsletter() -> str | None:
    return newsletter.run(briefing.get_db, config(), _delivery())


def bot_settings() -> tuple[str, int] | None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    owner = os.getenv("TELEGRAM_OWNER_ID", "").strip()
    if not token or not owner.lstrip("-").isdigit():
        return None
    return token, int(owner)


def _poll_forever(token: str, owner_id: int) -> None:
    api = bot.BotApi(token)
    gateway = bot.Gateway(os.getenv("GATEWAY_URL", "http://localhost:8003"),
                          os.getenv("GATEWAY_API_TOKEN", ""))
    while True:
        try:
            bot.poll_once(briefing.get_db, config(), api, owner_id, gateway)
        except Exception as exc:
            log.warning("Bot polling paused (%s)", type(exc).__name__)
            time.sleep(15)


def start_bot() -> bool:
    settings = bot_settings()
    if settings is None:
        log.warning("Bot controls are off (TELEGRAM_BOT_TOKEN / TELEGRAM_OWNER_ID not set)")
        return False
    threading.Thread(target=_poll_forever, args=settings, daemon=True, name="bot").start()
    return True
