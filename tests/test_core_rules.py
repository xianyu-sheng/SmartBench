"""
Tests for the unified diagnostic framework rules.
"""

import tempfile
from pathlib import Path

import pytest

from smartbench.core.rules.base import (
    DiagnosticRule,
    Finding,
    Location,
    RuleRegistry,
    Severity,
)
from smartbench.core.rules.common import (
    NullDereferenceRule,
    ResourceLeakRule,
    register_builtin_rules,
)
from smartbench.core.rules.quality import (
    ExceptionTooBroadRule,
    InsecureRandomRule,
    SqlInjectionRule,
    TodoFixmeRule,
    UnusedImportRule,
)
from smartbench.core.rules.security import (
    CommandInjectionRule,
    HardcodedSecretRule,
    PathTraversalRule,
)
from smartbench.graph.schema import CodeGraph, CodeNode, NodeType


class TestSeverity:
    def test_ordering(self):
        assert Severity.INFO < Severity.WARNING
        assert Severity.WARNING < Severity.ERROR

    def test_values(self):
        assert Severity.ERROR.value == "error"
        assert Severity.WARNING.value == "warning"
        assert Severity.INFO.value == "info"


class TestLocation:
    def test_simple_location(self):
        loc = Location(file_path="main.py", line_start=10)
        assert loc.file_path == "main.py"
        assert loc.line_start == 10
        assert loc.line_end == 10

    def test_full_location(self):
        loc = Location(
            file_path="main.py",
            line_start=10,
            line_end=20,
            column_start=5,
            column_end=15,
        )
        assert loc.line_end == 20
        assert loc.column_start == 5

    def test_to_dict_roundtrip(self):
        loc = Location(
            file_path="main.py",
            line_start=10,
            line_end=20,
            column_start=5,
            column_end=15,
        )
        d = loc.to_dict()
        loc2 = Location.from_dict(d)
        assert loc2.file_path == loc.file_path
        assert loc2.line_start == loc.line_start


class TestFinding:
    def test_simple_finding(self):
        finding = Finding(
            rule_id="test_rule",
            rule_name="Test Rule",
            severity=Severity.WARNING,
            location=Location(file_path="main.py", line_start=10),
            message="Test message",
        )
        assert finding.rule_id == "test_rule"
        assert finding.severity == Severity.WARNING

    def test_to_dict_roundtrip(self):
        finding = Finding(
            rule_id="test_rule",
            rule_name="Test Rule",
            severity=Severity.ERROR,
            location=Location(file_path="main.py", line_start=10),
            message="Test message",
            confidence=0.9,
            metadata={"key": "value"},
        )
        d = finding.to_dict()
        finding2 = Finding.from_dict(d)
        assert finding2.rule_id == finding.rule_id
        assert finding2.message == finding.message


class TestRuleRegistry:
    def test_register_and_retrieve(self):
        class TestRule(DiagnosticRule):
            @property
            def rule_id(self) -> str:
                return "test_rule"

            @property
            def rule_name(self) -> str:
                return "Test Rule"

            def analyze(self, ir):
                return []

        registry = RuleRegistry()
        registry.register(TestRule())

        assert registry.get_rule("test_rule") is not None
        assert "test_rule" in registry.list_rule_ids()

    def test_register_duplicate_fails(self):
        class TestRule(DiagnosticRule):
            @property
            def rule_id(self) -> str:
                return "test_rule"

            @property
            def rule_name(self) -> str:
                return "Test Rule"

            def analyze(self, ir):
                return []

        registry = RuleRegistry()
        registry.register(TestRule())

        with pytest.raises(ValueError):
            registry.register(TestRule())

    def test_get_rules_for_language(self):
        class PythonOnlyRule(DiagnosticRule):
            @property
            def rule_id(self) -> str:
                return "py_rule"

            @property
            def rule_name(self) -> str:
                return "Python Rule"

            @property
            def supported_languages(self):
                return {"python"}

            def analyze(self, ir):
                return []

        class AllLangsRule(DiagnosticRule):
            @property
            def rule_id(self) -> str:
                return "all_rule"

            @property
            def rule_name(self) -> str:
                return "All Rule"

            def analyze(self, ir):
                return []

        registry = RuleRegistry()
        registry.register(PythonOnlyRule())
        registry.register(AllLangsRule())

        python_rules = registry.get_rules_for_language("python")
        assert len(python_rules) == 2

        go_rules = registry.get_rules_for_language("go")
        assert len(go_rules) == 1


