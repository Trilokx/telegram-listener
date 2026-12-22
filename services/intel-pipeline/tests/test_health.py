"""/health must fail when the config or database is missing or unreadable."""
import os

import duckdb
import pytest
from fastapi.testclient import TestClient

import scheduler
from schema import migrate

VALID_CONFIG = "groups:\n  general:\n    channels: []\n"
needs_non_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


@pytest.fixture
def paths(monkeypatch, tmp_path):
    config = tmp_path / "groups.yaml"
    config.write_text(VALID_CONFIG)
    database = tmp_path / "intelligence.db"
    conn = duckdb.connect(str(database))
    migrate(conn)
    conn.close()
    monkeypatch.setattr(scheduler.ingest, "CONFIG_PATH", config)
    monkeypatch.setattr(scheduler.briefing, "DB_PATH", database)
    return config, database


def _assert_unhealthy(*problems):
    client = TestClient(scheduler.app)
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "error", "problems": list(problems)}
    assert client.get("/health/ready").status_code == 503


def test_healthy_with_config_and_database(paths):
    client = TestClient(scheduler.app)
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/health/ready").status_code == 200


def test_missing_config(paths):
    paths[0].unlink()
    _assert_unhealthy("config")


@pytest.mark.parametrize(
    "content",
    ["", "[1, 2]", "groups: [", "retention: {}\n", "groups:\n  general:\n    channels: [{}]\n",
     VALID_CONFIG + "retention:\n  messages_days: -1\n"],
)
def test_invalid_config(paths, content):
    paths[0].write_text(content)
    _assert_unhealthy("config")


@needs_non_root
def test_unreadable_config(paths):
    paths[0].chmod(0)
    _assert_unhealthy("config")


def test_missing_database_is_not_recreated(paths):
    paths[1].unlink()
    _assert_unhealthy("database")
    assert not paths[1].exists()


def test_corrupt_database(paths):
    paths[1].write_bytes(b"not a database" * 1000)
    _assert_unhealthy("database")


def test_empty_database_without_schema(paths):
    paths[1].unlink()
    duckdb.connect(str(paths[1])).close()
    _assert_unhealthy("database")


@needs_non_root
def test_unreadable_database(paths):
    paths[1].chmod(0)
    _assert_unhealthy("database")


def test_both_missing(paths):
    for path in paths:
        path.unlink()
    _assert_unhealthy("config", "database")
