"""Channel registration, startup wiring and scheduled cleanup tests."""
import duckdb

import ingest
import scheduler
from schema import migrate


class _FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_register_channels_uses_gateway_channels_and_defaults(monkeypatch, tmp_path):
    db_path = tmp_path / "test.duckdb"
    conn = duckdb.connect(str(db_path))
    migrate(conn)
    conn.close()

    calls = {}

    def fake_get(url, **kwargs):
        calls["url"] = url
        calls["headers"] = kwargs.get("headers")
        return _FakeResponse({"channels": {
            "101": {"name": "Configured updates"},
            "202": {"name": "Default updates"},
        }})

    monkeypatch.setenv("GATEWAY_API_TOKEN", "gateway-token")
    monkeypatch.setattr(ingest.httpx, "get", fake_get)
    monkeypatch.setattr(ingest, "get_db", lambda: duckdb.connect(str(db_path)))
    monkeypatch.setattr(ingest, "load_config", lambda: {
        "defaults": {"group": "general", "type": "news", "filter": {}},
        "groups": {
            "research": {
                "channels": [
                    {
                        "channel_id": 101,
                        "type": "analysis",
                        "filter": {"keywords_banned": ["spam"]},
                    }
                ]
            }
        },
    })

    assert ingest.register_channels_from_listener() == 2
    assert calls["url"].endswith("/channels")
    assert calls["headers"]["Authorization"] == "Bearer gateway-token"

    conn = duckdb.connect(str(db_path))
    rows = conn.execute(
        "SELECT channel_id, group_name, channel_type, filter_json FROM channels ORDER BY channel_id"
    ).fetchall()
    conn.close()
    assert rows[0][0:3] == (101, "research", "analysis")
    assert "spam" in rows[0][3]
    assert rows[1][0:3] == (202, "general", "news")


def test_resolve_channel_info_falls_back_to_defaults():
    config = {
        "defaults": {"group": "general", "type": "news", "filter": {}},
        "groups": {"research": {"channels": [{"channel_id": 5, "type": "analysis"}]}},
    }
    assert ingest.resolve_channel_info(config, 5)["group_name"] == "research"
    fallback = ingest.resolve_channel_info(config, 99)
    assert fallback == {"group_name": "general", "type": "news", "filter": {}}


def test_start_scheduler_registers_cleanup_job(monkeypatch):
    captured = {}

    class FakeScheduler:
        def __init__(self, **_kwargs):
            self.jobs = {}

        def add_job(self, fn, **kwargs):
            self.jobs[kwargs["id"]] = kwargs

        def start(self):
            captured["started"] = True
            captured["scheduler"] = self

    monkeypatch.setattr(scheduler, "BackgroundScheduler", FakeScheduler)
    monkeypatch.setattr(scheduler.retention, "load_retention_config", lambda: {"cleanup_hour_utc": 4})
    sched = scheduler.start_scheduler()
    assert captured["started"] is True
    cleanup = sched.jobs["cleanup"]
    assert cleanup["trigger"] == "cron"
    assert cleanup["hour"] == 4
    assert cleanup["minute"] == 15
    assert cleanup["id"] == "cleanup"


def test_startup_validates_db_registers_channels_and_starts_scheduler(monkeypatch):
    order = []

    monkeypatch.setattr(scheduler, "validate_runtime_env", lambda: order.append("validate"))
    monkeypatch.setattr(scheduler, "init_db", lambda: order.append("init_db"))
    monkeypatch.setattr(
        scheduler.ingest,
        "register_channels_from_listener",
        lambda: order.append("register_channels") or 2,
    )
    monkeypatch.setattr(scheduler, "start_scheduler", lambda: order.append("scheduler") or "sched")

    assert scheduler.startup() == "sched"
    assert order == ["validate", "init_db", "register_channels", "scheduler"]
