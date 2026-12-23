"""Durable generic same-story deduplication and batched Hype/Facts/Signal scoring."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import yaml

import storage
import textmatch

log = logging.getLogger("intel-pipeline")


BASE_DIR = Path(__file__).parent.parent.parent
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", str(BASE_DIR / "config" / "groups.yaml")))
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "db" / "intelligence.db")))

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
PROVIDER_MAX_PRICE = {"prompt": 0.5, "completion": 1}
DAILY_BUDGET_USD = float(os.getenv("LLM_DAILY_BUDGET_USD", "0.05"))
SCORE_STOP_USD = float(os.getenv("LLM_SCORE_STOP_USD", "0.045"))
# Hard ceiling over a calendar month, whatever the daily limit allows.
MONTHLY_BUDGET_USD = float(os.getenv("LLM_MONTHLY_BUDGET_USD", "1.0"))
# Tags too broad to say that two messages are about the same thing.
# ``defaults.generic_tags`` in groups.yaml adds more.
GENERIC_TAGS = frozenset("news breaking alert update market markets signal ai tech".split())
HFS_BATCH_SIZE = 20
# LLM same-story matching only for recent messages; older backlog goes in as 'new'.
DEDUP_LLM_HOURS = float(os.getenv("INTEL_DEDUP_LLM_HOURS", "48"))
# Responses are kept only as long as needed for idempotent replay, and bounded.
MAX_STORED_RESPONSE_CHARS = int(os.getenv("LLM_RESPONSE_MAX_CHARS", "8000"))
# Seconds to wait before retry 1 and 2 after an HTTP 429 from OpenRouter.
RATE_LIMIT_BACKOFF = (2.0, 5.0)
# After retries are exhausted on a 429, skip LLM dedup for this many seconds.
LLM_COOLDOWN_SECONDS = 60.0
_llm_cooldown_until = 0.0

HASHTAG_RE = re.compile(r"(?<![\w#])#([A-Za-z][A-Za-z0-9_]{2,})\b")
REFERENCE_RE = re.compile(
    r"\b(?:ref|case|report|story|id)\s*[:#]\s*([A-Za-z0-9][A-Za-z0-9_-]{2,})\b",
    re.IGNORECASE,
)
UPDATE_RE = re.compile(
    r"\b(update|updated|breaking|follow[- ]?up|revised|correction|confirmed)\b",
    re.IGNORECASE,
)


class BudgetExceeded(RuntimeError):
    """The next request cannot fit inside its daily budget boundary."""


def _is_auth_error(exc: BaseException) -> bool:
    """A rejected key (401/403) must fail hard instead of degrading silently."""
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code in (401, 403)
    )


class PendingLLMRequest(RuntimeError):
    """A prior request has uncertain provider state and must not be repaid."""


def llm_enabled() -> bool:
    """The paid model is an option that is off unless switched on explicitly."""
    return os.getenv("INTEL_LLM_ENABLED", "").strip().lower() in {"1", "true", "yes"}


def get_db():
    return storage.connect(DB_PATH)


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as config_file:
        return yaml.safe_load(config_file) or {}


def extract_signal_hash(raw_text: str) -> str:
    return hashlib.sha256(raw_text.encode()).hexdigest()[:16]


def extract_story_identity(
    raw_text: str, generic: frozenset = GENERIC_TAGS
) -> tuple[str | None, str | None]:
    """Return a generic canonical story identifier from tags or explicit refs.

    Topics are expressed as hashtags (``#TopicName``) or explicit references
    (``Ref: 2026-001``). Messages without either rely on exact-source dedup and
    optional LLM story matching over recent candidates.
    """
    text = raw_text or ""
    tag_match = next(
        (m for m in HASHTAG_RE.finditer(text) if m.group(1).lower() not in generic), None
    )
    if tag_match:
        key = f"tag:{tag_match.group(1).lower()}"
        return key, key
    ref_match = REFERENCE_RE.search(text)
    if ref_match:
        key = f"ref:{ref_match.group(1).lower()}"
        return key, key
    return None, None


def should_process_message(raw_text: str, _source_id: str, filter_config: dict) -> bool:
    """Apply generic configured filters before storing or scoring an item."""
    text = raw_text or ""
    lowered = text.lower()
    if any(str(word).lower() in lowered for word in filter_config.get("keywords_banned", [])):
        return False
    required = filter_config.get("keywords_required") or []
    if required and not any(str(word).lower() in lowered for word in required):
        return False
    min_length = filter_config.get("min_length")
    if min_length is not None:
        try:
            if len(text) < int(min_length):
                return False
        except (TypeError, ValueError):
            pass
    return True


def daily_spend(conn) -> float:
    """Count charged and reserved OpenRouter spend for the current UTC day."""
    return float(
        conn.execute(
            """
            SELECT COALESCE(SUM(cost_usd), 0)
            FROM llm_usage
            WHERE created_at >= timezone(
                'UTC', date_trunc('day', CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
            )
              AND status IN ('reserved', 'completed', 'uncertain')
            """
        ).fetchone()[0]
    )


def monthly_spend(conn) -> float:
    """Charged and reserved spend for the current UTC month."""
    return float(
        conn.execute(
            """
            SELECT COALESCE(SUM(cost_usd), 0)
            FROM llm_usage
            WHERE created_at >= timezone(
                'UTC', date_trunc('month', CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
            )
              AND status IN ('reserved', 'completed', 'uncertain')
            """
        ).fetchone()[0]
    )


def adjusted_source_weight(current: float, vote: str) -> float:
    """Apply one feedback vote and clamp the durable source preference."""
    if vote not in {"up", "down"}:
        raise ValueError("vote must be 'up' or 'down'")
    factor = 1.1 if vote == "up" else 0.9
    return min(3.0, max(0.2, float(current) * factor))


def _maximum_request_cost(prompt: str, max_tokens: int) -> float:
    # UTF-8 bytes are a conservative upper bound for tokenizer tokens. Prices
    # are the required OpenRouter dollars-per-million provider maxima.
    return (
        len(prompt.encode("utf-8")) * PROVIDER_MAX_PRICE["prompt"]
        + max_tokens * PROVIDER_MAX_PRICE["completion"]
    ) / 1_000_000


def _provider_preferences() -> dict:
    provider = {"max_price": PROVIDER_MAX_PRICE}
    data_collection = os.getenv("OPENROUTER_DATA_COLLECTION", "").strip().lower()
    if data_collection in {"allow", "deny"}:
        provider["data_collection"] = data_collection
    return provider


def call_openrouter(
    conn,
    prompt: str,
    *,
    purpose: str,
    max_tokens: int,
    budget_limit: float = DAILY_BUDGET_USD,
) -> str:
    """Call the configured model once, cache its response, and reserve budget."""
    model = os.getenv("OPENROUTER_JEV_MODEL", "").strip()
    if not model:
        raise ValueError("OPENROUTER_JEV_MODEL environment variable not set")
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise ValueError("OPENROUTER_API_KEY environment variable not set")

    request_key = hashlib.sha256(
        json.dumps(
            {"model": model, "purpose": purpose, "prompt": prompt, "max_tokens": max_tokens},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    previous = conn.execute(
        "SELECT status, response_text FROM llm_usage WHERE request_key = ?",
        (request_key,),
    ).fetchone()
    if previous and previous[0] == "completed":
        if previous[1] is None:
            raise PendingLLMRequest(f"request {request_key[:12]} has no cached response")
        return previous[1]
    if previous and previous[0] in {"reserved", "uncertain"}:
        raise PendingLLMRequest(f"request {request_key[:12]} may already have been paid")

    reserve = _maximum_request_cost(prompt, max_tokens)
    if daily_spend(conn) + reserve > budget_limit:
        raise BudgetExceeded(f"daily LLM budget boundary ${budget_limit:.3f} reached")
    if monthly_spend(conn) + reserve > MONTHLY_BUDGET_USD:
        raise BudgetExceeded(f"monthly LLM budget ${MONTHLY_BUDGET_USD:.2f} reached")

    now = datetime.now(timezone.utc)
    if previous:
        conn.execute(
            """
            UPDATE llm_usage SET status = 'reserved', cost_usd = ?, response_text = NULL,
                updated_at = ? WHERE request_key = ?
            """,
            (reserve, now, request_key),
        )
    else:
        conn.execute(
            """
            INSERT INTO llm_usage
                (request_key, purpose, model, cost_usd, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'reserved', ?, ?)
            """,
            (request_key, purpose, model, reserve, now, now),
        )
    conn.commit()

    try:
        response = None
        for attempt in range(len(RATE_LIMIT_BACKOFF) + 1):
            response = httpx.post(
                OPENROUTER_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0,
                    "max_tokens": max_tokens,
                    "provider": _provider_preferences(),
                },
                timeout=60,
            )
            if getattr(response, "status_code", None) != 429 or attempt >= len(RATE_LIMIT_BACKOFF):
                break
            time.sleep(RATE_LIMIT_BACKOFF[attempt])
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"].strip()
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost")
        if cost is None:
            cost = (
                prompt_tokens * PROVIDER_MAX_PRICE["prompt"]
                + completion_tokens * PROVIDER_MAX_PRICE["completion"]
            ) / 1_000_000
        cost = float(cost)
        stored_response = content if len(content) <= MAX_STORED_RESPONSE_CHARS else None
        conn.execute(
            """
            UPDATE llm_usage SET prompt_tokens = ?, completion_tokens = ?, cost_usd = ?,
                status = 'completed', response_text = ?, updated_at = ?
            WHERE request_key = ?
            """,
            (prompt_tokens, completion_tokens, cost, stored_response,
             datetime.now(timezone.utc), request_key),
        )
        conn.commit()
        return content
    except Exception as exc:
        # A 4xx (incl. 429) was rejected before any generation: nothing was
        # charged, so mark it failed with cost 0 (replayable, not counted as
        # spend). A timeout/5xx/parse error may have been charged by the
        # provider: keep the reservation and block automatic replay.
        status_code = (
            exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        )
        if status_code is not None and 400 <= status_code < 500:
            conn.execute(
                "UPDATE llm_usage SET status = 'failed', cost_usd = 0, updated_at = ? "
                "WHERE request_key = ?",
                (datetime.now(timezone.utc), request_key),
            )
        else:
            conn.execute(
                "UPDATE llm_usage SET status = 'uncertain', updated_at = ? WHERE request_key = ?",
                (datetime.now(timezone.utc), request_key),
            )
        conn.commit()
        raise


def _record_step(conn, msg_id: int, step: str, run_id: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO message_steps (msg_id, step, run_id) VALUES (?, ?, ?)",
        (msg_id, step, run_id),
    )


def _recent_story_candidates(
    conn,
    received_at,
    limit: int = 12,
    exclusions: tuple[set[str], set[str]] = (set(), set()),
) -> list[dict]:
    # A story that started in an excluded group must not swallow a digest message.
    hidden, hidden_params = digest_filter_sql(exclusions)
    rows = conn.execute(
        f"""
        SELECT s.id, s.key, m.raw_text
        FROM stories s
        JOIN story_events se ON se.story_id = s.id AND se.kind = 'new'
        JOIN messages m ON m.id = se.msg_id
        WHERE s.last_seen >= ? - INTERVAL '24 hours' AND s.first_seen <= ?{hidden}
        ORDER BY s.last_seen DESC
        LIMIT ?
        """,
        (received_at, received_at, *hidden_params, limit),
    ).fetchall()
    return [{"id": row[0], "key": row[1], "text": row[2]} for row in rows]


def _parse_story_decision(text: str, candidate_ids: set[int]) -> tuple[int | None, str]:
    payload = _extract_json(text)
    story_id = payload.get("story_id")
    kind = payload.get("kind", "new")
    if story_id is not None:
        story_id = int(story_id)
    if story_id not in candidate_ids or kind not in {"coverage", "update"}:
        return None, "new"
    return story_id, kind


def _llm_story_match(conn, raw_text: str, candidates: list[dict]) -> tuple[int | None, str]:
    prompt = (
        "Decide whether the incoming Telegram item is the same underlying story as one "
        "candidate. Reply only as JSON: {\"story_id\": integer|null, "
        "\"kind\": \"coverage\"|\"update\"|\"new\"}. A new development is update; "
        "another report of the same facts is coverage.\n\n"
        f"Incoming: {raw_text[:1200]}\nCandidates:\n"
        + "\n".join(
            f"{item['id']}: {item['text'][:500]}" for item in candidates
        )
    )
    global _llm_cooldown_until
    if time.monotonic() < _llm_cooldown_until:
        return None, "new"
    try:
        response = call_openrouter(
            conn,
            prompt,
            purpose="same-story",
            max_tokens=80,
            budget_limit=DAILY_BUDGET_USD,
        )
    except httpx.HTTPError as exc:
        if _is_auth_error(exc):
            raise
        log.warning("same-story LLM unavailable (%s); treating as new story", type(exc).__name__)
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            _llm_cooldown_until = time.monotonic() + LLM_COOLDOWN_SECONDS
        return None, "new"
    try:
        return _parse_story_decision(response, {item["id"] for item in candidates})
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        log.warning("same-story LLM returned malformed JSON; treating as new story")
        return None, "new"


def _llm_dedup_allowed(received_at) -> bool:
    """Only recent messages are worth an LLM same-story call; the backlog is not."""
    if received_at is None:
        return True
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - received_at).total_seconds() / 3600
    return age_hours <= DEDUP_LLM_HOURS


def digest_exclusions(config: Optional[dict]) -> tuple[set[str], set[str]]:
    """Group names and channel IDs that ``digest: false`` keeps out of digest output."""
    groups: set[str] = set()
    channels: set[str] = set()
    for name, group in ((config or {}).get("groups", {}) or {}).items():
        if (group or {}).get("digest") is False:
            groups.add(str(name))
            channels.update(str(item.get("channel_id")) for item in group.get("channels", []) or [])
    return groups, channels


def digest_filter_sql(exclusions: tuple[set[str], set[str]]) -> tuple[str, list[str]]:
    """SQL condition (on ``messages m``) and parameters hiding excluded messages.

    Matches the stored group name, so history of an excluded group stays hidden,
    and the channel ID, so a channel moved into such a group is hidden at once.
    """
    clause, params = "", []
    for column, values in zip(("m.group_name", "m.source_id"), exclusions):
        if values:
            clause += f" AND COALESCE({column}, '') NOT IN ({', '.join('?' * len(values))})"
            params += sorted(values)
    return clause, params


def _mark_apart(conn, msg_id: int, run_id: str) -> None:
    conn.execute(
        """
        UPDATE messages SET processed = TRUE, llm_verdict = 'APART',
            llm_processed_at = CURRENT_TIMESTAMP
        WHERE id = ? AND processed IS NOT TRUE
        """,
        (msg_id,),
    )
    _record_step(conn, msg_id, "dedup", run_id)
    _record_step(conn, msg_id, "score", run_id)


def _channel_filter(config: dict, source_id: str, group_name: str) -> Optional[dict]:
    group_config = (config.get("groups", {}) or {}).get(group_name, {}) or {}
    channel = next(
        (
            item
            for item in group_config.get("channels", [])
            if str(item.get("channel_id")) == str(source_id)
        ),
        None,
    )
    return channel.get("filter") if channel else None


def _channel_allows_llm(config: Optional[dict], source_id: str, group_name: str) -> bool:
    """Per-channel/group privacy opt-out: no raw text leaves for disabled sources."""
    if not config:
        return True
    group_config = (config.get("groups", {}) or {}).get(group_name or "", {}) or {}
    if group_config.get("llm_enabled") is False:
        return False
    filter_config = _channel_filter(config, str(source_id), group_name or "")
    if filter_config and filter_config.get("llm_enabled") is False:
        return False
    return True


class StoryMatcher:
    """The last 24 hours of stored stories, searchable without a model."""

    WINDOW = timedelta(hours=24)

    def __init__(self) -> None:
        self.index = textmatch.Index()
        self.docs: dict[int, tuple[int, object, list[str], str]] = {}
        self.order: deque = deque()
        self.seeds: dict[int, int] = {}
        self.links: dict[str, int] = {}

    def load(self, conn, since, exclusions) -> None:
        hidden, params = digest_filter_sql(exclusions)
        rows = conn.execute(
            f"""
            SELECT se.story_id, m.id, m.raw_text, m.url, m.source_id,
                   COALESCE(m.published_at, m.received_at)
            FROM messages m JOIN story_events se ON se.msg_id = m.id
            WHERE COALESCE(m.published_at, m.received_at) >= ?{hidden}
            ORDER BY COALESCE(m.published_at, m.received_at), m.id
            """,
            (since - self.WINDOW, *params),
        ).fetchall()
        for story_id, msg_id, text, url, source_id, at in rows:
            self.add(story_id, msg_id, text or "", url, at, source_id)

    def add(self, story_id: int, msg_id: int, text: str, url, at, source_id: str = "") -> None:
        links = textmatch.external_links(text)
        if url:
            links.append(textmatch.canonical_url(url))
        self.index.add(msg_id, textmatch.tokens(text))
        self.docs[msg_id] = (story_id, at, links, str(source_id))
        self.order.append((at, msg_id))
        self.seeds.setdefault(story_id, msg_id)
        for link in links:
            self.links[link] = msg_id

    def _forget(self, before) -> None:
        while self.order and self.order[0][0] < before:
            _at, msg_id = self.order.popleft()
            entry = self.docs.pop(msg_id, None)
            if entry is None:
                continue
            story_id, _, links, _source = entry
            self.index.remove(msg_id)
            if self.seeds.get(story_id) == msg_id:
                del self.seeds[story_id]
            for link in links:
                if self.links.get(link) == msg_id:
                    del self.links[link]

    def match(self, text: str, url, at, source_id: str = "") -> int | None:
        self._forget(at - self.WINDOW)
        links = textmatch.external_links(text)
        if url:
            links.append(textmatch.canonical_url(url))
        for link in links:
            if link in self.links:
                return self.docs[self.links[link]][0]
        counts = textmatch.tokens(text)
        # Items of one feed are separate things however alike they read (release
        # notes, halts, odds); a feed only joins what another source reported.
        feed = str(source_id) if str(source_id).startswith("src:") else None
        found = [m for _score, m in self.index.search(counts) if self.docs[m][3] != feed]
        for msg_id in found[:5]:
            story_id = self.docs[msg_id][0]
            seed = self.seeds.get(story_id)
            if seed is None or seed == msg_id or (
                self.index.similarity(counts, self.index.docs[seed]) >= textmatch.SEED_MATCH
            ):
                return story_id
        return None


def _choose_story(
    conn,
    raw_text: str,
    received_at,
    allow_llm: bool = True,
    exclusions: tuple[set[str], set[str]] = (set(), set()),
    matcher: Optional[StoryMatcher] = None,
    url: Optional[str] = None,
    source_id: str = "",
    generic_tags: frozenset = GENERIC_TAGS,
) -> tuple[int | None, str, str]:
    identity, _label = extract_story_identity(raw_text, generic_tags)
    repeat_kind = "update" if UPDATE_RE.search(raw_text) else "coverage"

    if identity:
        candidates = _recent_story_candidates(conn, received_at, exclusions=exclusions)
        for item in candidates:
            if extract_story_identity(item["text"], generic_tags)[0] == identity:
                return item["id"], repeat_kind, identity

    key = identity or f"text:{extract_signal_hash(raw_text)}"
    if matcher is not None:
        story_id = matcher.match(raw_text, url, received_at, source_id)
        if story_id is not None:
            return story_id, repeat_kind, key

    if not identity and allow_llm and llm_enabled() and _llm_dedup_allowed(received_at):
        candidates = _recent_story_candidates(conn, received_at, exclusions=exclusions)
        if candidates:
            try:
                story_id, kind = _llm_story_match(conn, raw_text, candidates)
                return story_id, kind, key
            except (BudgetExceeded, PendingLLMRequest):
                pass
    return None, "new", key


def dedup_pending(conn, cursor: int = 0, run_id: str = "manual") -> int:
    """Fold messages into 24-hour stories and preserve exact-source dedup."""
    try:
        channel_config = load_config()
    except Exception:
        channel_config = None
    exclusions = digest_exclusions(channel_config)
    hidden_groups, hidden_channels = exclusions
    generic_tags = GENERIC_TAGS | {
        str(tag).lower()
        for tag in ((channel_config or {}).get("defaults") or {}).get("generic_tags") or []
    }
    rows = conn.execute(
        """
        SELECT id, source_id, group_name, raw_text,
               COALESCE(published_at, received_at), url, type
        FROM messages
        WHERE id > ?
          AND NOT EXISTS (
              SELECT 1 FROM message_steps ms
              WHERE ms.msg_id = messages.id AND ms.step = 'dedup'
          )
        ORDER BY COALESCE(published_at, received_at), id
        """,
        (cursor,),
    ).fetchall()
    matcher = StoryMatcher()
    if rows:
        matcher.load(conn, rows[0][4], exclusions)
    for msg_id, source_id, group_name, raw_text, received_at, url, kind_of in rows:
        # Newsletters are material for the editor only: no story, no post, no origin.
        if (kind_of == "newsletter" or group_name in hidden_groups
                or str(source_id) in hidden_channels):
            _mark_apart(conn, msg_id, run_id)
            cursor = max(cursor, msg_id)
            continue
        existing_event = conn.execute(
            "SELECT story_id FROM story_events WHERE msg_id = ?", (msg_id,)
        ).fetchone()
        if not existing_event:
            allow_llm = _channel_allows_llm(channel_config, source_id, group_name or "")
            story_id, kind, story_key = _choose_story(
                conn, raw_text, received_at, allow_llm=allow_llm, exclusions=exclusions,
                matcher=matcher, url=url, source_id=str(source_id), generic_tags=generic_tags,
            )
            if story_id is None:
                story_id = conn.execute(
                    """
                    INSERT INTO stories (key, first_seen, last_seen, n_coverage)
                    VALUES (?, ?, ?, 1) RETURNING id
                    """,
                    (story_key, received_at, received_at),
                ).fetchone()[0]
                kind = "new"
            else:
                conn.execute(
                    """
                    UPDATE stories SET last_seen = GREATEST(last_seen, ?),
                        n_coverage = n_coverage + 1 WHERE id = ?
                    """,
                    (received_at, story_id),
                )
            conn.execute(
                "INSERT INTO story_events (story_id, msg_id, kind) VALUES (?, ?, ?)",
                (story_id, msg_id, kind),
            )
            matcher.add(story_id, msg_id, raw_text, url, received_at, source_id)

        sig_hash = extract_signal_hash(raw_text)
        duplicate = conn.execute(
            "SELECT 1 FROM dedup_log WHERE signal_hash = ? AND source_id = ?",
            (sig_hash, str(source_id)),
        ).fetchone()
        if duplicate:
            conn.execute(
                "UPDATE messages SET processed = TRUE, llm_verdict = 'DEDUP' WHERE id = ?",
                (msg_id,),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO dedup_log (signal_hash, source_id) VALUES (?, ?)",
                (sig_hash, str(source_id)),
            )
        _record_step(conn, msg_id, "dedup", run_id)
        cursor = max(cursor, msg_id)
    conn.commit()
    return cursor


def _extract_json(text: str):
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    array_start, array_end = cleaned.find("["), cleaned.rfind("]")
    object_start, object_end = cleaned.find("{"), cleaned.rfind("}")
    if array_start >= 0 and array_end > array_start:
        cleaned = cleaned[array_start : array_end + 1]
    elif object_start >= 0 and object_end > object_start:
        cleaned = cleaned[object_start : object_end + 1]
    return json.loads(cleaned)


def parse_hfs_response(text: str, expected_ids: set[int]) -> dict[int, dict[str, int]]:
    """Parse and strictly validate a batched scoring response."""
    payload = _extract_json(text)
    items = payload.get("scores") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError("HFS response must be a JSON array")
    parsed: dict[int, dict[str, int]] = {}
    for item in items:
        msg_id = int(item["id"])
        if msg_id not in expected_ids or msg_id in parsed:
            raise ValueError(f"unexpected or duplicate message id {msg_id}")
        scores = {name: int(item[name]) for name in ("hype", "facts", "signal")}
        if any(value < 0 or value > 100 for value in scores.values()):
            raise ValueError("HFS scores must be between 0 and 100")
        parsed[msg_id] = scores
    if set(parsed) != expected_ids:
        raise ValueError("HFS response omitted one or more message ids")
    return parsed


def _hfs_prompt(rows: list[tuple]) -> str:
    messages = [
        {
            "id": row[0],
            "source": row[2],
            "group": row[3],
            "type": row[4],
            "text": row[5][:2000],
        }
        for row in rows
    ]
    return (
        "Score each item independently from 0 to 100 on Hype (attention without "
        "substance), Facts (objective verifiable information), and Signal (actionable "
        "now). Return only a JSON array with exactly one object per input: "
        "[{\"id\":1,\"hype\":0,\"facts\":0,\"signal\":0}].\nInputs:\n"
        + json.dumps(messages, ensure_ascii=False)
    )


def score_pending(conn, cursor: int = 0, run_id: str = "manual") -> int:
    """Score only each story's first message, in durable batches of about 20."""
    config = load_config()
    hidden_groups, hidden_channels = digest_exclusions(config)
    rows = conn.execute(
        """
        SELECT m.id, m.source_id, m.source_name, m.group_name, m.type, m.raw_text,
               m.processed, m.llm_verdict, se.kind
        FROM messages m
        JOIN story_events se ON se.msg_id = m.id
        WHERE m.id > ?
          AND EXISTS (
              SELECT 1 FROM message_steps ms
              WHERE ms.msg_id = m.id AND ms.step = 'dedup'
          )
          AND NOT EXISTS (
              SELECT 1 FROM message_steps ms
              WHERE ms.msg_id = m.id AND ms.step = 'score'
          )
        ORDER BY m.id
        """,
        (cursor,),
    ).fetchall()

    to_score: list[tuple] = []
    for row in rows:
        msg_id, source_id, _source_name, group_name, _type, raw_text, processed, verdict, kind = row
        if processed or verdict == "DEDUP":
            _record_step(conn, msg_id, "score", run_id)
            cursor = msg_id
            continue
        if group_name in hidden_groups or str(source_id) in hidden_channels:
            _mark_apart(conn, msg_id, run_id)
            cursor = msg_id
            continue
        filter_config = _channel_filter(config, source_id, group_name or "")
        if filter_config and not should_process_message(raw_text, source_id, filter_config):
            conn.execute(
                """
                UPDATE messages SET processed = TRUE, llm_verdict = 'FILTERED',
                    llm_processed_at = CURRENT_TIMESTAMP WHERE id = ?
                """,
                (msg_id,),
            )
            _record_step(conn, msg_id, "score", run_id)
            cursor = msg_id
        elif not _channel_allows_llm(config, source_id, group_name or ""):
            conn.execute(
                """
                UPDATE messages SET processed = TRUE, llm_verdict = 'LLM_DISABLED',
                    llm_processed_at = CURRENT_TIMESTAMP WHERE id = ?
                """,
                (msg_id,),
            )
            _record_step(conn, msg_id, "score", run_id)
            cursor = msg_id
        elif kind != "new":
            conn.execute(
                """
                UPDATE messages SET processed = TRUE, llm_verdict = ?,
                    llm_processed_at = CURRENT_TIMESTAMP WHERE id = ?
                """,
                (f"SAME_STORY_{kind.upper()}", msg_id),
            )
            _record_step(conn, msg_id, "score", run_id)
            cursor = msg_id
        elif not llm_enabled():
            conn.execute(
                """
                UPDATE messages SET processed = TRUE, llm_verdict = 'LLM_OFF',
                    llm_processed_at = CURRENT_TIMESTAMP WHERE id = ?
                """,
                (msg_id,),
            )
            _record_step(conn, msg_id, "score", run_id)
            cursor = msg_id
        else:
            to_score.append(row)
    conn.commit()

    for offset in range(0, len(to_score), HFS_BATCH_SIZE):
        batch = to_score[offset : offset + HFS_BATCH_SIZE]
        prompt = _hfs_prompt(batch)
        try:
            response = call_openrouter(
                conn,
                prompt,
                purpose="hfs",
                max_tokens=max(300, len(batch) * 55),
                budget_limit=min(SCORE_STOP_USD, DAILY_BUDGET_USD),
            )
        except (BudgetExceeded, PendingLLMRequest):
            break
        except httpx.HTTPError as exc:
            if _is_auth_error(exc):
                raise
            log.warning("HFS LLM unavailable (%s); stopping scoring for this run", type(exc).__name__)
            break
        scored_at = datetime.now(timezone.utc)
        try:
            scores = parse_hfs_response(response, {row[0] for row in batch})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            # Poison-pill guard: mark the batch as failed so later batches and
            # future runs are not blocked by one malformed cached response.
            log.warning("HFS response could not be parsed; marking %d messages failed", len(batch))
            for row in batch:
                msg_id = row[0]
                conn.execute(
                    """
                    UPDATE messages SET processed = TRUE, llm_verdict = 'LLM_PARSE_ERROR',
                        llm_processed_at = ? WHERE id = ?
                    """,
                    (scored_at, msg_id),
                )
                _record_step(conn, msg_id, "score", run_id)
                cursor = max(cursor, msg_id)
            conn.commit()
            continue
        for row in batch:
            msg_id, _source_id, _source_name, _group_name, _type, raw_text, *_ = row
            item = scores[msg_id]
            confidence = "HIGH" if item["signal"] >= 70 else "MEDIUM" if item["signal"] >= 40 else "LOW"
            verdict = f"HFS {item['hype']}/{item['facts']}/{item['signal']}"
            conn.execute(
                """
                UPDATE messages SET processed = TRUE, llm_summary = ?, llm_verdict = ?,
                    llm_confidence = ?, hype = ?, facts = ?, signal = ?, hfs_at = ?,
                    llm_processed_at = ? WHERE id = ?
                """,
                (
                    raw_text[:200], verdict, confidence, item["hype"], item["facts"],
                    item["signal"], scored_at, scored_at, msg_id,
                ),
            )
            _record_step(conn, msg_id, "score", run_id)
            cursor = max(cursor, msg_id)
        conn.commit()
    return cursor


def process_pending(max_messages: int = 50):
    """Compatibility entry point for one checkpointed dedup + score pass."""
    del max_messages
    conn = get_db()
    from schema import migrate

    migrate(conn)
    before = conn.execute("SELECT COUNT(*) FROM message_steps WHERE step = 'score'").fetchone()[0]
    dedup_pending(conn)
    score_pending(conn)
    after = conn.execute("SELECT COUNT(*) FROM message_steps WHERE step = 'score'").fetchone()[0]
    conn.close()
    return after - before


def generate_briefing(group_name: str) -> dict | None:
    conn = get_db()
    signals = conn.execute(
        """
        SELECT llm_verdict, llm_confidence, source_name, received_at
        FROM messages
        WHERE group_name = ? AND processed = TRUE AND signal IS NOT NULL
          AND received_at > CURRENT_TIMESTAMP - INTERVAL '2 hours'
        ORDER BY signal DESC, received_at DESC LIMIT 20
        """,
        (group_name,),
    ).fetchall()
    conn.close()
    if not signals:
        return None
    formatted = [f"{verdict} — {source}" for verdict, _confidence, source, _received in signals]
    return {
        "group": group_name,
        "count": len(signals),
        "signals": formatted,
        "summary": f"{len(signals)} signals in the last 2 hours for {group_name}:\n"
        + "\n".join(formatted[:10]),
    }


if __name__ == "__main__":
    process_pending()
