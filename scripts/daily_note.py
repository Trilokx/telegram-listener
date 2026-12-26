#!/usr/bin/env python3
"""Keep the sent bulletins as one Markdown note a day. No model is involved.

Reads the copies ``editor_host.py`` keeps (``<day>-<edition>.json``) and writes
``YYYY-MM-DD--daily--nieuwsbrieven.md`` into the folder named in the plain-text
file ``<out>/../config/daily-note-dir``. Without that file nothing happens.

Only the part between a block's two marker comments is ever replaced; anything
else in the note stays as it is. All source text is treated as data.

    python3 scripts/daily_note.py            # every day that still has copies
    python3 scripts/daily_note.py --dag 2026-01-31
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

OUT = "~/.local/state/telegram-listener/nieuwsbrief"
EDITIONS = ("ochtend", "middag", "avond")
COPY = re.compile(r"(\d{4}-\d{2}-\d{2})-(ochtend|middag|avond)\.json")
MAX_LINE = 240
QUERY_KEPT = {"id", "v"}  # what an address needs to name a page; the rest may track
NOT_A_SOURCE = re.compile(
    r"unsubscribe|afmeld|opt-?out|log-?in|sign-?in|sign-?up|subscribe|redirect|"
    r"token|magic|invite|joinchat|^/\+|^/c/", re.IGNORECASE)
NEUTRAL = str.maketrans({"[": "(", "]": ")", "<": "‹", ">": "›", "`": "'", "#": "",
                         "*": "", "|": "/", "^": "", "~": "≈", "\\": "/", "$": "\\$"})


def plain(value, limit: int = MAX_LINE) -> str:
    """Outside text as one harmless line: no links, tags, markup or addresses."""
    text = html.unescape(str(value or ""))
    text = re.sub(r"\S+@\S+\.\w+|\b(?:https?://|www\.)\S+", "", text)
    text = "".join(c if c.isprintable() else " " for c in text).translate(NEUTRAL)
    text = re.sub(r"%{2,}", "%", re.sub(r"={2,}", "=", re.sub(r"-{3,}", "–", text)))
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip("\\,;:")
    return cut + "…"


def clean_url(value) -> str:
    """A source address without anything that follows or signs in the reader, or ""."""
    try:
        parts = urlsplit(html.unescape(str(value or "")).strip())
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
                or "@" in parts.netloc or "%40" in parts.path
                or NOT_A_SOURCE.search(parts.path)
                or any(len(p) > 80 and "-" not in p for p in parts.path.split("/"))):
            return ""
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query)
                           if k in QUERY_KEPT and re.fullmatch(r"[\w-]{1,40}", v)])
        return urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe="/%:@,;=+&.-_~!'"),
                           query, ""))
    except ValueError:
        return ""


def item(head: str, line: str, url: str, name: str) -> str:
    head, line, url = plain(head, 200), plain(line), clean_url(url)
    text = f"- **{head}**" if head else "-"
    if line:
        text += f" {line}" if not head or head[-1] in ".:?!…" else f" — {line}"
    if url:
        text += f" [{plain(name, 60) or 'bron'}]({url})"
    return text


def _bare(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", fragment))


def from_layout(text: str) -> list[str]:
    """The fixed morning layout: its points are only in the text that was sent."""
    lines = []
    desk = re.search(r"<blockquote><b>[^<]*</b>(.*?)</blockquote>", text, re.DOTALL)
    if desk:
        lines += [plain(_bare(desk[1]), 450), ""]
    for row in text.splitlines():
        found = re.match(r"•\s*(.*?)<b>(.*?)</b>(.*)$", row)
        link = re.search(r'<a href="([^"]*)">(.*?)</a>', row)
        if not found or not link:
            continue
        rest = re.sub(r"\s*\((?:[^()<]*)<a [^>]*>.*?</a>\)\.?", "", found[3])
        rest = re.sub(r"^\s*—\s*", "", _bare(rest))
        head = _bare(found[1] + found[2])
        lines.append(item(head, rest, link[1], _bare(link[2]).removeprefix("meldt ")))
    return lines


def block(record: dict) -> str:
    """One edition: a short lead, then a heading, a short line and a link per point."""
    text = str(record.get("text") or "")
    if text.startswith("<b>"):
        lines = from_layout(text)
    else:
        lines = [plain(record["summary"], 450), ""] if record.get("summary") else []
        lines += [item(p.get("what"), p.get("why"), p.get("link"), p.get("name"))
                  for p in record.get("points") or []]
        lines += [item(i.get("person"), i.get("text"), i.get("url"), "bericht")
                  for i in record.get("insights") or []]
    return "\n".join(lines).strip()


def frontmatter(day: str, today: str) -> str:
    name = f"{day}--daily--nieuwsbrieven"
    fields = [
        ("uid", name), ("title", f'"Nieuwsbrieven {day}"'), ("type", "daily"),
        ("status", "active"), ("created", today), ("modified", today), ("date", day),
        ("source", "import"), ("tier", "personal"), ("domain", "personal-operations"),
        ("area", "nieuws"), ("project", ""), ("topics", "[nieuwsbrieven]"),
        ("tags", "[daily, nieuwsbrief]"), ("people", "[]"), ("agents", "[]"),
        ("links", "[]"), ("assets", "[]"), ("confidence", "low"), ("review", "on-demand"),
    ]
    head = "".join(f"{key}: {value}".rstrip() + "\n" for key, value in fields)
    return f"---\n{head}---\n# Nieuwsbrieven {day}\n"


def put(note: str, edition: str, content: str) -> str:
    """The note with this edition's own block added or replaced."""
    start, end = f"%% nieuwsbrief:{edition} %%", f"%% /nieuwsbrief:{edition} %%"
    fresh = f"{start}\n{content}\n{end}"
    if start in note:
        head, _, tail = note.partition(start)
        if end not in tail:
            raise ValueError(f"end marker of {edition} is missing; left as it is")
        return head + fresh + tail.partition(end)[2]
    heading = re.search(rf"(?m)^## {edition.title()}[ \t]*$", note)
    if heading:
        return f"{note[:heading.end()]}\n\n{fresh}{note[heading.end():]}"
    section = f"## {edition.title()}\n\n{fresh}\n"
    later = "|".join(e.title() for e in EDITIONS[EDITIONS.index(edition) + 1:])
    found = re.search(rf"(?m)^## (?:{later})[ \t]*$", note) if later else None
    if found:
        return f"{note[:found.start()]}{section}\n{note[found.start():]}"
    return f"{note.rstrip()}\n\n{section}"


