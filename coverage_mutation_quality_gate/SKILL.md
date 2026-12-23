---
name: coverage-mutation-quality-gate
description: Gate a test run offline over a normalized JSON export of coverage and mutation results — recompute line/branch/function coverage micro and per-file/per-criticality so a strong average cannot hide a broken critical file, weighted diff coverage with evidence floors, mutation score killed/(killed+survived+timeout) plus effective score including no_coverage (timeouts are never kills, survived critical mutants fail, ignored mutants need justification and are capped, mutants on generated files excluded from scoring, duplicate/density dilution fails, combined non-killed share capped, mutation sliver by files/lines/critical-lines fails, inconclusive timeout/error mutants in critical files warn), exclusion/generated-abuse checks (combined generated+excluded unmeasured share capped, critical generated/excluded files fail, generated flag needs evidence plus substantive justification, filler justifications rejected), diff cross-checked against file counts, test-run evidence (failed/xpass fail, skipped/xfail/flaky/rerun/duration/zero-assertion caps, assertion/rerun-evidence floors), missing-baseline and token-important-share warnings, baseline criticality-downgrade and churn gates, declared aggregates cross-checked against recomputation as an unwaivable integrity failure, paired baseline regression, strict schema (unknown fields, booleans-are-not-numbers, path-normalized duplicates incl. zero-width chars, dangling references, covered>executable, hostile magnitudes, duplicate JSON keys, stale/future/empty never clean-PASS), hard policy floors plus weaker-than-default policy never silently passing, audited expiring waivers with Unicode-aware self-approval folding (titles, diminutives, token subsets) that never yield a clean PASS, a control-char-escaped text report (no newline log injection), a near-linear masked shareable report with salted pseudonyms, a canonical order-insensitive fingerprint, honest n/N denominators, skipped-check accounting, and a prioritized remediation plan. Offline, read-only, no API keys, no network.
version: 1.2.1
---

# Coverage & Mutation Quality Gate

Use this skill before merging or releasing when a CI run exports coverage
and mutation results: given a normalized JSON export (schema in
`docs/protocol.md`), it recomputes every metric from raw per-file counts,
per-mutant statuses, and per-test outcomes, and decides PASS /
PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL. It never runs tests, never
touches the network, and never writes a file.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity (including
  `1e999`), nesting over 100 levels, lone surrogates, invalid UTF-8,
  input over 25 MB, hostile integer magnitudes, timestamps whose UTC
  conversion overflows the representable range, a malformed `--policy`
  file (unknown fields are never echoed), missing/naive `generated_at`,
  naive `--now` — always a clean error, never a traceback.
- **Unknown or missing data fails closed.** Unknown fields anywhere,
  wrong types (booleans are not numbers), present-but-null non-nullable
  values, and invalid enums are FAIL findings (`schema-validation`).
  Only named nullable scalars may be `null` (branch/function counts,
  `assertions`, `rerun_count`, declared/baseline ratios, mutant
  `justification`/`line`/`column`, `generated_justification`).
  `schema_version` must be the integer 1 (`true`/`1.0` rejected).
  Duplicate paths are detected after normalization (Unicode NFC, case,
  whitespace, lexical `./`/`../` resolution, backslashes, zero-width
  U+200B/U+200C/U+200D/U+FEFF removed); duplicate
  mutant/test ids (whitespace-trimmed) and dangling mutant/diff
  references fail. No files, no executable lines,
  or no tests is `empty-export` FAIL. Missing diff/mutation/branch/
  function/declared/baseline/assertion/rerun evidence warns and is
  counted as a skipped check — never a clean PASS; *partial* evidence
  below the evidence floors fails outright.
- **Declared aggregates are cross-checked, never trusted.** A
  `declared_metrics` value disagreeing with recomputation beyond
  tolerance is `declared-metric-mismatch`, an unwaivable integrity
  failure. Declaring a metric that was not measured also fails.
