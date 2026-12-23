"""Text of one downloaded PDF, within a size, page and time limit.

The parsing runs in a child process, so that a file which keeps the parser busy
can be stopped. The child gets no environment.
"""
from __future__ import annotations

import io
import subprocess
import sys

MAX_BYTES = 5_000_000
MAX_PAGES = 100
MAX_SECONDS = 30


def read(body: bytes) -> str:
    """The text; raises ``ValueError`` when the file is over a limit or unreadable."""
    if len(body) > MAX_BYTES:
        raise ValueError(f"larger than {MAX_BYTES} bytes")
    try:
        done = subprocess.run(
            [sys.executable, "-I", __file__, str(MAX_PAGES)],
            input=body, capture_output=True, timeout=MAX_SECONDS, env={},
        )
    except subprocess.TimeoutExpired:
        raise ValueError(f"not read within {MAX_SECONDS} seconds") from None
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ValueError(reason[-1][:200] if reason else "unreadable")
    return done.stdout.decode("utf-8", "replace")


def _child(max_pages: int) -> None:
    import pypdf

    pages = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read())).pages
    if len(pages) > max_pages:
        sys.exit(f"more than {max_pages} pages")
    text = "\n".join(page.extract_text() or "" for page in pages)
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))


if __name__ == "__main__":
    _child(int(sys.argv[1]))
