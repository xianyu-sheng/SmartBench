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


def fixture(root: Path):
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
    for index in range(100):
        header = f"import mod{index - 1}\n" if index in (1, 2) else ""
        body = "".join(f"def work_{index}_{n}(value):\n    return value + {n}\n" for n in range(10))
        (root / f"mod{index}.py").write_text(header + body, encoding="utf-8", newline="\n")
    git("add", ".")
    git("commit", "-qm", "initial")
    (root / "mod0.py").write_text("def changed():\n    return 42\n", encoding="utf-8")
    git("commit", "-qam", "update mod0")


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


def child():
    from io import StringIO

    from rich.console import Console

    from smartbench.cli.unified import run_unified_diagnosis

    result, _ = run_unified_diagnosis(
        console=Console(file=StringIO()),
        project="repo",
        output="report.json",
        deterministic_output=True,
        min_confidence=0.6,
        rules=["unused_import"],
        base_ref="HEAD~1" if "diff" in sys.argv else None,
        ir_cache="cached" in sys.argv,
    )
    if result.errors:
        raise RuntimeError(result.errors)
    print(peak_mib())


def measure(work: Path):
    print(platform.platform(), platform.python_version(), flush=True)
    repo = work / "repo"
    repo.mkdir()
    fixture(repo)
    env = dict(os.environ, SMARTBENCH_CACHE_DIR=str(work / "cache"), PYTHONUTF8="1")
    full_findings = None
    measurements = []
    for scope, count in (("full", 100), ("diff", 3)):
        reference = None
        for mode in ("uncached", "cached"):
            timings, memory = [], []
            for iteration in range(4 if mode == "cached" else 3):
                start = time.perf_counter()
                peak = subprocess.check_output(
                    [sys.executable, str(Path(__file__).resolve()), "child", scope, mode],
                    text=True,
                    cwd=work,
                    env=env,
                )
                elapsed = time.perf_counter() - start
                raw = (work / "report.json").read_bytes()
                report = json.loads(raw)
                assert len(report["ir_source_units"]) == count
                assert len(report["findings"]) == 2
                locations = sorted(
                    (f["location"]["file_path"], f["location"]["line_start"], f["message"])
                    for f in report["findings"]
                )
                if full_findings is None:
                    full_findings = locations
                assert locations == full_findings
                if reference is None:
                    reference = raw
                assert raw == reference, "deterministic output changed"
                if mode != "cached" or iteration:
                    timings.append(elapsed)
                    memory.append(float(peak))
            measurement = {
                "scope": scope,
                "mode": mode,
                "seconds": round(statistics.median(timings), 6),
                "peak_mib": round(max(memory), 3),
                "iterations": len(timings),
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
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "fixture": {
            "files": 100,
            "functions": sum(
                path.read_text(encoding="utf-8").count("def ") for path in repo.glob("*.py")
            ),
            "changed_files": 1,
            "dependent_files": 2,
        },
        "measurements": measurements,
    }


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        child()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--output", type=Path, help="Write measurements to a JSON file")
        output = parser.parse_args().output
        with tempfile.TemporaryDirectory() as temp:
            report = measure(Path(temp))
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