- **Honest denominators.** Line/branch/function coverage is
  denominator-weighted (micro) and also reported as per-file median and
  worst files; reported ratios never exceed 1.0. Branch/function
  evidence is executable-line-weighted with plausibility checks
  (1/1 branches on a 1000-line file fails). Generated files are
  excluded from coverage denominators but require evidence plus a
  substantive justification, a critical generated file fails, and the
  combined generated+excluded unmeasured share is capped so hiding
  places cannot stack. Diff entries are cross-checked against the
  file's own counts (impossible numbers are unwaivable) and
  generated/unknown diff entries never count. Mutation score is
  `killed/(killed+survived+timeout)` — timeouts are never kills — the
  effective score adds `no_coverage`, individual **and combined**
  non-killed/inconclusive shares are capped, mutants on
  generated/zero-executable files are excluded from scoring, duplicate
  mutant locations and implausible mutant density fail, and mutation
  evidence must cover files, executable lines, and critical/high lines.
  Test evidence floors cover xfail share, assertion and rerun_count
  measurement, rerun floods, and all-zero durations; baseline
  criticality downgrades, null baseline coverage, and heavy file
  churn fail; an absent baseline warns as missing evidence.
- **A strong average cannot hide a broken critical file.**
  Per-criticality micro floors and per-file floors (critical/high fail,
  normal/low warn), survived mutants in critical files fail,
  inconclusive timeout/compile-error/runtime-error mutants in
  critical files warn, critical-file diff coverage has its own floor,
  and at ≥1,000 non-generated executable lines a token critical/high
  share (<5%, `token-important-share`) or none at all
  (`no-important-files`) warns so dilution cannot hide a relabelled
  weak file behind a huge well-covered one.
- **Exclusion abuse fails.** Excluded share uses the
  included+generated+excluded denominator; excluding a critical file
  fails; generated exclusions require `generated_evidence`; filler or
  vague justifications are rejected; ignored mutants need substantive
  justification and are share-capped. Justifications are
  shape-checked, not semantically verified — fluent nonsense of the
  right shape passes; semantic review stays with humans.
- **Policy cannot be weakened silently.** Every threshold has a hard
  floor/cap; attempts past it are clamped and fail as
  `policy-weakening`. Weaker-than-default values inside the bound fail
  when embedded and unpinned, and warn (naming the keys) when merged
  beside or pinned in a `--policy` file — never a silent clean PASS.
  Embedded-policy waivers warn unless `--policy` pins `waivers`. Pin
  policy with `--policy` for a real gate and pin `"waivers": []`
  explicitly (omitted fields merge from embedded).
- **Waivers are audited.** Scoped to rule + subject (`*` only matches
  global findings), requester != approver under Unicode-aware identity
  folding (case, accents, initials, homoglyphs, titles, diminutives
  like Bob/Robert, token subsets like Emma/Emma Jane Blair; Ann/Anna
  and Chris/Christopher stay distinct), substantive reason, exact
  bounded expiry. Waived findings yield at best PASS_WITH_WAIVERS;
  integrity rules are unwaivable; expired/invalid/unused waivers are
  reported.
- **Masked reports leak nothing.** `--masked` pseudonymizes paths, ids,
  operators, origin, environment, justifications, waiver
  people/reasons/subjects, and unknown field names (including dotted
  and repr-escaped forms) with a per-run salt, keeps structural keys
  intact even when a path equals a structural word, and replaces the
  fingerprint. Masking is near-linear (single-pass Aho-Corasick):
  on a 5,000-file / 30,000-mutant export the masking increment is
  ~0.56s within a ~2.8s full masked check. Text output escapes all
  control/format characters in echoed strings, so a path or
  environment cannot forge a report line.
- **Fingerprint is canonical.** Order-insensitive over entities and
  waivers, int/float distinguished, binding export + effective +
  attempted policy. The `fingerprint` subcommand is informational: it
  exits 0 for any parseable export, even a FAIL verdict; use `check`
  for the gate exit code.

## Usage

```bash
python3 scripts/coverage_mutation_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/coverage_mutation_guard.py check export.json --format json --masked
python3 scripts/coverage_mutation_guard.py fingerprint export.json
python3 scripts/coverage_mutation_guard.py explain mutation-score
cat export.json | python3 scripts/coverage_mutation_guard.py check -
```

Default format is text; `--format json` for machines. See
`docs/protocol.md` for the full schema, every rule, and exit codes, and
`examples/walkthrough.md` for captured output.
