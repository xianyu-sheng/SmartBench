"""Regression tests for the dependency-light consent outreach entry point."""

import json
import subprocess
import sys
from pathlib import Path


def test_dry_run_starts_without_installed_project_dependencies(tmp_path):
    """The dry-run bot must work on a clean runner before PyPI dependencies exist."""
    ledger = tmp_path / "consent.json"
    ledger.write_text(json.dumps({"cases": []}), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "tools" / "consent_outreach.py"

    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(script),
            "--ledger",
            str(ledger),
            "--limit",
            "5",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "dry run: no email sent" in result.stderr
    assert json.loads(ledger.read_text(encoding="utf-8")) == {"cases": []}
