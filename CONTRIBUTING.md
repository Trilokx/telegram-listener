# Contributing

Thank you for helping improve Telegram Listener. Keep changes general-purpose,
tested and safe with respect to secrets and private data.

## Ways to contribute

- Report bugs or request features via
  [issues](https://github.com/Trilokx/telegram-listener/issues).
- Improve documentation or the showcase assets in `docs/assets/`.
- Submit pull requests for open issues; keep changes focused.

## Ground rules

- The project is a generic listening and intelligence stack. Do not add
  domain-specific routing, prompts, sample channels, filters, vocabularies,
  integrations or documentation.
- Never commit secrets, `.env` files, API keys, tokens, session files,
  databases, raw messages, real channel IDs, real chat IDs or personal host
  paths. Tests use synthetic values only.
- Keep configuration boundaries intact: `config/groups.yaml` is the single
  source for groups, filters, schedule and retention; gateway routing lives in
  the gitignored runtime config; `.env.example` must match the variables read
  by code and Compose.
- Do not weaken authentication, container hardening or fail-closed behaviour
  without an explicit security discussion.
- Keep existing tests passing and add tests for new behaviour.

## Development setup

See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for requirements, local setup and
the full task table. In short:

```bash
python3 -m venv .venv-gateway
.venv-gateway/bin/pip install -r services/gateway/requirements.txt pytest==8.3.3
.venv-gateway/bin/python -m pytest services/gateway/tests -q

python3 -m venv .venv-pipeline
.venv-pipeline/bin/pip install -r services/intel-pipeline/requirements.txt pytest==8.3.3
.venv-pipeline/bin/python -m pytest services/intel-pipeline/tests -q

python3 -m venv .venv-mcp
.venv-mcp/bin/pip install -r services/intel-mcp/requirements.txt pytest==8.3.3
PYTHONPATH=services/intel-mcp .venv-mcp/bin/python -m pytest services/intel-mcp/tests -q

ruff check services scripts
python3 scripts/secret_scan.py
```

`docker compose config -q` validates the Compose file and is part of CI. Run it
with dummy environment values if you do not have a local `.env`. CI also builds
both container images (`docker compose build`).

## Pull requests

1. Create a branch from `main` and keep commits logical and focused.
2. Add or update tests for behaviour changes.
3. Run all test suites, `ruff check services scripts`, the secret scan and
   `docker compose config -q`.
4. Update affected docs (`README.md`, `docs/*`, service READMEs,
   `.env.example`, `CHANGELOG.md`) and configuration comments.
5. In the pull request description, list tests and scans run, any open
   limitations and any maintainer-only credential actions (never paste secret
   values).
6. Do not merge your own pull request without review when branch protection
   requires it.

## Changing configuration

- **New environment variable:** read it in code, add it to `.env.example`
  (and the relevant service `.env.example`), add it to the explicit
  `environment:` block of the right service in `docker-compose.yml`, and add
  validation if it is required or has constraints. Remove unused variables.
- **Filters and groups:** edit the `config/groups.yaml` schema and update
  `processor.should_process_message`, docs and tests. Do not add real channel
  IDs or placeholder numeric IDs to templates.
- **Retention:** all ages belong in the `retention` block of
  `config/groups.yaml`; `retention.py` should read it and tests must cover new
  tables or behaviour.
- **Gateway config:** placeholders (`${VAR}`) must persist unresolved and
  secrets must never be returned by REST.

## Code style

- Keep Python code small, typed where practical and standard-library first.
- Never log raw message content, secrets or resolved headers.
- Close database connections you create and avoid leaving background tasks or
  duplicate handlers running after reconnect or re-login.
- Prefer parameterised SQL over string-formatted intervals or values.
- Keep comments accurate; stale documentation is treated as a bug.
- Public text, examples and assets are written in neutral English and avoid
  naming specific assistant vendors as the target audience.

## Code of conduct

By participating you agree to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Reporting security issues

Follow [SECURITY.md](SECURITY.md). Do not open a public issue with credentials
or raw private data.
