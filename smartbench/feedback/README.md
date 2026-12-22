# Human feedback (`smartbench.feedback/v1`)

SmartBench records human decisions and evaluates ranking offline.
Feedback must **never suppress a finding**.

## Event schema

One event per human decision:

- `schema_version`, `event_id` (deterministic hash), `recorded_at`
- `label`: `actionable`, `false_positive`, `design_trade_off`, `intentional`, `out_of_scope`,
  `theoretical`
- `rule_id`, `language`, project-relative `file_path`, `line_start`
- optional `confidence`, `reason`, `source`
- optional `trajectory_id`, `finding_signature`, `run_id`, and short,
  redacted `evidence_summary`

Use `false_positive` when a reviewer verifies that the reported condition
does not exist. Use `intentional` when the behavior exists by design.
Leave unresolved items pending outside the feedback store. Older readers
that do not recognize the new label skip it.

Identical events collapse on append (same label/rule/file/line/reason/source),
so double-clicking does not distort the priors.

## Storage

Default: `~/.smartbench/feedback/events.jsonl` (override with `--file` or
`SMARTBENCH_FEEDBACK_FILE`). Append-only JSONL; corrupt lines are skipped.
User-side only — nothing is written into the analyzed repository.

## Ranking policy

Priors are aggregated per `(rule_id, language)` with `*` fallbacks and Laplace
smoothing: `(actionable + 1) / (support + 2)`.

- `smartbench feedback rank` sorts findings by the prior (then confidence,
  then original order) and annotates each with `actionable_ratio` / `support` /
  `label_counts`.
- **No finding is dropped.** The policy block reports `suppressed: 0`.
- `smartbench feedback policy` suggests an advisory `min_confidence` for
  priors dominated by rejections (support ≥ 3, ratio < 0.5). Suggestions are
  printed, never applied automatically.

Phase 2 is now available behind explicit flags:

```bash
smartbench quick --project ./repo --feedback
smartbench preflight --input report.json --no-branches --feedback
```

Both are **off by default**, ranking/annotation only: every finding stays in the
output (`suppressed: 0`). Learned policies (phase 3+) remain tracked in #45.

## CLI

```bash
smartbench feedback add \
  --label actionable --rule-id resource_leak --language python \
  --file-path src/main.py --line 10 --confidence 0.6 \
  --finding-signature example-stable-fingerprint \
  --run-id run-123 --evidence-summary "close evidence at src/main.py:12" \
  --reason "confirmed by the maintainer"

smartbench feedback list [--rule-id ...] [--language ...] [--label ...] [--json]
smartbench feedback policy [--json]
smartbench feedback rank --input report.json --output ranked.json [--json]
```

## Offline evaluation

Run this from the repository root to replay the **synthetic** regression case.

```bash
smartbench feedback evaluate --train tests/fixtures/feedback/train.jsonl --holdout tests/fixtures/feedback/holdout.jsonl --k 1
```

In the first run a prior moves the actionable finding to the top. In the
second run both rules are unseen and the order stays unchanged. Both metrics
therefore go from 0.5 to 1.0 at k=1. The [expected report](../../tests/fixtures/feedback/expected.json)
checks reproducibility. These hand-built cases give no estimate of real-world gains.

### Preparing real snapshots

1. Set aside whole runs before tuning. Keep earlier decisions in a private
   training file. For each held-out run, retain every candidate in original
   report order with its original confidence. Have a human label all of them
   independently of the proposed ranking. Reviewing only the top few biases
   the comparison. The evaluator cannot check completeness or authorship.
2. Use `feedback add --file PATH` or export one v1 event per JSONL line.
   Include a rule ID, run ID, stable finding signature, and the same language
   used for ranking. For a normalized trajectory finding, call
   `smartbench.trajectory.finding_signature([finding])` on just that item.
   The trajectory's top-level signature covers the whole list. Check for
   renamed files or moved lines manually, since either can change a signature.
   Keep related decisions together using the trajectory ID. Resolve repeat
   judgments before freezing either file. Keep real snapshots outside Git.
3. Pass both paths explicitly. Evaluation rejects empty files, malformed events,
   repeated event IDs or signatures, and any run, signature, event or nonempty
   trajectory ID shared across splits. Older records lacking these identifiers
   remain readable by the store. Recover missing data from the original report
   before evaluating. No user store, model, network or analysis session is needed.

### Reading the report

The frozen baseline sorts by descending confidence with input order breaking
ties. The comparison reuses `rank_findings` with priors from training only.
Held-out labels are used solely for scoring. A missing or duplicated candidate
invalidates the result.

For each run, only `actionable` earns one point. Precision divides hits by
`min(k, run size)`. Binary NDCG discounts rank i by `1 / log2(i + 1)` starting
at rank 1 and divides by the ideal gain at the same cutoff. Runs with no
positives score zero on both measures. Each run has equal weight. The default
k is 3. Delta is policy minus baseline, computed before rounding.

Archive the JSON output with the SmartBench commit and frozen files. The
report includes counts and SHA-256 digests after CRLF to LF normalization.
It omits individual decisions, evidence text and source paths. Compare runs
using identical digests and k. Reserve a fresh holdout if results inform tuning.
