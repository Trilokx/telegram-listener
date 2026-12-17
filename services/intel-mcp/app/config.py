"""Runtime config for intel-mcp (stdio transport, reads env)."""
import os
from pathlib import Path

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://localhost:8003")
INTEL_PIPELINE_URL = os.getenv("INTEL_PIPELINE_URL", "http://localhost:8005")
GATEWAY_API_TOKEN = os.getenv("GATEWAY_API_TOKEN", "")
INTEL_API_TOKEN = os.getenv("INTEL_API_TOKEN", "")

# Config path resolution: default assumes running from the repository root.
REPO_ROOT = Path(
    os.getenv("TELEGRAM_INTEL_ROOT", Path(__file__).resolve().parent.parent.parent.parent)
)
GROUPS_YAML = REPO_ROOT / "config" / "groups.yaml"

# Optional: LLM-powered group suggestion
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
SUGGEST_MODEL = os.getenv("INTEL_MCP_SUGGEST_MODEL", "claude-haiku-4-5-20251001")

HTTP_TIMEOUT = float(os.getenv("INTEL_MCP_HTTP_TIMEOUT", "10"))
