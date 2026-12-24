"""intel-pipeline scheduler and authenticated REST API.

Runs ingest + dedup/classify + briefings and the retention cleanup job on a
schedule, and exposes a small FastAPI for MCP clients and operators.

Ports: 8005 (bound to 127.0.0.1 by docker-compose).

Endpoints:
  GET  /health                 public liveness (503 when config or DB is
                               missing or unreadable)
  GET  /health/ready           public readiness (same checks)
  POST /ingest                 authenticated webhook sink
  GET  /stats                  authenticated status report
  GET  /signals                authenticated ranked items (filter by group)
  GET  /stories                authenticated story timeline
  POST /feedback               authenticated feedback vote
  GET  /briefing/{group}       authenticated briefing preview
  POST /run/{step}             authenticated manual trigger (ingest|classify|
                               morning|evening|alert|cleanup)
  GET  /hub/...                authenticated reading of the news hub
  GET  /newsletter/current     authenticated: today's newsletter so far
  POST /newsletter/send        authenticated: send today's selection once

Schedules (overridable via env):
    INTEL_POLL_MINUTES       =  5   # pull new messages from gateway
    INTEL_SCORE_HOURS_UTC    = 6,18 # scoring, at most twice daily
    INTEL_MORNING_HOUR_UTC   =  6   # morning briefing hour
    INTEL_EVENING_HOUR_UTC   = 18   # evening briefing hour
    INTEL_ALERT_MINUTES      = 15   # HIGH-confidence alert scan
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

import uvicorn
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import alpha
import briefing
import durable
import hub
import hubconfig
import ingest
import newsletter
import processor
import retention
import sources
import stories as story_view
import storage
from runtime_config import validate_runtime_env
from schema import migrate

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# httpx logs full request URLs, and a Bot API URL contains the token.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("intel-pipeline")

POLL_MIN = int(os.getenv("INTEL_POLL_MINUTES", "5"))
SCORE_HOURS = tuple(
    dict.fromkeys(
        int(value.strip())
        for value in os.getenv("INTEL_SCORE_HOURS_UTC", "6,18").split(",")
        if value.strip()
    )
)
if not SCORE_HOURS or len(SCORE_HOURS) > 2 or any(hour < 0 or hour > 23 for hour in SCORE_HOURS):
    raise ValueError("INTEL_SCORE_HOURS_UTC must contain one or two UTC hours")
MORNING_HOUR = int(os.getenv("INTEL_MORNING_HOUR_UTC", "6"))
EVENING_HOUR = int(os.getenv("INTEL_EVENING_HOUR_UTC", "18"))
ALERT_MIN = int(os.getenv("INTEL_ALERT_MINUTES", "15"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_runtime_env()
    yield


app = FastAPI(title="intel-pipeline", version="1.0.0", lifespan=lifespan)


# ─── Authentication ─────────────────────────────────────────────────────────

def _configured_api_token() -> str:
    return os.getenv("INTEL_API_TOKEN", "").strip()


def require_auth(
    authorization: Optional[str] = Header(None),
    x_webhook_token: Optional[str] = Header(None, alias="X-Webhook-Token"),
) -> None:
    """Fail-closed token auth; accepts Bearer or X-Webhook-Token."""
    configured = _configured_api_token()
    if not configured:
        raise HTTPException(status_code=503, detail="API authentication is not configured")
    supplied = ""
    if x_webhook_token:
        supplied = x_webhook_token.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        supplied = authorization.split(" ", 1)[1].strip()
    if not supplied or not secrets.compare_digest(supplied, configured):
        raise HTTPException(status_code=401, detail="Invalid or missing API token")


# ─── Models ─────────────────────────────────────────────────────────────────

class IngestPayload(BaseModel):
    channel_id: int
    channel_name: Optional[str] = None
    message_id: Optional[int] = None
    text: Optional[str] = None
    image_b64: Optional[str] = None
    timestamp: Optional[str] = None
    is_edit: Optional[bool] = False


class FeedbackPayload(BaseModel):
    msg_id: Optional[int] = None
    story_id: Optional[int] = None
    vote: Literal["up", "down"]


# ─── Webhook ingest ─────────────────────────────────────────────────────────

@app.post("/ingest", dependencies=[Depends(require_auth)])
def ingest_webhook(payload: IngestPayload):
    """Webhook sink for gateway fan-out — stores raw message in DuckDB as pending."""
    if not payload.text or not payload.text.strip():
        return {"status": "skipped", "reason": "empty"}

    config = ingest.load_config()
    info = ingest.resolve_channel_info(config, payload.channel_id)
    if not processor.should_process_message(
        payload.text, str(payload.channel_id), ingest.spam_only(info.get("filter"))
    ):
        return {"status": "skipped", "reason": "filtered"}

    source_id = str(payload.channel_id)
    message_hash = (
        str(payload.message_id)
        if payload.message_id is not None
        else hashlib.sha256(payload.text.encode()).hexdigest()[:16]
    )
    conn = briefing.get_db()
    try:
        if source_id in sources.disabled_ids(conn):
            return {"status": "skipped", "reason": "switched off"}
        duplicate = conn.execute(
            "SELECT 1 FROM messages WHERE source_id = ? AND message_hash = ?",
            (source_id, message_hash),
        ).fetchone()
        if duplicate:
            return {"status": "skipped", "reason": "duplicate"}
        conn.execute(
            """INSERT INTO messages
               (source_id, source_name, group_name, type, raw_text, message_hash, published_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                source_id,
                payload.channel_name or f"channel_{payload.channel_id}",
                info["group_name"],
                info["type"],
                payload.text[:4096],
                message_hash,
                ingest.published_at(payload.timestamp),
            ),
        )
        conn.commit()
    except Exception as exc:
        log.warning("Webhook ingest failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Failed to store message")
    finally:
        conn.close()
    return {"status": "stored"}