class TestBuiltinRules:
    def test_register_builtin_rules(self):
        registry = RuleRegistry()
        register_builtin_rules(registry)

        assert registry.get_rule("null_dereference") is not None
        assert registry.get_rule("resource_leak") is not None

    def test_null_dereference_rule_metadata(self):
        rule = NullDereferenceRule()
        assert rule.rule_id == "null_dereference"
        assert rule.severity == Severity.ERROR
        assert rule.requires_llm is False

    def test_resource_leak_rule_metadata(self):
        rule = ResourceLeakRule()
        assert rule.rule_id == "resource_leak"
        assert rule.severity == Severity.WARNING

    def test_resource_leak_skips_try_finally_cleanup(self):
        source = (
            "def read(path):\n"
            "    handle = open(path)\n"
            "    try:\n"
            "        return handle.read()\n"
            "    finally:\n"
            "        handle.close()\n"
        )
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.py", "python")
        assert findings == []

    def test_resource_leak_skips_go_defer_cleanup(self):
        source = (
            "f, err := os.Open(path)\n"
            "if err != nil {\n"
            "    return nil, err\n"
            "}\n"
            "defer f.Close()\n"
        )
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.go", "go")
        assert findings == []

    def test_resource_leak_skips_go_ownership_transfer(self):
        source = (
            "f, err := os.Open(path)\n"
            "if err != nil {\n"
            "    return nil, err\n"
            "}\n"
            "return f, nil\n"
        )
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.go", "go")
        assert findings == []

    def test_resource_leak_still_flags_unclosed_open(self):
        source = "handle = open(path)\nreturn handle.read()\n"
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.py", "python")
        assert len(findings) == 1

    def test_resource_leak_confidence_meets_default_threshold(self):
        from smartbench.core import UnifiedDiagnosticConfig

        rule = ResourceLeakRule()
        assert rule.default_confidence is not None
        assert rule.default_confidence >= UnifiedDiagnosticConfig().min_confidence
        findings = rule._find_leak_patterns(
            "handle = open(path)\n", "main.py", "python"
        )
        assert findings[0].confidence == rule.default_confidence

    def test_resource_leak_flags_go_unclosed_open(self):
        source = (
            "f, err := os.Open(path)\n"
            "if err != nil {\n"
            "    log.Fatal(err)\n"
            "}\n"
            "data, _ := io.ReadAll(f)\n"
        )
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.go", "go")
        assert len(findings) == 1

    def test_resource_leak_go_defer_of_other_handle_does_not_suppress(self):
        # The old line-anchored (?!.*defer.*Close) lookahead suppressed any
        # line mentioning defer+Close, even for a different handle (issue #26).
        source = "f, err := os.Open(path); defer other.Close()\n"
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.go", "go")
        assert len(findings) == 1

    def test_resource_leak_go_same_line_defer_still_suppressed(self):
        source = "f, err := os.Open(path); defer f.Close()\n"
        findings = ResourceLeakRule()._find_leak_patterns(source, "main.go", "go")
        assert findings == []


