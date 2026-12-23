# Protocol — Coverage & Mutation Quality Gate v1.2.1

Offline, read-only, stdlib-only. The gate reads one normalized JSON
export of a test run, recomputes every metric from raw counts, and
decides a verdict. It never runs tests, never uses the network, and
never writes files.

## Verdicts and exit codes

| Verdict | Meaning | Exit |
|---|---|---|
| `PASS` | No failures, warnings, or waived findings | 0 |
| `PASS_WITH_WAIVERS` | Failures exist but all are validly waived | 1 |
| `PASS_WITH_WARNINGS` | No failures, at least one warning | 1 |
| `FAIL` | At least one unwaived failure | 1 |
| (input/usage error) | Malformed JSON/policy/CLI, hostile input | 2 |

Precedence: FAIL > PASS_WITH_WAIVERS > PASS_WITH_WARNINGS > PASS.
Exit 2 covers: invalid UTF-8, invalid JSON, duplicate JSON keys,
NaN/Infinity (including overflow like `1e999`), integers over 18
digits, nesting over 100 levels, lone surrogates, strings over 10,000
chars, input over 25 MB, export not an object, missing/naive/invalid
`generated_at`, naive `--now`, unreadable files, and a `--policy` file
that is not an object, has unknown fields (the field name is never
echoed), or has non-numeric values / non-list waivers. Exit 2 never
prints a traceback. Timestamps whose UTC conversion overflows the
representable range (e.g. `9999-12-31T23:00:00-12:00`,
`0001-01-01T00:00:00+14:00`) are exit 2 for `generated_at`/`--now`
and an `invalid-waiver` finding for waiver `expires_at`.

The `fingerprint` subcommand is **informational only**: it prints the
canonical fingerprint and exits 0 for any parseable export, even one
whose verdict is FAIL. Use `check` for the gate exit code.

Input cap is 25 MB (raised from 5 MB in v1.1.0: realistic monorepo
exports exceed 5 MB). Work stays bounded by the entity caps
(10,000 files, 100,000 mutants/tests), the 10,000-char string cap,
and linear-time masking/fingerprinting. Measured on a 5,000-file /
30,000-mutant export with 5,000 findings: the masking increment
itself is ~0.56s, but a full masked check takes ~2.8s end to end —
masking is near-linear, not free.

## Export schema

Unknown fields anywhere are `schema-validation` failures. Wrong types
(booleans are not integers/numbers), present-but-null non-nullable
values, and invalid enums are failures; the offending entity is
skipped or defaulted as noted and evaluation continues. Nullable
scalars (may be `null` or absent): `branches_total`,
`branches_covered`, `functions_total`, `functions_covered` (each pair
must be both measured or both null), mutant `justification`, test
`rerun_count`, test `assertions`, every `declared_metrics` value, and
baseline `line_coverage`/`mutation_score`, file
`generated_justification`, mutant `line`/`column`.

### Top level

| Field | Type | Notes |
|---|---|---|
| `schema_version` | int | Must be the integer 1 if present (`true`/`1.0` rejected) |
| `generated_at` | string | Required, timezone-aware ISO-8601 |
| `environment` | string | Optional, echoed |
| `origin` | string | Optional, echoed; masked in `--masked` |
| `files` | list | Required (see below) |
| `diff` | object | Optional; absent = missing-evidence warning |
| `mutants` | list | Optional; absent/empty = missing-evidence warning |
| `excluded_files` | list | Optional, default `[]`; null is a failure |
| `tests` | list | Required |
| `declared_metrics` | object | Optional; absent/partial warns |
| `baseline` | object | Optional; absent/null = missing-evidence warning + skipped check, never a clean PASS |
| `policy` | object | Optional embedded policy (exporter-controlled) |

### files[]

