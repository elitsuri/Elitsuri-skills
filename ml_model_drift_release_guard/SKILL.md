---
name: ml-model-drift-release-guard
description: Gate an ML model release offline over a normalized JSON export — recompute feature drift (PSI with documented epsilon smoothing, two-sample KS from bounded samples or CDF points, categorical total-variation and Jensen-Shannon divergence), score-distribution drift with mean/quantile/positive-rate shift, training-serving skew (mean in training-std units, std ratio, missing-value delta, out-of-range/unseen-category rates, feature staleness, schema-hash mismatch), confusion-matrix metrics (accuracy/precision/recall/F1/FPR/FNR), segment floors with minimum segment sizes and worst-segment disparity, baseline regression on absolute+relative deltas, calibration ECE/MCE/Brier from bins plus slope/intercept plausibility, Wilson-interval sample-size honesty, label/temporal/preprocessing leakage and train-test overlap signals, label maturity that blocks premature performance claims, class-balance shift, canary/shadow, rollback, artifact pinning, reproducibility, independent approval and monitoring evidence — never trusting declared aggregates (mismatch is an unwaivable integrity failure), strict schema (unknown fields, present-but-null, booleans-as-numbers, duplicate ids, dangling monitored features, hostile magnitudes, stale/future/empty exports never clean-PASS), hard floors on every threshold the export cannot weaken, audited expiring waivers (Unicode-aware approver folding incl. initials, bounded 2-character diminutives (Al/Alice; Ann/Anna and Chris/Christopher stay distinct) and Cyrillic/Greek homoglyphs, filler reasons rejected) that never yield a clean PASS and never waive integrity findings, a structurally masked shareable report (model/feature/segment/person ids pseudonymized incl. dotted and repr-escaped forms, structural keys uncorrupted, fingerprint replaced), a canonical order-insensitive fingerprint over export plus effective and attempted policy, required-evidence matrix (omitted windows/skew/maturity/overlap/baseline/availability evidence never clean-PASSes), token-denominator minimums (calibration/bin/sample/CDF/canary, sample/CDF evidence below the window fraction and degenerate samples warn, single segment warns), cross-section consistency (segment/calibration/bin totals, evidence totals vs missing rates, declared means/stds vs bin support with the Popoviciu bound, sample/CDF-implied moments vs declared means/rates/quantiles, prevalence, score mean vs bins, strictly ordered non-overlapping windows, timestamps, type/presence), Brier skill vs the prevalence baseline, embedded-policy weakening warnings, honest denominators, skipped-check accounting, and a prioritized remediation plan. Offline, read-only, no API keys, no network.
version: 1.2.1
---

# ML Model Drift & Release Guard

Use this skill before shipping a model release (retrain, feature change,
threshold change, serving migration): given a normalized JSON export of
the candidate versus a reference window and the current production
window (schema in `docs/protocol.md`), it recomputes drift, performance,
calibration, leakage, skew, and release-safety evidence from the raw
data and decides PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL.
It never calls a model API, never touches the network, and never writes
a file.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity
  (including `1e999`), nesting over 100 levels, lone surrogates, invalid
  UTF-8, input over 5 MB, hostile integer magnitudes (a 5001-digit JSON
  integer is a clean error, never a traceback), a malformed `--policy`
  file, missing/naive `generated_at`, naive `--now`.
- **Unknown data fails; missing data never clean-PASSes.** An unknown
  field anywhere, a wrong type (booleans are not numbers), or a
  present-but-null object/list is a FAIL finding
  (`schema-validation`); only named nullable scalars may be `null`
  (listed in `docs/protocol.md`). Duplicate feature/segment/category
  ids keep the first copy and fail. Monitored features that were not
  exported fail (`dangling-reference`). No features or zero evaluation
  rows FAILs (`empty-export`). The required-evidence matrix
  (`missing-evidence`, full list in `docs/protocol.md`) FAILs omitted
  windows/window fields, skew schema hashes, any data-quality field
  (maturity, overlap, preprocessing, split timestamps), feature type
  and prediction-time availability; it WARNs omitted baseline
  confusion, calibration slope/intercept, declared summary, score
  means/rates/quantiles, and per-feature quality/skew/importance
  statistics. A feature with no bins/categories/CDF/samples warns
  (`missing-drift-evidence`), no calibration bins warns
  (`missing-calibration-evidence`), no segments warns
  (`small-segment`), declared AUC warns (`unverifiable-auc`).
  Warnings exit 1 — only a complete export is a clean PASS. Token
  denominators (`insufficient-evidence`) fail: 1-row/1-bin calibration,
  calibration covering < 50% of evaluation rows, single-bin features,
  bin totals < 5% of window rows, samples n < 30, CDFs with < 5 points
  or not reaching ~1.0, canary/shadow rows < 100, shadow without a
  score-mean delta, canary error/latency without baselines. Sample or
  CDF evidence below `min_evidence_fraction` of window rows warns
  (absolute minimums are validity floors; the fraction governs a
  clean PASS), as do degenerate zero-variance samples and a single
  segment (zero disparity information, like zero segments).
  Cross-section contradictions (`cross-consistency`, integrity) fail:
  segment/calibration/bin totals vs window/evaluation rows,
  bin/category/sample evidence totals above the non-missing rows
  implied by the missing rate, declared means outside the bin-edge
  support or stds above the Popoviciu bound `width/2`, sample/CDF
  moments vs declared means (score samples also vs positive rate and
  quantiles), calibration prevalence vs confusion prevalence, score
  mean/positive rate vs the bins, prevalence vs label rate, identical
  or overlapping reference/current windows, future timestamps,
  approval before training, type/presence contradictions. Omitting
  per-feature `declared_psi` warns like declared-summary omission.
