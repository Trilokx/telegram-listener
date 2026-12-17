"""Offline tests for authenticated MCP clients and generic group tools."""
import pytest

from app import clients, config, groups, suggest


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_clients_require_and_send_tokens(monkeypatch):
    monkeypatch.setattr(config, "GATEWAY_API_TOKEN", "")
    with pytest.raises(RuntimeError, match="GATEWAY_API_TOKEN"):
        clients.gw_channels()

    monkeypatch.setattr(config, "GATEWAY_API_TOKEN", "gateway-token")
    monkeypatch.setattr(config, "INTEL_API_TOKEN", "intel-token")
    captured = {}

    def fake_get(url, **kwargs):
        captured[url] = kwargs
        return _Response({"channels": {}} if url.endswith("/channels") else {"signals": []})

    monkeypatch.setattr(clients.httpx, "get", fake_get)
    clients.gw_channels()
    clients.ip_signals(group="research", since_hours=12)
    gateway_call = captured[f"{config.GATEWAY_URL}/channels"]
    pipeline_call = captured[f"{config.INTEL_PIPELINE_URL}/signals"]
    assert gateway_call["headers"]["Authorization"] == "Bearer gateway-token"
    assert pipeline_call["headers"]["Authorization"] == "Bearer intel-token"
    assert pipeline_call["params"]["group"] == "research"


def test_groups_are_loaded_from_groups_yaml(monkeypatch, tmp_path):
    path = tmp_path / "groups.yaml"
    path.write_text(
        "groups:\n"
        "  general:\n"
        "    channels:\n"
        "      - channel_id: 1\n"
        "  research:\n"
        "    channels: []\n"
    )
    monkeypatch.setattr(config, "GROUPS_YAML", path)
    assert groups.group_names() == ["general", "research"]
    assert groups.channels_in("general") == [{"channel_id": 1}]
    assert groups.channels_in("research") == []


def test_suggest_group_uses_configured_names_and_heuristic(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    result = suggest.suggest(
        ["New research study findings from the lab report"],
        ["news", "research"],
    )
    assert result["group"] == "research"
    assert 0 < result["confidence"] <= 1

    empty = suggest.suggest([], ["news", "research"])
    assert empty["group"] == "news"
    assert empty["confidence"] == 0.0

    unmatched = suggest.suggest(["hello world"], ["news", "research"])
    assert unmatched["group"] in {"news", "research"}


def test_subscribe_uses_pipeline_placeholder_header(monkeypatch):
    import app.main as main

    recorded = {}
    monkeypatch.setattr(clients, "gw_add_channel", lambda cid: recorded.setdefault("channel", cid))
    monkeypatch.setattr(
        clients,
        "gw_add_subscriber",
        lambda **kwargs: recorded.setdefault("subscriber", kwargs),
    )
    monkeypatch.setattr(groups, "ingestion_webhook", lambda: "http://localhost:8005/ingest")
    response = main.subscribe([101], "research")
    assert response["results"][0]["status"] == "subscribed"
    assert recorded["channel"] == 101
    assert recorded["subscriber"]["webhook_url"] == "http://localhost:8005/ingest"
    assert recorded["subscriber"]["headers"] == {"X-Webhook-Token": "${INTEL_API_TOKEN}"}
    assert not hasattr(main, "watch" + "list")
    assert not hasattr(main, "mark_" + "token")
    assert hasattr(main, "suggest_group")
