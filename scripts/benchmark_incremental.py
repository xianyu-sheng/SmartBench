"""Repeatable local benchmark for changed-only and cached analysis (#13)."""

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def mixed_sources():
    """Three independent chains plus 30 unrelated source files per language."""
    files = {
        "go.mod": "module example.org/lib\n\ngo 1.21\n",
        "lib.go": "package lib\nfunc Value() int { return 1 }\n",
        "api/api.go": 'package api\nimport "example.org/lib"\nfunc Read() int { return lib.Value() }\n',
        "app/app.go": 'package app\nimport "example.org/lib/api"\nfunc Run() int { return api.Read() }\n',
        "js/value.js": "export function value() { return 1; }\n",
        "js/bridge.ts": 'import {value} from "./value.js";\nexport function read(): number { return value(); }\n',
        "js/app.js": 'import {read} from "./bridge.js";\nexport function run() { return read(); }\n',
        "ts/value.ts": "export function value(): number { return 1; }\n",
        "ts/bridge.js": 'import {value} from "./value.js";\nexport function read() { return value(); }\n',
        "ts/app.ts": 'import {read} from "./bridge.js";\nexport function run(): number { return read(); }\n',
    }
    affected = set(files) - {"go.mod"}
    markers = affected.copy()
    for i in range(30):
        files[f"pkg{i}/extra.go"] = f"package pkg{i}\nfunc Other() int {{ return {i} }}\n"
        files[f"js/extra{i}.js"] = f"export function other() {{ return {i}; }}\n"
        files[f"ts/extra{i}.ts"] = f"export function other(): number {{ return {i}; }}\n"
    markers.update({"pkg0/extra.go", "js/extra0.js", "ts/extra0.ts"})
    for name in markers:
        files[name] += f"// TODO: marker {name}\n"
    return files, affected, markers


def fixture(root: Path, suite: str = "python"):
    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=bench@example.com",
                "-c",
                "user.name=Bench",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.autocrlf=false",
                *args,
            ],
            cwd=root,
            check=True,
        )

    git("init", "-q")
    if suite == "mixed":
        files, affected, markers = mixed_sources()
        changed = {"lib.go", "js/value.js", "ts/value.ts"}
    else:
        files = {}
        for index in range(100):
            header = f"import mod{index - 1}\n" if index in (1, 2) else ""
            body = "".join(
                f"def work_{index}_{n}(value):\n    return value + {n}\n" for n in range(10)
            )
            files[f"mod{index}.py"] = header + body
        changed = {"mod0.py"}
        markers = {"mod1.py", "mod2.py"}
        affected = changed | markers
    for name, body in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(body, encoding="utf-8", newline="\n")
    git("add", ".")
    git("commit", "-qm", "initial")
    for name in changed:
        updated = (
            files[name].replace("return 1", "return 42")
            if suite == "mixed"
            else "def changed():\n    return 42\n"
        )
        (root / name).write_text(updated, encoding="utf-8", newline="\n")
    git("commit", "-qam", "update dependency roots")
    return set(files) - {"go.mod"}, changed, affected, markers


def peak_mib():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        # PROCESS_MEMORY_COUNTERS starts with two DWORDs then PeakWorkingSetSize.
        data = (ctypes.c_size_t * 12)()
        if ctypes.sizeof(ctypes.c_size_t) != 8 or not ctypes.windll.psapi.GetProcessMemoryInfo(
            wintypes.HANDLE(-1), ctypes.byref(data), ctypes.sizeof(data)
        ):
            raise RuntimeError("Windows measurement requires a 64-bit Python process")
        return data[1] / 2**20
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        2**20 if sys.platform == "darwin" else 1024
    )


