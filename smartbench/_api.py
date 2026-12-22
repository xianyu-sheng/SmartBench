"""Public analysis API loaded on demand by :mod:`smartbench`."""

from pathlib import Path
from typing import Optional

from smartbench.core import (
    AnalysisSession,
    UnifiedDiagnosticConfig,
    UnifiedDiagnosticEngine,
)


def analyze(
    project_path: Path | str,
    config: Optional[UnifiedDiagnosticConfig] = None,
    *,
    engine: Optional[UnifiedDiagnosticEngine] = None,
) -> AnalysisSession:
    """Analyze a repository with the shared deterministic session."""
    return AnalysisSession.analyze(project_path, config, engine=engine)


__all__ = [
    "AnalysisSession",
    "UnifiedDiagnosticConfig",
    "UnifiedDiagnosticEngine",
    "analyze",
]
