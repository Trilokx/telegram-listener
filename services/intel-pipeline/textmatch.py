"""Local text matching: same-story search and independent-origin counting.

No model and no third-party library: TF-IDF cosine over words and word pairs.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Cosine similarity above which two messages report the same news.
MATCH = 0.34
# A later member of a story must also resemble its first message at least this much,
# so that a chain of loosely related messages does not become one story.
SEED_MATCH = 0.15
# Near-identical wording: one origin, whoever repeats it.
COPY = 0.8

URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)
_PREFIX_RE = re.compile(
    r"^\W*(breaking|just in|new|alert|update|flash|developing)\b\W*", re.IGNORECASE
)
_DISCLAIMER_RE = re.compile(r"\bdisclaimer\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[\w$%]+(?:[.,]\d+)?", re.UNICODE)
_STOP = frozenset(
    "a an and are as at be been but by for from has have in into is it its of on or "
    "said says that the their this to was were will with after over under out up about "
    "de het een en van in op te is dat die voor met aan er om als bij ook naar "
    "just new now today".split()
)
# "- CNN", ": SEMAFOR", "according to Reuters", "via @handle": who reported it first.
_ATTRIBUTION_RES = (
    re.compile(r"(?:-|–|—|:)\s*([A-Z][A-Z0-9&. ]{1,24}[A-Z0-9])\s*\.?\s*$", re.MULTILINE),
    re.compile(r"\b(?:according to|per|source:|via)\s+@?([A-Z][\w&.]{2,24})"),
    # "NBC reports": outlets written as initials, or a few well-known names.
    re.compile(r"\b(?!(?:US|UK|EU|UN)\b)([A-Z]{2,6}|Reuters|Bloomberg|Axios|Politico|Semafor)"
               r"\s+(?:reports|reported)\b"),
)
# Footers that channels glue to a headline: "— link | AI comment", a bare "Source"
# line, their own handle.
_RESIDUE_RES = (
    re.compile(r"\s*[—–|-]?\s*\b(link|source)\s*\|\s*ai comment\b.*$", re.IGNORECASE | re.MULTILINE),
    re.compile(r"\s+[—–|-]\s*(link|source)\s*$", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*(source|link|ai comment)\s*$", re.IGNORECASE | re.MULTILINE),
    re.compile(r"\s*\(@\w+\)\s*$|\s+@\w+\s*$", re.MULTILINE),
)
_TRACKING = ("utm_", "ref", "fbclid", "gclid", "s", "t", "si")


def canonical_url(url: str) -> str:
    """Comparable form of a link: no scheme noise, tracking parameters or fragment."""
    parts = urlsplit(url.rstrip(".,;:!?"))
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host in {"twitter.com", "fxtwitter.com", "vxtwitter.com"}:
        host = "x.com"
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING
        )
    )
    return urlunsplit(("https", host, parts.path.rstrip("/"), query, ""))


def external_links(text: str) -> list[str]:
    """Canonical links to something outside the message itself, in order."""
    links: list[str] = []
    for raw in URL_RE.findall(text or ""):
        link = canonical_url(raw)
        parts = urlsplit(link)
        # Invite links and bare home pages are footers, not the story.
        if parts.netloc == "t.me" or not parts.path:
            continue
        if link not in links:
            links.append(link)
    return links


def strip_residue(text: str) -> str:
    """Text without channel footers."""
    for pattern in _RESIDUE_RES:
        text = pattern.sub("", text or "")
    return text


def clean(text: str) -> str:
    text = _DISCLAIMER_RE.split(text or "")[0]
    text = URL_RE.sub(" ", text)
    text = re.sub(r"@\w+", " ", text)
    return _PREFIX_RE.sub("", text.strip()).lower()


def tokens(text: str) -> Counter:
    words = [w for w in _WORD_RE.findall(clean(text)) if len(w) > 1 and w not in _STOP]
    counts = Counter(words)
    counts.update(f"{a} {b}" for a, b in zip(words, words[1:]))
    return counts


class Index:
    """Incremental TF-IDF index over a window of messages."""

    def __init__(self) -> None:
        self.docs: dict[int, Counter] = {}
        self.postings: defaultdict[str, set[int]] = defaultdict(set)

    def add(self, doc_id: int, counts: Counter) -> None:
        self.docs[doc_id] = counts
        for token in counts:
            self.postings[token].add(doc_id)

    def remove(self, doc_id: int) -> None:
        for token in self.docs.pop(doc_id, ()):
            posting = self.postings.get(token)
            if posting is not None:
                posting.discard(doc_id)
                if not posting:
                    del self.postings[token]

    def _vector(self, counts: Counter) -> dict[str, float]:
        total = len(self.docs) + 1
        vector = {
            token: (1 + math.log(count)) * (1 + math.log(total / (1 + len(self.postings.get(token, ())))))
            for token, count in counts.items()
        }
        norm = math.sqrt(sum(value * value for value in vector.values())) or 1.0
        return {token: value / norm for token, value in vector.items()}

    def similarity(self, first: Counter, second: Counter) -> float:
        a, b = self._vector(first), self._vector(second)
        if len(b) < len(a):
            a, b = b, a
        return sum(value * b.get(token, 0.0) for token, value in a.items())

    def search(self, counts: Counter, threshold: float = MATCH) -> list[tuple[float, int]]:
        """Documents at or above ``threshold``, best first."""
        common = max(20, len(self.docs) // 10)
        shared: Counter = Counter()
        for token in counts:
            posting = self.postings.get(token)
            if posting and len(posting) <= common:
                shared.update(posting)
        # One shared rare word is not the same news unless the message is tiny.
        needed = 2 if len(counts) > 4 else 1
        found = []
        for doc_id, hits in shared.items():
            if hits < needed:
                continue
            score = self.similarity(counts, self.docs[doc_id])
            if score >= threshold:
                found.append((score, doc_id))
        found.sort(key=lambda item: (-item[0], item[1]))
        return found


def origin_keys(text: str, links: list[str]) -> set[str]:
    """What ties a message to where its news came from."""
    keys = {f"link:{link}" for link in links}
    for pattern in _ATTRIBUTION_RES:
        for name in pattern.findall((text or "").strip()):
            keys.add(f"by:{name.strip().lower().rstrip('.')}")
    return keys


def count_origins(messages: list[dict]) -> int:
    """Independent origins among messages with ``source_id``, ``text`` and ``url``."""
    return len(set(origin_groups(messages)))


def origin_groups(messages: list[dict]) -> list[int]:
    """The origin of each message, as a number that messages of one origin share.

    Messages sharing a channel, link, named reporter or near-identical wording are
    one origin.
    """
    parent = list(range(len(messages)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    index = Index()
    counts = [tokens(m["text"]) for m in messages]
    for i, item in enumerate(counts):
        index.add(i, item)
    seen: dict[str, int] = {}
    for i, message in enumerate(messages):
        links = external_links(message["text"])
        if message.get("url"):
            links.append(canonical_url(message["url"]))
        for key in origin_keys(message["text"], links) | {f"source:{message['source_id']}"}:
            if key in seen:
                parent[find(i)] = find(seen[key])
            else:
                seen[key] = i
        for j in range(i):
            if find(i) != find(j) and index.similarity(counts[i], counts[j]) >= COPY:
                parent[find(i)] = find(j)
    return [find(i) for i in range(len(messages))]
