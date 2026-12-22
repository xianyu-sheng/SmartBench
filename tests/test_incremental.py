"""Exercise real Git diffs and compare cached CLI output byte for byte."""

import json
import subprocess
from io import StringIO

import pytest
from rich.console import Console

from smartbench.cli.unified import run_unified_diagnosis
from smartbench.frontends.python import _PythonFileLowerer


def git(root, *args):
    return subprocess.check_output(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=root,
        text=True,
    ).strip()


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q")
    for file, body in {
        "lib.py": "def value():\n    return 1\n",
        "middle.py": "from lib import value\n\ndef middle():\n    return value()\n",
        "app.py": "import middle as m\nimport decimal\n\ndef app():\n    return m.middle()\n",
        "other.py": "import fractions\n\ndef other():\n    return 0\n",
    }.items():
        (root / file).write_text(body, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    (root / "lib.py").write_text("def value():\n    return 2\n", encoding="utf-8")
    git(root, "commit", "-qam", "change lib")
    return root


def run(root, **kwargs):
    output = root.parent / "out.json"
    result, _ = run_unified_diagnosis(
        Console(file=StringIO()),
        project=str(root),
        output=str(output),
        rules=["unused_import"],
        min_confidence=0.6,
        deterministic_output=True,
        **kwargs,
    )
    assert not result.errors
    return output.read_bytes()


def test_transitive_dependents_and_positive_control(project):
    full = json.loads(run(project))
    diff = json.loads(run(project, base_ref="origin/main"))
    assert set(diff["ir_source_units"]) == {"lib.py", "middle.py", "app.py"}
    assert [f["location"]["file_path"] for f in diff["findings"]] == ["app.py"]
    assert len(full["findings"]) == 2
    assert not json.loads(run(project, base_ref="HEAD"))["ir_source_units"]


def test_worktree_deletion_and_untracked(project):
    (project / "lib.py").unlink()
    (project / "new file.py").write_text("new = 1\n", encoding="utf-8")
    report = json.loads(run(project, base_ref="HEAD"))
    assert set(report["ir_source_units"]) == {"middle.py", "app.py", "new file.py"}


def test_bad_base_is_not_a_clean_report(project):
    with pytest.raises(ValueError, match="base"):
        run(project, base_ref="no-such-ref")


def test_cache_reuse_and_single_invalidation(project, monkeypatch, tmp_path):
    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    calls = []
    original = _PythonFileLowerer.lower

    def spy(self, tree):
        calls.append(self.file_path)
        return original(self, tree)

    monkeypatch.setattr(_PythonFileLowerer, "lower", spy)
    reference = run(project)
    calls.clear()
    assert run(project, ir_cache=True) == reference
    assert len(calls) == 4
    calls.clear()
    assert run(project, ir_cache=True) == reference
    assert not calls
    (project / "lib.py").write_text("def value():\n    return 3\n", encoding="utf-8")
    updated = run(project, ir_cache=True)
    assert calls == ["lib.py"]
    assert updated == run(project)
    assert updated != reference
    for path in (tmp_path / "cache").rglob("*.json"):
        path.write_bytes(b"partial")
    calls.clear()
    assert run(project, ir_cache=True) == updated
    assert len(calls) == 4


def test_cli_flags_and_invalid_ref_exit(project, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from smartbench.cli.main import app

    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    runner = CliRunner()
    out = tmp_path / "cli.json"
    args = ["unified", "run", "-p", str(project), "--no-trajectory", "-o", str(out)]
    response = runner.invoke(app, [*args, "--changed-only", "--ir-cache"])
    assert response.exit_code == 0, response.output
    assert json.loads(out.read_text(encoding="utf-8"))["ir_source_units"] == {}
    response = runner.invoke(app, [*args, "--base-ref", "origin/main", "--ir-cache"])
    assert response.exit_code == 0, response.output
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["pipeline"]["scope"] == "changed_and_dependents"
    assert set(doc["ir_source_units"]) == {"lib.py", "middle.py", "app.py"}
    response = runner.invoke(app, [*args, "--base-ref", "no-such-ref"])
    assert response.exit_code == 2


@pytest.mark.parametrize(
    "files,changed,expected",
    [
        (
            {
                "pkg/lib.py": "",
                "pkg/api.py": "from . import lib\n",
                "consumer.py": "from pkg.api import test\n",
                "other.py": "import os\n",
            },
            "pkg/lib.py",
            {"pkg/lib.py", "pkg/api.py", "consumer.py"},
        ),
        (
            {
                "src/lib.ts": "",
                "src/api.ts": 'export {a} from "./lib.js"',
                "app.js": 'const a = require("./src/api")',
                "other.js": "",
            },
            "src/lib.ts",
            {"src/lib.ts", "src/api.ts", "app.js"},
        ),
        (
            {
                "pkg/data.go": "package pkg",
                "pkg/api.go": "package pkg",
                "main.go": 'package main\nimport (\n t "example.com/app/pkg"\n)\n',
                "other/o.go": "",
            },
            "pkg/data.go",
            {"pkg/api.go", "pkg/data.go", "main.go"},
        ),
    ],
)
def test_local_import_closure(tmp_path, files, changed, expected):
    from smartbench.core.incremental import affected_files

    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(body, encoding="utf-8")
    selected = affected_files(tmp_path, [tmp_path / name for name in files], {changed})
    assert {path.relative_to(tmp_path).as_posix() for path in selected} == expected


def test_go_manifest_diff_uses_shared_plan_and_cache(project, tmp_path, monkeypatch):
    import smartbench
    from smartbench.graph.tree_parser import get_parser

    if get_parser("go") is None:
        pytest.skip("requires graph extra")
    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    (project / "lib.go").write_text("package lib\nfunc A() {}\n", encoding="utf-8")
    git(project, "add", "lib.go")
    git(project, "commit", "-qm", "minority language")
    (project / "go.mod").write_text("module example.org/lib\n", encoding="utf-8")
    config = smartbench.UnifiedDiagnosticConfig(
        base_ref="HEAD", ir_cache=True, use_static_rules=False
    )
    cold = smartbench.analyze(project, config).ir
    warm = smartbench.analyze(project, config).ir
    assert set(cold.source_units) == set(warm.source_units) == {"lib.go"}
    assert cold.operations and cold.operations == warm.operations
    config.languages = ["python"]
    restricted = smartbench.analyze(project, config)
    assert not restricted.result.errors
    assert restricted.ir is None


def test_go_module_root_imports_and_transitive_dependents(tmp_path):
    from smartbench.core.incremental import affected_files

    files = {
        "go.mod": "module example.org/lib\n",
        "lib.go": "package lib",
        "helper.go": "package lib",
        "api/api.go": 'package api\nimport "example.org/lib"\n',
        "cmd/app.go": 'package main\nimport "example.org/lib/api"\n',
        "unrelated/file.go": 'package other\nimport "example.org/other"\n',
    }
    inputs = []
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
        if path.suffix == ".go":
            inputs.append(path)
    selected = affected_files(tmp_path, inputs, {"lib.go"})
    assert {path.name for path in selected} == {"lib.go", "helper.go", "api.go", "app.go"}


@pytest.mark.parametrize("changed", ["go.mod", "go.sum", "go.work", "nested/go.mod"])
def test_go_dependency_metadata_selects_go_only(tmp_path, changed):
    from smartbench.core.incremental import affected_files

    files = [tmp_path / name for name in ("lib.go", "app.go", "other.py")]
    for path in files:
        path.write_text("", encoding="utf-8")
    assert set(affected_files(tmp_path, files, {changed})) == set(files[:2])


def test_parser_mode_and_version_invalidate(project, tmp_path, monkeypatch):
    import smartbench
    from smartbench.graph import tree_parser

    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    calls = []
    original = _PythonFileLowerer.lower

    def spy(self, tree):
        calls.append(self.file_path)
        return original(self, tree)

    monkeypatch.setattr(_PythonFileLowerer, "lower", spy)
    run(project, ir_cache=True)
    monkeypatch.setattr(smartbench, "__version__", "test-version")
    run(project, ir_cache=True)
    assert len(calls) == 8
    monkeypatch.setattr("smartbench.ir.cache._version", lambda name: "other-mode")
    run(project, ir_cache=True)
    assert len(calls) == 12
    if tree_parser.get_parser("python") is not None:
        monkeypatch.setattr(tree_parser, "get_parser", lambda name: None)
        run(project, ir_cache=True)
        assert len(calls) == 16


def test_parse_failure_never_cached_as_success(project, tmp_path, monkeypatch):
    import smartbench

    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    config = smartbench.UnifiedDiagnosticConfig(ir_cache=True, base_ref="HEAD")
    (project / "new.py").write_text("def broken(:", encoding="utf-8")
    for _ in range(2):
        result = smartbench.analyze(project, config).result
        assert any("new.py" in error for error in result.errors)
    (project / "new.py").write_text("def ok():\n    pass\n", encoding="utf-8")
    assert smartbench.analyze(project, config).result.stats["ir_parse_errors"] == 0


def test_diff_budget_does_not_silently_skip_changed_file(project):
    import smartbench

    config = smartbench.UnifiedDiagnosticConfig(base_ref="origin/main", max_files=2)
    with pytest.raises(ValueError, match="max_files"):
        smartbench.analyze(project, config)


@pytest.mark.parametrize(
    "file,body,lang",
    [
        ("example.go", "package main\nfunc add(x int) int { return x+1 }\n", "go"),
        ("app.js", "function add(x) {return x+1;}\n", "javascript"),
        ("app.ts", "function add(x: number) {return x+1;}\n", "typescript"),
    ],
)
def test_cached_frontend_operations(tmp_path, monkeypatch, file, body, lang):
    import smartbench
    from smartbench.graph.tree_parser import get_parser

    if get_parser(lang) is None:
        pytest.skip("requires graph extra")
    root = tmp_path / "project"
    root.mkdir()
    (root / file).write_text(body, encoding="utf-8")
    monkeypatch.setenv("SMARTBENCH_CACHE_DIR", str(tmp_path / "cache"))
    config = smartbench.UnifiedDiagnosticConfig(
        languages=[lang], ir_cache=True, use_static_rules=False
    )
    cold = smartbench.analyze(root, config).ir
    warm = smartbench.analyze(root, config).ir
    assert cold.operations
    assert list((tmp_path / "cache").rglob("*.json"))
    for field in ("operations", "operation_edges", "facts"):
        assert json.dumps([x.to_dict() for x in getattr(cold, field)]) == json.dumps(
            [x.to_dict() for x in getattr(warm, field)]
        )


def test_nested_project_rename_and_staged_changes(project):
    nested = project / "tools"
    nested.mkdir()
    (nested / "old.py").write_text("def ok():\n    pass\n", encoding="utf-8")
    (nested / "caller.py").write_text("import old\n", encoding="utf-8")
    git(project, "add", "tools")
    git(project, "commit", "-qm", "nested")
    git(project, "mv", "tools/old.py", "tools/renamed.py")
    payload = json.loads(run(nested, base_ref="HEAD"))
    assert set(payload["ir_source_units"]) == {"caller.py", "renamed.py"}
