# ML Model Drift & Release Guard

Version 1.2.1.

Offline gate for ML model releases: given a normalized JSON export of a
candidate model versus a reference window and the current production
window (feature bins/categories/samples, score distribution, confusion
counts, segments, calibration bins, data-quality and release evidence),
it recomputes PSI/KS/TVD/JSD drift, confusion-matrix metrics, segment
floors and disparity, calibration ECE/MCE/Brier, leakage and skew
signals, label maturity, and canary/rollback/approval/monitoring
evidence — declared aggregates are cross-checked, never trusted — and
returns PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL with a
required-evidence matrix (omitted windows/skew/maturity/overlap/
baseline/availability evidence never clean-PASSes), token-denominator
minimums (sample/CDF evidence below the window fraction and
degenerate samples warn; a single segment warns), cross-section
consistency checks (evidence totals vs missing rates, declared
means/stds vs bin support, sample/CDF moments vs declared values,
strictly ordered windows), Brier skill vs the
prevalence baseline, tightened hard floors, embedded-policy
weakening warnings, audited waivers, honest denominators,
skipped-check accounting, and a prioritized remediation plan.

## Usage

```bash
# Gate an export (exit 0 clean PASS, 1 fail/warnings/waivers, 2 input error)
python3 scripts/ml_drift_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/ml_drift_guard.py check export.json --format json --masked

# Canonical fingerprint (order-insensitive; bin order preserved)
python3 scripts/ml_drift_guard.py fingerprint export.json

# Explain a rule
python3 scripts/ml_drift_guard.py explain label-leakage
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in
from the embedded one — pin `"waivers": []` explicitly. Hard floors
clamp weakening attempts and fail the gate either way; without a
policy file, embedded weakening of any default threshold warns and
blocks a clean PASS. The `require_*` toggles are not hard-floored:
false downgrades that check to a warning, never a clean PASS.

## Examples

```bash
python3 scripts/ml_drift_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
# verdict: PASS (exit 0)

python3 scripts/ml_drift_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
# verdict: FAIL (exit 1) — 84 failures, 26 warnings: drift, leakage,
# bin-edge mismatch, segment disparity, calibration error, immature
# labels, unsafe canary, self-approval, declared-summary mismatch...
```

See `examples/walkthrough.md` for real captured output.

## Policy

See `templates/policy-template.json` and the full table with hard
floors in `docs/protocol.md`. Keys cover drift warn/fail bands
(`psi_warn/fail`, `ks_warn/fail`, `tvd_warn/fail`, `jsd_warn/fail`,
score equivalents), score/missing/out-of-range/staleness/skew limits,
metric and segment floors, disparity and regression tolerances,
calibration budgets, leakage thresholds (including the alone
thresholds), label maturity, canary bounds (absolute error/latency
caps and share/rows tolerance), `min_train_rows`/`min_test_rows`, `require_canary` / `require_rollback_tested` /
`require_monitoring`, freshness, `declared_metric_tolerance`,
`waiver_max_days`, and `waivers` (exact rule + typed subject,
substantive reason, independent approver under Unicode-aware folding
including initials, bounded diminutives and homoglyphs, strict expiry; integrity findings
can never be waived; a waived run is never a clean PASS).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

353 tests: hand-computed PSI/KS/TVD/JSD/ECE/Brier/Wilson/confusion
math, every rule family, required-evidence omissions, token
denominators, cross-section contradictions, embedded-policy
weakening, Brier skill, schema attacks (unknown fields at every level,
present-but-null, booleans-as-numbers, duplicate ids), every policy
hard floor, waiver attacks (self-approval, initials, diminutives, homoglyphs,
filler, expiry), masking leaks (dotted/escaped ids, structural-valued
typed ids), fingerprint properties, and CLI exit codes/formats.

## Limits

The gate judges the export, not the live system. AUC and calibration
slope/intercept are declared-only (AUC warns as unverifiable). Brier
from bins assumes bin-mean predictions. Leakage detection covers the
documented signals only. See `SKILL.md` and `docs/protocol.md`.
