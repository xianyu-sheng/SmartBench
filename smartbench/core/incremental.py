"""Plan an opt-in diff before applying the frontend file budget."""

from __future__ import annotations

import ast
import posixpath
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath

from smartbench.path_safety import read_text_bounded
from smartbench.subprocess_utils import run_bounded

_JS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
_JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\b(?:import|require)\s*\(?\s*)['"](\.[^'"]+)['"]""")


def _git(root: Path, *args: str) -> str:
    result = run_bounded(
        ["git", *args], cwd=str(root), timeout=30, max_stdout_bytes=8 * 1024 * 1024
    )
    if (
        result.returncode
        or " output bytes omitted] ..." in result.stdout
        or "\ufffd" in result.stdout
    ):
        raise ValueError(
            "Cannot resolve Git base or read the complete diff. Check the ref and history."
        )
    return result.stdout


def changed_files(root: Path, base_ref: str) -> set[str]:
    """Compare the working tree to the merge base, keeping both ends of renames."""
    if not base_ref.strip() or base_ref.startswith("-"):
        raise ValueError("Invalid Git base reference")
    base = _git(root, "merge-base", "HEAD", base_ref).strip()
    tracked = _git(root, "diff", "--relative", "--no-renames", "--name-only", "-z", base, "--", ".")
    new = _git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    return {name for name in (tracked + new).split("\0") if name}


def _python_imports(path: PurePosixPath, text: str):
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                parent = path.parts[: -node.level]
                module = ".".join((*parent, module)).strip(".")
            names = [module, *(f"{module}.{item.name}".strip(".") for item in node.names)]
        else:
            continue
        for name in names:
            if name:
                parts = name.split(".")
                for end in range(1, len(parts) + 1):
                    yield "/".join(parts[:end])


def affected_files(root: Path, files: list[Path], changed: set[str]) -> list[Path]:
    """Compute reverse import closure. Deleted files remain dependency targets."""
    if not changed:
        return []
    current = {file.relative_to(root).as_posix(): file for file in files}
    names = set(current) | changed
    python_modules = defaultdict(set)
    js_modules = defaultdict(set)
    packages = set()
    reverse = defaultdict(set)
    for name in names:
        path = PurePosixPath(name)
        if path.suffix == ".py":
            parts = path.parts[:-1] if path.stem == "__init__" else path.with_suffix("").parts
            for i in range(len(parts)):  # Also resolve imports under src/ layouts.
                python_modules["/".join(parts[i:])].add(name)
        elif path.suffix in _JS:
            js_modules[str(path.with_suffix(""))].add(name)
            if path.stem == "index":
                js_modules[str(path.parent)].add(name)
        elif path.suffix == ".go":
            package = ("go", str(path.parent))
            packages.add(str(path.parent))
            reverse[name].add(package)
            reverse[package].add(name)

    affected = set(changed)
    changed_extensions = {PurePosixPath(name).suffix for name in changed}
    for name, file in current.items():
        path = PurePosixPath(name)
        if path.suffix in _JS:
            relevant = bool(changed_extensions & _JS)
        else:
            relevant = path.suffix in changed_extensions
        if not relevant:
            continue
        if path.suffix not in _JS and path.suffix not in {".py", ".go"}:
            affected.add(name)  # Structural-only adapters use a conservative whole-language scope.
            continue
        text = read_text_bounded(file, 2 * 1024 * 1024)
        if text is None:
            raise ValueError(f"Cannot read dependency input {name}")
        if path.suffix == ".py":
            try:
                for module in _python_imports(path, text):
                    for target in python_modules.get(module, ()):
                        reverse[target].add(name)
            except (SyntaxError, ValueError, RecursionError):
                affected.add(name)  # Preserve parse diagnostics.
        elif path.suffix in _JS:
            for specifier in _JS_IMPORT.findall(text):
                target = posixpath.normpath(posixpath.join(str(path.parent), specifier))
                if PurePosixPath(target).suffix in _JS:
                    target = posixpath.splitext(target)[0]
                for match in js_modules.get(target, ()):
                    reverse[match].add(name)
        else:
            # Go compiles files in a directory as a package.
            for block in re.findall(r"(?ms)^\s*import\s+(\(.*?\)|[^\n]+)", text):
                for specifier in re.findall(r'["`]([^"`]+)["`]', block):
                    parts = specifier.split("/")
                    for i in range(len(parts)):
                        target = "/".join(parts[i:])
                        if target in packages:
                            reverse["go", target].add(name)

    pending = list(affected)
    while pending:
        for dependent in reverse.get(pending.pop(), ()):
            if dependent not in affected:
                affected.add(dependent)
                pending.append(dependent)
    return [file for name, file in sorted(current.items()) if name in affected]
