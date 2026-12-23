# Protocol: ML Model Drift & Release Guard

Version 1.2.1. The gate is offline and read-only: it reads one export
JSON (plus an optional `--policy` JSON), recomputes everything from raw
evidence, and prints a report. Stdlib only, no network, no API keys.

Exit codes: `0` clean PASS · `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS · `2` usage/input error (always a clean message,
never a traceback).

## Export schema

Top level (unknown fields anywhere fail `schema-validation`;
present-but-null objects/lists fail; only the nullable scalars marked
† may be `null`; booleans are never numbers):

| Field | Type | Notes |
|---|---|---|
| `generated_at` | timestamp | Required, ISO-8601 with UTC offset |
| `environment` | string | Masked in `--masked` reports |
| `model` / `baseline_model` | object | `model_id`, `version`†, `artifact_hash`†, `training_data_snapshot_id`†, `code_commit`†, `author`†, `trained_at` |
| `reference_window` / `current_window` / `evaluation_window` | object | `start`, `end`, `row_count` |
| `features` | list ≤ 2000 | See below |
| `score_distribution` | object | Bins/samples, means, positive rates, quantiles |
| `performance` | object | Confusion counts, segments, calibration |
| `data_quality` | object | Rows, labels, overlap, split hygiene |
| `skew` | object | `training_schema_hash`†, `serving_schema_hash`† |
| `release` | object | Canary/shadow, rollback, approval, monitoring |
| `declared_summary` | object | Cross-checked, never trusted |
| `policy` | object | Embedded policy (exporter-controlled; prefer `--policy`) |

### Feature object

`feature_id` (required, unique), `type` (`numeric`|`categorical`),
`reference_type`, `current_type`, `in_reference`, `in_current`,
`reference_bins`/`current_bins` (`{bin_edges, counts}`; edges strictly
increasing, `len(edges) = len(counts)+1`, ≤ 200 bins),
`categories` (≤ 500 of `{category, reference_count, current_count}`),
`reference_sample`/`current_sample` (≤ 5000 numbers),
`reference_cdf`/`current_cdf` (≤ 200 `{x, cdf}`, cdf non-decreasing),
`reference_missing_rate`, `current_missing_rate`, `training_mean`,
`serving_mean`, `training_std`, `serving_std`, `out_of_range_rate`,
`unseen_category_rate`, `freshness_hours`, `importance`,
`univariate_auc`, `correlation`, `available_at_prediction`,
`availability_delay_hours`, `is_id_like`, `declared_psi`.
Rates are in [0, 1]; correlation in [-1, 1].

### Score distribution

`reference_bins`/`current_bins` as above, `reference_sample`/
`current_sample` (scores in [0, 1]), `reference_mean`, `current_mean`,
`reference_positive_rate`, `current_positive_rate`,
`reference_quantiles`/`current_quantiles` (`{p50, p90, p99}`, monotone).

### Performance

`confusion`/`baseline_confusion` (`{tp, fp, tn, fn}`, all required,
non-negative integers), `declared_auc`†, `baseline_auc`†,
`calibration_bins` (≤ 100 of `{count, mean_predicted, observed_rate}`),
`calibration_slope`†, `calibration_intercept`†, `segments` (≤ 500 of
`{segment_id, confusion, row_count}`).

### Data quality

`train_rows`, `test_rows`, `eval_rows`, `missing_label_rate`,
`label_maturity_rate`, `label_delay_hours`, `evaluation_age_hours`,
`reference_positive_label_rate`, `current_positive_label_rate`,
`train_test_overlap_count`, `duplicate_rows_across_splits`,
`preprocessing_fit_on_full_data`, `training_end`, `test_start`.

### Release

`canary` (`share`, `duration_hours`, `error_rate`,
`baseline_error_rate`, `latency_p95_ms`, `baseline_latency_p95_ms`,
`row_count`), `shadow` (`duration_hours`, `row_count`,
`score_mean_delta`), `rollback_plan_present`, `rollback_tested`,
`reproducibility` (`seed_pinned`, `environment_pinned`,
`rerun_metric_delta`), `approval` (`approver`†, `approved_at`,
`expires_at`), `monitoring` (`owner`†, `on_call`†,
`drift_alert_psi_threshold`, `performance_alert_configured`,
`alert_channel_present`, `monitored_feature_ids`).

### Declared summary

`feature_count`, `drifted_feature_count`, `worst_psi`, `accuracy`,
`precision`, `recall`, `f1`, `current_positive_rate`, `ece`,
`segment_count`. A feature counts as drifted when any of PSI/KS/TVD/JSD
reaches its fail band. Every declared value present is recomputed;
disagreement beyond `declared_metric_tolerance` is an integrity
failure. Per-feature `declared_psi` is checked the same way, and
omitting it on any feature warns `missing-evidence` (like
declared-summary omission), never a clean PASS.

## Metric definitions

- **PSI** `sum((q-p)*ln(q/p))`, p/q = reference/current proportions,
  each floored at epsilon `1e-4`, no renormalization. Identical
  distributions give 0; `[50,50] -> [25,75]` gives `0.25*ln(3) ≈ 0.2747`.
- **KS** two-sample statistic `sup|F_ref - F_cur|` from samples, or the
  sup gap between right-continuous step CDFs at supplied points.
- **TVD** `0.5 * sum|p-q|`; **JSD** Jensen-Shannon divergence, natural
  log, range `[0, ln 2]`, over the category union.
- **Confusion metrics** standard; undefined (zero denominator) is
  `None` and fails floors. F1 is the harmonic mean of precision/recall.
- **ECE** count-weighted mean `|observed - mean_predicted|`; **MCE**
  the max; **Brier** count-weighted
  `ybar*(1-p)^2 + (1-ybar)*p^2` (exact iff bin predictions equal the
  bin mean). Brier is gated against the constant-prevalence baseline
  `pbar*(1-pbar)` (pbar = calibration weighted observed rate):
  skill `1 - brier/baseline`. Fail when
  `brier > max(max_brier, baseline)` or brier exceeds the baseline by
  > 5%; warn when skill < `min_brier_skill`. A perfectly calibrated
  uncertain model (all p = 0.5, prevalence 0.5, brier 0.25, skill 0)
  therefore warns for no skill but does not fail an absolute cap;
  worse-than-baseline fails.
- **Wilson interval** score interval, z = 1.96, for recall/precision
  precision claims.
- **Skew** `|serving_mean - training_mean| / training_std`; std ratio
  must lie in [0.5, 2.0]. Declared moments must also be plausible
  against the bin-edge support (edges are finite in this schema; no
  open-ended outer bins): the mean inside `[edges[0], edges[-1]]`
  and the std at or below Popoviciu's bound `width/2` (mean slack
  `consistency_tolerance * width`; std cap `(width/2) *
  (1 + consistency_tolerance)`), so an inflated
  `training_std` cannot hide serving shift. The declared mean is
  also checked against the bin-midpoint mean (allowance half the
  widest bin plus the same slack; warn at the allowance, fail at
  allowance + `consistency_tolerance * width`).
- **Sample/CDF moments** sample means are checked against declared
  means with tolerance `max(consistency_tolerance * scale,
  4 * sample_std / sqrt(n))` (scale = bin support width, or 1 for
  scores; the observed sample std is used so an inflated declared
  std cannot widen it), warn at the tolerance and fail at twice it.
  Score samples also check the positive rate (share >= 0.5;
  tolerance `max(consistency_tolerance, 4 * sqrt(p(1-p)/n))`) and
  nearest-rank p50/p90/p99 quantiles (tolerance
  `max(consistency_tolerance, 1/sqrt(n))`). CDF points imply mean
  bounds (each increment `F(x_i)-F(x_{i-1})` is mass in
  `(x_{i-1}, x_i]`, placed at the left endpoint for the lower bound
  and the right for the upper; initial/residual mass at the nearest
  endpoint): a declared mean outside the bounds warns, and outside
  by more than `consistency_tolerance * scale` fails.
- **Leakage alone thresholds** univariate AUC at or above
  `leakage_auc_alone_threshold` (0.99) or |correlation| at or above
  `leakage_correlation_alone_threshold` (0.99) fails
  `label-leakage` regardless of importance; at the lower
  `leakage_auc_threshold`/`leakage_correlation_threshold` with low
  importance it warns in the band below the alone threshold.
- **Regression** fails when both absolute and relative drops exceed
  policy tolerances, warns (`performance-regression-warn`) when
  exactly one does (0.99 -> 0.96 warns), and cannot hard-fail from a
  baseline below `min_baseline_rows` (that warns `sample-size` and
  downgrades regression to the warn band).
- **Disparity** overall recall minus worst gated segment recall, and
  their ratio.

Missing evidence is accounted, never hidden: the report carries
`checks_run`, `skipped_checks` by reason, honest denominators
(evaluation rows, segment rows, calibration n), and a remediation plan
ordered failures-first.

## Required evidence, token denominators, cross-consistency

Omitted evidence never earns a clean PASS (`missing-evidence`).
FAIL when omitted: any window or window field; skew schema hashes;
any `data_quality` field (maturity, label delay, evaluation age,
overlap, duplicates, preprocessing flag, training/test timestamps,
row counts, label rates); feature `type` and
`available_at_prediction`; importance while univariate AUC/correlation
is at the leakage threshold. WARN when omitted: baseline confusion,
calibration slope/intercept, declared summary (whole or per-field),
environment, baseline model, model author/trained_at, score
means/positive rates/quantiles, segment `row_count`, per-feature
`declared_psi`, monitored
feature ids, and per-feature quality/skew/importance statistics
(missing rates, out-of-range/unseen rates, freshness, importance,
AUC, correlation, availability delay, ID-like flag, reference/current
type and presence flags, numeric training/serving mean/std). Fewer
than `min_features` features warns. Warnings exit 1: only a complete
export can be a clean PASS.

Token denominators fail or warn (`insufficient-evidence`):
calibration bins < `min_calibration_bins` (fail at 1), calibration
total < `min_calibration_fraction` of evaluation rows (fail; warn
below 90% coverage), feature/score bins < `min_bins` (fail at 1),
fewer than 2 categories, samples < `min_sample_size`, CDF points <
`min_cdf_points` (fail below 3) or a CDF not reaching ~1.0 (fail) /
starting above 0.01 (warn), bin/category totals below
`min_evidence_fraction` of their window `row_count` (bin counts are
window-row counts; a subsample down to that fraction is allowed),
sample size or CDF point count below `min_evidence_fraction` of the
window `row_count` (warn: the absolute `min_sample_size`/
`min_cdf_points` minimums are validity floors, the fraction governs
a clean PASS; CDF points carry no row denominator, so the point
count itself is the evidence count — this applies even when full
bins are also present, so supplementary sample/CDF evidence below
the fraction downgrades an otherwise clean export to warnings, and
a CDF (capped at 200 points) over a window above ~4,000 rows can
never clean-PASS; a sample/KS-only feature likewise cannot
clean-PASS, because `declared_psi` without bins mismatches and
omitting it warns), degenerate zero-variance
samples (warn), canary/shadow rows < `min_canary_rows`, shadow duration below
`min_canary_duration_hours`, shadow `score_mean_delta` omitted, and
canary error/latency value-or-baseline pairs incomplete.

Cross-section contradictions are integrity failures
(`cross-consistency`, warn band at `consistency_tolerance`, fail
beyond 2x unless stated): segment confusion totals vs evaluation
rows (segments are a partition; a single segment warns
`small-segment` like zero segments, since it carries no disparity
information), calibration total vs evaluation
rows and weighted observed rate vs confusion prevalence, bin/category
totals exceeding window rows, bin/category/sample evidence totals
exceeding the non-missing rows `(1 - missing_rate) * row_count`
beyond `consistency_tolerance` (plus one row of rounding slack; a
subsample below the non-missing population is allowed down to
`min_evidence_fraction`), declared means/stds outside the bin-edge
support / Popoviciu bound, sample and CDF-implied moments vs
declared means, score sample mean/positive-rate/quantiles vs
declared values, score mean vs bin-midpoint mean
(allowance = half the widest bin) and positive rate vs bins above
the 0.5 threshold (allowance = straddling-bin share), confusion
prevalence vs `current_positive_label_rate` (baseline prevalence vs
reference rate likewise), evaluation-window row count vs confusion
total, feature `type` contradicting reference/current type, a feature
in neither window, numeric-with-only-categories /
categorical-with-only-bins, future window/trained_at/training/test
timestamps, training extending into the evaluation window, approval
predating training. Windows are strictly ordered: the current
window must start at or after the reference window ends — identical
or overlapping windows fail `window-inconsistency`. `train_rows`/
`test_rows` of zero, or below `min_train_rows`/`min_test_rows`,
fail `data-quality`. Canary evidence is gated on absolute caps
(`max_canary_error_rate`, `max_canary_latency_p95_ms`) as well as
baseline deltas, and canary `row_count` must approximate
`share * current_window.row_count` within `canary_row_tolerance`
as a relative deviation (1.0 = within a factor of two).

Token strings prove nothing: artifact hash and training-data
snapshot need >= 8 characters, code commit >= 7, model id/version,
approver, owner, on-call and author >= 2, schema hashes >= 3 — none
a single repeated character or filler word. Approval expiry is
capped at `approval_max_days` from approval and from as-of.

## Policy

Defaults merge `default <- embedded <- --policy file`. Pin policy with
`--policy` for a real gate and pin `"waivers": []` explicitly. Hard
floors (tightened in v1.1.0: PSI fail <= 0.5, metric floors >= 0.3,
ECE <= 0.25, label maturity >= 0.8, leakage AUC threshold <= 0.99,
freshness <= 720h, skew <= 3 sigma, segment minimum rows <= 1000,
...) clamp weakening attempts and fail `policy-hard-floor`; warn
bands above their fail band clamp to the fail band. Without a
`--policy` file, an embedded policy that weakens ANY default
threshold — even inside the hard floors — warns
`embedded-policy-weakening` and cannot earn a clean PASS; a pinned
`--policy` file is the trusted route and does not warn (hard floors
still clamp it). Boolean keys `require_canary`,
`require_rollback_tested`, `require_monitoring` have NO hard floor:
setting one false downgrades that check to a warning (never a clean
PASS), and doing so in an embedded policy also warns
`embedded-policy-weakening`.

| Key | Default | Hard floor |
|---|---|---|
| `psi_warn` | 0.1 | max 0.25 |
| `psi_fail` | 0.25 | max 0.5 |
| `ks_warn` | 0.1 | max 0.25 |
| `ks_fail` | 0.2 | max 0.4 |
| `tvd_warn` | 0.1 | max 0.25 |
| `tvd_fail` | 0.2 | max 0.4 |
| `jsd_warn` | 0.05 | max 0.15 |
| `jsd_fail` | 0.1 | max 0.3 |
| `score_psi_warn` | 0.1 | max 0.25 |
| `score_psi_fail` | 0.25 | max 0.5 |
| `score_ks_warn` | 0.1 | max 0.25 |
| `score_ks_fail` | 0.2 | max 0.4 |
| `max_positive_rate_shift` | 0.05 | max 0.2 |
| `max_score_mean_shift` | 0.05 | max 0.2 |
| `max_quantile_shift` | 0.1 | max 0.3 |
| `max_missing_rate_delta` | 0.02 | max 0.1 |
| `max_out_of_range_rate` | 0.01 | max 0.1 |
| `max_unseen_category_rate` | 0.01 | max 0.1 |
| `max_feature_freshness_hours` | 24 | max 720 |
| `max_skew_std_units` | 0.5 | max 3 |
| `min_accuracy` | 0.7 | min 0.3 |
| `min_precision` | 0.6 | min 0.3 |
| `min_recall` | 0.6 | min 0.3 |
| `min_f1` | 0.6 | min 0.3 |
| `max_fpr` | 0.2 | max 0.5 |
| `max_fnr` | 0.4 | max 0.7 |
| `segment_min_recall` | 0.5 | min 0.3 |
| `segment_min_precision` | 0.5 | min 0.3 |
| `segment_min_f1` | 0.5 | min 0.3 |
| `segment_min_rows` | 100 | max 1000 |
| `max_segment_gap` | 0.2 | max 0.5 |
| `max_disparity_ratio` | 1.5 | max 3 |
| `max_metric_drop_abs` | 0.02 | max 0.1 |
| `max_metric_drop_rel` | 0.05 | max 0.25 |
| `max_ece` | 0.05 | max 0.25 |
| `max_mce` | 0.15 | max 0.5 |
| `max_brier` | 0.2 | max 0.5 |
| `calibration_slope_min` | 0.8 | min 0.5 |
| `calibration_slope_max` | 1.25 | max 2 |
| `max_calibration_intercept_abs` | 0.25 | max 1 |
| `leakage_importance_threshold` | 0.5 | max 0.9 |
| `leakage_auc_threshold` | 0.98 | max 0.99 |
| `leakage_correlation_threshold` | 0.95 | max 0.99 |
| `leakage_auc_alone_threshold` | 0.99 | max 0.995 |
| `leakage_correlation_alone_threshold` | 0.99 | max 0.995 |
| `max_missing_label_rate` | 0.05 | max 0.5 |
| `min_label_maturity_rate` | 0.95 | min 0.8 |
| `max_class_balance_shift` | 0.1 | max 0.3 |
| `min_eval_rows` | 500 | max 100000 |
| `max_wilson_half_width` | 0.05 | max 0.25 |
| `min_canary_share` | 0.01 | max 0.5 |
| `max_canary_share` | 0.25 | max 0.5 |
| `min_canary_duration_hours` | 1 | max 8760 |
| `max_canary_error_delta` | 0.01 | max 0.1 |
| `max_canary_latency_ratio` | 1.2 | max 2 |
| `max_canary_error_rate` | 0.05 | max 0.25 |
| `max_canary_latency_p95_ms` | 5000 | max 60000 |
| `canary_row_tolerance` | 1.0 | max 4 |
| `require_canary` | True | — |
| `require_rollback_tested` | True | — |
| `require_monitoring` | True | — |
| `min_features` | 2 | min 1 |
| `min_bins` | 4 | min 2 |
| `min_calibration_bins` | 4 | min 2 |
| `min_sample_size` | 30 | min 10 |
| `min_cdf_points` | 5 | min 3 |
| `min_evidence_fraction` | 0.05 | min 0.01 |
| `min_calibration_fraction` | 0.5 | min 0.1 |
| `consistency_tolerance` | 0.05 | max 0.25 |
| `min_canary_rows` | 100 | min 10 |
| `min_baseline_rows` | 100 | min 10 |
| `min_train_rows` | 500 | min 100 |
| `min_test_rows` | 200 | min 50 |
| `approval_max_days` | 180 | max 365 |
| `min_brier_skill` | 0.02 | min 0.001 |
| `declared_metric_tolerance` | 0.001 | max 0.01 |
| `max_export_age_hours` | 72 | max 168 |
| `future_tolerance_minutes` | 5 | max 60 |
| `waiver_max_days` | 90 | max 90 |
| `waivers` | [] | — |
## Waivers

Each waiver: `rule`, `subject_type`
(`feature|segment|model|export|metric|policy|release`), `subject_id`
(exact match; segment floors use `segment-id:metric`), `reason`
(substantive: ≥ 12 chars, ≥ 3 distinct words, ≥ 2 words of ≥ 4 chars,
≥ 8 distinct alphanumeric chars, filler/repeated patterns rejected),
`requested_by`, `approved_by` (must differ under Unicode-aware folding:
case, diacritics, digit suffixes, initials, token containment,
Cyrillic/Greek homoglyphs, and bounded 2-character diminutives —
`Al` folds to `Alice` when the surname matches or is absent, while
longer prefixes stay distinct: `Ann`/`Anna` and
`Chris`/`Christopher` are different people), `expires_on` (strict `YYYY-MM-DD`, future,
within `waiver_max_days`). One waiver waives exactly one finding;
integrity findings can never be waived; a waived run is never a clean
PASS; unused waivers warn; invalid waivers fail.

## Rule catalog

| Rule | Default severity | Integrity (unwaivable) | Title |
|---|---|---|---|
| `schema-validation` | fail | yes | Export violates the strict schema |
| `duplicate-id` | fail | yes | Duplicate identifier in a collection |
| `dangling-reference` | fail | yes | Reference to an undeclared feature/segment |
| `empty-export` | fail | yes | Export has no features or no evaluation rows |
| `stale-export` | fail | no | Export is older than the policy age limit |
| `future-export` | fail | yes | Export timestamp is in the future |
| `policy-hard-floor` | fail | yes | Policy attempts to weaken a hard floor |
| `policy-validation` | fail | yes | Embedded policy is malformed |
| `waiver-invalid` | fail | yes | Waiver is malformed, expired, or not independently approved |
| `waiver-unused` | warn | no | Waiver matches no finding |
| `feature-drift` | fail | no | Feature drift (PSI/KS/TVD/JSD) above threshold |
| `feature-drift-warn` | warn | no | Feature drift in the warning band |
| `score-drift` | fail | no | Prediction/score distribution drift above threshold |
| `score-drift-warn` | warn | no | Score drift in the warning band |
| `bin-edge-mismatch` | fail | yes | Reference and current bin edges differ |
| `missing-feature` | fail | no | Reference feature missing from current window |
| `new-feature` | warn | no | Feature present in current but not reference |
| `feature-type-change` | fail | yes | Feature changed type numeric<->categorical |
| `missing-drift-evidence` | warn | no | Feature has no usable drift evidence |
| `zero-bin-evidence` | warn | no | Bins/categories with zero total evidence |
| `training-serving-skew` | fail | no | Training vs serving statistics mismatch |
| `schema-hash-mismatch` | fail | yes | Training and serving schema hashes differ |
| `missing-value-shift` | fail | no | Missing-value rate shifted beyond tolerance |
| `out-of-range-rate` | fail | no | Out-of-range / unseen-category rate too high |
| `feature-staleness` | fail | no | Feature freshness exceeds the limit |
| `metric-floor` | fail | no | Overall performance metric below its floor |
| `segment-floor` | fail | no | A segment is below its performance floor |
| `small-segment` | warn | no | Segment too small to gate confidently |
| `segment-disparity` | fail | no | Worst-segment vs overall gap / disparity too large |
| `performance-regression` | fail | no | Candidate regressed versus baseline model |
| `calibration-error` | fail | no | Calibration error (ECE/MCE/Brier) above budget |
| `missing-calibration-evidence` | warn | no | No calibration bins exported |
| `calibration-implausible` | fail | no | Calibration slope/intercept implausible |
| `unverifiable-auc` | warn | no | AUC is declared-only and cannot be recomputed |
| `label-leakage` | fail | yes | Label/target leakage signal |
| `temporal-leakage` | fail | yes | Temporal leakage (future data in training/features) |
| `train-test-overlap` | fail | yes | Train/test overlap or duplicate rows across splits |
| `preprocessing-leakage` | fail | yes | Preprocessing fit on the full dataset |
| `id-like-feature` | warn | no | ID-like feature used as model input |
| `data-quality` | fail | no | Data quality below threshold (labels, rows, balance) |
| `immature-labels` | fail | no | Labels not yet mature for the evaluation window |
| `sample-size` | warn | no | Sample too small for the claimed metric precision |
| `class-balance-shift` | warn | no | Class balance shifted versus reference |
| `canary-evidence` | fail | no | Shadow/canary evidence missing or unsafe |
| `rollback-plan` | fail | no | Rollback plan missing or untested |
| `artifact-pinning` | fail | no | Model artifact / data / code not pinned |
| `reproducibility` | warn | no | Reproducibility evidence weak |
| `release-approval` | fail | no | Release approval missing, self-approved, or expired |
| `monitoring-plan` | fail | no | Monitoring plan incomplete |
| `declared-summary-mismatch` | fail | yes | Declared summary does not match recomputation |
| `window-inconsistency` | fail | yes | Window timestamps/counts are inconsistent |
| `missing-evidence` | warn | no | Required evidence was not exported |
| `insufficient-evidence` | fail | no | Evidence denominator too small to gate |
| `cross-consistency` | fail | yes | Export sections contradict each other |
| `embedded-policy-weakening` | warn | no | Embedded policy weakens a default threshold |
| `performance-regression-warn` | warn | no | Candidate drop exceeds one regression tolerance |
Some rules escalate by evidence: `zero-bin-evidence` fails on
zero-total evidence, `class-balance-shift` fails beyond 2x tolerance,
`reproducibility` fails on a large rerun delta,
`canary-evidence`/`monitoring-plan` follow the `require_*` policy
keys (false downgrades to warn, never clean PASS; no hard floor),
`missing-evidence` fails for the FAIL list above and warns otherwise,
`insufficient-evidence`/`cross-consistency` warn in their warn bands,
and `calibration-error` warns for low Brier skill.

## Fingerprint and masking

The fingerprint is SHA-256 over a canonical form of the export
(`generated_at` and embedded `policy` excluded; features, segments,
categories, calibration bins, and waivers sorted because their order
is not semantic; bin counts/edges and samples keep order) plus the
effective (clamped) and attempted (pre-clamp) policy. Restating a
default keeps it; any weakening attempt changes it.

`--masked` pseudonymizes model/feature/segment/person ids with stable
type-scoped labels and redacts environment, hashes, category names,
waiver people/reasons/subjects, unknown field names (including
repr-escaped forms), and invalid waiver rules; the fingerprint becomes
`masked`. Typed id fields (`feature_id`, `segment_id`, `subject_id`,
monitored ids, remediation subjects) are pseudonymized by position,
so an id equal to a structural value (`PASS`, `FAIL`,
`feature-drift`, `accuracy`) never leaks there, while verdict/rule
text survives. Free-text masking is word-boundary aware and never
rewrites dict keys, so structural text (`alert_channel`) survives.
Unknown `--policy` field names are never echoed to stderr in masked
mode.

## Input hardening

5 MB file cap, duplicate JSON keys rejected, NaN/Infinity (including
`1e999`) rejected, nesting over 100 levels rejected, lone surrogates
rejected, integers over 18 digits or magnitude 10^15 rejected as clean
exit-2 errors, collection caps (features 2000, segments 500, bins 200,
categories 500, samples 5000, calibration bins 100, waivers 200).
