# Walkthrough

All output below is real, captured from the shipped script (v1.2.1)
against the shipped examples at `--now 2026-12-20T12:00:00Z`. The healthy
export has 4 features (3 numeric binned, 1 categorical), a stable score
distribution, confusion counts beating the baseline, two equal segments,
calibration bins with ECE 0.01, mature labels, a bounded canary
(share 0.05 of the 8,000-row current window = 400 canary rows), tested
rollback, independent approval, and full monitoring coverage. Note
`policy source: file`: for a real gate, pin policy with `--policy`
(embedded policy is exporter-controlled; weakening any default in it
warns and blocks a clean PASS) and pin `"waivers": []` explicitly,
since fields omitted from the file merge in from the embedded policy.

## Healthy: PASS (exit 0)

```bash
python3 scripts/ml_drift_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
```

```text
ML Model Drift & Release Guard — PASS
as-of: 2026-12-20T12:00:00Z · generated_at: 2026-12-20T10:00:00Z · environment: prod · policy source: file · fingerprint: 4fdcdd2f6dcab5a35d5007f9d6eb1982b40a0cfc608eca4e4aecb07a493d7d88
checks run: 204 · skipped: 0 
failures: 0 · warnings: 0 · waived: 0 · features: 4 (0 drifted, worst PSI 0.001089) · segments: 2 · evaluation rows: 2000

Feature drift (PSI / KS / TVD / JSD)
- age_years (numeric): PSI 0.001089 · KS None · TVD None · JSD None
- monthly_income (numeric): PSI 0.00054 · KS None · TVD None · JSD None
- channel (categorical): PSI 0.00053 · KS None · TVD 0.01 · JSD 6.6e-05
- tenure_months (numeric): PSI 0.000232 · KS None · TVD None · JSD None

Score drift: PSI 0.00022 · KS None · mean shift 0.005 · positive-rate shift 0.01
Performance: accuracy 0.85 · precision 0.888889 · recall 0.8 · F1 0.842105 · FPR 0.1 · FNR 0.2 (n=2000)
- segment segment-a: rows 1000 · recall 0.8 · precision 0.888889 · F1 0.842105
- segment segment-b: rows 1000 · recall 0.8 · precision 0.888889 · F1 0.842105
Calibration: ECE 0.01 · MCE 0.01 · Brier 0.16 (n=2000)

Findings
- none

Remediation plan (failures first)
- Nothing to remediate.
```

## Breaking: FAIL (exit 1)

```bash
python3 scripts/ml_drift_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
```

84 failures and 26 warnings: unknown field, duplicate feature, PSI/TVD/JSD
drift, bin-edge mismatch, type change, missing/new feature, leakage
(unavailable + delayed + importance/AUC), schema-hash mismatch, score
drift, metric floors, baseline regression, segment floors/disparity and
segment-sum inconsistency, calibration error, immature labels, train/test
overlap, preprocessing and temporal leakage, unpinned artifact, unsafe
canary, no rollback, self-approval, incomplete monitoring, dangling
monitored feature, missing per-feature evidence on the brand-new feature,
and a declared summary that disagrees with recomputation. First 45 lines:

```text
ML Model Drift & Release Guard — FAIL
as-of: 2026-12-20T12:00:00Z · generated_at: 2026-12-20T10:00:00Z · environment: prod-eu.secret · policy source: default · fingerprint: 7dbade0ee254472323f7759a22e706e32fd08b16a6a1b0496330f4e674d19c5d
checks run: 238 · skipped: 4 {'psi_bin_edge_mismatch': 1, 'feature_drift_no_evidence': 2, 'missing_rate_not_exported': 1}
failures: 84 · warnings: 26 · waived: 0 · features: 5 (2 drifted, worst PSI 2.536957) · segments: 3 · evaluation rows: 2000

Feature drift (PSI / KS / TVD / JSD)
- age_years (numeric): PSI 1.155958 · KS None · TVD None · JSD None · DRIFTED
- monthly_income (numeric): PSI None · KS None · TVD None · JSD None
- channel (categorical): PSI 2.536957 · KS None · TVD 0.7 · JSD 0.276825 · DRIFTED
- tenure_months (numeric): PSI 0.000232 · KS None · TVD None · JSD None
- brand.new.feature (numeric): PSI None · KS None · TVD None · JSD None

Score drift: PSI 1.231089 · KS None · mean shift 0.38 · positive-rate shift 0.5
Performance: accuracy 0.3 · precision 0.428571 · recall 0.230769 · F1 0.3 · FPR 0.571429 · FNR 0.769231 (n=2000)
- segment segment-a: rows 1000 · recall 0.012346 · precision 0.1 · F1 0.021978
- segment tiny.segment: rows 4 · recall 0.5 · precision 0.5 · F1 0.5
- segment empty-segment: rows 0 · recall None · precision None · F1 None
Calibration: ECE 0.7 · MCE 0.7 · Brier 0.65 (n=2000)

Findings
- [fail] schema-validation export:export — unknown fields in export: ['unknown_exporter_field']
- [fail] duplicate-id feature:age_years — duplicate feature_id 'age_years'; first copy kept
- [fail] feature-drift feature:age_years — PSI 1.155958 >= fail threshold 0.25
- [fail] declared-summary-mismatch feature:age_years — declared_psi 0.01 != recomputed 1.155958
- [fail] cross-consistency feature:age_years — serving_mean vs current bin-midpoint mean 66.0 disagree by 24.0 > 20.0
- [fail] missing-value-shift feature:age_years — missing-rate delta 0.19 > 0.02
- [fail] out-of-range-rate feature:age_years — out-of-range rate 0.3 > 0.01
- [fail] feature-staleness feature:age_years — freshness 200.0h > 24h
- [fail] training-serving-skew feature:age_years — serving mean is 4.5 training std from training mean
- [fail] label-leakage feature:age_years — feature is not available at prediction time
- [fail] label-leakage feature:age_years — feature arrives 48.0h after prediction time
- [fail] label-leakage feature:age_years — importance 0.9 with univariate AUC 0.995 / correlation 0.99: leakage signal
- [warn] id-like-feature feature:age_years — ID-like feature used as model input
- [fail] feature-type-change feature:monthly_income — type changed numeric -> categorical
- [fail] cross-consistency feature:monthly_income — type numeric contradicts current_type categorical
- [fail] bin-edge-mismatch feature:monthly_income — reference/current bin edges or bin counts differ; PSI not computed
- [fail] declared-summary-mismatch feature:monthly_income — declared_psi 0.00054 != recomputed None
- [fail] feature-drift feature:channel — categorical PSI 2.536957 >= fail threshold 0.25
- [fail] feature-drift feature:channel — TVD 0.7 >= fail threshold 0.2
- [fail] feature-drift feature:channel — JSD 0.276825 >= fail threshold 0.1
- [fail] declared-summary-mismatch feature:channel — declared_psi 0.00053 != recomputed 2.536957
- [fail] missing-feature feature:tenure_months — feature in reference but missing from current
- [warn] cross-consistency feature:tenure_months — in_current is false but current evidence counts are present
- [warn] new-feature feature:brand.new.feature — feature in current but not in reference
- [warn] missing-evidence feature:brand.new.feature — reference_type not exported; the corresponding check cannot run and omitted evidence never earns a clean PASS
```

353 tests: hand-computed PSI/KS/TVD/JSD/ECE/Brier/Wilson/confusion
math, every rule family, required-evidence omissions, token
denominators, cross-section contradictions (evidence vs missing
rates, moments vs bin support/samples/CDFs), embedded-policy
weakening, Brier skill, schema attacks (unknown fields at every level,
present-but-null, booleans-as-numbers, duplicate ids), every policy
hard floor, waiver attacks (self-approval, initials, diminutives,
homoglyphs, filler, expiry), masking leaks (dotted/escaped ids,
structural-valued typed ids), fingerprint properties, docs/registry/
template sync, and CLI exit codes/formats.

## Limits

The gate judges the export, not the live system. AUC and calibration
slope/intercept are declared-only (AUC warns as unverifiable). Brier
from bins assumes bin-mean predictions. Leakage detection covers the
documented signals only. See `SKILL.md` and `docs/protocol.md`.
