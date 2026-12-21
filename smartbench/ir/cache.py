"""Optional local cache of file-local lowering, before linking or type evidence."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from importlib import metadata
from pathlib import Path

from smartbench.ir import (
    CONTRACT_SCHEMA_VERSION,
    EvidenceRef,
    FactKind,
    OperationEdge,
    OperationEdgeKind,
    OperationKind,
    SemanticFact,
    SemanticIR,
    SemanticOperation,
)
from smartbench.path_safety import read_bytes_bounded

_MAX_ENTRY = 32 * 1024 * 1024
_ACTIVE: ContextVar[Path | None] = ContextVar("smartbench_ir_cache", default=None)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "absent"


@contextmanager
def lowering_cache(root: Path, enabled: bool):
    """Scope caching to this analysis without mutating shared adapter instances."""
    directory = None
    if enabled:
        from smartbench import __version__

        packages = (
            "tree-sitter",
            "tree-sitter-python",
            "tree-sitter-go",
            "tree-sitter-javascript",
            "tree-sitter-typescript",
        )
        namespace = (
            "lowering-v1",
            __version__,
            CONTRACT_SCHEMA_VERSION,
            sys.version,
            str(root.resolve()),
            *map(_version, packages),
        )
        base = Path(os.environ.get("SMARTBENCH_CACHE_DIR") or Path.home() / ".cache/smartbench")
        directory = base / "ir" / _digest(json.dumps(namespace).encode())
    token = _ACTIVE.set(directory)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def _restore(record: dict, result_type):
    result = result_type()
    for op in record["operations"]:
        op["kind"] = OperationKind(op["kind"])
        op["location"] = EvidenceRef(**op["location"])
        op["operands"] = tuple(op["operands"])
        result.operations.append(SemanticOperation(**op))
    for edge in record["edges"]:
        edge["kind"] = OperationEdgeKind(edge["kind"])
        result.edges.append(OperationEdge(**edge))
    for fact in record["facts"]:
        fact.pop("fact_id")
        fact["predicate"] = FactKind(fact["predicate"])
        fact["evidence"] = tuple(EvidenceRef(**ref) for ref in fact["evidence"])
        result.facts.append(SemanticFact(**fact))
    result.files_analyzed = 1
    return result


def _load(path: Path, key: str, result_type):
    try:
        # On Windows reading with a 32 MiB limit can allocate the whole
        # buffer even when a serialized source unit occupies just a few KiB.
        data = read_bytes_bounded(path, min(path.stat().st_size, _MAX_ENTRY))
        if data:
            header, payload = data.split(b"\n", 1)
            payload = payload.removesuffix(b"}")
            if header == b'{"checksum":"' + _digest(payload).encode() + b'","data":':
                record = json.loads(payload)
                if record["key"] == key:
                    return _restore(record, result_type)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return None


def _save(path: Path, key: str, result) -> None:
    temp = None
    try:
        payload = json.dumps(
            {
                "key": key,
                "operations": [op.to_dict() for op in result.operations],
                "edges": [edge.to_dict() for edge in result.edges],
                "facts": [fact.to_dict() for fact in result.facts],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        if len(payload) + 100 > _MAX_ENTRY:
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(b'{"checksum":"' + _digest(payload).encode() + b'","data":\n')
            stream.write(payload)
            stream.write(b"}")
        temp.replace(path)
    except (OSError, TypeError, ValueError, RecursionError):
        # A read-only or full cache must never suppress analysis.
        if temp:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def lower_project(ir: SemanticIR, lower, result_type):
    """Reuse only successful single-file results, in frontend traversal order."""
    directory = _ACTIVE.get()
    if directory is None or not ir.source_units:
        return lower(ir)
    from smartbench.graph.tree_parser import get_parser

    if any(
        unit.language in {"go", "javascript", "typescript"} and get_parser(unit.language) is None
        for unit in ir.source_units.values()
    ):
        return lower(ir)  # Keep the frontend's normal missing-parser diagnostics.
    # Source checkouts can change the lowerer without a package version bump.
    code = read_bytes_bounded(Path(lower.__code__.co_filename))
    if not code:
        return lower(ir)
    frontend = _digest(code)
    total = result_type()
    for name, unit in sorted(ir.source_units.items()):
        slot = _digest(json.dumps([ir.schema_version, unit.language, name]).encode())
        path = directory / f"{slot}.json"
        mode = "tree-sitter" if get_parser(unit.language) is not None else "fallback"
        key = f"{slot}:{unit.content_hash}:{mode}:{frontend}"
        item = _load(path, key, result_type) if unit.content_hash else None
        if item is None:
            item = lower(replace(ir, source_units={name: unit}))
            if item.files_analyzed == 1 and not item.errors and unit.content_hash:
                _save(path, key, item)
        total.operations.extend(item.operations)
        total.edges.extend(item.edges)
        total.facts.extend(item.facts)
        total.files_analyzed += item.files_analyzed
        total.errors.extend(item.errors)
    return total
