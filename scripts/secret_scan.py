#!/usr/bin/env python3
"""Repository hygiene and secret scan.

Scans tracked text files (or the working tree outside git) for credential
patterns, personal host paths and legacy non-generic terms. Prints only
path, line and rule label — never the matching value.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", ".pytest_cache", ".ruff_cache", "node_modules"}
MAX_BYTES = 2_000_000

SECRET_RULES = [
    ("openrouter-key", re.compile(r"sk-or-v1-[A-Za-z0-9_-]{20,}")),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-style-key", re.compile(r"sk-[A-Za-z0-9]{32,}")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("github-pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("google-api-key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("telegram-bot-token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

PERSONAL_PATH_RE = re.compile(r"/Users/[A-Za-z0-9._-]+/")

LEGACY_TERMS = [
    "meme" + "coin",
    "copy" + "trade",
    "g" + "auls",
    "tick" + "er",
    "cry" + "pto",
    "trad" + "ing",
    "exch" + "ange",
    "watch" + "list",
    "dex" + "screener",
    "sol" + "ana",
    "ether" + "eum",
    "bit" + "coin",
    "coin" + "base",
    "bin" + "ance",
    "blo" + "fin",
    "tren" + "ches",
    "gm" + "gn",
]
LEGACY_RULES = [
    (f"legacy-term:{term}", re.compile(re.escape(term), re.IGNORECASE))
    for term in LEGACY_TERMS
]

FORBIDDEN_FILES = re.compile(
    r"(^|/)(\.env$|.*\.session$|.*\.db$|.*\.db-wal$|.*\.db-shm$|.*\.wal$|.*\.shm$|"
    r"services/gateway/data/config\.json$)"
)


def _tracked_files() -> list[Path]:
    try:
        result = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            check=True,
            capture_output=True,
        )
    except Exception:
        files = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                files.append(Path(dirpath) / name)
        return files
    names = [part for part in result.stdout.decode("utf-8", "ignore").split("\0") if part]
    return [ROOT / name for name in names]


def _is_text(path: Path) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    if len(data) > MAX_BYTES or b"\0" in data[:1024]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def scan() -> list[tuple[str, int, str]]:
    findings: list[tuple[str, int, str]] = []
    for path in _tracked_files():
        rel = path.relative_to(ROOT).as_posix()
        if FORBIDDEN_FILES.search(rel):
            findings.append((rel, 0, "forbidden-tracked-file"))
            continue
        if not path.is_file() or not _is_text(path):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        for line_no, line in enumerate(lines, start=1):
            for label, pattern in SECRET_RULES:
                if pattern.search(line):
                    findings.append((rel, line_no, label))
            if PERSONAL_PATH_RE.search(line):
                findings.append((rel, line_no, "personal-host-path"))
            for label, pattern in LEGACY_RULES:
                if pattern.search(line):
                    findings.append((rel, line_no, label))
    return findings


def main() -> int:
    findings = scan()
    if findings:
        for rel, line_no, label in findings:
            location = f"{rel}:{line_no}" if line_no else rel
            print(f"{location}: {label}")
        print(f"secret scan failed: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("secret scan passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
