# Roadmap

This page lists implemented capabilities and the hardening work planned next.
Items are not tied to release dates; completed work ships in the order it is
reviewed and merged on `main`.

## Implemented

- **Gateway:** one Telegram user session, runtime channel management without a
  restart, authenticated webhook fan-out and polling fallback, exponential
  reconnect/backoff with a watchdog, `/health/ready` readiness checks, and
  atomic config persistence that keeps `${VAR}` placeholders unresolved.
- **Pipeline:** polling and webhook ingest, generic grouping and filters,
  durable checkpointed dedup/story scoring, batched LLM scoring with budget
  caps, same-story matching, briefings and HIGH-confidence alerts, retention
  cleanup with per-group message ages, and startup environment validation.
- **Security:** localhost-only host ports, fail-closed bearer tokens on
  gateway and pipeline endpoints, authenticated MCP clients, redacted
  subscriber headers, least-privilege Compose environments and hardened
  non-root read-only containers.
- **Privacy:** `llm_enabled: false` opt-out per channel or group, bounded and
  aged cached LLM response text, logs without raw message bodies, and an
  OpenRouter data-collection preference.
- **Quality:** offline tests for gateway, pipeline and MCP behaviour, a CI
  workflow running tests, byte-compile checks, `docker compose config -q` and
  the secret/hygiene scan, pinned dependencies and documentation including the
  architecture, data flow, runbook and security model.

## Planned hardening

- **Webhook delivery:** persistent outbox/DLQ, retry with backoff, optional
  payload signing and per-subscriber circuit breaking. A failed webhook is
  currently counted/logged and dropped.
- **Persistent dedup across restarts:** make the gateway seen-message cache
  durable or add a per-subscriber idempotency key to tighten at-least-once
  delivery.
- **Media handling:** improve streaming and non-image filtering, and profile
  memory use for large media within the configured size cap.
- **Alert and briefing idempotence:** durable sent-tracking for
  HIGH-confidence alerts and briefing deduplication across restarts.
- **Pipeline concurrency:** coordinate scheduler jobs and manual `/run/*`
  triggers with a lock or queue, and revisit DuckDB connection handling across
  threads plus a schema version/checksum table.
- **Rate limiting:** add limits for `/ingest`, setup endpoints and LLM
  triggers through edge proxy or middleware.
- **Network exposure:** ship an example TLS reverse-proxy configuration for
  deployments that need remote access; direct exposure remains unsupported.
- **Dependency and container pinning:** add digest pinning and lockfiles/hashes
  for reproducible builds.
- **Observability and backups:** structured logs, metrics, alerts and scheduled
  encrypted backups.

See [ARCHITECTURE.md](ARCHITECTURE.md) for component boundaries and
[SECURITY.md](SECURITY.md) for the current security model and open limitations.
