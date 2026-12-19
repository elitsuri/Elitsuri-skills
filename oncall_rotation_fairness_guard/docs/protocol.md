# Protocol: roster schema, policy and rules

## Input schema (schema_version 1)

Top level (unknown keys are an input error):

| Key | Type | Notes |
|---|---|---|
| `schema_version` | `1` | required |
| `service` | `{id, tier}` | tier: `critical`, `standard`, `internal` |
| `generated_at` | datetime with offset | when the export was produced; must be ≤ `as_of` |
| `as_of` | datetime with offset | audit moment; inside `[window_start, window_end)` |
| `window_start`, `window_end` | datetime with offset | 1–92 days |
| `policy` | object, optional | overrides; see below |
| `members` | list, 1–500 | see below |
| `shifts` | list, 0–10000 | fully inside the window |
| `waivers` | list, optional | see below |
| `approvers` | list of `{id}`, optional | non-member waiver approvers (e.g. a manager) |

Member: `id` (opaque, `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`; email-shaped ids
are rejected), optional `fte` in (0, 1] (default 1), optional `timezone`
(declared home zone; any shift classified elsewhere is breaking), optional
`eligible_from` / `eligible_until` datetimes (default: window edges),
optional `skills: [{name, expires_on?}]`, optional
`unavailable: [{start, end, reason_code}]` with reason_code one of `pto`,
`sick`, `parental`, `training`, `other`, and optional personal caps
`personal_max_hours_7d`, `personal_max_nights_28d`,
`personal_min_rest_hours` — each may only be stricter than policy.

Shift: `id`, `member_id`, `role` (`primary`/`secondary`), `start`, `end`
(offset required, end after start, inside the window), `timezone` (IANA
name of where the member lives; nights/weekends are classified locally,
DST-correct), optional `required_skill`.

Waiver: `id`, `rule` (id-shaped, no free text), optional `member_id`,
`approver_id` (a roster member or declared approver, never a beneficiary
of the finding, never in a reciprocal/cyclic approval ring),
`reason`, `expires_at`, optional `shift_ids` (only findings on those
shifts), optional `max_findings` 1–10 (default 1). A waiver only covers
findings whose event ends on or before its expiry. See `SKILL.md`.

Duplicate JSON keys, non-finite constants, booleans where numbers belong,
and secret-like keys (`password`, `token`, `api_key`, …) anywhere in the
file are input errors. The tool reads one file (≤ 5 MB) and writes
nothing.

## Policy knobs and shipped defaults

Run `python3 scripts/oncall_guard.py defaults` for the authoritative list.
Any value weaker than its default produces a `policy-weakened` warning.
Internally inconsistent policy (floor > min rest, warn > max shift,
fairness warn ≥ fail, …) is an input error.

Key semantics:

- Rolling hour caps scale with FTE: effective cap =
  `min(policy × fte, personal cap if set)` — a personal cap can never
  loosen the FTE-scaled cap. Night cap is
  `min(max(1, floor(policy × fte)), personal cap if set)`.
- Weighted load per shift = role weight × (hours + night bonus × night
  hours + weekend bonus × weekend hours); primary weight 1,
  `secondary_weight` default 0.5, bonuses default 0.5 / 0.25.
- Expected load ∝ eligible days in window × FTE. Ratios, Gini (of load
  per eligible FTE-day) and rebalance amounts all use that denominator.
- Night = local [00:00, 06:00); the cap counts distinct local nights
  touched in any rolling 28-day window (a 24h shift touches two).
- Consecutive days = distinct local calendar dates touched by any shift.

## Rule catalogue

Breaking (FAIL): `primary-coverage-gap`, `secondary-coverage-gap` (when
required), `primary-overlap` / `secondary-overlap` beyond the handoff
allowance, `double-booked`, `duplicate-shift`, `unavailable-overlap`,
`ineligible-shift`, `missing-skill`, `skill-expired`,
`timezone-mismatch`,
`rest-below-absolute-floor` (unwaivable), `insufficient-rest`,
`excessive-shift-length` (unwaivable), `max-shift-hours`,
`rolling-hours-7d`, `rolling-hours-28d`, `consecutive-days`,
`nights-28d`, `fairness-overload`, `load-without-eligibility`,
`concentration`, and for critical services `roster-stale`,
`horizon-short`, `small-roster`.

Warnings: `policy-weakened` (breaking for the absolute floors),
`member-timezone-undeclared`, `short-rest`, `long-shift`,
`consecutive-days-warning`, `fairness-overload-warning`,
`fairness-underuse`, `load-gini`, `concentration-warning`,
`roster-stale` / `horizon-short` / `small-roster` (non-critical),
`invalid-waiver`, `unused-waiver`, and any waived breaking finding
(downgraded, still printed with its waiver id).

Waivable: `insufficient-rest`, `max-shift-hours`, `rolling-hours-7d`,
`rolling-hours-28d`, `consecutive-days`, `nights-28d`,
`fairness-overload`, `concentration`, `roster-stale`, `horizon-short`,
`small-roster`, `primary-overlap`, `secondary-overlap`,
`primary-overlap-total`, `secondary-overlap-total` (dual coverage per
rolling 24h above `max_<role>_overlap_minutes_per_24h`, default 180).
Everything else can never be waived. A waiver without `member_id` only
matches `fairness-overload`, `concentration`, `roster-stale`,
`horizon-short`, `small-roster`, `primary-overlap`, `secondary-overlap`,
`primary-overlap-total`, `secondary-overlap-total`. Aggregate window
findings (fairness, concentration, consecutive days, nights,
staleness/horizon/small-roster) are decided at `as_of`: their waiver
need not expire after the window. Roster-level waivers
(staleness/horizon/small-roster) have no individual beneficiary, so any
roster member or declared approver may approve one; the waived finding
still prints with approver and expiry — declare an external approver
and review those waivers if that is too loose for your team.

## Exit codes

`0` PASS, `2` PASS_WITH_WARNINGS, `3` FAIL, `1` input error. `simulate`
exits `3` when the move introduces any new breaking finding (compared by
rule + member + shift signature counts), otherwise the post-move verdict's
code.
