---
name: feature-flag-rollout-guard
description: Stop stale, ownerless, and dangerous feature flags from causing production incidents — gate a flag inventory on expiry and per-type age budgets, 100%-rollout cleanup, rollout jumps, missing or untested kill switches, fail-open permission defaults, fallback exposure, stale evaluations, dependency cycles and retired dependencies, exclusive-group segment conflicts, rollback time, and test coverage, with a cleanup plan ordered by severity and deadline. Offline, read-only, no API keys, no network.
version: 1.0.0
---

# Feature Flag Rollout Guard

Use this skill for any team shipping behind feature flags. Flags are
borrowed complexity: every flag doubles a code path, and the interest
is paid during incidents — the three-year-old release flag nobody owns,
the kill switch that was never tested, the permission flag whose
fallback default grants everyone access when the flag service is down,
the "gradual" rollout that jumped 20% to 100% on a Friday.

This skill keeps one inventory of flags and gates it in CI or on a
schedule, **before** the incident. It never connects to a flag vendor,
never changes a flag, and never writes a file.

## The hard gate: what is never done

- **No flag without an end.** Release and experiment flags must carry
  `expires_on`; ops, permission, and kill-switch flags must carry
  `next_review_on`. A missing end date is a gate error (exit 1), not a
  warning — permanent-by-accident is the failure mode being prevented.
- **No ship on anything but exit 0** (or exit 2 with warnings a human
  accepted). `check` exit `0` is PASS, `2` is PASS_WITH_WARNINGS, `3`
  is FAIL (breaking findings), `1` means the gate itself failed —
  malformed inventory, unknown keys, duplicate ids or JSON keys,
  impossible dates, self-dependencies — fail closed.
- **References must be real.** A `kill_switch_id` or dependency that is
  missing, retired, the wrong type, or in another environment breaks
  the gate. A kill switch that exists only in a spreadsheet protects
  nothing; one protecting a critical flag must itself be owned and
  test-covered, whatever criticality it declares.
- **Production is what the gate protects.** Breaking findings on
  dev/staging flags are downgraded to warnings (labeled as such), so a
  mixed inventory is not blocked by a dev flag. `--fail-on-warning`
  restores strictness. Usage errors exit 1, never 2 — a typo must not
  look like PASS_WITH_WARNINGS.
- **Weakening policy is visible.** Turning off owner or kill-switch
  requirements, raising age budgets, or widening rollout jumps past
  the recommended bounds always surfaces as a `policy-weakened`
  warning, and the fingerprint covers policy, so CI pinning detects
  silent weakening.
- **Owner emails are masked** in plan output (`j***@example.com`);
  findings never echo owner values.

## The flow

```text
inventory every flag (type, owner, created, expiry/review, rollout, kill switch)
  -> check   in CI and weekly; FAIL means a flag is expired, stale, or unsafe
  -> plan    cleanup/rollout actions ordered breaking-first, then by deadline
  -> decide  remove, extend with a dated decision, test the kill switch, roll back
  -> update  record the decision in the inventory; pin the fingerprint in CI
```

## Commands

Offline Python 3.9+, standard library only:

```bash
S=scripts/feature_flag_guard.py
python3 $S check examples/inventory-healthy.json --as-of 2026-12-19  # exit 0
python3 $S check examples/inventory-at-risk.json --as-of 2026-12-19  # exit 3
python3 $S check inventory.json --json
python3 $S check inventory.json --fail-on-warning   # strict CI
python3 $S plan inventory.json                      # actions by severity/deadline
python3 $S fingerprint inventory.json               # canonical SHA-256
```

`--as-of` pins the evaluation date for reproducible CI and tests.
`plan` returns the same exit code as `check`, so a cleanup plan can
gate a pipeline by itself. Full schema and severity table in
`docs/protocol.md`, worked examples in `examples/`, copy-ready
templates in `templates/`.

## Policy (defaults, all overridable in the inventory)

- `max_age_days` per type: release 90, experiment 60, ops 365,
  permission 180, kill_switch 730. Older than budget breaks the gate.
- `warn_expiry_days: 14`, `review_warn_days: 14` — expiry/review
  warning windows; past the date breaks.
- `cleanup_after_full_rollout_days: 30` — a release/experiment flag at
  100% for longer than this breaks: delete the flag and the dead
  branch. The clock is `full_rollout_since` when recorded (or a
  previous snapshot already at 100%); a flag that just finished a
  gradual rollout warns instead of breaking.
- `max_rollout_jump_percent: 25` — a bigger single increase breaks for
  high/critical flags, warns otherwise. Decreases (rollbacks) never
  count as jumps.
- `stale_evaluation_days: 30` — no evaluations or no recent evaluation
  means a dead code path or broken telemetry (kill switches exempt:
  silence is normal for them).
- `require_owner: true`, `require_kill_switch_for_critical: true`.
- `kill_switch_test_max_age_days: 90` — untested or stale-tested kill
  switches break.
- `max_rollback_minutes_critical: 15`.

Breaking findings include: expired flag still serving, stale flag,
cleanup overdue at 100%, ownerless high/critical flag, critical flag
without a kill switch, untested kill switch, fail-open permission
default (`default_value: true` on a permission flag), rollout jump on
a high/critical flag, dependency missing/retired/expired/cyclic,
exclusive-group segment conflict, retired flag still serving, and
overdue scheduled review. `default_value` is the fallback users get
when the flag service is unreachable — that is why a release flag with
`default_value: true` at 25% rollout warns: an outage exposes 100%.

Exclusive groups: two active flags in the same group and environment
serving overlapping segments break the gate. An empty
`target_segments` list means everyone, so it overlaps everything.
Segment and group names are compared case-insensitively, and padded
names (`" beta"`) are a gate error — a typo in a vendor export must
not silently disable a breaking check. Segment expansion — to
everyone (`previous_target_segments` -> empty) or by adding segments
at constant percent — counts as a rollout jump, and a
high/critical flag serving beyond the max rollout jump with no
recorded previous rollout warns:
a direct launch must not be indistinguishable from a gradual one.

Kill-switch semantics: ON (serving) means the feature is disabled;
`rollout_percent` is the share of traffic currently killed. An
engaged kill switch warns (confirm it is an active incident response),
and `default_value: true` warns that a flag-service outage would
disable the feature for everyone.

Summary counts always carry denominators (`stale 1/5 of live flags`),
never a bare percentage on an unstated base.

## Limits (stated plainly)

- The gate checks the inventory you give it. A flag that exists in
  code or in a vendor but not in the inventory is invisible; export or
  sync the inventory from your flag system and pin its fingerprint.
- Rollout percentages are compared as numbers; segment overlap inside
  dependencies is not modeled beyond exclusive groups. Flag ids must
  be unique across environments (suffix staging ids, e.g.
  `checkout_v2_staging`), because references are environment-scoped.
- `test_coverage` and `rollback_minutes` are attestations recorded by
  the owning team, not measurements. The gate enforces that they exist
  and are in budget; it cannot verify them.