# ─── Health ─────────────────────────────────────────────────────────────────

def storage_problems() -> list[str]:
    """Name what is missing or unreadable on disk: "config" and/or "database"."""
    problems: list[str] = []
    try:
        data = ingest.load_config()
        if not isinstance(data.get("groups"), dict):
            raise ValueError("groups mapping is required")
        ingest.get_channel_group_map(data)
        retention.normalize_retention(data.get("retention"))
    except Exception:
        problems.append("config")

    conn = None
    try:
        # Check first: duckdb.connect would silently create an empty database.
        # No open() here: closing any descriptor drops DuckDB's file lock.
        if not briefing.DB_PATH.is_file() or not os.access(briefing.DB_PATH, os.R_OK | os.W_OK):
            raise FileNotFoundError("database file")
        conn = briefing.get_db()
        conn.execute("SELECT 1 FROM messages LIMIT 1").fetchone()
    except Exception:
        problems.append("database")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return problems


@app.get("/health")
def health():
    problems = storage_problems()
    if problems:
        return JSONResponse(status_code=503, content={"status": "error", "problems": problems})
    return {"status": "ok", "schedules": {
        "poll_minutes": POLL_MIN,
        "score_hours_utc": SCORE_HOURS,
        "alert_minutes": ALERT_MIN,
        "morning_hour_utc": MORNING_HOUR,
        "evening_hour_utc": EVENING_HOUR,
    }}


@app.get("/health/ready")
def health_ready():
    if storage_problems():
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    return {"status": "ready"}


# ─── Read APIs ──────────────────────────────────────────────────────────────

@app.get("/stats", dependencies=[Depends(require_auth)])
def stats():
    return briefing.status_report()


@app.get("/signals", dependencies=[Depends(require_auth)])
def signals(group: str | None = None, confidence: str | None = None,
            min_signal: int = 0, since_hours: int = 24, limit: int = 50):
    """Return scored story leads ranked with learned source weights."""
    if min_signal < 0 or min_signal > 100:
        raise HTTPException(422, "min_signal must be between 0 and 100")
    since_hours = max(1, min(int(since_hours), 24 * 365))
    limit = max(1, min(int(limit), 500))
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=since_hours)
    hidden, hidden_params = processor.digest_filter_sql(
        processor.digest_exclusions(ingest.load_config())
    )
    conn = briefing.get_db()
    try:
        q = """
            SELECT m.id, se.story_id, m.source_id, m.source_name, m.group_name, m.type,
                   m.raw_text, m.hype, m.facts, m.signal,
                   m.signal * COALESCE(sw.weight, 1.0) AS weighted_signal,
                   m.llm_verdict, m.llm_confidence, m.llm_tags,
                   m.received_at::VARCHAR AS received_at
            FROM messages m
            JOIN story_events se ON se.msg_id = m.id
            LEFT JOIN source_weights sw ON sw.source_id = m.source_id
            WHERE m.processed = TRUE AND m.signal IS NOT NULL
              AND m.signal >= ?
              AND m.received_at > ?
        """
        params: list = [int(min_signal), cutoff, *hidden_params]
        q += hidden
        if group:
            q += " AND m.group_name = ?"
            params.append(group)
        if confidence:
            q += " AND m.llm_confidence = ?"
            params.append(confidence.upper())
        q += " ORDER BY weighted_signal DESC, m.received_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(q, params).fetchall()
    finally:
        conn.close()
    cols = ["id", "story_id", "source_id", "source_name", "group_name", "type",
            "raw_text", "hype", "facts", "signal", "weighted_signal", "llm_verdict",
            "llm_confidence", "llm_tags", "received_at"]
    return {"count": len(rows), "signals": [dict(zip(cols, row)) for row in rows]}


