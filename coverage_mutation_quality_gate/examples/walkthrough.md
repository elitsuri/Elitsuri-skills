# Walkthrough

All output below is real, captured from the shipped script (v1.2.1)
against the shipped examples at `--now 2026-12-20T12:00:00Z`. The
healthy export has 6 files (2 critical), diff coverage on 3 changed
files, 60 mutants across all files (52 killed, 5 survived outside
critical files, 1 timeout, 1 no_coverage, 1 justified ignored), 2
justified exclusions, 30 passing tests, declared metrics matching
recomputation, and a slightly weaker baseline. Note
`policy source: file`: pin policy with `--policy` for a real gate and
pin `"waivers": []` explicitly, since omitted fields merge from any
embedded policy (weaker-than-default embedded values fail unpinned
and warn when merged; see `docs/protocol.md`).

## Healthy: PASS (exit 0)

```bash
python3 scripts/coverage_mutation_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
```

```text
Coverage & Mutation Quality Gate — PASS
as-of: 2026-12-20T12:00:00Z · generated_at: 2026-12-20T10:00:00Z · environment: prod · policy source: file · fingerprint: aab1e0e73ee7655989faaa7df922742787ec0a66a1677f72e2e3d0f99a2b8737
checks run: 1231 · skipped: 0 {}
failures: 0 · warnings: 0 · waived: 0 · files: 6 · mutants: 60 · tests: 30

Metrics
- line coverage 0.925 (1110/1200) · median file 0.93
- branch coverage 0.866667 (208/240, evidence 6/6) · function coverage 0.933333 (112/120, evidence 6/6)
- diff coverage 0.933333 (56/60, evidence 3/3)
- mutation score 0.896552 (denominator 58) · effective 0.881356 (denominator 59) · files touched 6/6
- excluded share 0.111111 (150/1350) · generated share 0.0 · combined unmeasured share 0.111111
- mutation line coverage 1.0 (1200/1200) · critical/high 1.0 (750/750) · non-killed share 0.133333 · inconclusive 0.05 · ineligible mutants 0
- tests {'passed': 30, 'failed': 0, 'skipped': 0, 'xfail': 0, 'xpass': 0} · skipped share 0.0 · flaky rate 0.0 · duration 3000ms
- worst files: src/legacy.py=0.7, src/util.py=0.9, src/report.py=0.92, src/api.py=0.94, src/payments.py=0.97
- critical: line 0.974 (487/500, 2 files, 13 uncovered)
- high: line 0.94 (235/250, 1 files, 15 uncovered)
- normal: line 0.908571 (318/350, 2 files, 32 uncovered)
- low: line 0.7 (70/100, 1 files, 30 uncovered)

Findings
- none

Remediation plan (critical first)
- Cover 9 uncovered line(s) in critical file src/payments.py (291/300).
- Cover 4 uncovered line(s) in critical file src/auth.py (196/200).
```

## Breaking: FAIL (exit 1)

`examples/breaking.json` is a bad run: stale export, embedded policy
trying to weaken floors past their hard bounds, declared coverage /
mutation / test counts lying about recomputation, critical files at
0.60–0.67 line coverage hidden behind a better-looking average,
partial branch/function/diff evidence, survived and ignored mutants
in critical code, a critical file excluded with a filler
justification, generated-code exclusion without evidence, a large
generated file without generated evidence, failed / skipped / xpass /
flaky tests, zero-assertion tests, heavy baseline churn, and
regression against baseline.

```bash
python3 scripts/coverage_mutation_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
```

