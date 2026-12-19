# Protocol: inventory schema, policy, severities

## Inventory format

```json
{
  "policy": { "...": "optional overrides, see below" },
  "flags": [ { "...": "one object per flag" } ]
}
```

Unknown keys anywhere, duplicate flag ids, duplicate JSON keys,
non-finite numbers (`NaN`, `Infinity`), and impossible dates are gate
errors (exit 1). The gate fails closed: a malformed inventory never
produces a PASS.

### Flag fields

Required:

| Field | Values | Notes |
|---|---|---|
| `id` | `^[a-z][a-z0-9_-]*$` | unique |
| `type` | `release`, `experiment`, `ops`, `permission`, `kill_switch` | drives age budget and end-date rule |
| `environment` | `prod`, `staging`, `dev` | references must stay in-environment |
| `status` | `active`, `retiring`, `retired` | retired flags must serve 0% |
| `owner` | string or `null` | team handle preferred; emails are masked in plan output |
| `created_on` | `YYYY-MM-DD` | not after `--as-of` |
| `default_value` | boolean | fallback when the flag service is unreachable |
| `rollout_percent` | integer 0-100 | booleans are not integers here |

Conditionally required (non-retired flags): `expires_on` for
release/experiment; `next_review_on` for ops/permission/kill_switch.

Optional: `previous_rollout_percent` (integer 0-100 or null, for jump
detection), `previous_target_segments` (segment list at the previous
snapshot; expansion to empty = everyone is a jump),
`full_rollout_since` (date the flag reached 100%; the cleanup clock),
`target_segments` (unique strings; empty = everyone),
`dependencies` (unique flag ids, no self-reference),
`exclusive_group` (string or null), `kill_switch_id` (flag id or
null), `last_evaluated_on`, `evaluations_30d` (non-negative integer
or null), `criticality` (`low`/`medium`/`high`/`critical`, default
`medium`), `rollback_minutes` (non-negative integer or null),
`test_coverage` (boolean, default false — attests both flag states
are tested), `last_tested_on` (kill switches), `description`.

## Policy defaults

| Key | Default | Weakening bound (warns beyond) |
|---|---|---|
| `warn_expiry_days` | 14 | below 7 |
| `review_warn_days` | 14 | below 7 |
| `cleanup_after_full_rollout_days` | 30 | above 60 |
| `stale_evaluation_days` | 30 | above 90 |
| `max_rollout_jump_percent` | 25 | above 50 |
| `require_owner` | true | false |
| `require_kill_switch_for_critical` | true | false |
| `kill_switch_test_max_age_days` | 90 | above 180 |
| `max_rollback_minutes_critical` | 15 | above 60 |
| `max_age_days.release` | 90 | above default |
| `max_age_days.experiment` | 60 | above default |
| `max_age_days.ops` | 365 | above default |
| `max_age_days.permission` | 180 | above default |
| `max_age_days.kill_switch` | 730 | above default |

## Severity table

Breaking (exit 3, prod flags; downgraded to warnings on dev/staging):
`flag-expired` (warning if retiring at 0%), `review-overdue`,
`stale-flag`, `cleanup-overdue`, `ownerless-flag` (high/critical with
`require_owner`), `rollout-jump` (high/critical),
`segment-expansion-to-everyone` and `segment-expansion`
(high/critical),
`fail-open-permission`, `fallback-exposes-all` (high/critical;
release/experiment/ops), `evaluation-stale` (high/critical),
`missing-kill-switch` (critical with policy on),
`kill-switch-untested`, `kill-switch-missing`,
`kill-switch-wrong-type`, `kill-switch-not-active`,
`kill-switch-environment-mismatch`, `kill-switch-not-ready`
(ownerless or uncovered kill switch protecting a critical flag),
`rollback-unplanned` (critical), `rollback-too-slow` (critical),
`no-test-coverage` (high/critical), `dependency-missing`,
`dependency-retired`, `dependency-expired`,
`dependency-environment-mismatch`, `dependency-behind-rollout`
(high/critical, any dependency type, active or retiring),
`dependency-cycle` (live flags only), `exclusive-group-conflict`,
`retired-but-serving`.

Warnings (exit 2): `policy-weakened`, `empty-inventory`,
`flag-expiring`, `review-due-soon`, `flag-aging`,
`end-date-beyond-age-budget`, `criticality-undeclared`,
`ownerless-flag` (lower criticality or policy off),
`cleanup-due-soon`, `full-rollout-date-stale`,
`permanent-permission`, `permission-for-everyone`, `dormant-flag`,
`rollout-jump` (low/medium), `rollout-history-missing`,
`segment-expansion-to-everyone` and `segment-expansion`
(low/medium), `cleanup-clock-inconsistent`, `experiment-majority`,
`fallback-exposes-all` (low/medium), `kill-switch-engaged`,
`kill-switch-fallback-kills`, `evaluation-stale` (low/medium),
`evaluation-unknown`, `no-evaluations` (explicit zero warns at any
age when serving), `missing-kill-switch` (high),
`kill-switch-test-due`, `rollback-too-slow` (high),
`no-test-coverage` (medium), `missing-description` (high/critical),
`retiring-still-serving`, `dependency-retiring`,
`dependency-behind-rollout` (low/medium), and any breaking finding
downgraded because the flag is not in prod.

Notes on semantics:

- Age is `--as-of` minus `created_on` in whole days. "Over budget"
  means strictly greater; exactly at budget warns via `flag-aging`
  only past 80% of budget.
- A rollout decrease is a rollback and never a jump.
- Kill switches are exempt from evaluation-staleness: silence is
  their normal state. They are not exempt from test freshness.
- Exclusive-group conflict requires both flags active, serving >0%,
  same environment and group, and overlapping segments. Empty segment
  list = everyone = overlaps everything. Segment/group comparison is
  case-insensitive; padded names are a gate error.
- Kill-switch semantics: ON (serving) = feature disabled;
  `rollout_percent` is the share of traffic currently killed. Kill
  switches are exempt from rollout-jump (engaging one in an incident
  is correct) and from dependency-behind-rollout comparisons (their
  percent is the killed share, not a served share).
- Fallback exposure applies whenever the served scope is less than
  everyone: rollout below 100% OR any target segments, including a
  segmented flag at 100%.
- Exclusive-group conflicts include retiring flags still serving.
- The cleanup clock is `full_rollout_since` when recorded, else a
  previous snapshot already at 100% plus flag age; unknown time at
  100% warns rather than breaks.
- CLI usage errors exit 1, never 2.
- `dependency-behind-rollout` compares percentages only; it does not
  model segment intersection.
- Retired flags skip live checks but break the gate if still serving
  >0%, and break dependents that still reference them.

## Plan ordering

Breaking flags first, then by earliest deadline (`expires_on` or
`next_review_on`), then by id. Each row lists finding codes and the
next action; owners that look like emails are masked.

## Fingerprint

SHA-256 of the semantic inventory: policy with defaults merged, flags
sorted by id, list fields sorted, declared defaults filled. Reordering
flags or spelling out a default does not change it; any real change
does. The inventory is validated before fingerprinting. Pin it in CI
to detect silent policy or inventory changes.
