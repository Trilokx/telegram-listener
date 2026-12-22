"""Offline gateway tests: auth, readiness, config placeholders, reconnect."""
import asyncio
import json
import os

import pytest
from fastapi.testclient import TestClient

from app import main as gw


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(gw, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(gw, "SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(gw, "_listener_task", None)
    monkeypatch.setattr(gw, "_polling_task", None)
    gw.connected = False
    gw.client = None
    gw._seen_message_ids.clear()
    (tmp_path / "config.json").write_text('{"channels": {}, "subscribers": {}}')
    gw.load_config()
    yield
    gw.connected = False
    gw.client = None


@pytest.fixture
def client():
    return TestClient(gw.app)


def test_sensitive_endpoints_fail_closed(client, monkeypatch):
    monkeypatch.delenv("GATEWAY_API_TOKEN", raising=False)
    calls = [
        ("get", "/channels", {}),
        ("get", "/subscribers", {}),
        ("get", "/messages/recent", {}),
        ("get", "/messages/history", {"params": {"channel_id": 1}}),
        ("get", "/dialogs", {}),
        ("post", "/channels", {"json": {"channel_id": 1}}),
        ("delete", "/channels/1", {}),
        ("post", "/subscribers", {
            "json": {"channel_id": 1, "webhook_url": "http://example.invalid/hook"}
        }),
        ("delete", "/subscribers/s1", {}),
        ("post", "/setup/request-code", {"json": {}}),
        ("post", "/setup/verify-code", {"json": {"code": "1", "phone_code_hash": "h"}}),
    ]
    for method, path, kwargs in calls:
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 503, (method, path, response.text)

    monkeypatch.setenv("GATEWAY_API_TOKEN", "gateway-test-token")
    for method, path, kwargs in calls:
        assert getattr(client, method)(path, **kwargs).status_code == 401, (method, path)

    wrong = {"Authorization": "Bearer wrong", "X-API-Token": "wrong"}
    assert client.get("/channels", headers=wrong).status_code == 401
    ok = {"Authorization": "Bearer gateway-test-token"}
    assert client.get("/channels", headers=ok).status_code == 200
    assert client.get("/subscribers", headers=ok).status_code == 200


def test_health_is_public_and_readiness_tracks_connection(client):
    assert client.get("/health").status_code == 200

    gw.connected = False
    ready = client.get("/health/ready")
    assert ready.status_code == 503
    assert ready.json()["ready"] is False

    gw.connected = True
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["ready"] is True


def _assert_unhealthy(client, status):
    gw.connected = True
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["status"] == status
    assert client.get("/health/ready").status_code == 503


def test_health_fails_when_config_is_missing(client):
    gw.CONFIG_PATH.unlink()
    _assert_unhealthy(client, "config_missing")


@pytest.mark.parametrize("content", ["", "{", "[]", '{"channels": 1}'])
def test_health_fails_when_config_is_invalid(client, content):
    gw.CONFIG_PATH.write_text(content)
    _assert_unhealthy(client, "config_unreadable")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_health_fails_when_config_is_unreadable(client):
    gw.CONFIG_PATH.chmod(0)
    _assert_unhealthy(client, "config_unreadable")


def test_subscriber_headers_are_redacted_and_placeholders_persist(client, monkeypatch, tmp_path):
    monkeypatch.setenv("GATEWAY_API_TOKEN", "gateway-test-token")
    monkeypatch.setenv("WEBHOOK_SECRET", "resolved-secret-value")
    config_path = gw.CONFIG_PATH
    config_path.write_text(json.dumps({
        "channels": {"101": {"name": "Example channel", "added_at": "2026-01-01T00:00:00+00:00"}},
        "subscribers": {
            "s1": {
                "channel_id": 101,
                "webhook_url": "http://example.invalid/hook",
                "label": "example",
                "headers": {"X-Webhook-Token": "${WEBHOOK_SECRET}"},
                "added_at": "2026-01-01T00:00:00+00:00",
            }
        },
    }))
    gw.load_config()
    assert gw.config.subscribers["s1"]["headers"]["X-Webhook-Token"] == "resolved-secret-value"

    headers = {"Authorization": "Bearer gateway-test-token"}
    response = client.get("/subscribers", headers=headers)
    assert response.status_code == 200
    assert "resolved-secret-value" not in response.text
    subscriber = response.json()["subscribers"]["s1"]
    assert "headers" not in subscriber
    assert subscriber["headers_configured"] is True

    added = client.post("/channels", headers=headers, json={"channel_id": 202, "name": "Another"})
    assert added.status_code == 200
    saved = config_path.read_text()
    assert "${WEBHOOK_SECRET}" in saved
    assert "resolved-secret-value" not in saved
    assert not list(config_path.parent.glob(".config.json.*.tmp"))


def test_validate_runtime_env_fails_fast():
    with pytest.raises(RuntimeError) as excinfo:
        gw.validate_runtime_env({})
    message = str(excinfo.value)
    assert "GATEWAY_API_TOKEN" in message
    assert "TELEGRAM_API_ID" in message

    valid = {
        "GATEWAY_API_TOKEN": "token",
        "TELEGRAM_API_ID": "12345",
        "TELEGRAM_API_HASH": "hash",
    }
    gw.validate_runtime_env(valid)

    with pytest.raises(RuntimeError):
        gw.validate_runtime_env({**valid, "TELEGRAM_API_ID": "not-a-number"})


def test_backoff_is_bounded(monkeypatch):
    monkeypatch.setattr(gw, "RECONNECT_BACKOFF_BASE", 2.0)
    monkeypatch.setattr(gw, "RECONNECT_BACKOFF_MAX", 5.0)
    assert gw._backoff_delay(1) == 2.0
    assert gw._backoff_delay(2) == 4.0
    assert gw._backoff_delay(3) == 5.0
    assert gw._backoff_delay(99) == 5.0


def test_reconnect_once_handles_failure_and_success():
    async def failing_connect():
        raise RuntimeError("network down")

    assert asyncio.run(gw.reconnect_once(failing_connect)) is False
    assert gw.connected is False

    async def good_connect():
        gw.connected = True
        return True

    assert asyncio.run(gw.reconnect_once(good_connect)) is True
    assert gw.connected is True
    gw._mark_disconnected("test")
    assert gw.connected is False


def test_background_tasks_are_not_duplicated(monkeypatch):
    async def scenario():
        gw.connected = True
        gw.client = object()
        calls = {"listener": 0, "poll": 0}
        stop = asyncio.Event()

        async def fake_listener(*_args, **_kwargs):
            calls["listener"] += 1
            await stop.wait()

        async def fake_poll(*_args, **_kwargs):
            calls["poll"] += 1
            await stop.wait()

        monkeypatch.setattr(gw, "listen_loop", fake_listener)
        monkeypatch.setattr(gw, "polling_fallback", fake_poll)
        gw._start_background_tasks()
        gw._start_background_tasks()
        await asyncio.sleep(0)
        assert calls == {"listener": 1, "poll": 1}
        stop.set()
        await gw._stop_telegram_tasks()

    asyncio.run(scenario())
