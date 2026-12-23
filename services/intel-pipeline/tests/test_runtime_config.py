"""Runtime env validation and compose/env consistency tests."""
from pathlib import Path

import pytest
import yaml

from runtime_config import validate_runtime_env

ROOT = Path(__file__).resolve().parents[3]


def _valid_env():
    return {
        "INTEL_LLM_ENABLED": "true",
        "OPENROUTER_API_KEY": "test-key",
        "OPENROUTER_JEV_MODEL": "test/model",
        "INTEL_API_TOKEN": "intel-token",
        "GATEWAY_API_TOKEN": "gateway-token",
        "CONFIG_PATH": str(ROOT / "config" / "groups.yaml"),
        "OPENROUTER_DATA_COLLECTION": "deny",
    }


def test_missing_required_env_vars_are_reported():
    with pytest.raises(RuntimeError) as excinfo:
        validate_runtime_env({"INTEL_LLM_ENABLED": "true"})
    message = str(excinfo.value)
    for name in ("OPENROUTER_API_KEY", "OPENROUTER_JEV_MODEL", "INTEL_API_TOKEN", "GATEWAY_API_TOKEN"):
        assert name in message


def test_valid_env_passes():
    validate_runtime_env(_valid_env())


def test_invalid_values_fail_validation():
    with pytest.raises(RuntimeError, match="OPENROUTER_DATA_COLLECTION"):
        validate_runtime_env({**_valid_env(), "OPENROUTER_DATA_COLLECTION": "sometimes"})
    with pytest.raises(RuntimeError, match="INTEL_SCORE_HOURS_UTC"):
        validate_runtime_env({**_valid_env(), "INTEL_SCORE_HOURS_UTC": "25"})
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN"):
        validate_runtime_env({**_valid_env(), "TELEGRAM_BOT_TOKEN": "only-token"})
    with pytest.raises(RuntimeError, match="LLM_DAILY_BUDGET_USD"):
        validate_runtime_env({**_valid_env(), "LLM_DAILY_BUDGET_USD": "-1"})


def test_compose_and_env_example_are_hardened_and_consistent():
    compose_text = (ROOT / "docker-compose.yml").read_text()
    env_text = (ROOT / ".env.example").read_text()
    compose = yaml.safe_load(compose_text)

    assert set(compose["services"]) == {"gateway", "intel-pipeline"}
    assert "env_file:" not in compose_text
    for service in compose["services"].values():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:")
        assert service.get("read_only") is True
        assert "ALL" in service.get("cap_drop", [])
        assert "no-new-privileges:true" in service.get("security_opt", [])

    for name in (
        "GATEWAY_API_TOKEN",
        "INTEL_API_TOKEN",
        "OPENROUTER_JEV_MODEL",
        "OPENROUTER_DATA_COLLECTION",
        "LLM_RESPONSE_MAX_CHARS",
        "GATEWAY_MAX_MEDIA_BYTES",
    ):
        assert name in env_text
        assert name in compose_text

    for dead in ("OPENROUTER_MODEL=", "INTEL_CLASSIFY_MINUTES", "SIGNAL_WEBHOOK_TOKEN"):
        assert dead not in env_text
        assert dead not in compose_text
