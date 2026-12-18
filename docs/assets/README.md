# Assets

All images, diagrams and recordings used in this repository's documentation,
with their source, license and modifications.

> **Illustrative visuals — fictional demo data.** Every visual in this folder
> is an illustrative mockup, diagram or animation created for documentation.
> None of them is a screenshot or recording of the running product, and all
> example payloads, channel names, headlines, scores and timestamps are
> fictional. No real tokens, endpoints, accounts, personal data or channel
> identifiers appear in any asset.

## Attribution log

| File | Description | Type | Source / author | License | Modifications |
|---|---|---|---|---|---|
| `banner.png` | README hero banner, 1600×800, dark theme | Original illustration | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `social-preview.png` | GitHub social preview, 1280×640 | Original illustration | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `icon.png` | Project mark ("listening waves"), 512×512 with transparent corners | Original mark | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `workflow.png` | Illustrative workflow diagram, 1600×900, with fictional example payloads | Original diagram, not a product screenshot | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `demo.gif` | Silent looped animation stepping through the workflow diagram, 960×540 | Original diagram animation, not a screen recording | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/build.py` | Reproducible build script (HTML/CSS/SVG → headless Chrome → PNG/GIF) | Build source | Creative Studio / project maintainers | Same as repository (MIT) | Single-project preset; env-overridable Chrome/ffmpeg paths; optional `html`-only mode |
| `src/html/banner.html` | Generated HTML source for `banner.png` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/html/social-preview.html` | Generated HTML source for `social-preview.png` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/html/icon.html` | Generated HTML source for `icon.png` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/html/workflow.html` | Generated HTML source for `workflow.png` and `demo.gif` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/brand/mark.svg` | SVG master of the original project mark | Original mark source | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/brand/simple-icons-telegram.svg` | Telegram glyph used only in the "MTProto gateway" node of the workflow diagram | Third-party mark | [Simple Icons](https://simpleicons.org) v16.41.0 (`telegram.svg`), retrieved 2026-12-18 | CC0 1.0 icon path data; Telegram trademark of its owner; nominative use, not affiliated or endorsed | None (unmodified) |
| `src/brand/NOTICE.md` | Notice for the Simple Icons Telegram glyph | Notice | Creative Studio / project maintainers | Same as repository (MIT) | None |
| `src/fonts/geist-latin-wght-normal.woff2` | Geist variable font used for text in banner, social preview and diagram | Third-party font | [Geist](https://github.com/vercel/geist-font) by The Geist Project Authors | SIL Open Font License 1.1 | None (unmodified) |
| `src/fonts/LICENSE-Geist.txt` | Geist font license text | License | The Geist Project Authors | SIL OFL 1.1 | None |

## Trademarks

All product names, logos and brands are property of their respective owners.
Use of these names, logos and brands does not imply endorsement.

The project icon (`icon.png`, `src/brand/mark.svg`) is an original "listening
waves" design. The only third-party mark in the asset set is the Telegram glyph
in the workflow diagram and animation, used for nominative identification of
the gateway connection and not combined with the project mark.

## Regenerating

Requirements: Python 3.10+, headless Google Chrome (override with the `CHROME`
environment variable) and `ffmpeg` (override with `FFMPEG`).

```bash
cd docs/assets/src
python3 build.py        # render PNG/GIF files into docs/assets and refresh HTML
python3 build.py html   # refresh HTML sources only (no browser needed)
```

`src/build.py` writes HTML into `src/html/`, renders it with headless Chrome and
combines the workflow frames with ffmpeg into `demo.gif`. Current PNGs are
rendered directly by Chrome and are not palette-optimized further; the GIF is a
stepped diagram animation rather than a recorded session.