@app.get("/stories", dependencies=[Depends(require_auth)])
def stories(since: datetime, limit: int = 100):
    """Return stories and their coverage/update timeline since an ISO timestamp.

    Events from ``digest: false`` groups are left out, and so is a story that has
    no other events.
    """
    hidden, hidden_params = processor.digest_filter_sql(
        processor.digest_exclusions(ingest.load_config())
    )
    # Count hidden events per story so LIMIT applies to the stories that remain.
    visible = f"""
        SELECT se.story_id,
               COUNT(*) FILTER (WHERE TRUE{hidden}) AS shown,
               COUNT(*) AS total
        FROM story_events se JOIN messages m ON m.id = se.msg_id
        GROUP BY se.story_id
    """
    conn = briefing.get_db()
    try:
        story_rows = conn.execute(
            f"""
            SELECT s.id, s.key, s.first_seen::VARCHAR, s.last_seen::VARCHAR,
                   s.n_coverage - COALESCE(v.total - v.shown, 0)
            FROM stories s LEFT JOIN ({visible}) v ON v.story_id = s.id
            WHERE s.last_seen >= ? AND (v.shown IS NULL OR v.shown > 0)
            ORDER BY s.last_seen DESC LIMIT ?
            """,
            (*hidden_params, since, min(max(int(limit), 1), 500)),
        ).fetchall()
        result = []
        for story_id, key, first_seen, last_seen, n_coverage in story_rows:
            events = conn.execute(
                f"""
                SELECT se.msg_id, se.kind, m.source_id, m.source_name,
                       m.received_at::VARCHAR
                FROM story_events se JOIN messages m ON m.id = se.msg_id
                WHERE se.story_id = ?{hidden} ORDER BY m.received_at
                """,
                (story_id, *hidden_params),
            ).fetchall()
            result.append({
                "id": story_id,
                "key": key,
                "first_seen": first_seen,
                "last_seen": last_seen,
                "n_coverage": n_coverage,
                "events": [
                    dict(zip(("msg_id", "kind", "source_id", "source_name", "received_at"), event))
                    for event in events
                ],
            })
    finally:
        conn.close()
    return {"count": len(result), "stories": result}


@app.post("/feedback", dependencies=[Depends(require_auth)])
def submit_feedback(payload: FeedbackPayload):
    """Record a vote and adjust the originating source's ranking weight."""
    if payload.msg_id is None and payload.story_id is None:
        raise HTTPException(422, "msg_id or story_id is required")
    with storage.LOCK:
        return _record_feedback(payload)


