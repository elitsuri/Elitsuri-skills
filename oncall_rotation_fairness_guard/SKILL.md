---
name: oncall-rotation-fairness-guard
description: Audit an on-call roster before it burns people out — primary/secondary coverage gaps, double-booked self-escalation, rest floors, rolling 7/28-day hours, night and weekend load in each member's own timezone, FTE- and eligibility-proportional fairness with Gini and rebalance amounts, skill expiry, PTO collisions, roster staleness and horizon, and audited expiring waivers that can never waive coverage or the absolute rest floor. Offline, read-only, no API keys, no network.
version: 1.0.0
---

# On-Call Rotation Fairness & Fatigue Guard

Use this skill when a team exports its on-call roster and needs an honest
answer before the rotation starts: is anyone uncovered, is anyone being
quietly overloaded, and is the load actually shared fairly once nights,
weekends, part-time fractions and join/leave dates are counted? Paging
tools show who is on call now; they rarely enforce the rotation policy the
team agreed on. This skill audits one JSON export, offline, and enforces
that policy in CI or cron. It never connects to a paging system, never
pages anyone, and never writes a file.

## The hard gate: what is never done

- **No verdict on a malformed roster.** `check` exit `0` is PASS, `2` is
  PASS_WITH_WARNINGS, `3` is FAIL (breaking findings), `1` means the gate
  itself failed — unknown keys, duplicate JSON keys or ids, naive
  datetimes without a UTC offset, unknown IANA timezones, shifts outside
  the audit window, secret-like keys, email-shaped member ids — fail
  closed. Member ids are opaque (`eng-1`); no real names are needed.
- **Coverage is exact, not sampled.** A sweep line over the whole window
  finds every primary gap (and secondary gap, when required) to the
  minute, and every overlap longer than the handoff allowance
  (`max_primary_overlap_minutes`, default 60; contiguous overlap is one
  window even when the overlapping pair changes, so chained handoffs
  cannot defeat the allowance; total dual coverage per rolling 24h is
  also capped — `max_primary_overlap_minutes_per_24h`, default 180 — so
  1-minute gaps between chained overlaps do not help either). Coverage
  percentages always carry their denominator: covered hours over window
  hours.
- **One person is never their own escalation.** Overlapping shifts for the
  same member — primary plus secondary included — are breaking
  (`double-booked`), as are exact duplicate shifts, shifts during a PTO /
  sick / parental block (`unavailable-overlap`, reason codes only, no free
  text), shifts outside the member's eligible period, and shifts whose
  required skill is missing or expired before the shift ends locally.
- **Fatigue floors have a floor.** Rest between consecutive shifts below
  `min_rest_hours` (default 11) is breaking; below
  `absolute_rest_floor_hours` (default 8) it is breaking and **cannot be
  waived**. Shifts above `max_shift_hours` (24) break; above
  `absolute_max_shift_hours` (36) they break unwaivably. Rolling hours are
  computed exactly (the true maximum over any 7-day and any 28-day
  window, not calendar buckets), with caps scaled by FTE and tightened —
  never loosened — by personal caps (the effective cap is always
  `min(FTE-scaled policy cap, personal cap)`). Distinct local nights
  touched (00:00–06:00 in the shift's timezone, DST-correct; a 24h shift
  touches two) are capped per rolling 28 days, and consecutive local
  calendar days on call are capped too. Declare a member `timezone` to
  lock classification: a shift classified in any other zone is breaking
  (`timezone-mismatch`), and an undeclared member using several zones
  warns for every member with shifts, so an unverifiable classification
  is never silent. (A single consistent fake zone with no declaration is
  input dishonesty no offline gate can see; the warning is the honest
  signal to declare.)
- **Fairness is proportional, with honest denominators.** Weighted load =
  role weight (primary 1, secondary `secondary_weight`) × (hours +
  `night_load_bonus` per night hour + `weekend_load_bonus` per weekend
  hour), all classified in the shift's local timezone. Expected load is
  proportional to eligible days inside the window × FTE, so a part-timer
  or a mid-window joiner is not judged against a full share. Load above
  `fairness_fail_ratio` (1.5×) breaks, above 1.25× warns, below 0.5× of a
  meaningful share warns as underuse, and the Gini coefficient of load
  per eligible FTE-day is reported with its member count. Primary-hour
  concentration above `max(50%, 1.5/n)` breaks: the rotation has a single
  point of failure. Rebalance suggestions name the two members and the
  weighted-load amount to move; a concrete shift move must still pass
  `simulate`.
- **A stale or short roster is a finding, not a footnote.** A roster
  generated more than `max_roster_age_hours` before `as_of`, fewer than
  `min_horizon_days` of roster after `as_of`, or fewer than
  `min_eligible_members` eligible at `as_of` breaks for critical services
  and warns otherwise. Swaps and PTO after generation are invisible to any
  audit; the gate says so instead of pretending.
