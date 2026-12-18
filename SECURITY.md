# Security policy

## Supported versions

| Version | Supported |
|---|---|
| `main` (pre-release) | Yes |
| Older snapshots and forks | No |

## Reporting a vulnerability

Please **do not** open a public issue for security problems.

Report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/Trilokx/telegram-listener/security/advisories/new).
Include steps to reproduce, the affected version or commit, and the impact.
Never include real tokens, session files, raw private messages or other live
credentials in the report; use synthetic examples.

You can expect an acknowledgement within 5 business days and a status update
within 10 business days. Fixed issues are disclosed in the release notes once a
patched version is available.

## Scope

In scope: the code in this repository (`services/gateway`,
`services/intel-pipeline`, `services/intel-mcp`, scripts and configuration).
Out of scope: third-party services and dependencies such as Telegram,
OpenRouter, Anthropic, Docker base images and Python packages; report those to
the relevant upstream project.

For the local security model, endpoint access matrix and credential rotation
checklist, see [docs/SECURITY.md](docs/SECURITY.md).
