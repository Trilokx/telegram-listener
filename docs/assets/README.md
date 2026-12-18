# Assets

All images, diagrams and recordings used in this repository's documentation,
with their source, license and modifications.

> **Illustrative visuals — fictional demo data.** Every visual in this folder
> is an illustrative mockup, diagram or animation created for documentation.
> None of them is a screenshot or recording of the running product, and all
> example payloads, channel names, headlines, scores and timestamps are
> fictional. No real tokens, credentials, external endpoints, accounts,
> personal data or channel identifiers appear in any asset.

## Inventory

| File | Dimensions | Size | Purpose |
|---|---|---|---|
| `banner.png` | 1600×800 (2:1) | 686 KB | README hero banner |
| `social-preview.png` | 1280×640 | 466 KB | GitHub social preview |
| `icon.png` | 512×512 (transparent corners) | 129 KB | Project mark |
| `workflow.png` | 1600×900 | 589 KB | Core flow with fictional example payloads |
| `demo.gif` | 960×540, silent loop, ~8 s | 223 KB | Steps through the workflow diagram |
| `src/` | — | — | Reproducible sources and brand/font inputs |

## Design

Palette: #26A5E4 → #7aa2ff on dark ink (#0a111b → #0f1a29); the Telegram
glyph is rendered in #26A5E4. All on-image text is English.

## Attribution log

| File | Description | Type | Source / author | License | Modifications |
|---|---|---|---|---|---|
| `banner.png` | README hero banner, 1600×800, dark theme, Telegram glyph on a dark tile with a signal motif | Original illustration incorporating a third-party mark | Creative Studio / project maintainers | Same as repository (MIT) for original artwork; Simple Icons glyph CC0 1.0 | Composed with the Simple Icons Telegram glyph rendered in #26A5E4 |
| `social-preview.png` | GitHub social preview, 1280×640, matching dark theme | Original illustration incorporating a third-party mark | Creative Studio / project maintainers | Same as repository (MIT) for original artwork; Simple Icons glyph CC0 1.0 | Composed with the Simple Icons Telegram glyph rendered in #26A5E4 |
| `icon.png` | Project mark (Telegram glyph on a rounded dark tile), 512×512 with transparent corners | Generated mark | Creative Studio / project maintainers | Same as repository (MIT) for the tile composition; Simple Icons glyph CC0 1.0 | Replaced the earlier "listening waves" mark with the Simple Icons Telegram glyph rendered in #26A5E4 |
| `workflow.png` | Illustrative workflow diagram, 1600×900, with fictional example payloads; shows the Telegram glyph in the header, MTProto gateway node and footer attribution | Original diagram, not a product screenshot | Creative Studio / project maintainers | Same as repository (MIT) for original artwork; Simple Icons glyph CC0 1.0 | Uses the Simple Icons Telegram glyph rendered in #26A5E4; footer reads "Telegram mark: Simple Icons (CC0); not affiliated with or endorsed by Telegram" |
| `demo.gif` | Silent looped animation stepping through the workflow diagram, 960×540 | Original diagram animation, not a screen recording | Creative Studio / project maintainers | Same as repository (MIT) for original artwork; Simple Icons glyph CC0 1.0 | Rendered from the workflow frames with the same Telegram glyph and footer attribution |
| `src/build.py` | Shared Creative Studio asset builder (HTML/CSS/SVG → headless Chrome → PNG/GIF) | Build source | Creative Studio / project maintainers | Same as repository (MIT) | Multi-project preset builder; selects the `telegram-listener` preset from the output folder basename; fixed macOS Chrome path and PATH/Homebrew `ffmpeg` lookup; no HTML-only mode |
| `src/html/banner.html` | Generated HTML source for `banner.png` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | Regenerated for the Telegram glyph artwork |
| `src/html/social-preview.html` | Generated HTML source for `social-preview.png` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | Regenerated for the Telegram glyph artwork |
| `src/html/icon.html` | Generated HTML source for `icon.png` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | Regenerated for the Telegram glyph artwork |
| `src/html/workflow.html` | Generated HTML source for `workflow.png` and `demo.gif` | Build source | Creative Studio / project maintainers | Same as repository (MIT) | Regenerated with the Telegram glyph in the header and gateway node and the Simple Icons attribution footer |
| `src/brand/mark.svg` | SVG master of the project icon (Telegram glyph on a rounded dark tile) | Generated mark source | Creative Studio / project maintainers | Same as repository (MIT) for the tile composition; Simple Icons glyph CC0 1.0 | Replaced the earlier "listening waves" mark with the Simple Icons Telegram glyph rendered in #26A5E4 |
| `src/brand/simple-icons-telegram.svg` | Telegram glyph used in `banner.png`, `social-preview.png`, `icon.png`, `workflow.png`, `demo.gif` and `src/brand/mark.svg` | Third-party mark | [Simple Icons](https://simpleicons.org) v16.41.0 (`telegram.svg`), retrieved 2026-12-18 | CC0 1.0 icon path data; Telegram name and logo are trademarks of their owner; nominative use, not affiliated or endorsed | None (unmodified) |
| `src/brand/NOTICE.md` | Notice for the Simple Icons Telegram glyph | Notice | Creative Studio / project maintainers | Same as repository (MIT) | Updated trademark and nominative-use wording |
| `src/fonts/geist-latin-wght-normal.woff2` | Geist variable font used for text in banner, social preview and diagram | Third-party font | [Geist](https://github.com/vercel/geist-font) by The Geist Project Authors | SIL Open Font License 1.1 | None (unmodified) |
| `src/fonts/LICENSE-Geist.txt` | Geist font license text | License | The Geist Project Authors | SIL OFL 1.1 | None |

## Trademarks and logo attribution

All product names, logos and brands are property of their respective owners.
Use of these names, logos and brands does not imply endorsement.

Telegram and the Telegram name and logo are trademarks of their respective
owner. The Telegram mark in this asset set is the third-party
[Simple Icons](https://simpleicons.org) v16.41.0 (`telegram.svg`) glyph,
licensed CC0 1.0 and rendered in #26A5E4. It is not official Telegram artwork
supplied by Telegram. The glyph is used nominatively to identify the platform
this project integrates with, with no affiliation with or endorsement by
Telegram or the Simple Icons project implied.

The remaining artwork, illustrations and diagrams are original project assets
released under the repository's MIT license. No other third-party marks are
included in this asset set.

## Regenerating

`docs/assets/src/` contains the shared Creative Studio builder (`build.py`),
its generated HTML sources, brand SVGs and font inputs. The PNGs are rendered
by headless Google Chrome and the GIF is assembled with `ffmpeg`; the current
builder selects its `telegram-listener` preset from the output folder basename.

To rebuild from a checkout, place or copy the assets folder at a path whose
basename is `telegram-listener`, then run:

```bash
cd telegram-listener/src
python3 build.py
```

The script uses `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`
and looks for `ffmpeg` on `PATH` (falling back to `/opt/homebrew/bin/ffmpeg`).
It rebuilds every asset, rewrites `src/html/*.html` and `src/brand/mark.svg`,
and has no HTML-only mode. The binaries in this commit were copied from
Creative Studio's generated asset set rather than rebuilt locally.

`src/brand/mark.svg` is the icon (glyph on dark tile) as SVG.

## Limitations

PNGs are rendered directly by Chrome and are not palette-optimized further. The
GIF is a stepped diagram animation rather than a recorded session.
