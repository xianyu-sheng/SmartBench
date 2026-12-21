"""
Code quality diagnostic rules (language-agnostic).
"""

import ast
import re
from typing import Dict, List, Tuple

from smartbench.core.rules.base import (
    AnalysisMethod,
    DiagnosticRule,
    Finding,
    Location,
    Severity,
)
from smartbench.graph.schema import CodeGraph


class TodoFixmeRule(DiagnosticRule):
    """Detects TODO/FIXME comments that need attention."""

    analysis_method = AnalysisMethod.HEURISTIC

    @property
    def rule_id(self) -> str:
        return "todo_fixme"

    @property
    def rule_name(self) -> str:
        return "TODO/FIXME Comment"

    @property
    def severity(self) -> Severity:
        return Severity.INFO

    @property
    def description(self) -> str:
        return "Detects TODO and FIXME comments"

    def analyze(self, ir: CodeGraph) -> List[Finding]:
        findings: List[Finding] = []

        # Collect source files using our helper method
        source_files = self._collect_source_files(ir)

        for file_path, language in source_files:
            source = self._read_source(ir, file_path)
            if source:
                patterns = self._find_comments(source, file_path)
                findings.extend(patterns)

        return findings

    def _find_comments(self, source: str, file_path: str) -> List[Finding]:
        findings: List[Finding] = []

        comment_patterns = [
            (
                r"(?://|#|/\*|<!--)\s*(FIXME|XXX|HACK|BUG):?\s*(.*)",
                Severity.WARNING,
                "FIXME/BUG comment",
            ),
            (r"(?://|#|/\*|<!--)\s*(TODO):?\s*(.*)", Severity.INFO, "TODO comment"),
        ]

        for pattern, severity, base_message in comment_patterns:
            for match in re.finditer(pattern, source):
                line_no = source[: match.start()].count("\n") + 1
                todo_type = match.group(1)
                message = match.group(2).strip() if match.group(2) else ""

                finding = Finding(
                    rule_id=self.rule_id,
                    rule_name=self.rule_name,
                    severity=severity,
                    location=Location(
                        file_path=file_path,
                        line_start=line_no,
                        line_end=line_no,
                    ),
                    message=f"{todo_type}: {message}" if message else todo_type,
                    confidence=1.0,
                )
                findings.append(finding)

        return findings


