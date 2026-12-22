"""A missing database stays missing unless a first install asked for a new one."""
import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import processor
import retention
import scheduler
import storage

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def database(monkeypatch, tmp_path):
    path = tmp_path / "db" / "intelligence.db"
    path.parent.mkdir()
    config = tmp_path / "groups.yaml"
    config.write_text("groups:\n  general:\n    channels: []\n")
    for module in (scheduler.briefing, scheduler.ingest, processor):
        monkeypatch.setattr(module, "DB_PATH", path)
        monkeypatch.setattr(module, "CONFIG_PATH", config)
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setattr(scheduler, "validate_runtime_env", lambda: None)
    monkeypatch.setattr(scheduler, "start_scheduler", lambda: "sched")
    monkeypatch.setattr(scheduler.ingest, "register_channels_from_listener", lambda: 0)
    return path


def _health():
    return TestClient(scheduler.app).get("/health").status_code


def _request_new(database):
    (database.parent / storage.NEW_DATABASE_MARKER).touch()


def test_first_install_creates_once_and_consumes_marker(database):
    _request_new(database)
    scheduler.startup()
    assert _health() == 200
    assert not (database.parent / storage.NEW_DATABASE_MARKER).exists()


def test_restart_after_database_loss_does_not_create_one(database):
    _request_new(database)
    scheduler.startup()
    database.unlink()
    assert _health() == 503
    for _restart in range(2):
        scheduler.startup()
        assert not database.exists()
        assert _health() == 503


@pytest.mark.parametrize(
    "connect",
    [
        lambda: scheduler.briefing.get_db(),
        lambda: scheduler.ingest.get_db(),
        lambda: processor.get_db(),
        lambda: retention._connect(),
    ],
)
def test_no_runtime_path_creates_a_database(database, connect):
    with pytest.raises(storage.DatabaseMissing):
        connect()
    assert not database.exists()


def test_empty_database_file_is_not_adopted(database):
    scheduler.storage.duckdb.connect(str(database)).close()
    scheduler.startup()
    assert _health() == 503


def test_stale_marker_is_consumed_by_an_existing_database(database):
    _request_new(database)
    scheduler.startup()
    _request_new(database)
    scheduler.startup()
    database.unlink()
    scheduler.startup()
    assert not database.exists()


def test_init_runtime_only_marks_when_asked(tmp_path):
    env = {**os.environ, "TL_RUNTIME_DIR": str(tmp_path)}
    script = ["sh", str(ROOT / "scripts" / "init_runtime.sh")]
    marker = tmp_path / "db" / storage.NEW_DATABASE_MARKER
    subprocess.run(script, env=env, check=True, capture_output=True)
    assert not marker.exists()
    subprocess.run([*script, "--new-database"], env=env, check=True, capture_output=True)
    assert marker.exists()
    marker.unlink()
    (tmp_path / "db" / "intelligence.db").touch()
    refused = subprocess.run([*script, "--new-database"], env=env, capture_output=True)
    assert refused.returncode == 1
    assert not marker.exists()
