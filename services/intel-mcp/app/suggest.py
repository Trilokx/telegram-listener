"""Suggest a configured group for a Telegram channel."""
from __future__ import annotations

import json
import logging

from app import config, groups

log = logging.getLogger("intel-mcp.suggest")

_SYSTEM_TEMPLATE = (
    "You classify Telegram channels into topic groups based on recent messages.\n"
    "Available groups: {names}.\n"
    "Respond with JSON only: "
    "{{\"group\": \"<name>\", \"confidence\": <0-1 float>, \"rationale\": \"<one sentence>\"}}.\n"
    "No preamble, no markdown, JSON only."
)

_GENERIC_KEYWORDS = {
    "news": ("announcement", "breaking", "press release", "report", "update", "news"),
    "research": ("study", "research", "paper", "analysis", "findings", "method"),
    "general": ("note", "summary", "statement", "overview"),
}


def _heuristic(blob: str, names: list[str]) -> dict:
    lowered = blob.lower()
    scores = {
        name: sum(word in lowered for word in _GENERIC_KEYWORDS.get(name, (name.lower(),)))
        for name in names
    }
    best = max(names, key=lambda name: scores.get(name, 0))
    if scores.get(best, 0) == 0:
        fallback = "general" if "general" in names else names[0]
        return {
            "group": fallback,
            "confidence": 0.2,
            "rationale": "no category keywords matched (heuristic)",
        }
    return {
        "group": best,
        "confidence": min(0.5 + 0.1 * scores[best], 0.9),
        "rationale": f"heuristic keyword match: {scores}",
    }


def suggest(messages: list[str], group_names: list[str] | None = None) -> dict:
    """Classify based on recent messages. Returns {group, confidence, rationale}."""
    names = [name for name in (group_names or groups.group_names()) if name]
    if not names:
        names = ["general"]
    if not messages:
        return {"group": names[0], "confidence": 0.0, "rationale": "no messages"}

    if not config.ANTHROPIC_API_KEY:
        return _heuristic(" ".join(messages), names)

    try:
        import anthropic

        client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
        prompt = (
            "Recent messages (most recent first):\n\n"
            + "\n---\n".join(message[:400] for message in messages[:20])
        )
        response = client.messages.create(
            model=config.SUGGEST_MODEL,
            max_tokens=200,
            system=_SYSTEM_TEMPLATE.format(names=", ".join(names)),
            messages=[{"role": "user", "content": prompt}],
        )
        text = response.content[0].text.strip()
        result = json.loads(text)
        if result.get("group") not in names:
            result["group"] = names[0]
            result.setdefault("confidence", 0.0)
            result.setdefault("rationale", "model returned an unknown group")
        return result
    except Exception as exc:
        log.warning("LLM group suggestion failed (%s)", type(exc).__name__)
        return {"group": names[0], "confidence": 0.0, "rationale": f"error: {type(exc).__name__}"}