def child(suite: str, scope: str, cached: bool):
    from io import StringIO

    from rich.console import Console

    from smartbench.cli.unified import run_unified_diagnosis

    result, _ = run_unified_diagnosis(
        console=Console(file=StringIO()),
        project="repo",
        output="report.json",
        deterministic_output=True,
        min_confidence=0.6,
        rules=["todo_fixme" if suite == "mixed" else "unused_import"],
        base_ref="HEAD~1" if scope == "diff" else None,
        ir_cache=cached,
    )
    if result.errors:
        raise RuntimeError(result.errors)
    if suite == "mixed":
        from smartbench.ir import validate_semantic_ir

        ir = result.ir
        if (
            not ir
            or not result.pipeline.get("shared_semantic_ir")
            or "semantic_linker" not in ir.meta
        ):
            raise RuntimeError("Expected linked SemanticIR from the shared analysis session")
        missing = set(ir.source_units) - {op.location.file_path for op in ir.operations}
        if missing:
            raise RuntimeError(
                f"Missing operations for {sorted(missing)}. Install smartbench[graph]."
            )
        errors = validate_semantic_ir(ir.operations)
        if errors:
            raise RuntimeError(errors)
    return result


def check_scope(report, expected):
    actual = set(report["ir_source_units"])
    if actual != expected:
        raise RuntimeError(
            f"Unexpected analysis scope: missing {sorted(expected - actual)}, "
            f"extra {sorted(actual - expected)}"
        )


def measure(work: Path, suite: str = "python"):
    print(platform.platform(), platform.python_version(), flush=True)
    repo = work / "repo"
    repo.mkdir()
    sources, changed, affected, markers = fixture(repo, suite)
    env = dict(
        os.environ,
        SMARTBENCH_CACHE_DIR=str(work / "cache"),
        SMARTBENCH_INTENT_FILE=str(work / "empty-intent.yaml"),
        PYTHONUTF8="1",
    )
    full_findings = None
    measurements = []
    for scope, expected in (("full", sources), ("diff", affected)):
        reference = None
        for mode in ("uncached", "cached"):
            timings, memory = [], []
            for iteration in range(4 if mode == "cached" else 3):
                start = time.perf_counter()
                peak = subprocess.check_output(
                    [sys.executable, str(Path(__file__).resolve()), "child", suite, scope, mode],
                    text=True,
                    cwd=work,
                    env=env,
                )
                elapsed = time.perf_counter() - start
                raw = (work / "report.json").read_bytes()
                report = json.loads(raw)
                check_scope(report, expected)
                findings = {f["location"]["file_path"]: f for f in report["findings"]}
                if set(findings) != markers & expected or len(findings) != len(report["findings"]):
                    raise RuntimeError(f"Missing, extra or repeated findings in {scope}/{mode}")
                if full_findings is None:
                    full_findings = findings
                if findings != {p: f for p, f in full_findings.items() if p in expected}:
                    raise RuntimeError(f"Findings differ from full analysis in {scope}/{mode}")
                if reference is None:
                    reference = raw
                if raw != reference:
                    raise RuntimeError(f"Deterministic report changed in {scope}/{mode}")
                if mode != "cached" or iteration:
                    timings.append(elapsed)
                    memory.append(float(peak))
            measurement = {
                "scope": scope,
                "mode": mode,
                "seconds": round(statistics.median(timings), 6),
                "peak_mib": round(max(memory), 3),
                "iterations": len(timings),
                "source_files": len(expected),
                "findings": len(findings),
                "operations": report["stats"]["ir_operations"],
            }
            measurements.append(measurement)
            print(
                scope,
                mode,
                measurement["seconds"],
                "seconds",
                measurement["peak_mib"],
                "MiB",
                flush=True,
            )
    fixture_info = {
        "files": len(sources),
        "changed_files": len(changed),
        "dependent_files": len(affected - changed),
    }
    if suite == "python":
        fixture_info["functions"] = sum(
            path.read_text(encoding="utf-8").count("def ") for path in repo.glob("*.py")
        )
    else:
        fixture_info["languages"] = sorted(report["ir_languages"])
        fixture_info["changed_paths"] = sorted(changed)
        fixture_info["dependent_paths"] = sorted(affected - changed)
    return {
        "suite": suite,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "fixture": fixture_info,
        "measurements": measurements,
    }


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        child(sys.argv[2], sys.argv[3], sys.argv[4] == "cached")
        print(peak_mib())
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--output", type=Path, help="Write measurements to a JSON file")
        parser.add_argument(
            "--suite",
            choices=["python", "mixed"],
            default="python",
            help="Mixed Go/JS/TS requires smartbench[graph]",
        )
        args = parser.parse_args()
        output = args.output
        with tempfile.TemporaryDirectory() as temp:
            report = measure(Path(temp), args.suite)
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
