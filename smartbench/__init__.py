"""
SmartBench — AI-powered universal code diagnosis tool.

Analyzes any codebase with multi-agent debate engine + code graph + pluggable diagnostics.
"""

from importlib import import_module
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from smartbench._api import (
        AnalysisSession,
        UnifiedDiagnosticConfig,
        UnifiedDiagnosticEngine,
        analyze,
    )

try:
    # Single source of truth is pyproject.toml; read it from installed metadata
    # so the version can never drift between the two (issue #3).
    __version__ = _pkg_version("smartbench")
except PackageNotFoundError:  # source tree without an install
    __version__ = "0.0.0.dev0"

__author__ = "xianyu-sheng"


def __getattr__(name: str):
    """Load the analysis engine only when a public API symbol is used."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module("smartbench._api"), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()).union(__all__))


__all__ = [
    "AnalysisSession",
    "UnifiedDiagnosticConfig",
    "UnifiedDiagnosticEngine",
    "__author__",
    "__version__",
    "analyze",
]
