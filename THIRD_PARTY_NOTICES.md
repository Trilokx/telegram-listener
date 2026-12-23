# Third-party notices

This project depends on and includes third-party open-source material. The
licenses of the respective projects apply to their code and assets.

## Runtime dependencies

| Component | Version | License | Source |
|---|---|---|---|
| FastAPI | 0.115.0 | MIT | <https://github.com/fastapi/fastapi> |
| Uvicorn | 0.30.6 (gateway), 0.32.0 (pipeline) | BSD-3-Clause | <https://github.com/encode/uvicorn> |
| Pydantic | 2.10.6 | MIT | <https://github.com/pydantic/pydantic> |
| Telethon | 1.36.0 | MIT | <https://github.com/LonamiWebs/Telethon> |
| HTTPX | 0.27.2 | BSD-3-Clause | <https://github.com/encode/httpx> |
| DuckDB | 1.1.3 | MIT | <https://github.com/duckdb/duckdb> |
| PyYAML | 6.0.2 | MIT | <https://github.com/yaml/pyyaml> |
| APScheduler | 3.10.4 | MIT | <https://github.com/agronholm/apscheduler> |
| pypdf | 6.1.3 | BSD-3-Clause | <https://github.com/py-pdf/pypdf> |
| MCP Python SDK | 1.2.0 | MIT | <https://github.com/modelcontextprotocol/python-sdk> |
| Anthropic Python SDK | 0.39.0 | MIT | <https://github.com/anthropics/anthropic-sdk-python> |

Dependencies are installed at build or test time from the pinned versions in
`services/*/requirements.txt`; their full license texts are shipped in the
corresponding packages.

## Adapted code

The Hacker News, Techmeme and Polymarket field mappings in
`services/intel-pipeline/sources.py` follow the connectors of
[omni-scraper-mcp](https://github.com/Trilokx/omni-scraper-mcp) (MIT).

## Fonts, icons and media

| Item | License | Source |
|---|---|---|
| Geist font (`docs/assets/src/fonts/geist-latin-wght-normal.woff2`) | SIL Open Font License 1.1 (`docs/assets/src/fonts/LICENSE-Geist.txt`) | <https://github.com/vercel/geist-font> |
| Telegram glyph from Simple Icons v16.41.0 (`docs/assets/src/brand/simple-icons-telegram.svg`) | CC0 1.0 icon path data; Telegram name and logo are trademarks of their owner | <https://github.com/simple-icons/simple-icons> |

The Telegram glyph is used nominatively to identify the platform in the
illustrative banner, social preview, project icon, workflow diagram and
animation under `docs/assets/`, rendered in #26A5E4. It is a third-party Simple
Icons glyph, not official Telegram artwork, and its use does not imply
affiliation with or endorsement by Telegram or the Simple Icons project. All
product names, logos and brands are property of their respective owners. Use of
these names, logos and brands does not imply endorsement.

All other visuals in `docs/assets/` are original project assets released under
the same MIT license as the repository; see
[docs/assets/README.md](docs/assets/README.md) for the full attribution log.
