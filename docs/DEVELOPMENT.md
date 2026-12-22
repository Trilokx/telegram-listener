# Development

## Requirements

- Python 3.11+ for the gateway, pipeline and MCP tests (the containers use
  Python 3.11; `intel-mcp` declares Python 3.10+).
- Docker with Compose v2 for container builds and `docker compose config -q`.
- `git` for a local checkout.

No live Telegram account, OpenRouter key or running container is required for
the offline test suites.

## Setup

```bash
git clone https://github.com/Trilokx/telegram-listener.git
cd telegram-listener
python3 -m venv .venv-gateway
.venv-gateway/bin/pip install -r services/gateway/requirements.txt pytest==8.3.3
cp .env.example .env
```

Create one virtualenv per service (or install the three requirement files in
separate venvs) so pinned versions do not conflict.

## Common tasks

| Task | Command |
|---|---|
| Gateway tests | `.venv-gateway/bin/python -m pytest services/gateway/tests -q` |
| Pipeline tests | `.venv-pipeline/bin/python -m pytest services/intel-pipeline/tests -q` |
| MCP tests | `PYTHONPATH=services/intel-mcp .venv-mcp/bin/python -m pytest services/intel-mcp/tests -q` |
| Lint | `ruff check services scripts` |
| Secret and hygiene scan | `python3 scripts/secret_scan.py` |
| Byte-compile check | `python3 -m compileall -q services scripts` |
| Compose validation | `docker compose config -q` (with dummy env values if needed) |
| Build container images | `docker compose build` (with dummy env values if needed) |
| Run the stack locally | `./scripts/init_runtime.sh --new-database && docker compose up -d --build` (drop the flag after the first install) |
| MCP smoke test | `cd services/intel-mcp && .venv/bin/python -m app.main` |

Run `secret_scan.py` with a Python interpreter that has only the standard
library available; it scans tracked and untracked, non-ignored text files.

## Project layout

```text
telegram-listener/
├── config/groups.yaml          groups, filters, schedule and retention
├── db/                         DuckDB data directory (runtime database ignored)
├── docker-compose.yml          gateway and intel-pipeline services
├── services/
│   ├── gateway/                Telegram ingest, authenticated REST and webhooks
│   ├── intel-pipeline/         durable pipeline, scheduler, REST and retention
│   └── intel-mcp/              host-side stdio MCP server
├── docs/                       architecture, data, runbook, security, setup, roadmap
│   └── assets/                 banner, social preview, icon, diagram, GIF and sources
├── scripts/secret_scan.py      secret and repository hygiene scan
├── .github/workflows/ci.yml    CI workflow
├── .env.example                environment template (no real values)
├── CONTRIBUTING.md             contribution guide
├── SECURITY.md                 vulnerability reporting policy
├── THIRD_PARTY_NOTICES.md      dependency and asset notices
├── CHANGELOG.md                release history
└── LICENSE                     MIT license
```

## Release process

1. Update `CHANGELOG.md` under a new version heading.
2. Bump the version in `services/intel-mcp/pyproject.toml` and any other
   version references that apply.
3. Open a pull request and merge when CI is green on `main`.
4. Tag the release (`vX.Y.Z`) on `main` and publish the GitHub release with
   notes from the changelog and the assets listed in `docs/assets/README.md`.
