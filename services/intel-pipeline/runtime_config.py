"""Startup validation for environment variables actually used by the pipeline."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import yaml

import retention

log = logging.getLogger("intel-pipeline")

BASE_DIR = Path(__file__).parent.parent.parent
REQUIRED_VARS = (
    "INTEL_API_TOKEN",
    "GATEWAY_API_TOKEN",
)
# Only needed when the optional paid model is switched on.
LLM_VARS = ("OPENROUTER_API_KEY", "OPENROUTER_JEV_MODEL")


def _int_value(env, name: str, default: int, errors: list[str]) -> int | None:
    raw = env.get(name, str(default))
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        errors.append(f"{name} must be an integer")
        return None
    return value


def _float_value(env, name: str, default: float, errors: list[str]) -> float | None:
    raw = env.get(name, str(default))
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        errors.append(f"{name} must be a number")
        return None
    return value


def validate_runtime_env(environ: dict | None = None) -> None:
    """Fail fast when required settings are missing or values are invalid."""
    env = os.environ if environ is None else environ
    errors: list[str] = []

    llm = str(env.get("INTEL_LLM_ENABLED", "")).strip().lower() in {"1", "true", "yes"}
    required = REQUIRED_VARS + (LLM_VARS if llm else ())
    missing = [name for name in required if not str(env.get(name, "")).strip()]
    if missing:
        errors.append("missing required environment variables: " + ", ".join(missing))

    data_collection = str(env.get("OPENROUTER_DATA_COLLECTION", "")).strip().lower()
    if data_collection and data_collection not in {"allow", "deny"}:
        errors.append("OPENROUTER_DATA_COLLECTION must be 'allow', 'deny' or empty")

    score_hours_raw = str(env.get("INTEL_SCORE_HOURS_UTC", "6,18"))
    hours: list[int] = []
    try:
        hours = [int(part.strip()) for part in score_hours_raw.split(",") if part.strip()]
    except ValueError:
        errors.append("INTEL_SCORE_HOURS_UTC must contain one or two UTC hours")
    if not hours or len(hours) > 2 or any(hour < 0 or hour > 23 for hour in hours):
        if "INTEL_SCORE_HOURS_UTC must contain one or two UTC hours" not in errors:
            errors.append("INTEL_SCORE_HOURS_UTC must contain one or two UTC hours")

    for name, default, lower, upper in (
        ("INTEL_POLL_MINUTES", 5, 1, None),
        ("INTEL_ALERT_MINUTES", 15, 1, None),
        ("INTEL_MORNING_HOUR_UTC", 6, 0, 23),
        ("INTEL_EVENING_HOUR_UTC", 18, 0, 23),
        ("LLM_RESPONSE_MAX_CHARS", 8000, 1, None),
    ):
        value = _int_value(env, name, default, errors)
        if value is not None:
            if value < lower or (upper is not None and value > upper):
                errors.append(f"{name} is out of range")

    for name, default in (
        ("LLM_DAILY_BUDGET_USD", 0.05),
        ("LLM_SCORE_STOP_USD", 0.045),
        ("LLM_MONTHLY_BUDGET_USD", 1.0),
        ("INTEL_DEDUP_LLM_HOURS", 48),
    ):
        value = _float_value(env, name, default, errors)
        if value is not None and value <= 0:
            errors.append(f"{name} must be positive")

    bot_token = str(env.get("TELEGRAM_BOT_TOKEN", "")).strip()
    chat_id = str(env.get("TELEGRAM_BRIEFING_CHAT_ID", "")).strip()
    hub_chat = str(env.get("TELEGRAM_HUB_CHAT_ID", "")).strip()
    owner = str(env.get("TELEGRAM_OWNER_ID", "")).strip()
    if owner and not owner.isdigit():
        errors.append("TELEGRAM_OWNER_ID must be a numeric user id")
    if bot_token and (hub_chat or owner):
        pass  # news hub: the daily briefing chat is not used
    elif bool(bot_token) != bool(chat_id):
        errors.append(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_BRIEFING_CHAT_ID must be configured together"
        )
    elif not bot_token:
        log.warning("Telegram briefing delivery is disabled (bot token/chat id not set)")

    config_path = Path(env.get("CONFIG_PATH", str(BASE_DIR / "config" / "groups.yaml")))
    if not config_path.is_file():
        errors.append("CONFIG_PATH does not point to a readable configuration file")
    else:
        try:
            with open(config_path, encoding="utf-8") as handle:
                data = yaml.safe_load(handle) or {}
            retention.normalize_retention(data.get("retention"))
        except Exception as exc:
            errors.append(f"invalid runtime config: {type(exc).__name__}")

    if errors:
        raise RuntimeError("Invalid intel-pipeline configuration: " + "; ".join(errors))