class TestSecurityRules:
    def test_command_injection_metadata(self):
        rule = CommandInjectionRule()
        assert rule.rule_id == "command_injection"
        assert rule.severity == Severity.ERROR

    def test_path_traversal_metadata(self):
        rule = PathTraversalRule()
        assert rule.rule_id == "path_traversal"
        assert rule.severity == Severity.ERROR

    def test_hardcoded_secret_metadata(self):
        rule = HardcodedSecretRule()
        assert rule.rule_id == "hardcoded_secret"
        assert rule.severity == Severity.WARNING

    def test_legacy_path_rule_ignores_relative_import(self):
        findings = PathTraversalRule()._find_path_patterns(
            'import { readFile } from "../../../files";',
            "src/index.ts",
            "typescript",
        )
        assert findings == []

    def test_legacy_path_rule_keeps_suspicious_file_operation(self):
        findings = PathTraversalRule()._find_path_patterns(
            "fs.readFile(`../${req.query.path}`);",
            "src/index.ts",
            "typescript",
        )
        assert len(findings) == 1
        assert findings[0].confidence == 0.7

    def test_test_placeholder_secret_has_low_confidence(self):
        findings = HardcodedSecretRule()._find_secret_patterns(
            'access_token = "test-access-token"',
            "tests/test_auth.py",
        )
        assert len(findings) == 1
        assert findings[0].confidence == 0.2

    def test_null_dereference_finds_patterns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = Path(tmpdir) / "test.py"
            test_file.write_text("""
def bad_func():
    x = None
    print(x.foo)
    None.bar()
""")

            graph = CodeGraph(meta={"project_path": tmpdir})
            rule = NullDereferenceRule()

            # Create a dummy node to trigger file reading
            node = CodeNode(
                id="test",
                node_type=NodeType.FUNCTION,
                name="test",
                file_path=str(test_file.relative_to(tmpdir)),
                language="python",
            )
            graph.add_node(node)

            findings = rule.analyze(graph)
            assert isinstance(findings, list)


class TestQualityRules:
    def test_todo_fixme_metadata(self):
        rule = TodoFixmeRule()
        assert rule.rule_id == "todo_fixme"
        assert rule.severity == Severity.INFO

    def test_todo_comment_is_not_reported_twice(self):
        findings = TodoFixmeRule()._find_comments("// TODO: remove duplication", "app.ts")
        assert len(findings) == 1
        assert findings[0].severity == Severity.INFO

    def test_unused_import_metadata(self):
        rule = UnusedImportRule()
        assert rule.rule_id == "unused_import"
        assert rule.severity == Severity.INFO

    def test_unused_import_checks_bound_names_and_ignores_future(self):
        source = """from __future__ import annotations
import typing as t
import decimal
from pathlib import Path as P
from collections import (
    Counter as c,
)
def identity(value: t.Any) -> P:
    return P(value)
"""
        findings = UnusedImportRule()._find_unused_imports(source, "sample.py")
        assert [(f.location.line_start, f.message, f.confidence) for f in findings] == [
            (3, "Import 'decimal' appears to be unused", 0.6),
            (6, "Import 'c' appears to be unused", 0.6),
        ]

    def test_unused_import_preserves_exports_and_forward_references(self):
        source = """from pathlib import Path as Path
import typing as t
import os.path
from .helpers import helper
__all__ = ["helper"]
value: "t.Any" = os.path.curdir
"""
        rule = UnusedImportRule()
        assert rule._find_unused_imports(source, "app.py") == []
        assert rule._find_unused_imports("import os\n(", "broken.py") == []

    def test_broad_exception_metadata(self):
        rule = ExceptionTooBroadRule()
        assert rule.rule_id == "broad_exception"
        assert rule.severity == Severity.WARNING

    def test_insecure_random_metadata(self):
        rule = InsecureRandomRule()
        assert rule.rule_id == "insecure_random"
        assert rule.severity == Severity.WARNING

    def test_sql_injection_metadata(self):
        rule = SqlInjectionRule()
        assert rule.rule_id == "sql_injection"
        assert rule.severity == Severity.ERROR
        assert rule.enabled_by_default is False

    def test_all_rules_registered(self):
        registry = RuleRegistry()
        register_builtin_rules(registry)

        # Check that we have a good number of rules now
        rule_ids = registry.list_rule_ids()
        assert len(rule_ids) >= 5
        assert "null_dereference" in rule_ids
        assert "resource_leak" in rule_ids
        assert "command_injection" not in rule_ids
        assert "path_traversal" not in rule_ids
        assert "security_data_flow" in rule_ids
        assert "todo_fixme" in rule_ids
