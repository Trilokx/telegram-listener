"""Authenticated HTTP clients for the gateway and intel-pipeline services."""
from __future__ import annotations

from typing import Any, Optional

import httpx

from app import config


def _bearer(token_name: str, token: str) -> dict[str, str]:
    value = (token or "").strip()
    if not value:
        raise RuntimeError(f"{token_name} is not configured")
    return {"Authorization": f"Bearer {value}", "Accept": "application/json"}


def _gateway_headers() -> dict[str, str]:
    return _bearer("GATEWAY_API_TOKEN", config.GATEWAY_API_TOKEN)


def _pipeline_headers() -> dict[str, str]:
    return _bearer("INTEL_API_TOKEN", config.INTEL_API_TOKEN)


def _get(url: str, headers: dict[str, str], **params) -> Any:
    response = httpx.get(
        url,
        params={k: v for k, v in params.items() if v is not None},
        headers=headers,
        timeout=config.HTTP_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def _post(url: str, headers: dict[str, str], json_body: dict) -> Any:
    response = httpx.post(
        url, json=json_body, headers=headers, timeout=config.HTTP_TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def _delete(url: str, headers: dict[str, str]) -> Any:
    response = httpx.delete(url, headers=headers, timeout=config.HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


# ─── Gateway ────────────────────────────────────────────────────────────────

def gw_health() -> dict:
    return _get(f"{config.GATEWAY_URL}/health", _gateway_headers())


def gw_dialogs(limit: int = 300) -> dict:
    return _get(f"{config.GATEWAY_URL}/dialogs", _gateway_headers(), limit=limit)


def gw_channels() -> dict:
    return _get(f"{config.GATEWAY_URL}/channels", _gateway_headers())


def gw_add_channel(channel_id: int, name: Optional[str] = None) -> dict:
    body = {"channel_id": channel_id}
    if name:
        body["name"] = name
    return _post(f"{config.GATEWAY_URL}/channels", _gateway_headers(), body)


def gw_remove_channel(channel_id: int | str) -> dict:
    return _delete(f"{config.GATEWAY_URL}/channels/{channel_id}", _gateway_headers())


def gw_subscribers() -> dict:
    return _get(f"{config.GATEWAY_URL}/subscribers", _gateway_headers())


def gw_add_subscriber(channel_id: int, webhook_url: str,
                      label: str, headers: Optional[dict] = None) -> dict:
    body: dict[str, Any] = {
        "channel_id": channel_id,
        "webhook_url": webhook_url,
        "label": label,
    }
    if headers:
        body["headers"] = headers
    return _post(f"{config.GATEWAY_URL}/subscribers", _gateway_headers(), body)


def gw_remove_subscriber(subscriber_id: str) -> dict:
    return _delete(
        f"{config.GATEWAY_URL}/subscribers/{subscriber_id}", _gateway_headers()
    )


def gw_messages_history(channel_id: int, limit: int = 20) -> dict:
    return _get(
        f"{config.GATEWAY_URL}/messages/history",
        _gateway_headers(),
        channel_id=channel_id,
        limit=limit,
    )


# ─── Intel-pipeline ─────────────────────────────────────────────────────────

def ip_health() -> dict:
    try:
        return _get(f"{config.INTEL_PIPELINE_URL}/health", _pipeline_headers())
    except httpx.HTTPError:
        return {"status": "unavailable"}


def ip_signals(group: Optional[str] = None,
               confidence: Optional[str] = None,
               since_hours: int = 24,
               limit: int = 50) -> dict:
    return _get(
        f"{config.INTEL_PIPELINE_URL}/signals",
        _pipeline_headers(),
        group=group,
        confidence=confidence,
        since_hours=since_hours,
        limit=limit,
    )


def ip_briefing(group: str) -> dict:
    return _get(
        f"{config.INTEL_PIPELINE_URL}/briefing/{group}", _pipeline_headers()
    )


def ip_hub(path: str, **params) -> dict:
    return _get(f"{config.INTEL_PIPELINE_URL}/hub/{path}", _pipeline_headers(), **params)
