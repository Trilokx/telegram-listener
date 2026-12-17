# Roadmap and open audit items

Status reflects the generic listener + P0 hardening milestone. Completed items
are implemented in code and covered by tests where practical; open items are
listed honestly.

## Completed (P0)

- Generic cleanup: domain-specific service, prompts, filters, examples,
  routing blueprint, legacy schema and stale documentation removed; core
  gateway, durable intel pipeline and generic MCP retained.
- Security and network: localhost-only host ports; fail-closed token auth on
  gateway and pipeline sensitive endpoints (including setup, channels,
  subscribers, messages, dialogs, ingest, run triggers, feedback, signals,
  stories, briefing); authenticated MCP clients; subscriber headers redacted;
  least-privilege Compose environment without wholesale `env_file`; non-root,
  read-only, `cap_drop: [ALL]` and `no-new-privileges` containers.
- Gateway reliability: startup/disconnect reconnect loop with bounded
  exponential backoff, watchdog, `connected=False` on loss, `/health/ready`
  readiness used by healthchecks, single task/handler start per connection,
  atomic config persistence that keeps `${VAR}` placeholders, no resolved
  secrets returned.
- Pipeline/config: scheduler registers channels from the gateway at startup
  (and each ingest run), fixing zero-channel deployments; startup validation
  for required env vars including `OPENROUTER_JEV_MODEL`; dead env vars and
  placeholder IDs removed; clear separation between gateway routing config and
  `config/groups.yaml`.
- Data/privacy/retention: single-source retention config with daily cleanup
  job for messages (group overrides), stories, story events, feedback, dedup
  log, runs, message steps and LLM usage; cached LLM response text bounded and
  cleared by age; logs contain no raw message bodies; OpenRouter data flow and
  per-channel opt-out documented; backup/restore procedure documented.
- Tests/CI: original 21 pipeline tests kept passing (fixtures generalised),
  new tests for auth, readiness/reconnect, retention, config/secret
  placeholders, startup registration and generic cleanup; GitHub Actions
  workflow runs pytest, `docker compose config`, secret scan and byte-compile
  check; dependencies pinned.
- Documentation: README, ARCHITECTURE, RUNBOOK, SECURITY, DATA, CONTRIBUTING,
  CHANGELOG, `.env.example`, Compose comments, config comments, docs and
  service READMEs rewritten for the generic stack.

## Remaining P1/P2 items

- **Gateway webhook delivery:** persistent outbox/DLQ, retry with backoff,
  optional payload signing and per-subscriber circuit breaking. Currently a
  failed webhook is counted/logged and dropped.
- **Persistent dedup across restarts:** `_seen_message_ids` is in-memory and
  poll fallback covers recent gaps; a durable idempotency key per subscriber
  would tighten at-least-once delivery.
- **Media handling:** size cap is enforced, but streaming/non-image filtering
  and memory profiling for large media could be improved.
- **Alert/briefing idempotence:** durable sent-tracking for HIGH-confidence
  alerts and briefing dedup across restarts; currently alerts scan a rolling
  window.
- **Pipeline concurrency:** coordinate scheduler jobs and manual `/run/*`
  triggers with a lock/queue and consider connection pooling/close semantics
  for DuckDB across threads; schema version/checksum table.
- **Rate limiting:** add limits for `/ingest`, setup endpoints and LLM triggers
  (edge proxy or middleware); localhost binding and auth are in place but not
  abuse throttling.
- **Network exposure:** TLS/reverse proxy configuration is deployment-specific
  and not included; do not expose the services directly.
- **Dependency/container pinning:** Python packages and base tags are pinned;
  digest pinning and lockfiles/hashes would further improve reproducibility.
- **Observability:** structured logs/metrics/alerts and automated backup
  scheduling are not included.
- **Secret/history operations (owner action):** credential rotation and any
  historical git scrub of older repositories are operational tasks for the
  repository owner; see `docs/SECURITY.md` and `docs/RUNBOOK.md`. No real
  accounts, sessions or credentials were touched in this work.
