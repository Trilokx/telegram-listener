# Changelog

All notable changes to this project are documented here. The format follows
Keep a Changelog and the project uses semantic versioning.

## [2.0.0] — Generic listener + P0 hardening

### Changed

- The stack is now a generic Telegram listener and intelligence pipeline:
  gateway (Telegram ingest + authenticated HTTP fan-out), generic intel
  pipeline (storage, grouping, durable dedup/stories, scoring, briefings) and a
  generic intel-mcp. All domain-specific prompts, examples, filters, default
  groups, routing documents and sample configurations were removed.
- Gateway channel routing, pipeline grouping/filtering/retention and MCP group
  discovery now have clear, separate ownership. The extra routing blueprint
  file was removed; `config/groups.yaml` is the single source for groups,
  filters, schedule and retention.
- Example configs contain no channel IDs; `services/gateway/data/config.json`
  is runtime state and gitignored.
- Pipelines register monitored channels from the gateway at startup and on
  each ingest run, fixing fresh-deploy zero-channel polling.
- Startup environment validation added for both services, including
  `OPENROUTER_JEV_MODEL`; dead variables removed from Compose and example env
  files.
- Dependencies pinned and Docker base images updated; tests, CI workflow and
  repository hygiene/secret scan added.

### Added

- Fail-closed token authentication on all mutating/sensitive gateway and
  pipeline endpoints (including setup, channels, subscribers, messages,
  dialogs, ingest, run triggers, feedback, signals, stories and briefings) and
  authenticated MCP clients. Missing token configuration returns 503; an
  invalid token returns 401.
- Gateway connection supervisor with exponential reconnect/backoff, watchdog,
  `connected=False` on loss, `/health/ready` (503 while disconnected) used by
  container healthchecks, and single-instance listener/polling task startup.
- Gateway performs auth-protected setup, persists placeholders instead of
  resolved secrets with atomic config writes, redacts subscriber headers from
  API responses, caps media size and stops logging message bodies at INFO.
- Single-source retention configuration (`config/groups.yaml`) enforced by a
  scheduled daily cleanup job for messages (with per-group overrides), stories,
  story events, feedback, dedup log, runs, message steps and LLM usage,
  including clearing aged cached response text.
- Generic story identity from hashtags/explicit references, generic filters,
  per-channel/group LLM opt-out (`llm_enabled: false`), bounded LLM response
  caching, malformed-response isolation and OpenRouter data-collection setting.
- Compose hardening: localhost-only published ports, no wholesale `env_file`,
  least-privilege per-service environment, non-root user, read-only rootfs,
  tmpfs, `cap_drop: [ALL]`, `no-new-privileges`.
- Documentation set rewritten for the generic stack: architecture, data,
  privacy/OpenRouter flow, retention, backup/restore runbook, security and
  credential rotation checklist, MCP/agent setup, roadmap and contribution
  guide.
- Tests for gateway auth/readiness/reconnect/config placeholders, pipeline
  auth, retention, runtime validation, channel registration/startup wiring,
  MCP auth/groups and repository hygiene, plus a CI workflow running pytest,
  `docker compose config`, secret scan and compile checks.

### Removed

- The domain-specific third-party service and its Compose entry, tests, docs,
  environment variables and MCP tools.
- The legacy standalone schema module, the legacy routing blueprint and the
  example private-service Compose override.
- Hardcoded personal paths, placeholder channel IDs, personal chat IDs and
  stale domain-specific documentation.

## [1.0.0] — Initial clean import

- Initial private import containing the gateway, intel pipeline and intel-mcp
  services with the original 21 pipeline tests.