`path` (string), `criticality` (`critical|high|normal|low`),
`generated` (bool, default false), `generated_evidence` (bool),
`generated_justification` (nullable string), `executable_lines`,
`covered_lines` (ints), `branches_total`, `branches_covered`,
`functions_total`, `functions_covered` (nullable ints).
Duplicate paths after normalization (Unicode NFC, strip,
backslash→slash, lexical `.`/`..` resolution — `src/../src/util.py`
equals `src/util.py`, leading `..` kept — casefold, and zero-width
characters U+200B/U+200C/U+200D/U+FEFF removed, so
`src/util\u200b.py` equals `src/util.py`) fail and the
later copy is dropped. Covered > executable/total fails and is
clamped for recomputation, so reported ratios never exceed 1.0.
Negative counts fail. Caps: 10,000 files, 10,000,000 lines per file.

Generated files are excluded from coverage denominators, but the flag
is not free: every `generated: true` file requires
`generated_evidence: true` **and** a substantive
`generated_justification` (`generated-evidence`), a critical file
flagged generated fails outright (`generated-critical-file`), their
executable share of (eligible + generated) is capped
(`generated-share`), and the **combined** generated+excluded share of
the total executable universe (eligible + generated + excluded) is
capped by `max_unmeasured_share` (`unmeasured-share`) so the two
hiding places cannot be stacked. Zero-executable eligible files are
excluded from denominators, counted, and warned about. Criticality
labelling must be meaningful at scale: a codebase with ≥1,000
non-generated executable lines and no critical/high files warns
(`no-important-files`), and one where critical/high files hold a
token share (<5% of non-generated executable lines, reported as
honest n/N plus `important_share`) warns (`token-important-share`) —
a token critical file plus a huge well-covered normal file must not
dilute a relabelled, weakly covered file into a clean PASS. Below
1,000 lines the share is not judged (small codebases are noisy);
per-file/per-criticality floors and the baseline checks still apply.
No files / no scored files / no tests = `empty-export`.

### diff

`{"changed_files_total": int, "files": [{"path", 
"changed_executable_lines", "changed_covered_lines"}]}`.
Only **eligible** entries (known, non-generated, executable > 0)
count toward diff coverage and the evidence rate
(eligible entries / `changed_files_total`; below
`min_diff_evidence_rate` fails as `partial-diff-evidence`).
Entries on generated/zero-executable/unknown/excluded files are
flagged (`diff-ineligible-entries`, plus `dangling-reference` when
unknown/excluded) and excluded — a diff touching only generated code
leaves diff coverage unchecked (warn + skipped), never a clean PASS.
`changed_files_total` 0 or absent diff warns (unchecked, skipped).
Entries are cross-checked against the file's own counts:
`changed_executable_lines` above the file's `executable_lines`, or
`changed_covered_lines` above its `covered_lines`, is the unwaivable
`diff-inconsistency` integrity failure (clamped for scoring).
Weighted diff coverage = Σcovered/Σexecutable over eligible entries;
critical files in the diff must also meet
`critical_min_line_coverage`.

### mutants[]

`id`, `path`, `operator`, `status`
(`killed|survived|timeout|no_coverage|compile_error|runtime_error|ignored`),
optional `justification`, optional `line`/`column` (ints ≥ 1).
Duplicate ids fail (ids are whitespace-trimmed before comparison);
unknown paths fail (`dangling-reference`). Cap 100,000.

Mutants on generated, zero-executable, or unknown files are
**excluded from every score** so they cannot dilute survivors;
material volume (> max(5, 10% of mutants)) fails
(`ineligible-mutants`), small volume warns. All shares below use
eligible mutants as the denominator.

- mutation score = killed / (killed + survived + timeout).
  **Timeouts are never kills.**
- effective score = killed / (killed + survived + timeout + no_coverage).
- `no_coverage`, `ignored`, compile/runtime-error, and timeout shares
  are capped individually, **and** combined: non-killed share
  (everything not killed) ≤ `max_non_killed_share`, inconclusive
  share (timeout + no_coverage + ignored + errors) ≤
  `max_inconclusive_mutant_share`. Sitting at every individual cap
  at once still fails.
- Duplicate substance cannot dilute: two mutants at the same
  file+operator+line(+column) fail unwaivably (`duplicate-mutant`);
  density caps fail (`mutant-density`) above max(25, executable/2)
  mutants per file+operator or max(50, executable) per file, so 200
  identical killed mutants on one file fail even without line data.