- **Drift is recomputed, with documented math.** PSI is
  `sum((q-p)*ln(q/p))` over reference/current bin proportions, each
  floored at epsilon `1e-4` (no renormalization) so zero bins stay
  finite. KS is the two-sample statistic from bounded samples or the
  sup CDF gap from CDF points. Categorical drift is total variation
  distance and Jensen-Shannon divergence (natural log) over the union
  of categories, plus categorical PSI. Reference/current bin edges that
  differ are an integrity failure (`bin-edge-mismatch`) — PSI over
  different bins is meaningless and is not computed. Type flips
  numeric<->categorical are integrity failures. Warn/fail bands are
  policy thresholds with hard floors.
- **Performance is recomputed from confusion counts.** Accuracy,
  precision, recall, F1, FPR, FNR come from tp/fp/tn/fn; undefined
  metrics (zero denominator) fail their floor. Segment recall/
  precision/F1 floors apply only at or above `segment_min_rows`;
  smaller segments warn instead of silently passing, and policy cannot
  raise that minimum past the hard cap to exempt slices. Worst-segment
  vs overall recall gap and disparity ratio gate fairness. Baseline
  regression fails when both absolute and relative drops exceed
  tolerance and warns when exactly one does (0.99 -> 0.96 warns); a
  baseline under `min_baseline_rows` warns and cannot hard-fail the
  candidate. Wilson
  intervals bound recall/precision claims: too-wide intervals warn
  (`sample-size`).
- **Calibration is recomputed from bins.** ECE is the count-weighted
  mean |observed − mean predicted|, MCE the max, and Brier the
  count-weighted `ybar*(1-p)^2 + (1-ybar)*p^2` (exact when every
  prediction in a bin equals the bin mean — stated, not hidden).
  Brier is gated by skill vs the constant-prevalence baseline
  `pbar*(1-pbar)`: calibrated uncertainty (all p = 0.5, brier 0.25,
  skill 0) warns for no skill but does not fail; worse than baseline
  fails. Slope outside the policy band or a large intercept is
  `calibration-implausible`; omitted slope/intercept warn.
- **Leakage invalidates the release.** Features unavailable at
  prediction time or arriving after it, high importance combined with
  near-perfect univariate AUC/correlation (alone thresholds 0.99 fail
  regardless of importance, with a warn band below), train/test overlap,
  duplicate rows across splits, preprocessing fit on the full dataset,
  and training data extending past test start are integrity failures.
  ID-like features warn.
- **Splits must be sized.** `train_rows`/`test_rows` below
  `min_train_rows` (500) / `min_test_rows` (200) fail `data-quality`.
- **Labels must be mature.** Label maturity below the policy floor, or
  an evaluation window younger than the label delay, fails
  (`immature-labels`): immature labels cannot prove performance.
- **Release safety is evidence, not assertion.** A bounded canary
  (share/duration/rows consistent with the current window within
  `canary_row_tolerance`, error and latency vs baseline and under the
  absolute `max_canary_error_rate`/`max_canary_latency_p95_ms` caps)
  or shadow run,
  a present (and by default tested) rollback plan, pinned artifact
  hash / training-data snapshot / code commit (token strings like
  `"x"` fail: hashes/snapshots >= 8 chars, commits >= 7), seed+environment
  reproducibility with a rerun delta, a named approver who is not the
  author with a future expiry capped at `approval_max_days` (180) and
  not predating training, and monitoring with named owner, on-call, a drift
  alert threshold at or below the PSI fail band, performance alerts,
  and coverage of every exported feature.
- **Declared aggregates are cross-checked, never trusted.** The
  declared summary (feature/drifted counts, worst PSI, metrics, ECE,
  positive rate, segment count) and per-feature `declared_psi` are
  recomputed; disagreement beyond tolerance is
  `declared-summary-mismatch`, an unwaivable integrity failure.
