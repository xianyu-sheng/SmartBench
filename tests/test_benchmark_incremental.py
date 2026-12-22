"""Contract tests for the published incremental benchmark report."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import benchmark_incremental as benchmark


@pytest.fixture
def mixed_repo(tmp_path, monkeypatch):
    from smartbench.graph.tree_parser import get_parser

    if any(get_parser(lang) is None for lang in ("go", "javascript", "typescript")):
        pytest.skip("requires graph extra")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("SMARTBENCH_INTENT_FILE", str(tmp_path / "empty.yaml"))
    root = tmp_path / "repo"
    root.mkdir()
    benchmark.fixture(root, "mixed")
    return root


@pytest.mark.parametrize(
    "changed,dependents",
    [
        ("lib.go", {"api/api.go", "app/app.go"}),
        ("js/value.js", {"js/bridge.ts", "js/app.js"}),
        ("ts/value.ts", {"ts/bridge.js", "ts/app.ts"}),
    ],
)
def test_independent_chains(mixed_repo, changed, dependents):
    from smartbench import UnifiedDiagnosticConfig, analyze

    path = mixed_repo / changed
    path.write_text(path.read_text(encoding="utf-8").replace("42", "43"), encoding="utf-8")
    config = UnifiedDiagnosticConfig(base_ref="HEAD", rule_ids=["todo_fixme"], min_confidence=0.6)
    result = analyze(mixed_repo, config).result
    assert not result.errors
    assert set(result.ir.source_units) == {changed} | dependents
    assert {f.location.file_path for f in result.findings} == {changed} | dependents


def test_mixed_fixture_checks_exact_scope_and_cache_reuse(mixed_repo, tmp_path, monkeypatch):
    from smartbench.ir import cache

    root = mixed_repo
    expected = {
        "lib.go",
        "api/api.go",
        "app/app.go",
        "js/value.js",
        "js/bridge.ts",
        "js/app.js",
        "ts/value.ts",
        "ts/bridge.js",
        "ts/app.ts",
    }
    assert set(
        subprocess.check_output(
            ["git", "diff", "--name-only", "HEAD~1"], cwd=root, text=True
        ).splitlines()
    ) == {"lib.go", "js/value.js", "ts/value.ts"}

    hits = []
    load = cache._load

    def counted(*args):
        item = load(*args)
        if item is not None:
            hits.append(item)
        return item

    monkeypatch.setattr(cache, "_load", counted)
    results = []
    snapshots = []
    for scope, cached in (("full", False), ("diff", False), ("diff", True), ("diff", True)):
        ir = benchmark.child("mixed", scope, cached).ir
        assert set(ir.languages) == {"go", "javascript", "typescript"}
        snapshots.append(
            {
                field: [item.to_dict() for item in getattr(ir, field)]
                for field in ("operations", "operation_edges", "facts", "type_evidence")
            }
        )
        results.append((tmp_path / "report.json").read_bytes())
    assert len(hits) == len(expected)
    assert snapshots[1] == snapshots[2] == snapshots[3]
    assert results[1] == results[2] == results[3]
    full, diff = map(json.loads, results[:2])
    assert len(full["ir_source_units"]) == 99
    assert len(full["findings"]) == 12
    assert set(diff["ir_source_units"]) == expected
    assert {f["location"]["file_path"] for f in diff["findings"]} == expected
    assert diff["pipeline"]["shared_semantic_ir"]
    assert diff["stats"]["ir_operations"] > 0

    # Invalidate one frontend at a time, retaining the same dependency graph.
    for name in ("lib.go", "js/value.js", "ts/value.ts"):
        path = root / name
        path.write_text(path.read_text(encoding="utf-8").replace("42", "43"), encoding="utf-8")
        hits.clear()
        updated = benchmark.child("mixed", "diff", True)
        assert len(hits) == len(expected) - 1
        assert set(updated.ir.source_units) == expected
        assert (
            updated.ir.source_units[name].content_hash
            != diff["ir_source_units"][name]["content_hash"]
        )
        cached_report = (tmp_path / "report.json").read_bytes()
        benchmark.child("mixed", "diff", False)
        assert (tmp_path / "report.json").read_bytes() == cached_report


def test_equal_file_count_cannot_mask_wrong_scope():
    with pytest.raises(RuntimeError, match="scope"):
        benchmark.check_scope({"ir_source_units": {"wrong.ts": {}}}, {"right.ts"})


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
    assert {(entry["scope"], entry["mode"]) for entry in report["measurements"]} == {
        ("full", "uncached"),
        ("full", "cached"),
        ("diff", "uncached"),
        ("diff", "cached"),
    }
    assert all(entry["seconds"] >= 0 for entry in report["measurements"])
    assert all(entry["peak_mib"] > 0 for entry in report["measurements"])