- Survived mutants in critical files fail per file; `no_coverage` in
  critical files warns per file; inconclusive mutants in critical
  files (`timeout`, `compile_error`, `runtime_error`) also warn per
  file and status (`inconclusive-critical-mutant`) — they are never
  kills and must not pass silently in critical code.
- Ignored mutants need a substantive justification (see below).
- Evidence is threefold, all must pass: file coverage = distinct
  eligible files touched / eligible files ≥
  `min_mutation_file_coverage`; **line coverage** = executable lines
  in touched files / eligible executable lines ≥
  `min_mutation_line_coverage`; **important coverage** = the same
  restricted to critical/high files ≥
  `min_important_mutation_coverage`. Mutants only on the smallest
  files, or none on critical/high code, fail
  (`partial-mutation-evidence`).
- Scored mutants below `min_mutants_for_score` warn.
- Per-operator and per-criticality breakdowns are reported; an
  operator with ≥10 scored mutants scoring >0.2 below the floor warns.

### excluded_files[]

`path`, `executable_lines`, `criticality`, `reason_category`
(`generated|vendor|test_fixture|migration|legacy|other`),
`justification`, `generated_evidence` (bool). Excluded share =
excluded executable / (eligible + generated + excluded executable).
Excluding a critical file fails. `generated` category requires
`generated_evidence: true`. Justifications must be substantive
(≥20 chars, ≥4 distinct words, not filler/repeated-token padding;
`other` requires ≥40 chars). A path both included and excluded fails.

Justifications (exclusions, generated files, ignored mutants, waiver
reasons) are **shape-checked, not semantically verified**: the gate
rejects filler, repetition, and vagueness by length/word-shape
heuristics, but a fluent nonsense word salad of the right shape will
pass. Treat a passing justification as "present and non-trivial",
never as "true"; semantic review stays with humans.

### tests[]

`id`, `status` (`passed|failed|skipped|xfail|xpass`), `duration_ms`
(int), `flaky` (bool), `rerun_count` (nullable int), `assertions`
(nullable int). Ids are whitespace-trimmed before duplicate
comparison. Failed tests fail; `xpass` fails; skipped share, **xfail
share** (`max_xfail_share`), flaky rate (flaky flag or
rerun_count > 0), total duration, and zero-assertion share are
capped. Reruns are capped per test (`max_reruns_per_test`) and in
total (more reruns than tests fails). Assertion evidence is floored
over non-skipped tests: measured on none warns
(`missing-assertion-evidence`, skipped check), below
`min_assertion_evidence_rate` fails (`partial-assertion-evidence`).
Rerun/flaky evidence is floored the same way over non-skipped tests
(`rerun_evidence` n/N is reported): `rerun_count` null/absent on
every non-skipped test warns (`missing-flaky-evidence`, skipped
check — the `flaky` flag alone is not rerun evidence), and measured
below `min_rerun_evidence_rate` fails (`partial-flaky-evidence`).
Nearly all durations zero (≥90% of non-skipped, at least `min_tests`)
warns (`missing-duration-evidence`). Fewer than `min_tests` warns.
Cap 100,000 tests, 86,400,000 ms per test.

### declared_metrics

Any of `line_coverage`, `branch_coverage`, `function_coverage`,
`diff_coverage`, `mutation_score`, `effective_mutation_score`
(ratios in [0,1]) and `tests_total`, `tests_passed`, `tests_failed`,
`tests_skipped` (ints). Each present value is cross-checked against
recomputation (ratios within `declared_tolerance`, counts exact).
Mismatch — or declaring an unmeasured metric — is the unwaivable
`declared-metric-mismatch`. Absent/empty warns; partial warns with
n/N. Declared values are never used as inputs.

### baseline

Absent or `null` baseline warns (`missing-baseline-evidence`) and is
counted as a skipped check — regression and criticality-downgrade
checks are unchecked, so it is never a clean PASS, exactly like
missing diff/mutation/declared/assertion evidence.

