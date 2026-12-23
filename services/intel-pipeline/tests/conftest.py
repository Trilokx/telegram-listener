import sys
from pathlib import Path

import pytest

SERVICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_DIR))


@pytest.fixture(autouse=True)
def _optional_model_enabled(monkeypatch):
    """The model is off by default; the existing tests exercise it switched on."""
    monkeypatch.setenv("INTEL_LLM_ENABLED", "true")
