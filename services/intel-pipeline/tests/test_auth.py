"""Authentication tests for the intel-pipeline REST API."""
import duckdb
import pytest
from fastapi.testclient import TestClient

import scheduler
from schema import migrate


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setenv("INTEL_API_TOKEN", "intel-test-token")


def _client():
    return TestClient(scheduler.app)


PROTECTED = [
    ("get", "/stats", {}),
    ("get", "/signals", {}),
    ("get", "/stories", {"params": {"since": "2026-01-01T00:00:00"}}),
    ("post", "/feedback", {"json": {"vote": "up", "msg_id": 1}}),
    ("get", "/briefing/general", {}),
    ("post", "/run/cleanup", {}),
    ("post", "/ingest", {"json": {"channel_id": 1, "text": "A generic news update that is long enough."}}),
]


def test_protected_endpoints_fail_closed_without_token(monkeypatch):
    monkeypatch.delenv("INTEL_API_TOKEN", raising=False)
    client = _client()
    for method, path, kwargs in PROTECTED:
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 503, (method, path, response.text)


def test_protected_endpoints_reject_wrong_token():
    client = _client()
    for method, path, kwargs in PROTECTED:
        headers = {"Authorization": "Bearer wrong-token"}
        response = getattr(client, method)(path, headers=headers, **kwargs)
        assert response.status_code == 401, (method, path, response.text)


def test_health_is_public_and_ready_reports_db(monkeypatch):
    client = _client()
    assert client.get("/health").status_code == 200

    conn = duckdb.connect(":memory:")
    migrate(conn)
    monkeypatch.setattr(scheduler.briefing, "get_db", lambda: conn.cursor())
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"

    def broken_db():
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(scheduler.briefing, "get_db", broken_db)
    assert client.get("/health/ready").status_code == 503


def test_stats_accepts_bearer_token(monkeypatch):
    monkeypatch.setattr(scheduler.briefing, "status_report", lambda: {"total_messages": 0})
    client = _client()
    response = client.get("/stats", headers={"Authorization": "Bearer intel-test-token"})
    assert response.status_code == 200
    assert response.json() == {"total_messages": 0}


def test_ingest_accepts_webhook_header_and_deduplicates(monkeypatch):
    db = duckdb.connect(":memory:")
    migrate(db)
    monkeypatch.setattr(scheduler.briefing, "get_db", lambda: db.cursor())
    monkeypatch.setattr(
        scheduler.ingest,
        "load_config",
        lambda: {"defaults": {"group": "general", "type": "news"}, "groups": {}},
    )
    client = _client()
    payload = {
        "channel_id": 101,
        "channel_name": "Example updates",
        "message_id": 7,
        "text": "A generic news update that is long enough to store.",
    }
    headers = {"X-Webhook-Token": "intel-test-token"}
    first = client.post("/ingest", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json() == {"status": "stored"}

    second = client.post("/ingest", json=payload, headers=headers)
    assert second.status_code == 200
    assert second.json()["reason"] == "duplicate"

    row = db.execute(
        "SELECT source_id, group_name, type, message_hash FROM messages"
    ).fetchall()
    assert row == [("101", "general", "news", "7")]


def test_run_cleanup_endpoint_requires_auth(monkeypatch):
    monkeypatch.setattr(scheduler.retention, "run_cleanup", lambda: {"messages_deleted": 2})
    client = _client()
    headers = {"Authorization": "Bearer intel-test-token"}
    response = client.post("/run/cleanup", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"step": "cleanup", "cleanup": {"messages_deleted": 2}}

    unknown = client.post("/run/unknown", headers=headers)
    assert unknown.status_code == 404
