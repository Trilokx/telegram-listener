"""Group configuration — reads config/groups.yaml."""
from __future__ import annotations

from typing import Optional

import yaml

from app import config


def load() -> dict:
    """Return the full groups.yaml as a dict, or an empty skeleton."""
    if not config.GROUPS_YAML.exists():
        return {"groups": {}}
    with open(config.GROUPS_YAML, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {"groups": {}}


def group_names() -> list[str]:
    return list((load().get("groups") or {}).keys())


def group(name: str) -> Optional[dict]:
    return (load().get("groups") or {}).get(name)


def channels_in(name: str) -> list[dict]:
    return (group(name) or {}).get("channels") or []


def ingestion_webhook() -> str:
    """Default webhook for adding a channel to the intel pipeline."""
    return f"{config.INTEL_PIPELINE_URL.rstrip('/')}/ingest"