`{"label", "line_coverage", "mutation_score", "files":
[{"path", "line_coverage", "criticality"?}]}`. Paired comparison on
normalized paths present in both baseline and scored candidate files
**with measured baseline coverage**; a null baseline `line_coverage`
counts as unpaired (warned, counted in
`baseline_null_coverage_files`), never silently dropped.
New/deleted files are counted. Paired share of the union below
`min_baseline_paired_rate` **fails** (`baseline-file-set`); below
0.85 warns. Baseline `criticality` is enforced: a file downgraded
(e.g. critical → low), flagged generated, excluded, or deleted
relative to a critical/high baseline entry fails
(`criticality-downgrade`). Per-file drop over
`max_file_regression_drop` fails (over half warns). Overall line /
mutation drop over `max_regression_drop` fails.

## Coverage recomputation

Micro (denominator-weighted) line/branch/function coverage over scored
(non-generated, executable > 0) files; branch/function evidence rate is
**executable-line-weighted** (measured files' executable lines / scored
executable lines), so a huge unmeasured file cannot hide behind tiny
measured ones; the file-count rate is also reported and warns when
below 0.5 while the line rate passes. Missing everywhere warns +
skipped; partial below the evidence floor fails. Plausibility:
`branches_total` below max(2, executable/100) on a ≥100-line file
fails (`implausible-branch-evidence` — 1/1 branches on a 1000-line
file is not evidence); `functions_total` below max(2, executable/500)
on a ≥500-line file warns (`implausible-function-evidence`). Per-criticality micro floors and per-file floors
(critical/high fail, normal/low warn). Median per-file line coverage
and the five worst files are reported. Every rate ships its n/N
denominator in the report; `checks_run` and `skipped_checks` account
for what was and was not checked.

## Policy

Embedded `policy` merges under `--policy` file values (file wins per
key; `policy_source` reports `file+embedded` when embedded values
actually contribute). Pin `--policy` and `"waivers": []` for a real
gate. Each key has a default and a hard bound the export cannot
weaken: attempting past the bound clamps to the bound and fails as
`policy-weakening` (unwaivable). Unknown embedded keys fail as
`schema-validation`; unknown `--policy` keys are exit 2 without
echoing the name.

Weaker-than-default values inside the hard bound are **never a
silent clean PASS**, and the finding names every weakened key:

- embedded-sourced with no `--policy` file at all: **FAIL**
  `policy-weakening` (the exporter may not weaken its own gate
  unpinned);
- embedded-sourced merged in beside a `--policy` file that did not
  pin the key: **WARN** `policy-weakening`;
