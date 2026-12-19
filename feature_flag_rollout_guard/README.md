# Feature Flag Rollout Guard

Stop stale, ownerless, and dangerous feature flags from causing
production incidents. One JSON inventory of your flags, gated offline
in CI or on a schedule: expiry and per-type age budgets, 100%-rollout
cleanup, rollout jumps, missing or untested kill switches, fail-open
permission defaults, fallback exposure during flag-service outages,
stale evaluations, dependency cycles and retired dependencies,
exclusive-group segment conflicts, rollback time, and test coverage —
plus a cleanup plan ordered by severity and deadline.

No vendor connection, no API keys, no network, read-only. Python 3.9+
standard library only.

## Quick start

```bash
S=scripts/feature_flag_guard.py
python3 $S check examples/inventory-healthy.json --as-of 2026-12-19  # PASS, exit 0
python3 $S check examples/inventory-at-risk.json --as-of 2026-12-19  # FAIL, exit 3
python3 $S plan  examples/inventory-at-risk.json --as-of 2026-12-19  # what to do first
python3 $S fingerprint examples/inventory-healthy.json               # pin in CI
python3 -m unittest discover -s tests                                # 72 tests
```

Exit codes: `0` PASS, `2` PASS_WITH_WARNINGS, `3` FAIL (breaking
findings), `1` gate error (malformed inventory — fail closed).
`--fail-on-warning` makes warnings fail strict CI. `--json` for
machine-readable output. `--as-of YYYY-MM-DD` pins the evaluation date.

## Why

Feature flags are borrowed complexity. The failures are predictable:
the release flag at 100% for a year with the dead branch still in the
codebase, the kill switch nobody ever tested, the permission flag that
fails open when the flag service is down, two pricing experiments
serving the same users, the rollout that jumped from 20% to 100%.
This gate makes each of those a CI failure with a named owner and a
deadline, instead of a 3 a.m. discovery.

## Layout

- `SKILL.md` — agent-facing instructions and the hard gate
- `docs/protocol.md` — full schema, policy, and severity table
- `scripts/feature_flag_guard.py` — the gate (check / plan / fingerprint)
- `examples/` — healthy (PASS) and at-risk (FAIL) inventories, walkthrough
- `templates/` — inventory template and CI workflow
- `tests/` — 72 unit and CLI tests

## Limits

The gate checks the inventory you give it; flags missing from the
inventory are invisible, so sync it from your flag system. Rollout
percentages are compared as numbers. `test_coverage` and
`rollback_minutes` are team attestations the gate enforces for
presence and budget, not measurements it can verify.
