"""
Telegram Listener Gateway — centralized Telegram channel monitoring.

One Telegram user session, many monitored channels, HTTP webhook fan-out to
subscribers. Channels and subscribers are managed through the authenticated
REST API and persisted atomically in config.json. Environment placeholders
(``${VAR}``) are resolved at runtime and are never written back to disk.

Public endpoints:
  GET  /health              - liveness and connection status (503 when the
                              runtime config is missing or unreadable)
  GET  /health/ready        - readiness (also 503 while Telegram is disconnected)

Authenticated endpoints (``Authorization: Bearer <GATEWAY_API_TOKEN>`` or
``X-API-Token``; fail-closed when the token is not configured):
  GET/POST/DELETE /channels
  GET/POST/DELETE /subscribers
  GET  /messages/recent
  GET  /messages/history
  GET  /dialogs
  POST /setup/request-code
  POST /setup/verify-code
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import secrets as pysecrets
import tempfile
import threading
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("telegram-listener")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

# ─── Config ───────────────────────────────────────────────────────────────────

CONFIG_PATH = Path(os.getenv("CONFIG_PATH", "/app/data/config.json"))
SESSION_DIR = Path(os.getenv("SESSION_DIR", "/app/data/sessions"))
SESSION_NAME = os.getenv("TELEGRAM_SESSION_NAME", "telegram_listener")

TELEGRAM_API_ID = int(os.getenv("TELEGRAM_API_ID", "0") or "0")
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH", "")
TELEGRAM_PHONE = os.getenv("TELEGRAM_PHONE", "")

# Polling fallback: every N minutes, pull recent messages per channel and
# replay any we haven't seen. Guards against Telethon event gaps.
POLL_INTERVAL_MINUTES = int(os.getenv("POLL_INTERVAL_MINUTES", "10"))
POLL_LOOKBACK = int(os.getenv("POLL_LOOKBACK", "30"))  # messages per channel per poll
MAX_MEDIA_BYTES = int(os.getenv("GATEWAY_MAX_MEDIA_BYTES", str(5 * 1024 * 1024)))

# Connection supervision (not user-tunable to keep the env surface minimal).
WATCHDOG_INTERVAL_SECONDS = 30.0
RECONNECT_BACKOFF_BASE = 2.0
RECONNECT_BACKOFF_MAX = 300.0
SETUP_RECONNECT_WAIT_SECONDS = 10.0

_seen_message_ids: dict[str, set[int]] = {}  # channel_id → set of recent msg ids

# ─── Models ───────────────────────────────────────────────────────────────────

class ChannelAdd(BaseModel):
    channel_id: int
    name: Optional[str] = None


class SubscriberAdd(BaseModel):
    channel_id: int
    webhook_url: str
    label: Optional[str] = None
    headers: Optional[dict] = None


class Config(BaseModel):
    channels: dict[str, dict] = Field(default_factory=dict)       # channel_id → {name, added_at}
    subscribers: dict[str, dict] = Field(default_factory=dict)    # uuid → {channel_id, webhook_url, label, headers}


# ─── State ────────────────────────────────────────────────────────────────────

config = Config()
raw_config = Config()
recent_messages = deque(maxlen=50)
stats = {"messages_received": 0, "messages_forwarded": 0, "errors": 0, "started_at": None}

client = None  # Telethon TelegramClient
connected = False
_generation = 0
_config_lock = threading.RLock()
_wakeup_event: Optional[asyncio.Event] = None
_supervisor_task: Optional[asyncio.Task] = None
_listener_task: Optional[asyncio.Task] = None
_polling_task: Optional[asyncio.Task] = None
_shutdown = False

# ─── Lifecycle ───────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _shutdown, _wakeup_event, _supervisor_task, connected
    _shutdown = False
    validate_runtime_env()
    load_config()
    _wakeup_event = asyncio.Event()
    _supervisor_task = asyncio.create_task(connection_supervisor())
    try:
        yield
    finally:
        _shutdown = True
        _notify_wakeup()
        await _stop_telegram_tasks()
        if _supervisor_task is not None:
            _supervisor_task.cancel()
            try:
                await _supervisor_task
            except (asyncio.CancelledError, Exception):
                pass
            _supervisor_task = None
        await _disconnect_client()
        connected = False
        pending = _pending_setup.pop("client", None)
        if pending is not None:
            try:
                await pending.disconnect()
            except Exception:
                pass


app = FastAPI(title="Telegram Listener Gateway", version="2.0.0", lifespan=lifespan)

# ─── Authentication ───────────────────────────────────────────────────────────

def _configured_api_token() -> str:
    return os.getenv("GATEWAY_API_TOKEN", "").strip()


def require_auth(
    authorization: Optional[str] = Header(None),
    x_api_token: Optional[str] = Header(None, alias="X-API-Token"),
) -> None:
    """Fail-closed token authentication for all data and mutating endpoints."""
    configured = _configured_api_token()
    if not configured:
        raise HTTPException(status_code=503, detail="API authentication is not configured")
    supplied = ""
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization.split(" ", 1)[1].strip()
    elif x_api_token:
        supplied = x_api_token.strip()
    if not supplied or not pysecrets.compare_digest(supplied, configured):
        raise HTTPException(status_code=401, detail="Invalid or missing API token")


# ─── Config Persistence ──────────────────────────────────────────────────────

_ENV_VAR_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _resolve_env(value):
    """Substitute ${VAR} in strings with env var values (recursive)."""
    if isinstance(value, str):
        def _replace(match: re.Match) -> str:
            name = match.group(1)
            resolved = os.getenv(name)
            if resolved is None:
                logger.warning("Config placeholder ${%s} is not set in the environment", name)
                return ""
            return resolved

        return _ENV_VAR_RE.sub(_replace, value)
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(v) for v in value]
    return value


def _refresh_runtime_config() -> None:
    """Build the resolved runtime view without mutating the persisted model."""
    global config
    config = Config(**_resolve_env(raw_config.model_dump()))


def load_config() -> None:
    global raw_config
    with _config_lock:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            raw_config = Config(**data)
            _refresh_runtime_config()
            logger.info(
                "Loaded config: %d channels, %d subscribers",
                len(raw_config.channels),
                len(raw_config.subscribers),
            )
        else:
            raw_config = Config()
            _refresh_runtime_config()


def _atomic_write_text(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def save_config() -> None:
    """Persist the raw (placeholder-preserving) config atomically."""
    with _config_lock:
        payload = json.dumps(raw_config.model_dump(), indent=2) + "\n"
        _atomic_write_text(CONFIG_PATH, payload)


def _mutate_raw_config(mutator) -> None:
    """Apply a mutation to the raw config, persist it, then refresh runtime."""
    with _config_lock:
        mutator(raw_config)
        save_config()
        _refresh_runtime_config()


# ─── Telegram Connection ─────────────────────────────────────────────────────

def _telegram_credentials() -> tuple[int, str]:
    raw_id = os.getenv("TELEGRAM_API_ID")
    api_id = int(raw_id) if raw_id not in (None, "") else TELEGRAM_API_ID
    api_hash = os.getenv("TELEGRAM_API_HASH", TELEGRAM_API_HASH)
    return api_id, api_hash


def _session_path() -> Path:
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    return SESSION_DIR / os.getenv("TELEGRAM_SESSION_NAME", SESSION_NAME)


def validate_runtime_env(environ: Optional[dict] = None) -> None:
    """Validate required environment variables and fail fast on misconfig."""
    env = os.environ if environ is None else environ
    errors: list[str] = []
    required = ("GATEWAY_API_TOKEN", "TELEGRAM_API_ID", "TELEGRAM_API_HASH")
    missing = [name for name in required if not str(env.get(name, "")).strip()]
    if missing:
        errors.append("missing required environment variables: " + ", ".join(missing))
    if "TELEGRAM_API_ID" not in missing:
        try:
            if int(str(env.get("TELEGRAM_API_ID", "0"))) <= 0:
                errors.append("TELEGRAM_API_ID must be a positive integer")
        except ValueError:
            errors.append("TELEGRAM_API_ID must be a positive integer")
    for name, default in (("POLL_INTERVAL_MINUTES", "10"), ("POLL_LOOKBACK", "30"),
                          ("GATEWAY_MAX_MEDIA_BYTES", str(5 * 1024 * 1024))):
        try:
            if int(str(env.get(name, default))) <= 0:
                errors.append(f"{name} must be a positive integer")
        except ValueError:
            errors.append(f"{name} must be a positive integer")
    if errors:
        raise RuntimeError("Invalid gateway configuration: " + "; ".join(errors))


async def _disconnect_client() -> None:
    global client
    old = client
    client = None
    if old is not None:
        try:
            await old.disconnect()
        except Exception as exc:  # pragma: no cover - best effort cleanup
            logger.debug("Disconnect raised %s", type(exc).__name__)


async def start_telegram() -> bool:
    """Open one Telegram client and mark the gateway connected.

    Tasks are started once by the supervisor, never here, so reconnecting or
    re-logging in cannot register duplicate handlers.
    """
    global client, connected, _generation
    from telethon import TelegramClient as TC

    api_id, api_hash = _telegram_credentials()
    session_path = _session_path()

    new_client = TC(str(session_path), api_id, api_hash)
    await new_client.connect()

    if not await new_client.is_user_authorized():
        logger.error("Telegram session is not authorized. Complete the setup flow first.")
        try:
            await new_client.disconnect()
        except Exception:
            pass
        connected = False
        return False

    me = await new_client.get_me()
    client = new_client
    connected = True
    _generation += 1
    stats["started_at"] = datetime.now(timezone.utc).isoformat()
    logger.info("Connected to Telegram as @%s (%s)", getattr(me, "username", None), getattr(me, "id", None))

    # Load dialogs to initialise pts (prevents message drops after reconnect).
    dialogs = await new_client.get_dialogs()
    logger.info("Loaded %d dialogs", len(dialogs))
    return True


def _mark_disconnected(reason: str) -> None:
    global connected
    if connected:
        logger.warning("Telegram connection lost: %s", reason)
    connected = False
    _notify_wakeup()


def _notify_wakeup() -> None:
    event = _wakeup_event
    if event is not None:
        try:
            event.set()
        except RuntimeError:  # pragma: no cover - loop already closed
            pass


async def _wait_for_wakeup(timeout: float) -> None:
    event = _wakeup_event
    if event is None:
        await asyncio.sleep(timeout)
        return
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        event.clear()


async def _stop_telegram_tasks() -> None:
    global _listener_task, _polling_task
    tasks = [task for task in (_listener_task, _polling_task) if task is not None]
    _listener_task = None
    _polling_task = None
    for task in tasks:
        if not task.done():
            task.cancel()
    for task in tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


def _start_background_tasks() -> None:
    """Start listener and polling tasks at most once per live client."""
    global _listener_task, _polling_task
    loop = asyncio.get_running_loop()
    if client is None or not connected:
        return
    if _listener_task is None or _listener_task.done():
        _listener_task = loop.create_task(listen_loop(client, _generation))
    if _polling_task is None or _polling_task.done():
        _polling_task = loop.create_task(polling_fallback(client, _generation))


def _backoff_delay(attempt: int) -> float:
    """Exponential reconnect delay with a hard cap."""
    exponent = max(0, attempt - 1)
    return min(RECONNECT_BACKOFF_MAX, RECONNECT_BACKOFF_BASE * (2 ** exponent))


async def reconnect_once(connect=None) -> bool:
    """One connection attempt; failures never escape to the supervisor."""
    global connected
    await _stop_telegram_tasks()
    connected = False
    await _disconnect_client()
    connector = connect or start_telegram
    try:
        ok = await connector()
    except Exception as exc:
        connected = False
        logger.warning("Telegram connection attempt failed (%s); will retry", type(exc).__name__)
        return False
    if not ok:
        connected = False
    return bool(ok)


async def connection_supervisor() -> None:
    """Keep the Telegram connection alive with bounded exponential backoff."""
    attempt = 1
    while not _shutdown:
        if connected and client is not None:
            try:
                alive = client.is_connected()
            except Exception:
                alive = False
            listener_alive = _listener_task is not None and not _listener_task.done()
            if alive and listener_alive:
                await _wait_for_wakeup(WATCHDOG_INTERVAL_SECONDS)
                continue
            _mark_disconnected("watchdog detected a dead connection or listener")

        if await reconnect_once():
            attempt = 1
            _start_background_tasks()
            await _wait_for_wakeup(WATCHDOG_INTERVAL_SECONDS)
        else:
            delay = _backoff_delay(attempt)
            logger.info("Reconnecting to Telegram in %.1fs (attempt %d)", delay, attempt)
            await _wait_for_wakeup(delay)
            attempt += 1


async def restart_telegram() -> None:
    """Drop the current client and let the supervisor reconnect cleanly."""
    global connected
    connected = False
    await _stop_telegram_tasks()
    await _disconnect_client()
    _notify_wakeup()


async def listen_loop(telegram_client=None, generation: Optional[int] = None) -> None:
    """Listen for new and edited messages in configured channels."""
    from telethon import events

    tc = telegram_client or client
    gen = _generation if generation is None else generation
    if tc is None:
        return

    @tc.on(events.NewMessage())
    async def handler(event):
        if str(event.chat_id) not in config.channels:
            return
        await process_message(event, is_edit=False)

    @tc.on(events.MessageEdited())
    async def edit_handler(event):
        if str(event.chat_id) not in config.channels:
            return
        await process_message(event, is_edit=True)

    logger.info("Listener started for %d monitored channels", len(config.channels))
    try:
        await tc.run_until_disconnected()
    finally:
        if gen == _generation:
            _mark_disconnected("listener stream ended")


async def polling_fallback(telegram_client=None, generation: Optional[int] = None) -> None:
    """Periodically pull recent messages per channel; replay anything unseen.

    Complements Telethon events — covers gaps from reconnects, pts drift,
    or missed updates. Idempotent via _seen_message_ids dedup.
    """
    tc = telegram_client or client
    gen = _generation if generation is None else generation
    if tc is None:
        return

    # Warm the dedup cache so we don't re-replay historical messages on boot.
    await asyncio.sleep(60)
    if gen != _generation or not connected:
        return
    await _warm_seen_cache(tc)

    while gen == _generation and not _shutdown:
        await asyncio.sleep(POLL_INTERVAL_MINUTES * 60)
        if gen != _generation or not connected:
            return
        for cid_str in list(config.channels.keys()):
            try:
                cid = int(cid_str)
                seen = _seen_message_ids.setdefault(cid_str, set())
                replayed = 0
                async for msg in tc.iter_messages(cid, limit=POLL_LOOKBACK):
                    if msg.id in seen:
                        continue
                    seen.add(msg.id)
                    if len(seen) > POLL_LOOKBACK * 4:
                        for old in sorted(seen)[:POLL_LOOKBACK]:
                            seen.discard(old)
                    await _replay_message(msg, cid)
                    replayed += 1
                if replayed:
                    logger.info("Polling replayed %d missed messages on %s", replayed, cid_str)
            except Exception as exc:
                logger.warning("Polling channel %s failed: %s", cid_str, type(exc).__name__)


async def _warm_seen_cache(telegram_client) -> None:
    """Seed dedup set with recent message ids per channel on startup."""
    for cid_str in list(config.channels.keys()):
        try:
            cid = int(cid_str)
            seen = _seen_message_ids.setdefault(cid_str, set())
            async for msg in telegram_client.iter_messages(cid, limit=POLL_LOOKBACK):
                seen.add(msg.id)
        except Exception as exc:
            logger.debug("warm seen cache on %s: %s", cid_str, type(exc).__name__)


async def _replay_message(msg, channel_id: int) -> None:
    """Shape the same interface as a Telethon event for process_message."""
    class _E:
        pass

    event = _E()
    event.chat_id = channel_id
    event.message = msg
    await process_message(event, is_edit=False)


async def process_message(event, is_edit: bool = False) -> None:
    """Process a message and forward it to subscribers."""
    channel_id = str(event.chat_id)
    if channel_id not in config.channels:
        return

    stats["messages_received"] += 1

    # Dedup live/polling deliveries, but allow edits through.
    seen = _seen_message_ids.setdefault(channel_id, set())
    if event.message.id in seen and not is_edit:
        return
    seen.add(event.message.id)

    message_text = event.message.message or ""
    timestamp = event.message.date.isoformat() if event.message.date else datetime.now(timezone.utc).isoformat()

    image_b64 = None
    if event.message.media and client is not None:
        file_info = getattr(event.message, "file", None)
        media_size = getattr(file_info, "size", None) if file_info else None
        if media_size is not None and media_size > MAX_MEDIA_BYTES:
            logger.warning(
                "Skipping media larger than limit for message %s in channel %s",
                event.message.id,
                channel_id,
            )
        else:
            try:
                data = await client.download_media(event.message, bytes)
                if data is not None:
                    if len(data) > MAX_MEDIA_BYTES:
                        logger.warning("Skipping downloaded media above size limit")
                    else:
                        image_b64 = base64.b64encode(data).decode("ascii")
            except Exception as exc:
                logger.warning("Failed to download media (%s)", type(exc).__name__)

    channel_name = config.channels.get(channel_id, {}).get("name", f"channel_{channel_id}")

    msg_data = {
        "channel_id": int(channel_id),
        "channel_name": channel_name,
        "message_id": event.message.id,
        "text": message_text,
        "image_b64": image_b64,
        "timestamp": timestamp,
        "is_edit": is_edit,
    }

    # Keep only metadata in memory; message bodies are never logged at INFO.
    recent_messages.appendleft({
        "channel": channel_name,
        "message_id": event.message.id,
        "time": timestamp,
        "is_edit": is_edit,
        "has_image": image_b64 is not None,
    })

    subscribers = [
        (sid, sub) for sid, sub in config.subscribers.items()
        if str(sub["channel_id"]) == channel_id
    ]
    if not subscribers:
        logger.debug("No subscribers for channel %s", channel_name)
        return

    async with httpx.AsyncClient(timeout=10) as http:
        for sid, sub in subscribers:
            label = sub.get("label", sid)
            try:
                headers = dict(sub.get("headers") or {})
                headers["Content-Type"] = "application/json"
                resp = await http.post(sub["webhook_url"], json=msg_data, headers=headers)
                if resp.status_code < 300:
                    stats["messages_forwarded"] += 1
                    logger.info(
                        "Forwarded message %s from %s to subscriber %s",
                        event.message.id,
                        channel_name,
                        label,
                    )
                else:
                    stats["errors"] += 1
                    logger.warning("Webhook subscriber %s returned HTTP %d", label, resp.status_code)
            except Exception as exc:
                stats["errors"] += 1
                logger.warning("Webhook subscriber %s failed (%s)", label, type(exc).__name__)


# ─── Setup Endpoints (one-time login) ────────────────────────────────────────

class CodeRequest(BaseModel):
    phone: Optional[str] = None


class CodeVerify(BaseModel):
    code: str
    phone_code_hash: str
    password: Optional[str] = None


_pending_setup: dict = {}


@app.post("/setup/request-code", dependencies=[Depends(require_auth)])
async def setup_request_code(req: CodeRequest):
    """Step 1: request a Telegram verification code (authenticated)."""
    from telethon import TelegramClient as TC

    phone = req.phone or os.getenv("TELEGRAM_PHONE", TELEGRAM_PHONE)
    if not phone:
        raise HTTPException(400, "Phone number required")
    api_id, api_hash = _telegram_credentials()
    if not api_id or not api_hash:
        raise HTTPException(400, "TELEGRAM_API_ID/TELEGRAM_API_HASH are not configured")

    previous = _pending_setup.get("client")
    if previous is not None:
        try:
            await previous.disconnect()
        except Exception:
            pass
        _pending_setup.clear()

    tc = TC(str(_session_path()), api_id, api_hash)
    await tc.connect()
    sent = await tc.send_code_request(phone)
    _pending_setup.update({"hash": sent.phone_code_hash, "client": tc, "phone": phone})
    return {"status": "code_sent", "phone_code_hash": sent.phone_code_hash}


@app.post("/setup/verify-code", dependencies=[Depends(require_auth)])
async def setup_verify_code(req: CodeVerify):
    """Step 2: verify the code (+ optional 2FA password) and reconnect once."""
    tc = _pending_setup.get("client")
    phone = _pending_setup.get("phone", os.getenv("TELEGRAM_PHONE", TELEGRAM_PHONE))
    if not tc:
        raise HTTPException(400, "Call /setup/request-code first")

    try:
        await tc.sign_in(phone=phone, code=req.code, phone_code_hash=req.phone_code_hash)
    except Exception as exc:
        if "password" in type(exc).__name__.lower():
            if not req.password:
                await tc.disconnect()
                _pending_setup.clear()
                return {"status": "2fa_required", "message": "Send again with password field"}
            await tc.sign_in(password=req.password)
        else:
            await tc.disconnect()
            _pending_setup.clear()
            raise HTTPException(400, "Verification failed")

    me = await tc.get_me()
    await tc.disconnect()
    _pending_setup.clear()

    await restart_telegram()
    deadline = asyncio.get_running_loop().time() + SETUP_RECONNECT_WAIT_SECONDS
    while not connected and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.1)
    return {"status": "ok", "user": getattr(me, "first_name", None), "connected": connected}


# ─── Channel Management ──────────────────────────────────────────────────────

def _public_subscriber(sub: dict) -> dict:
    """Never return resolved or stored webhook headers."""
    result = {key: value for key, value in sub.items() if key != "headers"}
    result["headers_configured"] = bool(sub.get("headers"))
    return result


@app.get("/channels", dependencies=[Depends(require_auth)])
async def list_channels():
    return {"channels": config.channels}


@app.post("/channels", dependencies=[Depends(require_auth)])
async def add_channel(req: ChannelAdd):
    """Add a channel to monitor; the live listener picks it up immediately."""
    cid = str(req.channel_id)
    name = req.name

    if not name and client and connected:
        try:
            entity = await client.get_entity(req.channel_id)
            name = getattr(entity, "title", None) or f"channel_{cid}"
        except Exception:
            name = f"channel_{cid}"

    entry = {
        "name": name or f"channel_{cid}",
        "added_at": datetime.now(timezone.utc).isoformat(),
    }

    def _mutate(raw: Config) -> None:
        raw.channels[cid] = entry

    with _config_lock:
        _mutate_raw_config(_mutate)
    return {"status": "added", "channel_id": cid, "name": entry["name"]}


@app.delete("/channels/{channel_id}", dependencies=[Depends(require_auth)])
async def remove_channel(channel_id: str):
    if channel_id not in raw_config.channels:
        raise HTTPException(404, "Channel not found")

    def _mutate(raw: Config) -> None:
        raw.channels.pop(channel_id, None)
        raw.subscribers = {
            sid: sub for sid, sub in raw.subscribers.items()
            if str(sub["channel_id"]) != channel_id
        }

    with _config_lock:
        _mutate_raw_config(_mutate)
    return {"status": "removed"}


# ─── Subscriber Management ───────────────────────────────────────────────────

@app.get("/subscribers", dependencies=[Depends(require_auth)])
async def list_subscribers():
    return {
        "subscribers": {
            sid: _public_subscriber(sub) for sid, sub in config.subscribers.items()
        }
    }


@app.post("/subscribers", dependencies=[Depends(require_auth)])
async def add_subscriber(req: SubscriberAdd):
    """Add a webhook subscriber for a channel."""
    cid = str(req.channel_id)
    if cid not in raw_config.channels:
        raise HTTPException(400, f"Channel {cid} not monitored. Add it first via POST /channels")

    sid = str(uuid.uuid4())[:8]
    entry = {
        "channel_id": req.channel_id,
        "webhook_url": req.webhook_url,
        "label": req.label or f"sub_{sid}",
        "headers": req.headers,
        "added_at": datetime.now(timezone.utc).isoformat(),
    }

    def _mutate(raw: Config) -> None:
        raw.subscribers[sid] = entry

    with _config_lock:
        _mutate_raw_config(_mutate)
    return {"status": "added", "subscriber_id": sid, "headers_configured": bool(req.headers)}


@app.delete("/subscribers/{subscriber_id}", dependencies=[Depends(require_auth)])
async def remove_subscriber(subscriber_id: str):
    if subscriber_id not in raw_config.subscribers:
        raise HTTPException(404, "Subscriber not found")

    def _mutate(raw: Config) -> None:
        raw.subscribers.pop(subscriber_id, None)

    with _config_lock:
        _mutate_raw_config(_mutate)
    return {"status": "removed"}


# ─── Status & Debug ──────────────────────────────────────────────────────────

def config_problem() -> Optional[str]:
    """Check the config on disk; the in-memory copy can outlive a deleted file."""
    try:
        Config(**json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return "config_missing"
    except Exception:
        return "config_unreadable"
    return None


@app.get("/health")
async def health():
    problem = config_problem()
    if problem:
        return JSONResponse(status_code=503, content={"status": problem, "connected": connected})
    return {
        "status": "ok" if connected else "disconnected",
        "connected": connected,
    }


@app.get("/health/ready")
async def health_ready():
    if connected and config_problem() is None:
        return {"ready": True, "connected": True}
    return JSONResponse(status_code=503, content={"ready": False, "connected": connected})


@app.get("/messages/recent", dependencies=[Depends(require_auth)])
async def get_recent_messages(limit: int = 10):
    return {"messages": list(recent_messages)[: max(0, min(limit, 50))]}


@app.get("/messages/history", dependencies=[Depends(require_auth)])
async def get_channel_history(channel_id: str, limit: int = 20):
    """Fetch recent messages from a specific channel by ID."""
    if not client or not connected:
        raise HTTPException(503, "Telegram not connected")
    try:
        cid = int(channel_id)
        messages = []
        async for msg in client.iter_messages(cid, limit=limit):
            if msg.message:
                messages.append({
                    "id": msg.id,
                    "text": msg.message,
                    "date": msg.date.isoformat() if msg.date else None,
                    "has_media": bool(msg.media),
                })
        return {"channel_id": cid, "messages": messages, "count": len(messages)}
    except Exception as exc:
        logger.error("Failed to get history for channel %s: %s", channel_id, type(exc).__name__)
        raise HTTPException(500, "Failed to fetch channel history")


@app.get("/dialogs", dependencies=[Depends(require_auth)])
async def get_all_dialogs(limit: int = 200):
    """Get all dialogs (channels, groups, chats) from the Telegram session."""
    if not client or not connected:
        raise HTTPException(503, "Telegram not connected")
    try:
        dialogs = []
        async for dialog in client.iter_dialogs(limit=limit):
            entity = dialog.entity
            dialogs.append({
                "id": dialog.id,
                "name": dialog.name,
                "username": getattr(entity, "username", None),
                "type": "channel" if dialog.is_channel else "group" if dialog.is_group else "private",
                "unread": dialog.unread_count,
                "date": dialog.date.isoformat() if dialog.date else None,
            })
        return {"dialogs": dialogs, "total": len(dialogs)}
    except Exception as exc:
        logger.error("Failed to get dialogs: %s", type(exc).__name__)
        raise HTTPException(500, "Failed to fetch dialogs")
