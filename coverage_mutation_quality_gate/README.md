# Coverage & Mutation Quality Gate

Version 1.2.1.

Offline gate for coverage + mutation-testing exports: given a normalized
JSON export (per-file line/branch/function counts, diff coverage,
mutants, exclusions, test outcomes), it recomputes every metric from the
raw data — declared aggregates are cross-checked, never trusted — and
returns PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL with
per-criticality and per-file floors, honest mutation denominators
(timeouts are not kills; `no_coverage` cannot hide survivors),
generated/exclusion-abuse checks (combined unmeasured share capped,
generated flag needs evidence), diff cross-checks, missing-baseline
and token-important-share warnings, baseline
criticality-downgrade/churn gates, evidence floors (including
rerun_count measurement) so partial or missing measurement never
passes clean, inconclusive mutants in critical files warned,
control-char-escaped text output, hard policy floors with
weaker-than-default policy never silently passing, audited waivers, a
near-linear masked shareable report, and a prioritized remediation
plan.

## Usage

```bash
# Gate an export (exit 0 clean PASS, 1 fail/warnings/waivers, 2 input error)
python3 scripts/coverage_mutation_guard.py check export.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
python3 scripts/coverage_mutation_guard.py check export.json --format json --masked

# Canonical fingerprint (entity order does not matter; informational
# only — exits 0 for any parseable export, even a FAIL verdict)
python3 scripts/coverage_mutation_guard.py fingerprint export.json

# Explain a rule
python3 scripts/coverage_mutation_guard.py explain survived-critical-mutant
```

Pin policy with `--policy` for a real gate: an embedded policy is
exporter-controlled, and fields absent from the policy file merge in
from the embedded one — pin `"waivers": []` explicitly. Hard floors
clamp weakening attempts and fail the gate either way; weaker-than-
default values fail when embedded and unpinned and warn otherwise,
never a silent clean PASS.

## Examples

```bash
python3 scripts/coverage_mutation_guard.py check examples/healthy.json \
    --policy templates/policy-template.json --now 2026-12-20T12:00:00Z
# verdict: PASS (exit 0)

python3 scripts/coverage_mutation_guard.py check examples/breaking.json \
    --now 2026-12-20T12:00:00Z
# verdict: FAIL (exit 1) — stale, policy weakening, declared lies,
# survived critical mutants, exclusion abuse, partial evidence...
```

See `examples/walkthrough.md` for real captured output and
`docs/protocol.md` for the schema, rules, policy defaults/hard bounds,
and exit codes.

## Tests

```bash
python3 -m unittest discover -s tests
```

Offline, read-only, stdlib only. No API keys, no network, never writes
files.
