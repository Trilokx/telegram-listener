## Summary

<!-- What changed and why? Link related issues. -->

## Checklist

- [ ] Changes are focused and generic; no domain-specific content was added.
- [ ] Tests added or updated for behaviour changes.
- [ ] All three test suites pass.
- [ ] `ruff check services scripts` passes.
- [ ] `python3 scripts/secret_scan.py` passes.
- [ ] `docker compose config -q` passes (with dummy values if needed).
- [ ] Docs, `.env.example`, service READMEs and `CHANGELOG.md` are updated
      where relevant.
- [ ] No secrets, tokens, session files, databases, real channel IDs, chat IDs
      or personal paths are included.

## Tests and scans run

<!-- List commands and results. Never paste secret values or raw private
messages. -->
