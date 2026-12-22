"""Contract tests for the published incremental benchmark report."""

import json
import subprocess
import sys
from pathlib import Path


def test_benchmark_writes_machine_readable_measurements(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_incremental.py"
    output = tmp_path / "incremental-report.json"

    result = subprocess.run(
        [sys.executable, str(script), "--output", str(output)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["fixture"] == {
        "files": 100,
        "functions": 991,
        "changed_files": 1,
        "dependent_files": 2,
    }
    assert {
        (entry["scope"], entry["mode"])
        for entry in report["measurements"]
    } == {
        ("full", "uncached"),
        ("full", "cached"),
        ("diff", "uncached"),
        ("diff", "cached"),
    }
    assert all(entry["seconds"] >= 0 for entry in report["measurements"])
    assert all(entry["peak_mib"] > 0 for entry in report["measurements"])