def write_note(folder: Path, vault: Path, day: str, today: str) -> bool:
    """Bring one day's note up to date; True when the file changed."""
    blocks = {}
    for edition in EDITIONS:
        source = folder / f"{day}-{edition}.json"
        if not source.is_file():
            continue
        record = json.loads(source.read_text(encoding="utf-8"))
        # Only what certainly arrived.
        if record.get("message_id") is not None and (content := block(record)):
            blocks[edition] = content
    if not blocks:
        return False
    target = vault / f"{day}--daily--nieuwsbrieven.md"
    old = target.read_bytes().decode("utf-8") if target.exists() else None
    note = old.replace("\r\n", "\n") if old is not None else frontmatter(day, today)
    if not note.startswith("---\n"):
        raise ValueError(f"{target.name} has no header; left as it is")
    before = note
    for edition, content in blocks.items():
        note = put(note, edition, content)
    if old is not None:
        if note == before:
            return False
        head, mark, body = note.partition("\n---\n")
        note = re.sub(r"(?m)^modified:.*$", f"modified: {today}", head) + mark + body
        if "\r\n" in old:
            note = note.replace("\n", "\r\n")
    # The temporary file stays outside the folder, so no half note is ever synced.
    handle, name = tempfile.mkstemp(dir=folder.parent, prefix=".daily-note-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(note.encode("utf-8"))
        os.chmod(name, target.stat().st_mode & 0o777 if old is not None else 0o644)
        os.replace(name, target)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return True


def note_dir(folder: Path) -> Path | None:
    setting = folder.parent / "config" / "daily-note-dir"
    if not setting.is_file():
        return None
    value = setting.read_text(encoding="utf-8").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("the note folder does not exist")
    return path


def write(out: str, days: list[str] | None = None) -> tuple[int, int]:
    """(notes changed, days that failed). Does nothing without a configured folder."""
    folder = Path(out).expanduser()
    vault = note_dir(folder)
    if vault is None:
        return 0, 0
    if days is None:
        days = sorted({m[1] for p in folder.glob("*.json") if (m := COPY.fullmatch(p.name))})
    changed = failed = 0
    for day in days:
        try:
            changed += write_note(folder, vault, day, date.today().isoformat())
        except Exception as exc:
            failed += 1
            print(f"daily note {day}: not written ({type(exc).__name__}: {exc})", file=sys.stderr)
    return changed, failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=OUT, help="folder with the copy of each bulletin")
    parser.add_argument("--dag", action="append", type=lambda v: date.fromisoformat(v).isoformat(),
                        help="only this day; may be repeated")
    args = parser.parse_args(argv)
    if note_dir(Path(args.out).expanduser()) is None:
        print("no note folder configured", file=sys.stderr)
        return 2
    changed, failed = write(args.out, args.dag)
    print(f"daily notes: {changed} written, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