def _record_feedback(payload: FeedbackPayload):
    conn = briefing.get_db()
    try:
        if payload.msg_id is not None:
            row = conn.execute(
                """
                SELECT m.source_id, se.story_id FROM messages m
                LEFT JOIN story_events se ON se.msg_id = m.id WHERE m.id = ?
                """,
                (payload.msg_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT m.source_id, se.story_id FROM story_events se
                JOIN messages m ON m.id = se.msg_id
                WHERE se.story_id = ? ORDER BY CASE se.kind WHEN 'new' THEN 0 ELSE 1 END,
                    m.received_at LIMIT 1
                """,
                (payload.story_id,),
            ).fetchone()
        if not row:
            raise HTTPException(404, "message or story not found")
        source_id, story_id = row
        if payload.story_id is not None and story_id != payload.story_id:
            raise HTTPException(422, "msg_id does not belong to story_id")
        current = conn.execute(
            "SELECT weight FROM source_weights WHERE source_id = ?", (source_id,)
        ).fetchone()
        weight = processor.adjusted_source_weight(current[0] if current else 1.0, payload.vote)
        conn.execute(
            "INSERT INTO feedback (msg_id, story_id, vote) VALUES (?, ?, ?)",
            (payload.msg_id, story_id, payload.vote),
        )
        conn.execute(
            """
            INSERT INTO source_weights (source_id, weight, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT (source_id) DO UPDATE SET weight = EXCLUDED.weight,
                updated_at = now()
            """,
            (source_id, weight),
        )
        conn.commit()
    finally:
        conn.close()
    return {"msg_id": payload.msg_id, "story_id": story_id, "vote": payload.vote,
            "source_id": source_id, "source_weight": weight}


@app.get("/briefing/{group}", dependencies=[Depends(require_auth)])
def briefing_for(group: str, hours: int = 2):
    text = briefing.generate_group_briefing(group, hours=hours)
    return {"group": group, "hours": hours, "briefing": text}


@app.post("/run/{step}", dependencies=[Depends(require_auth)])
def run_step(step: str):
    """Trigger a step manually: ingest | classify | morning | evening | alert | cleanup,
    or with the hub enabled: collect | process | signals."""
    if step in {"morning", "evening", "alert"} and hub.enabled():
        raise HTTPException(status_code=409, detail="replaced by the news hub")
    match step:
        case "collect":
            return {"step": step, "sources": hub.collect()}
        case "process":
            return {"step": step, **hub.process()}
        case "signals":
            return {"step": step, **hub.signals()}
        case "ingest":
            n = ingest.run_ingest()
            return {"step": step, "stored": n}
        case "classify":
            conn = briefing.get_db()
            try:
                run_id = durable.run_pipeline(conn)
            finally:
                conn.close()
            return {"step": step, "run_id": run_id}
        case "morning":
            sent = briefing.run_morning_briefing()
            return {"step": step, "status": "sent" if sent else "not_sent"}
        case "evening":
            sent = briefing.run_evening_briefing()
            return {"step": step, "status": "sent" if sent else "not_sent"}
        case "alert":
            n = briefing.send_high_confidence_alert()
            return {"step": step, "alerts": n}
        case "cleanup":
            return {"step": step, "cleanup": retention.run_cleanup()}
    raise HTTPException(status_code=404, detail=f"unknown step: {step}")


# ─── News hub ───────────────────────────────────────────────────────────────

class EditorResult(BaseModel):
    day: str
    picks: dict


class MorningText(BaseModel):
    written: dict
    extra: list = []
    dry: bool = False


class FeedBody(BaseModel):
    content: str  # base64 of the feed as the publisher sent it


def _read(query):
    conn = briefing.get_db()
    try:
        return query(conn, ingest.load_config())
    finally:
        conn.close()


def _rows(conn, sql: str, params: list, columns: tuple) -> list[dict]:
    return [dict(zip(columns, row)) for row in conn.execute(sql, params).fetchall()]


@app.get("/hub/stories", dependencies=[Depends(require_auth)])
def hub_stories(since_hours: int = 24, topic: str | None = None, q: str | None = None,
                limit: int = 50):
    found = _read(lambda conn, config: story_view.search(
        conn, config, since_hours=max(1, min(since_hours, 24 * 365)), topic=topic, query=q,
        limit=max(1, min(limit, 200))))
    return {"count": len(found), "stories": found}


def _utc(value: datetime) -> datetime:
    """Stored times are naive UTC; a value without offset is taken as UTC."""
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


@app.get("/hub/messages", dependencies=[Depends(require_auth)])
def hub_messages(since_hours: int = 24, q: str | None = None, source: str | None = None,
                 limit: int = 100, since: datetime | None = None,
                 until: datetime | None = None):
    """Every stored message, whether or not it was selected for anything.

    ``q``: every word has to occur. ``since``/``until`` replace ``since_hours``.
    """
    def query(conn, config):
        hidden, params = processor.digest_filter_sql(processor.digest_exclusions(config))
        sql = f"""SELECT m.id, m.source_id, m.source_name, m.group_name, m.raw_text, m.url,
                         COALESCE(m.published_at, m.received_at)::VARCHAR, m.message_hash
                  FROM messages m WHERE COALESCE(m.published_at, m.received_at) > ?{hidden}"""
        start = _utc(since) if since else hubconfig.utcnow() - timedelta(
            hours=max(1, min(since_hours, 24 * 365)))
        params = [start, *params]
        if until:
            sql += " AND COALESCE(m.published_at, m.received_at) <= ?"
            params.append(_utc(until))
        for word in (q or "").split():
            sql += " AND contains(lower(m.raw_text), lower(?))"
            params.append(word)
        if source:
            sql += " AND (m.source_id = ? OR lower(m.source_name) = lower(?))"
            params += [source, source]
        sql += " ORDER BY COALESCE(m.published_at, m.received_at) DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        rows = _rows(conn, sql, params, ("id", "source_id", "source_name", "group_name",
                                         "text", "url", "published_at", "message_hash"))
        for row in rows:  # newsletters are stored in full
            row["text"] = (row["text"] or "")[:sources.MAX_TEXT]
            row["url"] = story_view.message_link(
                row["source_id"], row.pop("message_hash"), row["url"])
        # Agents are models: llm_enabled: false sources stay out.
        return [row for row in rows if processor._channel_allows_llm(
            config, row["source_id"], row["group_name"] or "")]
    found = _read(query)
    return {"count": len(found), "messages": found}


@app.get("/hub/host-feeds", dependencies=[Depends(require_auth)])
def hub_host_feeds():
    """Feeds the host command fetches, because the publisher refuses the container."""
    with storage.LOCK:
        return {"feeds": _read(sources.host_feeds)}


@app.post("/hub/feeds/{key}", dependencies=[Depends(require_auth)])
def hub_feed(key: str, payload: FeedBody):
    try:
        body = base64.b64decode(payload.content, validate=True)
    except ValueError:
        raise HTTPException(422, "content is not base64")
    if len(body) > sources.MAX_BYTES:
        raise HTTPException(413, "feed too large")
    with storage.LOCK:
        try:
            return _read(lambda conn, config: sources.ingest_feed(conn, config, key, body))
        except KeyError:
            raise HTTPException(404, "not a host feed")


@app.get("/hub/sources", dependencies=[Depends(require_auth)])
def hub_sources():
    def query(conn, config):
        columns = ("source_id", "name", "kind", "enabled", "last_success", "last_item",
                   "last_error", "failures")
        found = _rows(conn, "SELECT source_id, name, kind, enabled, last_success::VARCHAR, "
                      "last_item::VARCHAR, last_error, failures FROM source_state ORDER BY 1",
                      [], columns)
        return {"sources": found, "health": sources.health(conn, config)}
    return _read(query)


@app.get("/hub/newsletter", dependencies=[Depends(require_auth)])
def hub_newsletter():
    def query(conn, _config):
        sent = _rows(conn, "SELECT day, mode, body, sent_at::VARCHAR FROM newsletters "
                     "ORDER BY day DESC LIMIT 1", [], ("day", "mode", "body", "sent_at"))
        picks = _rows(conn, "SELECT day, points FROM editor_picks WHERE variant = ? "
                      "ORDER BY day DESC LIMIT 1", [newsletter.VARIANT], ("day", "points"))
        return {"newsletter": sent[0] if sent else None, "selections": picks}
    return _read(query)


@app.get("/hub/source-tally", dependencies=[Depends(require_auth)])
def hub_source_tally(days: int = 7):
    return _read(lambda conn, config: hub.source_tally(conn, config, max(1, min(days, 90))))


@app.get("/hub/alerts", dependencies=[Depends(require_auth)])
def hub_alerts(limit: int = 100):
    """The Now shadow log: what would have been reported, and what was rejected."""
    found = _read(lambda conn, _config: _rows(
        conn, "SELECT at::VARCHAR, decision, rule, reason, delivery, story_id, headline "
        "FROM alert_log ORDER BY at DESC LIMIT ?", [max(1, min(limit, 1000))],
        ("at", "decision", "rule", "reason", "delivery", "story_id", "headline")))
    return {"count": len(found), "alerts": found}


@app.get("/hub/signals", dependencies=[Depends(require_auth)])
def hub_signals(since_hours: int = 48):
    """Recent signals and how earlier ones have done against the benchmark."""
    return _read(lambda conn, config: {
        "signals": alpha.recent(conn, config, max(1, min(since_hours, 24 * 365))),
        "review": alpha.review(conn),
    })


Edition = Optional[Literal["ochtend", "middag", "avond"]]


@app.get("/newsletter/current", dependencies=[Depends(require_auth)])
def newsletter_current(edition: Edition = None):
    return _read(lambda conn, config: newsletter.current(conn, config, edition))


@app.post("/newsletter/send", dependencies=[Depends(require_auth)])
def newsletter_send(edition: Edition = None):
    return hub.send_newsletter(edition)


@app.get("/newsletter/morning-job", dependencies=[Depends(require_auth)])
def morning_job():
    return {"job": hub.morning_job()}


@app.post("/newsletter/morning", dependencies=[Depends(require_auth)])
def morning_send(payload: MorningText):
    return hub.send_morning(payload.written, payload.extra, payload.dry)


@app.get("/newsletter/editor-job", dependencies=[Depends(require_auth)])
def editor_job(edition: Edition = None):
    return {"job": _read(lambda conn, config: newsletter.editor_job(conn, config, edition))}


@app.post("/newsletter/editor-result", dependencies=[Depends(require_auth)])
def editor_result(payload: EditorResult):
    with storage.LOCK:
        try:
            kept = _read(lambda conn, config: newsletter.accept(
                conn, config, payload.day, payload.picks))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
    return {"kept": kept}


# ─── Scheduler ──────────────────────────────────────────────────────────────

def _safe(fn, label):
    def wrapped():
        try:
            fn()
        except Exception as exc:
            log.exception("%s failed: %s", label, exc)
    return wrapped


def _run_classify() -> str:
    conn = briefing.get_db()
    try:
        return durable.run_pipeline(conn)
    finally:
        conn.close()


def start_scheduler():
    sched = BackgroundScheduler(timezone="UTC")
    sched.add_job(_safe(lambda: ingest.run_ingest(), "ingest"),
                  trigger="interval", minutes=POLL_MIN, id="ingest")
    if hub.enabled():
        return _start_hub_jobs(sched)
    sched.add_job(_safe(_run_classify, "classify"),
                  trigger="cron", hour=",".join(str(hour) for hour in SCORE_HOURS),
                  minute=0, id="classify")
    sched.add_job(_safe(lambda: briefing.send_high_confidence_alert(), "alert"),
                  trigger="interval", minutes=ALERT_MIN, id="alert")
    sched.add_job(_safe(briefing.run_morning_briefing, "morning"),
                  trigger="cron", hour=MORNING_HOUR, minute=0, id="morning")
    sched.add_job(_safe(briefing.run_evening_briefing, "evening"),
                  trigger="cron", hour=EVENING_HOUR, minute=0, id="evening")
    cleanup_hour = retention.load_retention_config().get("cleanup_hour_utc", 3)
    sched.add_job(_safe(retention.run_cleanup, "cleanup"),
                  trigger="cron", hour=int(cleanup_hour), minute=15, id="cleanup")
    sched.start()
    log.info(
        "scheduler started: poll=%dm score=%s UTC alert=%dm morning=%02d:00 evening=%02d:00 cleanup=%02d:15 UTC",
        POLL_MIN, SCORE_HOURS, ALERT_MIN, MORNING_HOUR, EVENING_HOUR, int(cleanup_hour),
    )
    return sched


def _start_hub_jobs(sched):
    """The hub replaces the scoring, briefing and alert jobs.

    The newsletter is sent by the daily editor command, not on a schedule.
    """
    sched.add_job(_safe(hub.collect, "collect"), trigger="interval", minutes=1, id="collect")
    sched.add_job(_safe(hub.process, "process"), trigger="interval", minutes=2, id="process")
    sched.add_job(_safe(hub.signals, "signals"), trigger="interval", minutes=2, id="signals")
    if processor.llm_enabled():
        sched.add_job(_safe(_run_classify, "classify"), trigger="cron",
                      hour=",".join(str(hour) for hour in SCORE_HOURS), minute=0, id="classify")
    cleanup_hour = int(retention.load_retention_config().get("cleanup_hour_utc", 3))
    sched.add_job(_safe(retention.run_cleanup, "cleanup"),
                  trigger="cron", hour=cleanup_hour, minute=15, id="cleanup")
    sched.start()
    log.info("news hub started: poll=%dm cleanup=%02d:15 UTC", POLL_MIN, cleanup_hour)
    return sched


def init_db() -> bool:
    """Migrate the existing database; create one only for a marked first install."""
    storage.create_if_requested(briefing.DB_PATH)
    try:
        conn = briefing.get_db()
    except storage.DatabaseMissing as exc:
        log.error("%s. /health stays 503; restore it and restart (first install: "
                  "scripts/init_runtime.sh --new-database)", exc)
        return False
    try:
        migrate(conn)
    finally:
        conn.close()
    log.info("db schema initialised")
    return True


def startup():
    """Validate configuration, initialise storage, register channels, schedule jobs."""
    validate_runtime_env()
    if init_db() is not False:
        ingest.register_channels_from_listener()
    return start_scheduler()


def main():
    startup()
    uvicorn.run(app, host="0.0.0.0", port=8005, log_level="info")


if __name__ == "__main__":
    main()
