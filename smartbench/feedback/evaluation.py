"""Compare ranking with and without feedback on disjoint, frozen JSONL files."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from math import log2
from pathlib import Path
from statistics import fmean
from typing import Any, cast

from smartbench.feedback.policy import ACTIONABLE, RANK_SCHEMA_VERSION, rank_findings
from smartbench.feedback.schema import FeedbackEvent, validate_event


def _parse(line: bytes, split: str) -> FeedbackEvent:
    try:
        raw = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid JSON") from exc
    if not isinstance(raw, dict):
        raise ValueError("expected an event object")
    for key in ("event_id", "recorded_at", "run_id", "finding_signature", "rule_id"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"{key} is required")
    for key in ("trajectory_id", "language", "file_path"):
        if not isinstance(raw.get(key, ""), str):
            raise ValueError(f"{key} must be a string")
    confidence = raw.get("confidence")
    if split == "holdout" or confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, (float, int)):
            raise ValueError("confidence must be a number")
        if not 0 <= confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
    if "line_start" in raw and type(raw["line_start"]) is not int:
        raise ValueError("line_start must be an integer")
    errors = validate_event(raw)
    if errors:
        raise ValueError(errors[0])
    event = FeedbackEvent.from_dict(raw)
    if event is None:
        raise ValueError("invalid feedback event")
    return event


def _snapshot(path: Path, split: str) -> tuple[list[FeedbackEvent], dict[str, Any]]:
    # Never skip a bad row or read the mutable user store implicitly.
    data = path.read_bytes().replace(b"\r\n", b"\n")
    events = []
    seen: dict[str, set[str]] = defaultdict(set)
    for number, line in enumerate(data.split(b"\n"), 1):
        if not line.strip():
            continue
        try:
            event = _parse(line, split)
            for key in ("event_id", "finding_signature"):
                value = getattr(event, key)
                if value in seen[key]:
                    raise ValueError(f"duplicate {key}")
                seen[key].add(value)
        except ValueError as exc:
            raise ValueError(f"{split} line {number}: {exc}") from exc
        events.append(event)
    if not events:
        raise ValueError(f"{split} is empty")
    return events, {
        "sha256_lf": hashlib.sha256(data).hexdigest(),
        "events": len(events),
        "runs": len({event.run_id for event in events}),
        "actionable": sum(event.label == ACTIONABLE for event in events),
    }


def _metrics(order: list[int], relevant: set[int], k: int) -> dict[str, float]:
    top = order[:k]
    hits = [index in relevant for index in top]
    dcg = sum(hit / log2(i + 2) for i, hit in enumerate(hits))
    ideal = sum(1 / log2(i + 2) for i in range(min(k, len(relevant))))
    return {"precision_at_k": sum(hits) / len(top), "ndcg_at_k": dcg / ideal if ideal else 0.0}


def evaluate(train: Path, holdout: Path, k: int = 3) -> dict[str, Any]:
    """Macro-average across runs. Only the training split supplies priors."""
    if k < 1:
        raise ValueError("k must be positive")
    history, train_info = _snapshot(train, "train")
    cases, holdout_info = _snapshot(holdout, "holdout")
    for key in ("event_id", "run_id", "finding_signature", "trajectory_id"):
        used = {getattr(row, key) for row in history} - {""}
        if any(getattr(row, key) in used for row in cases):
            raise ValueError(f"train and holdout overlap on {key}")

    runs: dict[str, list[FeedbackEvent]] = defaultdict(list)
    for case in cases:
        runs[case.run_id].append(case)
    baseline, policy = [], []
    for rows in runs.values():
        # Project only scoring features. Keep labels and evidence out of ranking.
        findings = [
            {
                "index": i,
                "rule_id": row.rule_id,
                "language": row.language,
                "file_path": row.file_path,
                "confidence": row.confidence,
            }
            for i, row in enumerate(rows)
        ]
        reference = sorted(range(len(rows)), key=lambda i: -(rows[i].confidence or 0.0))
        ranked = cast(list[dict[str, Any]], rank_findings(findings, history)["findings"])
        order = [item["index"] for item in ranked]
        if sorted(order) != list(range(len(rows))):
            raise ValueError("ranking must preserve every finding exactly once")
        relevant = {i for i, row in enumerate(rows) if row.label == ACTIONABLE}
        baseline.append(_metrics(reference, relevant, k))
        policy.append(_metrics(order, relevant, k))

    result: dict[str, Any] = {
        "schema_version": "smartbench.feedback.evaluation/v1",
        "baseline_version": "confidence-desc-stable/v1",
        "policy_version": RANK_SCHEMA_VERSION,
        "k": k,
        "train": train_info,
        "holdout": holdout_info,
        "baseline": {},
        "policy": {},
        "delta": {},
    }
    for metric in baseline[0]:
        before = fmean(run[metric] for run in baseline)
        after = fmean(run[metric] for run in policy)
        result["baseline"][metric] = round(before, 6)
        result["policy"][metric] = round(after, 6)
        result["delta"][metric] = round(after - before, 6)
    return result