class UnusedImportRule(DiagnosticRule):
    """Detects potentially unused imports."""

    analysis_method = AnalysisMethod.HEURISTIC
    # Below the default min_confidence (0.7): the engine warns at startup
    # instead of letting this rule die silently (issue #26).
    default_confidence = 0.6

    @property
    def rule_id(self) -> str:
        return "unused_import"

    @property
    def rule_name(self) -> str:
        return "Potentially Unused Import"

    @property
    def severity(self) -> Severity:
        return Severity.INFO

    @property
    def description(self) -> str:
        return "Detects potentially unused imports"

    def analyze(self, ir: CodeGraph) -> List[Finding]:
        findings: List[Finding] = []

        # Use the helper method to collect source files
        source_files = self._collect_source_files(ir)

        for file_path, language in source_files:
            source = self._read_source(ir, file_path)
            if source:
                patterns = self._find_unused_imports(source, file_path)
                findings.extend(patterns)

        return findings

    def _find_unused_imports(self, source: str, file_path: str) -> List[Finding]:
        if not file_path.endswith(".py"):
            return []
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            return []

        # File-level heuristic. Count reads of the local binding, including
        # possible forward references and __all__ entries in string literals.
        used: set[str] = set()
        imports: list[tuple[int, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                used.add(node.id)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                used.update(re.findall(r"\w+", node.value))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.ImportFrom) and node.module == "__future__" and not node.level:
                    continue
                for alias in node.names:
                    if alias.name == "*" or alias.asname == alias.name:
                        continue  # Wildcard or explicit re-export.
                    name = alias.asname or alias.name.split(".")[0]
                    imports.append((alias.lineno, name))

        return [
            Finding(
                rule_id=self.rule_id,
                rule_name=self.rule_name,
                severity=self.severity,
                location=Location(file_path=file_path, line_start=line, line_end=line),
                message=f"Import '{name}' appears to be unused",
                confidence=self.default_confidence,
            )
            for line, name in sorted(imports)
            if name not in used
        ]


class ExceptionTooBroadRule(DiagnosticRule):
    """Detects overly broad exception handling."""

    analysis_method = AnalysisMethod.HEURISTIC

    @property
    def rule_id(self) -> str:
        return "broad_exception"

    @property
    def rule_name(self) -> str:
        return "Overly Broad Exception"

    @property
    def severity(self) -> Severity:
        return Severity.WARNING

    @property
    def description(self) -> str:
        return "Detects overly broad exception handling"

    def analyze(self, ir: CodeGraph) -> List[Finding]:
        findings: List[Finding] = []

        # Use the helper method to collect source files
        source_files = self._collect_source_files(ir)

        for file_path, language in source_files:
            source = self._read_source(ir, file_path)
            if not source:
                continue

            patterns = self._find_broad_exceptions(source, file_path, language)
            findings.extend(patterns)

        return findings

    def _find_broad_exceptions(self, source: str, file_path: str, language: str) -> List[Finding]:
        findings: List[Finding] = []

        patterns: Dict[str, List[Tuple[str, str]]] = {
            "python": [
                (
                    r"except\s*:\s*(?:#|$|//)",
                    "Bare 'except:' catches all exceptions",
                ),
                (
                    r"except\s+(?:Exception|BaseException)\s*[:,)]",
                    "Catching too broad exception type",
                ),
            ],
            "java": [
                (
                    r"catch\s*\(\s*(?:Exception|Throwable)\s+\w+\s*\)",
                    "Catching too broad exception type",
                ),
            ],
            "go": [
                (
                    r"recover\s*\(\)",
                    "Using recover() without type assertion",
                ),
            ],
        }

        lang_patterns = patterns.get(language, [])
        for pattern, message in lang_patterns:
            for match in re.finditer(pattern, source):
                line_no = source[: match.start()].count("\n") + 1
                finding = Finding(
                    rule_id=self.rule_id,
                    rule_name=self.rule_name,
                    severity=self.severity,
                    location=Location(
                        file_path=file_path,
                        line_start=line_no,
                        line_end=line_no,
                    ),
                    message=message,
                    confidence=0.7,
                )
                findings.append(finding)

        return findings


class InsecureRandomRule(DiagnosticRule):
    """Detects use of insecure random number generators."""

    analysis_method = AnalysisMethod.HEURISTIC

    @property
    def rule_id(self) -> str:
        return "insecure_random"

    @property
    def rule_name(self) -> str:
        return "Insecure Random Number Generator"

    @property
    def severity(self) -> Severity:
        return Severity.WARNING

    @property
    def description(self) -> str:
        return "Detects use of insecure random number generators for security purposes"

    def analyze(self, ir: CodeGraph) -> List[Finding]:
        findings: List[Finding] = []

        # Use the helper method to collect source files
        source_files = self._collect_source_files(ir)

        for file_path, language in source_files:
            source = self._read_source(ir, file_path)
            if not source:
                continue

            patterns = self._find_insecure_random(source, file_path, language)
            findings.extend(patterns)

        return findings

    def _find_insecure_random(self, source: str, file_path: str, language: str) -> List[Finding]:
        findings: List[Finding] = []

        patterns: Dict[str, List[Tuple[str, str]]] = {
            "python": [
                (
                    r"(?:random\.random|random\.randint|random\.randrange|random\.choice|random\.shuffle)\s*\(",
                    "Using insecure random module - use secrets module for security-sensitive operations",
                ),
            ],
            "java": [
                (
                    r"new\s+Random\s*\(",
                    "Using insecure Random class - use SecureRandom for security-sensitive operations",
                ),
            ],
            "go": [
                (
                    r"math/rand\.(?:Intn|Int|Int31|Int63|Float32|Float64|Shuffle|Read)",
                    "Using insecure math/rand - use crypto/rand for security-sensitive operations",
                ),
            ],
        }

        lang_patterns = patterns.get(language, [])
        for pattern, message in lang_patterns:
            for match in re.finditer(pattern, source):
                line_no = source[: match.start()].count("\n") + 1
                finding = Finding(
                    rule_id=self.rule_id,
                    rule_name=self.rule_name,
                    severity=self.severity,
                    location=Location(
                        file_path=file_path,
                        line_start=line_no,
                        line_end=line_no,
                    ),
                    message=message,
                    confidence=0.7,
                )
                findings.append(finding)

        return findings


class SqlInjectionRule(DiagnosticRule):
    """Detects potential SQL injection vulnerabilities."""

    analysis_method = AnalysisMethod.HEURISTIC

    # Structural regex matching cannot prove that interpolated values are
    # attacker-controlled. Keep the heuristic available for explicit audits,
    # but prefer the AST data-flow rule in default scans.
    enabled_by_default: bool = False

    @property
    def rule_id(self) -> str:
        return "sql_injection"

    @property
    def rule_name(self) -> str:
        return "Potential SQL Injection"

    @property
    def severity(self) -> Severity:
        return Severity.ERROR

    @property
    def description(self) -> str:
        return "Detects potential SQL injection vulnerabilities"

    def analyze(self, ir: CodeGraph) -> List[Finding]:
        findings: List[Finding] = []

        # Use the helper method to collect source files
        source_files = self._collect_source_files(ir)

        for file_path, language in source_files:
            source = self._read_source(ir, file_path)
            if not source:
                continue

            patterns = self._find_sql_patterns(source, file_path, language)
            findings.extend(patterns)

        return findings

    def _find_sql_patterns(self, source: str, file_path: str, language: str) -> List[Finding]:
        findings: List[Finding] = []

        patterns: Dict[str, List[Tuple[str, str]]] = {
            "python": [
                (
                    r"(?:execute|query|run)\s*\(\s*f[\"'].*(?:\+|%s|%d|format)",
                    "Potential SQL injection with formatted string",
                ),
                (
                    r"(?:execute|query|run)\s*\(\s*[\"'].*\".*\s*\+",
                    "Potential SQL injection with string concatenation",
                ),
            ],
            "javascript": [
                (
                    r"(?:query|execute|all|run)\s*\(\s*[`\"'].*\$\{[^}]*\}",
                    "Potential SQL injection with template literal",
                ),
                (
                    r"(?:query|execute|all|run)\s*\(\s*[^)]*\s*\+",
                    "Potential SQL injection with string concatenation",
                ),
            ],
            "typescript": [
                (
                    r"(?:query|execute|all|run)\s*\(\s*[`\"'].*\$\{[^}]*\}",
                    "Potential SQL injection with template literal",
                ),
                (
                    r"(?:query|execute|all|run)\s*\(\s*[^)]*\s*\+",
                    "Potential SQL injection with string concatenation",
                ),
            ],
            "go": [
                (
                    r"Query(?:Context|Row|RowContext)?\s*\(\s*[^,]+\+",
                    "Potential SQL injection with string concatenation",
                ),
                (
                    r"Exec(?:Context)?\s*\(\s*[^,]+\+",
                    "Potential SQL injection with string concatenation",
                ),
            ],
        }

        lang_patterns = patterns.get(language, [])
        for pattern, message in lang_patterns:
            for match in re.finditer(pattern, source):
                line_no = source[: match.start()].count("\n") + 1
                finding = Finding(
                    rule_id=self.rule_id,
                    rule_name=self.rule_name,
                    severity=self.severity,
                    location=Location(
                        file_path=file_path,
                        line_start=line_no,
                        line_end=line_no,
                    ),
                    message=message,
                    confidence=0.75,
                )
                findings.append(finding)

        return findings


def register_quality_rules(registry):
    """Register all quality rules."""
    registry.register(TodoFixmeRule())
    registry.register(UnusedImportRule())
    registry.register(ExceptionTooBroadRule())
    registry.register(InsecureRandomRule())
    registry.register(SqlInjectionRule())
