#!/usr/bin/env python3
"""Search everything that came in: words and a period, read only.

    INTEL_API_TOKEN=... python3 scripts/search_news.py fed rates --dagen 7
    python3 scripts/search_news.py --van 2026-01-01 --tot 2026-01-31 outage

Every word has to occur. Prints newest first: date (UTC), source, link and the
first line; ``--json`` gives the full text. The token comes from the
environment, or from a plain-text ``--env-file``.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from datetime import date

from editor_host import api, read_token


def path(words: list[str], days: int, start: str | None, end: str | None, limit: int) -> str:
    query = {"limit": limit, "since_hours": days * 24}
    if words:
        query["q"] = " ".join(words)
    if start:
        query["since"] = f"{date.fromisoformat(start)}T00:00:00"
    if end:
        query["until"] = f"{date.fromisoformat(end)}T23:59:59"
    return "/hub/messages?" + urllib.parse.urlencode(query)


def lines(messages: list[dict]) -> list[str]:
    found = []
    for item in messages:
        text = (item["text"] or "").strip().splitlines()
        found.append(" | ".join((
            str(item["published_at"])[:16], item["source_name"] or item["source_id"],
            item["url"] or "-", text[0][:200] if text else "")))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("words", nargs="*")
    parser.add_argument("--dagen", type=int, default=7, help="days back (default 7)")
    parser.add_argument("--van", help="first day, YYYY-MM-DD (replaces --dagen)")
    parser.add_argument("--tot", help="last day, YYYY-MM-DD")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--api", default="http://127.0.0.1:8005")
    parser.add_argument("--env-file", help="file holding INTEL_API_TOKEN")
    args = parser.parse_args(argv)

    token = read_token(args.env_file)
    if not token:
        print("INTEL_API_TOKEN is not set", file=sys.stderr)
        return 2
    try:
        where = path(args.words, args.dagen, args.van, args.tot, args.limit)
    except ValueError:
        parser.error("dates are YYYY-MM-DD")
    try:
        messages = api(args.api, token, where)["messages"]
    except OSError as exc:
        detail = f"HTTP {exc.code}" if hasattr(exc, "code") else type(exc).__name__
        print(f"pipeline unreachable ({detail})", file=sys.stderr)
        return 5
    if args.json:
        print(json.dumps(messages, ensure_ascii=False, indent=2))
    else:
        print("\n".join(lines(messages)) or "nothing found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