- **Waivers are audited, expiring and bounded.** A waiver names a rule, a
  member (global only for fairness/concentration/staleness/horizon/
  small-roster/role-overlap), an approver who is a roster member or a
  declared `approvers` entry and not the waived member, a reason, and an
  expiry within `waiver_max_days` after `as_of`. It covers at most
  `max_findings` findings (default 1), only findings whose event ends on
  or before its expiry (aggregate window findings — fairness,
  concentration, consecutive days, nights, staleness/horizon/
  small-roster — are decided at `as_of`), and only findings touching the
  named `shift_ids` when given. Reciprocal or cyclic approvals apply to
  none of the ring — beneficiaries are resolved per finding from waivers
  that could actually apply, so routing one side through a global
  fairness/overlap waiver does not hide the ring, an overlap participant
  cannot waive their own overlap, and a dead waiver cannot veto a live
  one. Allocation is a maximum bipartite matching, so the verdict does
  not depend on member or waiver ordering.
  Roster-level waivers (staleness/horizon/small-roster) have no
  individual beneficiary, so any roster member or declared approver may
  approve one; it still prints with approver and expiry. A waived finding
  downgrades to a warning that still prints. It can never waive a coverage gap,
  double-booking, PTO collision, missing/expired skill, ineligibility, or
  the absolute rest/shift caps. Expired, self-approved, non-waivable and
  unused waivers all warn, so a waiver cannot be reused silently.
- **Weakening policy is visible.** Any loosening of any policy knob versus
  the shipped defaults surfaces as a `policy-weakened` warning naming the
  key, the value and the default; weakening an absolute floor
  (`absolute_rest_floor_hours`, `absolute_max_shift_hours`,
  `waiver_max_days`) is breaking, not a warning. Personal caps may only be stricter than
  policy; a looser personal cap is an input error. The `fingerprint`
  command hashes the canonical policy + roster (SHA-256) so CI can pin
  exactly what was approved, including `as_of`, `generated_at`, approvers
  and waiver reasons.

## Workflow

1. Export the roster as JSON (see `templates/roster-template.json` and
   `docs/protocol.md` for the exact schema). Split shifts at the window
   edges; use opaque member ids; give every shift the timezone its member
   actually lives in, because nights and weekends are local facts.
2. Run `python3 scripts/oncall_guard.py check roster.json` (add `--json`
   for machine output). Fix breaking findings first: gaps, double
   booking, PTO collisions, rest floors.
3. Read the per-member table: primary/secondary/night/weekend hours,
   weighted load versus fair share, rolling maxima versus caps. Follow
   the rebalance suggestions, verifying each concrete move with
   `python3 scripts/oncall_guard.py simulate roster.json --shift-id S
   --to-member M`, which exits 3 if the move introduces any new breaking
   finding even when the total count is unchanged.
4. If a breaking finding is genuinely accepted, record a waiver with an
   independent approver and a near expiry — never edit the policy quietly.
   Pin `python3 scripts/oncall_guard.py fingerprint roster.json` in CI
   (see `templates/ci-workflow.yml`) so roster or policy changes are
   reviewed, not drifted into.
5. Re-export and re-check weekly, and whenever someone joins, leaves,
   changes FTE, or books leave. A roster is a promise about people's
   nights; audit it like one.

## Commands

- `check <file> [--json]` — audit one roster. Exit 0/2/3/1 as above.
- `simulate <file> --shift-id S --to-member M [--json]` — reassign one
  shift on a copy and diff breaking findings. Exit 3 if any new breaking
  finding is introduced, otherwise the new verdict's exit code.
- `fingerprint <file>` — canonical SHA-256 of policy + roster for CI.
- `defaults` — print the shipped default policy as JSON.

## Limits, stated plainly

- On-call hours are availability, not worked hours. The guard cannot see
  pages, incident load, or sleep actually lost; pair it with paging-volume
  data before drawing conclusions about a person.
- One audit window of 1–92 days, shifts fully inside it. Boundary shifts
  must be split at export. Rolling maxima are exact inside the window; a
  shift just before the window is invisible, so export a window that
  starts before the period you care about.
- Night is local [00:00, 06:00) and weekend is local Saturday/Sunday.
  Public holidays are not modelled; encode a holiday as a weekend-weight
  policy change or an unavailable block only if the member is truly off.
- Fairness compares load to eligible-days × FTE. It does not know about
  seniority, preference, or compensation; use waivers with reasons for
  deliberate asymmetry instead of hiding it.
- Timezone classification uses the IANA database via `zoneinfo`; a zone
  missing from the host is an input error, never a silent UTC fallback.

See `docs/protocol.md` for the full schema and rule catalogue,
`examples/walkthrough.md` for a worked healthy/unhealthy pair, and
`README.md` for installation and testing.
