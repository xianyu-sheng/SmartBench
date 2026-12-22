"""Offline ranking evaluation uses explicit, disjoint snapshots only."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from smartbench.cli.main import app
from smartbench.feedback import make_event

FIXTURE = Path(__file__).parent / "fixtures" / "feedback"


def _row(run, signature, rule="r", label="actionable", confidence=0.5):
    return make_event(
        rule_id=rule,
        language="go",
        run_id=run,
        finding_signature=signature,
        label=label,
        confidence=confidence,
        reason="private decision",
        trajectory_id="trajectory-" + signature,
        recorded_at="2026-01-01T00:00:00Z",
    ).to_dict()


def _write(path, *rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _run(train, holdout, k):
    return CliRunner().invoke(
        app,
        [
            "feedback",
            "evaluate",
            "--train",
            str(train),
            "--holdout",
            str(holdout),
            "--k",
            str(k),
        ],
    )


def test_macro_metrics_short_runs_and_no_positives(tmp_path, monkeypatch):
    train = _write(tmp_path / "train", _row("old", "one"))
    holdout = _write(
        tmp_path / "holdout",
        _row("a", "two", "other", "intentional", 0.9),
        _row("a", "three"),
        _row("b", "four", "other"),
        _row("c", "five", "r", "theoretical"),
    )
    monkeypatch.setenv("SMARTBENCH_FEEDBACK_FILE", str(holdout))
    before = train.read_bytes(), holdout.read_bytes()
    result = _run(train, holdout, 2)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["holdout"]["runs"] == 3
    assert report["holdout"]["actionable"] == 2
    assert report["baseline"]["precision_at_k"] == 0.5
    assert report["baseline"]["ndcg_at_k"] == pytest.approx(0.543643, abs=1e-6)
    assert report["policy"]["ndcg_at_k"] == pytest.approx(2 / 3)
    assert report["delta"]["precision_at_k"] == 0
    assert "private decision" not in result.output
    assert (train.read_bytes(), holdout.read_bytes()) == before


def test_ndcg_uses_all_positives_in_the_ideal_order(tmp_path):
    train = _write(tmp_path / "train", _row("old", "one"))
    holdout = _write(
        tmp_path / "holdout",
        _row("a", "two", "other", "theoretical", 0.9),
        _row("a", "three"),
        _row("a", "four"),
    )
    result = _run(train, holdout, 2)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["baseline"]["ndcg_at_k"] == pytest.approx(0.386853)
    assert report["policy"]["ndcg_at_k"] == 1.0


def test_ties_keep_input_order_and_can_regress(tmp_path):
    train = _write(tmp_path / "train", _row("old", "one"))
    holdout = _write(
        tmp_path / "holdout", _row("new", "two", "other"), _row("new", "three", "r", "intentional")
    )
    result = _run(train, holdout, 1)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["delta"] == {"precision_at_k": -1, "ndcg_at_k": -1}


@pytest.mark.parametrize(
    "field,value",
    [
        ("run_id", "old"),
        ("finding_signature", "one"),
        ("trajectory_id", "trajectory-one"),
        ("event_id", _row("old", "one")["event_id"]),
        ("run_id", None),
        ("finding_signature", " "),
        ("confidence", None),
        ("confidence", True),
        ("confidence", 1.5),
        ("label", "unknown"),
        ("rule_id", ""),
    ],
)
def test_reject_leakage_and_invalid_events(tmp_path, field, value):
    train = _write(tmp_path / "train", _row("old", "one"))
    holdout = _write(tmp_path / "holdout", {**_row("new", "two"), field: value})
    result = _run(train, holdout, 1)
    assert result.exit_code == 2
    assert field in result.output
    assert "private decision" not in result.output


@pytest.mark.parametrize("problem", ["empty", "corrupt", "duplicate", "zero_k"])
def test_never_score_partial_snapshots(tmp_path, problem):
    row = _row("old", "one")
    train = _write(tmp_path / "train", row)
    holdout = _write(tmp_path / "holdout", _row("new", "two"))
    if problem == "empty":
        train.write_bytes(b"")
    elif problem == "corrupt":
        train.write_bytes(train.read_bytes() + b"{")
    elif problem == "duplicate":
        _write(train, row, row)
    result = _run(train, holdout, 0 if problem == "zero_k" else 1)
    assert result.exit_code == 2
    assert "precision_at_k" not in result.output


def test_only_training_labels_reach_ranker_and_suppression_fails(tmp_path, monkeypatch):
    from smartbench.feedback import evaluation

    train = _write(tmp_path / "train", _row("old", "one"))
    holdout = _write(tmp_path / "holdout", _row("new", "two"))

    def broken_ranker(findings, history):
        assert [row.run_id for row in history] == ["old"]
        assert findings == [
            {"index": 0, "rule_id": "r", "file_path": "", "language": "go", "confidence": 0.5}
        ]
        return {"findings": []}

    monkeypatch.setattr(evaluation, "rank_findings", broken_ranker)
    with pytest.raises(ValueError, match="preserve every finding"):
        evaluation.evaluate(train, holdout)


def test_frozen_synthetic_report():
    result = _run(FIXTURE / "train.jsonl", FIXTURE / "holdout.jsonl", 1)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == json.loads(
        (FIXTURE / "expected.json").read_text(encoding="utf-8")
    )