- `--policy`-file-sourced: **WARN** `policy-weakening` (the
  operator's deliberate choice, still never silent).

Stricter-than-default values are always fine. Waivers sourced from
the embedded policy warn (`embedded-policy-waivers`) unless
`--policy` pins `waivers` explicitly.

| Key | Default | Hard bound |
|---|---|---|
| `min_line_coverage` | 0.8 | floor 0.5 |
| `min_branch_coverage` | 0.7 | floor 0.4 |
| `min_function_coverage` | 0.8 | floor 0.5 |
| `min_diff_coverage` | 0.8 | floor 0.5 |
| `min_mutation_score` | 0.7 | floor 0.4 |
| `min_effective_mutation_score` | 0.6 | floor 0.3 |
| `critical_min_line_coverage` | 0.9 | floor 0.7 |
| `high_min_line_coverage` | 0.85 | floor 0.6 |
| `normal_min_line_coverage` | 0.75 | floor 0.4 |
| `low_min_line_coverage` | 0.5 | floor 0.2 |
| `max_excluded_share` | 0.2 | cap 0.5 |
| `max_generated_share` | 0.3 | cap 0.6 |
| `max_no_coverage_share` | 0.2 | cap 0.5 |
| `max_ignored_share` | 0.05 | cap 0.2 |
| `max_mutant_error_share` | 0.1 | cap 0.3 |
| `max_timeout_share` | 0.1 | cap 0.3 |
| `max_skipped_share` | 0.1 | cap 0.3 |
| `max_flaky_rate` | 0.05 | cap 0.2 |
| `max_zero_assertion_share` | 0.1 | cap 0.4 |
| `max_total_duration_ms` | 3600000 | cap 86400000 |
| `min_branch_evidence_rate` | 0.9 | floor 0.5 |
| `min_function_evidence_rate` | 0.9 | floor 0.5 |
| `min_diff_evidence_rate` | 0.9 | floor 0.5 |
| `min_mutation_file_coverage` | 0.5 | floor 0.2 |
| `declared_tolerance` | 0.005 | cap 0.05 |
| `max_regression_drop` | 0.02 | cap 0.1 |
| `max_file_regression_drop` | 0.1 | cap 0.3 |
| `max_age_hours` | 72 | cap 720 |
| `max_waiver_days` | 90 | cap 365 |
| `min_mutants_for_score` | 20 | floor 5 |
| `min_tests` | 10 | floor 1 |
| `max_unmeasured_share` | 0.35 | cap 0.6 |
| `max_xfail_share` | 0.1 | cap 0.3 |
| `min_assertion_evidence_rate` | 0.9 | floor 0.5 |
| `min_rerun_evidence_rate` | 0.9 | floor 0.5 |
| `max_non_killed_share` | 0.4 | cap 0.65 |
| `max_inconclusive_mutant_share` | 0.25 | cap 0.5 |
| `min_mutation_line_coverage` | 0.5 | floor 0.2 |
| `min_important_mutation_coverage` | 0.8 | floor 0.4 |
| `max_reruns_per_test` | 5 | cap 50 |
| `min_baseline_paired_rate` | 0.6 | floor 0.3 |
| `waivers` | `[]` | list of waiver objects |

Freshness: age over `max_age_hours` fails (`stale-export`);
`generated_at` more than 1h in the future fails (`future-export`).

## Waivers

`{"rule", "subject", "requester", "approver", "reason",
"expires_at"}` inside policy. Valid only if: rule is known and not an
integrity rule; subject non-empty (`*` matches only `global`
findings; file subjects match exactly or after path normalization);
requester and approver are different people under Unicode-aware
folding (NFKD accent stripping, casefold, Cyrillic/Greek homoglyph
mapping, token order, initial forms like `Blair E.` vs
`E. Blair`/`Emma Blair`, title stripping — `Dr Emma Blair` —,
diminutive canonicalization — Bob/Robert, Bill/William,
Liz/Elizabeth, Mike/Michael, … — and token-subset matching —
`Emma Blair` vs `Emma Jane Blair`; deliberately **not** prefix
matching, so Ann/Anna and Chris/Christopher stay distinct people);
reason substantive; `expires_at` timezone-aware, in the future, and
within `max_waiver_days` by exact timedelta comparison (90 days +
23 hours exceeds a 90-day cap).
Invalid/expired waivers fail as `invalid-waiver`; a valid waiver
matching no failure warns as unused. Waived failures are marked, and
the best verdict with any waived finding is `PASS_WITH_WAIVERS`.

Integrity (unwaivable) rules: `schema-validation`,
`plausibility-cap`, `duplicate-file`, `duplicate-id`,
`dangling-reference`, `covered-exceeds-executable`,
`declared-metric-mismatch`, `empty-export`, `policy-weakening`,
`invalid-waiver`, `stale-export`, `future-export`,
`diff-inconsistency`, `duplicate-mutant`.

## Rules

| Rule | Meaning |
|---|---|
| `baseline-file-set` | Baseline and candidate file sets differ a lot; paired comparison is thin. |
| `baseline-regression` | Overall coverage/mutation dropped vs baseline beyond tolerance. |
| `branch-coverage` | Micro branch coverage below floor. |
| `covered-exceeds-executable` | Covered counts above executable/total counts, or negative counts. Unwaivable. |
| `criticality-coverage` | Per-criticality micro line coverage below its floor. |
| `criticality-downgrade` | Baseline critical/high file downgraded, generated, excluded, or deleted in the candidate. |
| `dangling-reference` | Mutant/diff entry referencing a file not in the export. Unwaivable. |
| `declared-metric-mismatch` | Declared aggregate disagrees with recomputation beyond tolerance. Unwaivable integrity failure. |
| `diff-coverage` | Weighted diff coverage below floor. |
| `diff-inconsistency` | Changed lines exceed the file's executable/covered lines. Unwaivable. |
| `diff-ineligible-entries` | Diff entries on generated/zero-executable/unknown files, excluded from diff coverage. |
| `duplicate-file` | Same normalized file path exported twice. Unwaivable. |
| `duplicate-id` | Duplicate mutant/test id. Unwaivable. |
| `duplicate-mutant` | Two mutants at the same file+operator+line(+column). Unwaivable. |
| `duration-budget` | Total test duration above budget. |
| `effective-mutation-score` | Effective score including no_coverage in the denominator below floor. |
| `embedded-policy-waivers` | Waivers came from the embedded (exporter-controlled) policy instead of a pinned --policy file. |
| `empty-export` | No files, no executable lines, or no tests. Unwaivable. |
| `excluded-critical-file` | A critical file was excluded from coverage. |
| `exclusion-justification` | Exclusion justification filler/vague, or generated exclusion without evidence. |
| `exclusion-share` | Excluded executable lines above share cap. |
| `failed-tests` | Failed tests present. |
| `file-coverage` | An individual critical/high file below its floor (normal/low files warn). |
| `file-regression` | A paired file's line coverage dropped sharply. |
| `flaky-rate` | Flaky/rerun tests above rate cap. |
| `function-coverage` | Micro function coverage below floor. |
| `future-export` | generated_at is in the future beyond clock skew. Unwaivable. |
| `generated-critical-file` | A critical file flagged generated, hiding it from coverage denominators. |
| `generated-evidence` | generated:true file without generated_evidence and a substantive generated_justification. |
| `generated-share` | Generated-flagged executable lines above share cap. |
| `ignored-mutant` | Ignored mutants unjustified or above share cap. |
| `implausible-branch-evidence` | Branch total implausibly low for the file's executable lines (e.g. 1 branch on 1000 lines). |
| `implausible-function-evidence` | Function total implausibly low for the file's executable lines. |
| `inconclusive-critical-mutant` | Timeout/compile-error/runtime-error mutant(s) in a critical file: inconclusive, never a kill, warned per file like no_coverage in critical files. |
| `inconclusive-mutant-share` | Combined inconclusive mutant share (timeout + no_coverage + ignored + errors) above cap. |
| `ineligible-mutants` | Mutants on generated/zero-executable/unknown files, excluded from scoring; material volume fails. |
| `invalid-waiver` | Waiver malformed, self-approved, filler reason, expired, over-long, or targeting an integrity rule. Unwaivable. |
| `line-coverage` | Micro line coverage below floor. |
| `low-operator-score` | An operator with enough mutants scores far below the mutation floor. |
| `missing-assertion-evidence` | Assertion counts measured on no non-skipped test; unchecked, never a clean PASS. |
| `missing-baseline-evidence` | No baseline section: regression and criticality-downgrade checks unchecked; never a clean PASS. |
| `missing-branch-evidence` | Branch coverage not measured anywhere. |
| `missing-declared-metrics` | No declared_metrics to cross-check. |
| `missing-diff-evidence` | No diff section: diff coverage unchecked; never a clean PASS. |
| `missing-duration-evidence` | Nearly all test durations are zero; duration evidence is not credible. |
| `missing-flaky-evidence` | rerun_count measured on no non-skipped test; flaky/rerun evidence unchecked, never a clean PASS. |
| `missing-function-evidence` | Function coverage not measured anywhere. |
| `missing-mutation-evidence` | No mutants: mutation quality unchecked; never a clean PASS. |
| `mutant-density` | Implausibly many mutants per file or per file+operator; identical mutants cannot dilute survivors. |
| `mutant-error-share` | Compile/runtime-error mutants above share cap. |
| `mutation-score` | Mutation score killed/(killed+survived+timeout) below floor. Timeouts are not kills. |
| `no-coverage-share` | no_coverage mutants above the share cap. |
| `no-important-files` | Large codebase with no critical/high files; criticality labelling is probably not meaningful. |
| `non-killed-share` | Combined non-killed mutant share (survived + timeout + no_coverage + ignored + errors) above cap. |
| `partial-assertion-evidence` | Assertion counts on too small a share of non-skipped tests. |
| `partial-branch-evidence` | Branch counts on too few files. |
| `partial-declared-metrics` | Only some declared metrics present. |
| `partial-diff-evidence` | Diff entries cover too small a share of changed files. |
| `partial-flaky-evidence` | rerun_count measured on too small a share of non-skipped tests. |
| `partial-function-evidence` | Function counts on too few files. |
| `partial-mutation-evidence` | Mutants touch too small a share of eligible files. |
| `plausibility-cap` | Counts beyond plausibility caps (hostile magnitudes, entity floods). Unwaivable. |
| `policy-weakening` | Policy attempted to weaken a threshold past its hard floor/cap; the hard bound was applied. Unwaivable. |
| `schema-validation` | Unknown fields, wrong types, present-but-null non-nullable values, or invalid enum values. Unwaivable. |
| `skipped-share` | Skipped tests above share cap. |
| `small-mutation-sample` | Too few scored mutants for a stable score. |
| `small-test-suite` | Fewer tests than min_tests. |
| `stale-export` | Export older than max_age_hours. Unwaivable. |
| `survived-critical-mutant` | Survived mutant(s) in a critical file. |
| `timeout-share` | Timeout mutants above share cap. |
| `token-important-share` | Large codebase (>=1000 non-generated executable lines) where critical+high files hold a token share (<5%) of executable lines; criticality labelling is probably not meaningful and dilution can hide weak files. |
| `unmeasured-share` | Combined generated+excluded executable share of the total executable universe above cap. |
| `xfail-share` | Expected-failure (xfail) tests above share cap. |
| `xpass-tests` | Unexpected passes (xpass) present. |
| `zero-assertion-share` | Tests with zero assertions above share cap. |
| `zero-executable-files` | Files with zero executable lines (excluded from denominators, counted). |

## Masked report

`--masked` pseudonymizes file paths, mutant/test ids, operators,
origin, environment, baseline label, justifications (including
generated justifications), waiver people/reasons/**subjects** (used,
unused, and case-variant), and unknown field names — including
dotted/path-like values and repr/JSON-escaped forms — using per-run
salted digests (`file-<8hex>` etc.). Structural keys are never
rewritten, even when a path equals a structural word; operator
breakdown keys are pseudonymized. The fingerprint is replaced with
`"masked"` so a candidate export cannot be confirmed against a
masked report. Counts, ratios, verdict, and rule names remain
visible. Masking is a single Aho-Corasick pass per report string
(near-linear in report size); waiver matching is indexed, not
quadratic.

## Fingerprint

SHA-256 over a canonical encoding of the export (entities sorted:
files/diff/excluded/baseline by normalized path, mutants/tests by id,
waivers sorted; int and float distinguished) plus effective and
attempted policy. Entity order does not affect it; any data or policy
change does.

## CLI

```
coverage_mutation_guard.py [check] <export.json|-> [--policy FILE]
    [--now ISO8601] [--masked] [--format text|json]   # default text
coverage_mutation_guard.py fingerprint <export.json|-> [--policy FILE] [--now ...]
    # informational only: exits 0 for any parseable export, even FAIL
coverage_mutation_guard.py explain <rule>
coverage_mutation_guard.py --help | --version
```

Output ordering is deterministic (findings sorted by severity class,
rule, subject; remediation critical-uncovered and survived-critical
first). Text output escapes every control/format character
(newline, carriage return, tab, ESC, other Cc/Cf/Zl/Zp) in echoed strings
as a visible `\n`/`\uXXXX` escape, so a path or environment cannot
forge a report line (log injection); JSON output is unchanged and
already safe. The tool is read-only and writes nothing.