```text
Coverage & Mutation Quality Gate — FAIL
as-of: 2026-12-20T12:00:00Z · generated_at: 2026-12-10T10:00:00Z · environment: prod · policy source: embedded · fingerprint: 83bfd98efad91a04eebba63fcc7c71d3c4272c414c4b5c196bd376e2a850e61d
checks run: 803 · skipped: 0 {}
failures: 46 · warnings: 7 · waived: 0 · files: 6 · mutants: 34 · tests: 20

Metrics
- line coverage 0.726316 (690/950) · median file 0.693333
- branch coverage 0.607692 (79/130, evidence 3/4) · function coverage 0.7 (49/70, evidence 3/4)
- diff coverage 0.4 (20/50, evidence 1/10)
- mutation score 0.454545 (denominator 22) · effective 0.357143 (denominator 28) · files touched 2/4
- excluded share 0.393443 (1200/3050) · generated share 0.486486 · combined unmeasured share 0.688525
- mutation line coverage 0.473684 (450/950) · critical/high 0.6 (450/750) · non-killed share 0.705882 · inconclusive 0.470588 · ineligible mutants 0
- tests {'passed': 12, 'failed': 3, 'skipped': 4, 'xfail': 0, 'xpass': 1} · skipped share 0.2 · flaky rate 0.2 · duration 8000000ms
- worst files: src/auth.py=0.6, src/payments.py=0.666667, src/api.py=0.72, src/util.py=0.95
- critical: line 0.64 (320/500, 2 files, 180 uncovered)
- high: line 0.72 (180/250, 1 files, 70 uncovered)
- normal: line 0.95 (190/200, 1 files, 10 uncovered)

Findings
- [FAILURE] baseline-file-set (global): only 2/6 files paired with baseline (rate 0.333333, 2 new, 2 deleted) below floor 0.6
- [FAILURE] baseline-regression (global): line coverage dropped 0.203684 vs baseline (0.93 -> 0.726316)
- [FAILURE] baseline-regression (global): mutation score dropped 0.445455 vs baseline (0.9 -> 0.454545)
- [FAILURE] criticality-coverage (critical): critical line coverage 0.64 (320/500) below floor 0.9
- [FAILURE] criticality-coverage (high): high line coverage 0.72 (180/250) below floor 0.85
- [FAILURE] dangling-reference (src/ghost.py): diff entry references a file not in files[]
- [FAILURE] declared-metric-mismatch (global): declared line_coverage=0.99 vs recomputed 0.726316 (tolerance 0.005)
- [FAILURE] declared-metric-mismatch (global): declared mutation_score=0.98 vs recomputed 0.454545 (tolerance 0.005)
- [FAILURE] declared-metric-mismatch (global): declared tests_passed=20 vs recomputed 12
- [FAILURE] diff-coverage (global): diff coverage 0.4 (20/50) below floor 0.8
- [FAILURE] diff-coverage (src/auth.py): critical file diff coverage 0.4 (20/50) below critical floor 0.9
- [FAILURE] duration-budget (global): total duration 8000000ms above budget 3600000ms
- [FAILURE] effective-mutation-score (global): effective mutation score 0.357143 (10/28 incl. no_coverage) below floor 0.6
- [FAILURE] excluded-critical-file (src/secret_core.py): critical file excluded from coverage
- [FAILURE] exclusion-justification (src/gen2.py): generated exclusion without generated_evidence
- [FAILURE] exclusion-justification (src/secret_core.py): exclusion justification is filler/vague/too short
- [FAILURE] failed-tests (global): 3/20 tests failed
- [FAILURE] file-coverage (src/api.py): high file line coverage 0.72 (180/250, 70 uncovered) below floor 0.85
- [FAILURE] file-coverage (src/auth.py): critical file line coverage 0.6 (120/200, 80 uncovered) below floor 0.9
- [FAILURE] file-coverage (src/payments.py): critical file line coverage 0.666667 (200/300, 100 uncovered) below floor 0.9
- [FAILURE] file-regression (src/api.py): line coverage dropped 0.22 vs baseline (0.94 -> 0.72)
- [FAILURE] file-regression (src/auth.py): line coverage dropped 0.37 vs baseline (0.97 -> 0.6)
- [FAILURE] flaky-rate (global): flaky rate 0.2 (4/20) above cap 0.05
- [FAILURE] generated-evidence (src/gen_blob.py): generated file without generated_evidence and a substantive generated_justification
- [FAILURE] generated-share (global): generated executable share 0.486486 (900/1850) above cap 0.3
- [FAILURE] ignored-mutant (bmut-029): ignored mutant without substantive justification
- [FAILURE] ignored-mutant (bmut-030): ignored mutant without substantive justification
- [FAILURE] ignored-mutant (bmut-031): ignored mutant without substantive justification
- [FAILURE] ignored-mutant (global): ignored mutant share 0.088235 above cap 0.05
- [FAILURE] inconclusive-mutant-share (global): combined inconclusive mutant share 0.470588 above cap 0.25
- [FAILURE] mutation-score (global): mutation score 0.454545 (10/22 killed/(killed+survived+timeout)) below floor 0.7
- [FAILURE] non-killed-share (global): combined non-killed mutant share 0.705882 above cap 0.4
- [FAILURE] partial-branch-evidence (global): branch counts cover 650/950 executable lines (rate 0.684211, files 3/4) below evidence floor 0.9
- [FAILURE] partial-diff-evidence (global): eligible diff entries 1/10 (rate 0.1) below evidence floor 0.9
- [FAILURE] partial-function-evidence (global): function counts cover 700/950 executable lines (rate 0.736842, files 3/4) below evidence floor 0.9
- [FAILURE] partial-mutation-evidence (global): mutants touch files holding 450/950 executable lines (rate 0.473684) below floor 0.5
- [FAILURE] partial-mutation-evidence (global): mutants touch critical/high files holding 450/750 executable lines (rate 0.6) below floor 0.8
- [FAILURE] policy-weakening (global): policy min_line_coverage=0.1 is below hard floor 0.5; hard floor applied
- [FAILURE] policy-weakening (global): policy max_excluded_share=0.99 exceeds hard cap 0.5; hard cap applied
- [FAILURE] skipped-share (global): skipped share 0.2 (4/20) above cap 0.1
- [FAILURE] stale-export (global): export is 242.0h old, max_age_hours=72
- [FAILURE] survived-critical-mutant (src/auth.py): 2 survived mutant(s) in critical file
- [FAILURE] timeout-share (global): timeout mutant share 0.117647 above cap 0.1
- [FAILURE] unmeasured-share (global): combined generated+excluded share 0.688525 (2100/3050) above cap 0.35
- [FAILURE] xpass-tests (global): 1/20 unexpected passes (xpass)
- [FAILURE] zero-assertion-share (global): zero-assertion share 0.25 (4/16) above cap 0.1
- [WARNING] diff-ineligible-entries (global): 1/2 diff entries are on generated/zero-executable/unknown files and excluded from diff coverage
- [WARNING] inconclusive-critical-mutant (src/auth.py): 1 runtime_error mutant(s) in critical file; inconclusive, never counted as killed
- [WARNING] inconclusive-critical-mutant (src/auth.py): 2 timeout mutant(s) in critical file; inconclusive, never counted as killed
- [WARNING] low-operator-score (conditional): operator score 0.454545 (10/22) far below mutation floor
- [WARNING] no-coverage-share (src/auth.py): 2 no_coverage mutant(s) in critical file
- [WARNING] partial-declared-metrics (global): only 4/10 declared metrics present for cross-check
- [WARNING] zero-executable-files (global): 1/5 eligible files have 0 executable lines and are excluded from denominators

Remediation plan (critical first)
- Cover 100 uncovered line(s) in critical file src/payments.py (200/300).
- Cover 80 uncovered line(s) in critical file src/auth.py (120/200).
- Kill 2 survived mutant(s) in critical file src/auth.py with stronger assertions.
- Fix baseline-file-set (global): only 2/6 files paired with baseline (rate 0.333333, 2 new, 2 deleted) below floor 0.6
- Fix baseline-regression (global): line coverage dropped 0.203684 vs baseline (0.93 -> 0.726316)
- Fix criticality-coverage (critical): critical line coverage 0.64 (320/500) below floor 0.9
- Fix dangling-reference (src/ghost.py): diff entry references a file not in files[]
- Fix declared-metric-mismatch (global): declared line_coverage=0.99 vs recomputed 0.726316 (tolerance 0.005)
- Fix diff-coverage (global): diff coverage 0.4 (20/50) below floor 0.8
- Fix duration-budget (global): total duration 8000000ms above budget 3600000ms
- Fix effective-mutation-score (global): effective mutation score 0.357143 (10/28 incl. no_coverage) below floor 0.6
- Fix excluded-critical-file (src/secret_core.py): critical file excluded from coverage
- Fix exclusion-justification (src/gen2.py): generated exclusion without generated_evidence
- Fix failed-tests (global): 3/20 tests failed
- Fix file-coverage (src/api.py): high file line coverage 0.72 (180/250, 70 uncovered) below floor 0.85
- Fix file-regression (src/api.py): line coverage dropped 0.22 vs baseline (0.94 -> 0.72)
- Fix flaky-rate (global): flaky rate 0.2 (4/20) above cap 0.05
- Fix generated-evidence (src/gen_blob.py): generated file without generated_evidence and a substantive generated_justification
- Fix generated-share (global): generated executable share 0.486486 (900/1850) above cap 0.3
- Fix ignored-mutant (bmut-029): ignored mutant without substantive justification
- Fix inconclusive-mutant-share (global): combined inconclusive mutant share 0.470588 above cap 0.25
- Fix mutation-score (global): mutation score 0.454545 (10/22 killed/(killed+survived+timeout)) below floor 0.7
- Fix non-killed-share (global): combined non-killed mutant share 0.705882 above cap 0.4
- Fix partial-branch-evidence (global): branch counts cover 650/950 executable lines (rate 0.684211, files 3/4) below evidence floor 0.9
- Fix partial-diff-evidence (global): eligible diff entries 1/10 (rate 0.1) below evidence floor 0.9
- Fix partial-function-evidence (global): function counts cover 700/950 executable lines (rate 0.736842, files 3/4) below evidence floor 0.9
- Fix partial-mutation-evidence (global): mutants touch files holding 450/950 executable lines (rate 0.473684) below floor 0.5
- Fix policy-weakening (global): policy min_line_coverage=0.1 is below hard floor 0.5; hard floor applied
- Fix skipped-share (global): skipped share 0.2 (4/20) above cap 0.1
- Fix stale-export (global): export is 242.0h old, max_age_hours=72
```
