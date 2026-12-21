"""Release permissions are independent of normal test and build events."""

from pathlib import Path

import yaml


def test_release_requires_explicit_dispatch():
    workflow = Path(__file__).parents[1] / ".github/workflows/release.yml"
    config = yaml.load(workflow.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert set(config["on"]) == {"workflow_dispatch"}
    assert config["on"]["workflow_dispatch"]["inputs"]["version"]["required"] == "true"
    gate = config["jobs"]["version"]
    assert "github.actor == github.repository_owner" in gate["if"]
    assert gate["permissions"]["contents"] == "read"
