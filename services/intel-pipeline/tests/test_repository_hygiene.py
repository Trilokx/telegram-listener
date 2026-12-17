"""Repository-level generic cleanup, config and CI checks."""
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def test_non_generic_service_and_legacy_files_are_gone():
    assert not (ROOT / "services" / ("meme" + "coin-radar")).exists()
    assert not (ROOT / "config" / "channels.yaml").exists()
    assert not (ROOT / "db" / "schema.py").exists()
    assert (ROOT / "db" / ".gitkeep").exists()


def test_example_configs_contain_no_channel_ids_or_secrets():
    example = json.loads(
        (ROOT / "services" / "gateway" / "data" / "config.example.json").read_text()
    )
    assert example == {"channels": {}, "subscribers": {}}

    groups_text = (ROOT / "config" / "groups.yaml").read_text()
    assert not re.search(r"channel_id:\s*-?\d", groups_text)
    groups = yaml.safe_load(groups_text)
    assert "retention" in groups
    assert groups["retention"]["cleanup_hour_utc"] >= 0
    assert groups["defaults"]["group"] in groups["groups"]


def test_ci_workflow_runs_tests_compose_and_secret_scan():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "pytest" in workflow
    assert "docker compose config" in workflow
    assert "scripts/secret_scan.py" in workflow


def test_secret_scan_passes_on_tracked_tree():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "secret_scan.py")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
