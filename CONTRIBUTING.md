# Contributing

Thank you for helping improve the generic Telegram listener and intelligence
stack. Keep changes general-purpose, tested and safe with respect to secrets
and private data.

## Ground rules

- The project is a generic listening/intelligence tool. Do not add
  domain-specific routing, prompts, sample channels, filters, vocabularies,
  integrations or documentation.
- Never commit secrets, `.env` files, API keys, tokens, session files,
  databases, raw messages, real channel IDs, real chat IDs or personal host
  paths. Tests use synthetic values only.
- Keep configuration boundaries intact: `config/groups.yaml` is the single
  source for groups, filters, schedule and retention; gateway routing lives in
  the gitignored runtime config; `.env.example` must match variables actually
  read by code and Compose.
- Do not weaken authentication, container hardening or fail-closed behaviour
  without an explicit security discussion.
- Keep existing pipeline tests passing and add tests for new behaviour.

## Development setup

Python 3.11+ is the runtime target. Each service has pinned dependencies.

```bash
# Gateway tests
python -m venv .venv-gateway
.venv-gateway/bin/pip install -r services/gateway/requirements.txt pytest==8.3.3
.venv-gateway/bin/python -m pytest services/gateway/tests -q

# Pipeline tests (includes the original checkpointing/scoring/resilience/
# story-dedup suite and new auth, retention, config and cleanup tests)
python -m venv .venv-pipeline
.venv-pipeline/bin/pip install -r services/intel-pipeline/requirements.txt pytest==8.3.3
.venv-pipeline/bin/python -m pytest services/intel-pipeline/tests -q

# MCP tests
python -m venv .venv-mcp
.venv-mcp/bin/pip install -r services/intel-mcp/requirements.txt pytest==8.3.3
PYTHONPATH=services/intel-mcp .venv-mcp/bin/python -m pytest services/intel-mcp/tests -q

# Repository hygiene / secret scan
python scripts/secret_scan.py
```

`docker compose config -q` validates the compose file and is part of CI. Run
it with dummy environment values if you do not have a local `.env`.

## Pull requests

1. Create a branch from `main` and keep commits logical and focused.
2. Run all test suites, the secret scan and `docker compose config -q`.
3. Update affected docs (`README.md`, `docs/*`, service READMEs,
   `.env.example`, `CHANGELOG.md`) and configuration comments.
4. In the PR description, list tests/scans run, any open limitations and any
   owner-only credential actions (never paste secret values).
5. Do not merge your own PR without review when branch protection requires it.

## Changing configuration

- **New environment variable:** read it in code, add it to `.env.example`
  (and the relevant service `.env.example`), add it to the explicit
  `environment:` block of the right service in `docker-compose.yml`, and add
  validation if it is required or has constraints. Remove dead variables.
- **Filters/groups:** edit `config/groups.yaml` schema and update
  `processor.should_process_message`, docs and tests. Do not add real channel
  IDs or placeholder numeric IDs to templates.
- **Retention:** all ages belong in the `retention` block of
  `config/groups.yaml`; `retention.py` should read it and tests must cover new
  tables/behaviour.
- **Gateway config:** placeholders (`${VAR}`) must persist unresolved and
  secrets must never be returned by REST.

## Code style

- Keep Python code small, typed where practical and standard-library first.
- Never log raw message content, secrets or resolved headers.
- Close database connections you create and avoid leaving background tasks or
  duplicate handlers running after reconnect/re-login.
- Prefer parameterised SQL over string-formatted intervals/values.
- Keep comments accurate; stale documentation is treated as a bug.

## Reporting security issues

Follow [SECURITY.md](SECURITY.md). Do not open a public issue with credentials
or raw private data.