- **Policy cannot weaken the gate — pin it with `--policy`.** An
  embedded policy is exporter-controlled; pin real thresholds in a
  `--policy` file and pin `"waivers": []` explicitly (absent fields
  merge in from the embedded policy). Every report names its
  `policy_source`. Hard floors clamp weakening attempts and FAIL
  (`policy-hard-floor`): PSI fail <= 0.5, KS/TVD fail <= 0.4, metric
  and segment floors >= 0.3, segment minimum rows <= 1000, ECE <= 0.25,
  label maturity >= 0.8, missing-label rate <= 0.5, leakage AUC
  threshold <= 0.99, freshness <= 720h, skew <= 3 sigma, declared
  tolerance <= 0.01, export age <= 168h, waiver duration <= 90 days,
  and the rest of the table in `docs/protocol.md`. Warn bands above
  their fail band clamp too. Without `--policy`, an embedded policy
  weakening ANY default threshold warns
  (`embedded-policy-weakening`) and cannot clean-PASS; the pinned file
  is the trusted route. The `require_*` toggles have no hard floor:
  false downgrades that check to a warning (never a clean PASS), and
  embedded false also warns as weakening. There are no disable toggles
  for integrity checks.
- **Waivers are audited and never clean.** A waiver scopes to one rule +
  one typed subject (`subject_type`: feature/segment/model/export/
  metric/policy/release; segment-floor subjects carry the metric, e.g.
  `segment-a:recall`), needs a substantive reason (≥ 12 characters,
  ≥ 3 distinct words, ≥ 2 words of ≥ 4 characters, ≥ 8 distinct
  alphanumeric characters; filler is rejected), an approver different
  from the requester (Unicode-aware folding: diacritics, digit
  suffixes, initials, and Cyrillic/Greek homoglyphs fold, so
  `Аlice` cannot approve `Alice`; bounded 2-character diminutives
  fold too, so `Al` cannot approve `Alice Author`, while `Ann`/`Anna`
  and `Chris`/`Christopher` stay distinct), and a strict
  `YYYY-MM-DD` expiry in
  the future within the cap. One waiver waives exactly one finding.
  Integrity rules can never be waived. A waived run is at best
  PASS_WITH_WAIVERS (exit 1). Expired/malformed waivers fail; unused
  waivers warn.
- **Reports are shareable and fingerprintable.** `--masked`
  pseudonymizes model/feature/segment/person ids (including dotted ids,
  repr-escaped unknown field names, and typed id fields whose value
  equals a structural word like `PASS` or `feature-drift`) with stable
  type-scoped labels,
  redacts environment, hashes, category names, waiver people/reasons,
  and unknown fields, replaces the fingerprint with `masked`, and never
  echoes unknown `--policy` field names to stderr. Masking is
  word-boundary aware (a feature named `channel` does not corrupt
  `alert_channel`) and never rewrites dict keys, so an id equal to a
  structural key cannot corrupt the report shape. The canonical
  fingerprint is an order-insensitive SHA-256 over the export
  (`generated_at` and embedded `policy` excluded; feature/segment/
  category/calibration/waiver order is not semantic, bin order is)
  plus effective (clamped) and attempted (pre-clamp) policy, so any
  weakening attempt changes it. Metrics carry honest denominators,
  skipped checks are counted by reason, and remediation is ordered
  failures-first.

## Commands

```bash
python3 scripts/ml_drift_guard.py check export.json [--policy policy.json] \
    [--now 2026-12-20T12:00:00Z] [--format text|json|md] [--masked]
python3 scripts/ml_drift_guard.py fingerprint export.json [--policy policy.json] [--masked]
python3 scripts/ml_drift_guard.py explain label-leakage
```

Exit codes: `0` clean PASS · `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS · `2` usage/input error. `--now` defaults to the
current UTC time; pin it in CI/tests for determinism.

## Honest limits

The gate judges the export, not the live system: omitted evidence
fails or warns per the required-evidence matrix (never a clean PASS)
but the gate cannot invent what was not exported — an exporter that
fabricates consistent-looking evidence is out of scope. AUC and calibration
slope/intercept are declared-only (AUC warns as unverifiable; slope/
intercept are plausibility-checked, not refit). Brier from bins assumes
bin-mean predictions. Leakage detection covers the documented signals;
a cleverly renamed post-outcome feature with modest importance will not
be caught offline. Drift statistics describe the exported windows;
they do not prove causality or future stability.

See `docs/protocol.md` for the export schema, metric definitions, rule
catalog, hard floors and waiver rules; `examples/` for a passing export
and a breaking one; `templates/` for policy/export templates and CI.
