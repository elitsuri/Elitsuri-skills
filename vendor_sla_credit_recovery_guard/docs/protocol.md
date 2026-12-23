# Vendor SLA Credit Recovery Guard — Protocol

Offline, read-only gate over a normalized JSON export of vendor contracts
and SLA measurement periods. It recomputes availability and service
credits from raw evidence, catches unclaimed/lost credits before claim
deadlines, exclusion abuse, chronic breaches, and exporter
inconsistencies. It never writes files, never contacts a vendor, uses no
network and no API keys, and is **not legal advice**: contract terms in
the export are user-supplied data taken at face value.

Verdicts: `PASS` / `PASS_WITH_WARNINGS` / `PASS_WITH_WAIVERS` / `FAIL`.
Exit codes: `0` clean PASS only; `1` FAIL, PASS_WITH_WARNINGS, or
PASS_WITH_WAIVERS; `2` input/usage error (clean message, never a
traceback).

```bash
python3 scripts/vendor_sla_guard.py check export.json [--policy policy.json] \
    [--now 2026-12-20T12:00:00+00:00] [--format text|json|md] [--masked]
python3 scripts/vendor_sla_guard.py fingerprint export.json [--policy policy.json] [--masked]
python3 scripts/vendor_sla_guard.py explain <rule-id>
```

`--now` is the evaluation instant (claim deadlines, staleness, aging).
It must be timezone-aware. Default: current UTC time. Pin `--now` in CI
for reproducible runs.

## Export schema

Top level (unknown fields fail; only these are allowed):

| field | required | type |
|---|---|---|
| `generated_at` | yes | timezone-aware ISO timestamp |
| `vendors` | yes | list of vendor objects |
| `periods` | yes | list of period objects |
| `policy` | no | object (see Policy) |
| `waivers` | no | list of waiver objects |
| `declared_summary` | no | object (see below) |

Missing/invalid/naive `generated_at`, or `vendors`/`periods` missing or
not lists, is an input error (exit 2). Everything else that is malformed
is a `schema-validation` FAIL finding (fail closed, evaluation continues
on the valid subset). Empty `vendors` or `periods` is `empty-export`
FAIL: empty proves nothing.

### Vendor

All fields required; nullable only where stated.

| field | type | notes |
|---|---|---|
| `id` | string | unique, non-blank, ≤200 chars |
| `name` | string | |
| `service` | string | |
| `currency` | string | 3-letter uppercase code, e.g. `USD`; **format-only** — matched against `[A-Z]{3}`, not validated against the ISO 4217 list, so `ZZZ` is accepted as its own bucket and never converted |
| `period_fee_cents` | int | ≥0, ≤10^15; fee for one measurement period |
| `sla_target_percent` | number | (0, 100], ≤4 decimal places |
| `measurement_window_days` | int | 1..3660 |
| `credit_tiers` | list | each `{below_percent, credit_percent}` |
| `credit_cap_percent` | number \| null | [0, 1000] |
| `claim_deadline_days` | int | 0..3650; days after period end to file |
| `allowed_exclusion_reasons` | list of strings | matched case/whitespace-normalized |
| `chronic_breach` | object \| null | `{window_periods, breach_count}`, breach_count ≤ window_periods |
| `owner` | string \| null | person/team who files claims |
| `contract_end_date` | date \| null | `YYYY-MM-DD` |
| `auto_renew` | bool | |
| `renewal_notice_days` | int \| null | 0..3650 |

Credit tier: `below_percent` in (0, 100], `credit_percent` in [0, 1000]
(values >100 are a `tier-credit-over-100` finding, not a schema error,
so the export still evaluates).

### Period

All fields required; nullable only where stated.

| field | type | notes |
|---|---|---|
| `id` | string | unique |
| `vendor_id` | string | must reference an exported vendor |
| `start`, `end` | timestamps | timezone-aware, end > start |
| `total_minutes` | number | must match end−start within tolerance |
| `downtime_minutes` | number | **gross** downtime, before exclusions |
| `excluded_minutes` | number | subset of gross downtime excluded from SLA math |
| `exclusions` | list | `{reason, minutes, evidence_ref\|null}`; minutes must sum to `excluded_minutes` exactly |
| `incidents` | list | `{id, start, end, counted, exclusion_reason\|null}` |
| `declared_availability_percent` | number \| null | exporter claim, cross-checked |
| `declared_credit_cents` | int \| null | exporter claim, cross-checked |
| `claim` | object | required; see below |

Claim object (all fields required, nullable as named):
`status` ∈ `not_filed|filed|approved|denied|credited`,
`filed_at` timestamp|null, `amount_cents` int|null,
`evidence_ref` string|null, `denial_reason` string|null.

### Declared summary (optional)

`{breach_period_count, total_credit_owed_cents_by_currency,
unclaimed_cents_by_currency}` — each field optional/nullable; unknown
fields fail. Currency maps are `{ISO: int cents}`. Cross-checked against
recomputation; any mismatch (including omitting a currency with a
non-zero recomputed value, or adding a currency with a non-zero value
that recomputation does not have) is an unwaivable integrity failure.
Zero is symmetric and passes either way: omitting a currency whose
recomputed value is 0, or adding one with value 0, is not a mismatch.
`unclaimed` means credit owed on periods whose claim is `not_filed`.

### Waiver

`{rule, vendor_id|null, period_id|null, approver, requested_by, reason,
expires_at, approved_at}` — all required. Null vendor/period scopes the
waiver to all vendors/periods for that rule.

## Recomputation semantics (exact)

- Effective downtime = `downtime_minutes − excluded_minutes`.
- Availability % = `100 × (total_minutes − effective) / total_minutes`,
  computed with exact decimal arithmetic (percents parsed as decimals,
  never binary floats).
- Breach: availability **strictly below** `sla_target_percent`.
  Exactly at target is not a breach.
- Applicable tier: among tiers with `availability < below_percent`, the
  one with the highest `credit_percent`. Availability exactly at a
  tier's `below_percent` does not trigger that tier. A breach with no
  applicable tier is `tier-gap` FAIL. A tier whose `below_percent` is
  above the target pays credit without a breach (`tier-above-target`
  warn) and that credit is still recomputed as owed.
- Credit percent is capped at `credit_cap_percent` when set.
- Credit cents = round-half-up(`period_fee_cents × credit_percent / 100`)
  in exact integer arithmetic (percent scaled by 10^4; a .5-cent result
  rounds up). Money is always integer cents; currencies are never mixed
  or converted.
- Incidents: **counted** incidents represent effective downtime — their
  union duration (overlaps merged, never double-counted) must equal
  effective downtime within `incident_union_tolerance_minutes`.
  **Excluded** incidents (`counted: false` with an `exclusion_reason`)
  represent excluded minutes — their union must equal
  `excluded_minutes` within the same tolerance. The naive (unmerged) sum
  is reported alongside the union so overlap double-counting is visible.
  A counted incident must not carry an `exclusion_reason`
  (`incident-counted-excluded`); an uncounted incident must carry one
  (`incident-uncounted-unexplained`), and it must be an allowed reason.
  An incident with end before start is `incident-invalid-interval`;
  one lying outside its measurement period is
  `incident-outside-period`.
- Claim deadline = period `end` + `claim_deadline_days`. Filing exactly
  at the deadline instant is on time; after it is `late-claim`. An
  unclaimed credit is `lost-credit` once evaluation time passes the
  deadline; on the deadline day it is urgent (`claim-deadline-soon`
  FAIL inside `claim_urgent_days`, WARN inside `claim_warn_days`).
  Deadline arithmetic is overflow-safe: the deadline is never built as
  a `datetime`, comparisons use differences, and the deadline date is
  formatted proleptically from its ordinal — a period ending
  9999-12-31 with `claim_deadline_days: 3650` reports claim deadline
  `10009-12-28`, which is effectively never due at any representable
  evaluation/filing time (no `lost-credit`, no `late-claim`). Likewise
  renewal-notice dates before year 1 (contract end 0001-01-01 minus
  `renewal_notice_days`) render with a zero/negative year and are
  simply long past, and an arbitrarily large `renewal_buffer_days` /
  `claim_warn_days` policy value cannot overflow. No schema-valid
  input produces a traceback.
- Period completion: a period whose `end` is after the evaluation
  instant (`--now`) is `period-not-ended` and never clean-PASSes.
  Availability/credit for it are still recomputed against the full
  window (and still counted in metrics and the declared-summary
  cross-check), but they are provisional. Severity is WARN when the
  period is merely incomplete (running or not yet started, no breach
  yet, claim `not_filed`), and FAIL when it is already in breach
  against the full window — effective downtime can only grow, so that
  breach cannot heal — or when the claim status (`filed`, `approved`,
  `denied`, `credited`) implies the period already completed. A period
  ending exactly at the evaluation instant counts as ended. The rule
  is waivable (not an integrity rule).

## Checks

Rule ids are kebab-case; `explain <rule>` prints severity, whether the
rule is an unwaivable integrity rule, and its meaning.

**Integrity (unwaivable):** `schema-validation`, `empty-export`,
`stale-export`, `future-export`, `duplicate-id` (first copy kept),
`dangling-reference`, `policy-weakening`, `unknown-policy-field`,
`total-minutes-mismatch`, `excluded-exceeds-downtime`,
`exclusion-sum-mismatch`, `downtime-exceeds-total`, `incident-union-mismatch`,
`declared-availability-mismatch`, `declared-credit-mismatch`,
`declared-summary-mismatch`, `overlapping-periods`, `invalid-waiver`,
`waiver-integrity-attempt`.

**Exclusions:** reason not in the vendor's allowed list
(`exclusion-reason-not-allowed`); missing `evidence_ref`
(`exclusion-evidence-missing` — FAIL when the exclusion, or total
excluded minutes, reaches `material_exclusion_minutes`, else WARN;
splitting exclusions cannot evade materiality); excluded share of gross
downtime above warn/fail percents (`exclusion-abuse`).

**Tiers:** `tier-duplicate`, `tier-nonmonotonic` (worse availability
paying less), `tier-above-target`, `tier-exceeds-cap`,
`tier-credit-over-100`, `missing-credit-tiers`, `tier-gap`.

**Claim lifecycle (money recovery):** `lost-credit`,
`claim-deadline-soon`, `claim-owner-missing` (unclaimed credit, no
owner), `late-claim`, `under-claimed` (filed/approved below owed, with
the shortfall), `stale-claim`, `approved-uncredited` (warn/fail by age
since `filed_at` — the export has no separate approval timestamp),
`short-credit`, `over-credit`, `denied-without-reason`, `claim-denied`
(warn: money lost unless appealed), `claim-without-credit`,
`claim-timestamp-invalid` (missing where required, before period end,
or in the future), `claim-amount-missing`, `claim-evidence-missing`,
`claim-state-inconsistent`.

**Chronic breach & renewal:** within the vendor's last
`chronic_breach.window_periods` periods (chronological), breach count ≥
`breach_count` is `chronic-breach` (WARN, or FAIL when credits in that
window are also unclaimed), stating the termination-right threshold is
met per the supplied terms. An auto-renewing contract whose renewal
notice deadline (contract end − `renewal_notice_days`) is within
`renewal_buffer_days` while the vendor is in chronic or repeated (≥2)
breach is `renewal-notice-risk` FAIL (only while evaluation time is on or
before contract end; a contract that already auto-renewed gets no
renewal finding, though `period-after-contract-end` may still fire). `renewal-notice-unknown`,
`measurement-window-mismatch` (period length vs
`measurement_window_days` differs by >1 day), `vendor-owner-missing`,
`duplicate-exclusion-reason`, `missing-incident-evidence` (downtime >0
but no incidents exported).

**Coverage & contract bounds:** a vendor with no evaluated measurement
periods — none exported, or every period invalid, dangling, or
duplicate-skipped — is `vendor-without-periods` FAIL (waivable, scoped
by `vendor_id`, e.g. for a newly signed vendor with no completed
period yet; its chronic-breach check is listed as skipped).
`period-not-ended` is described under Recomputation semantics.
`period-after-contract-end`: a period starting after `contract_end_date`
WARNs (FAIL when credit was claimed — claim status beyond `not_filed` —
under a non-renewing contract); a period that starts on/before the
contract end but extends beyond it WARNs only when the contract does
not auto-renew (FAIL when credit was claimed for the post-contract
time), while an auto-renewing contract crossing its renewal date is
normal. A period ending exactly at midnight at the start of the day
after `contract_end_date` covers the contract's last day and does not
extend beyond it.

**Concentration:** `vendor-concentration` — a vendor above `vendor_concentration_warn_percent` of
its currency's period fees warns (skipped when fewer than two vendors
share the currency).

**Honest denominators & skipped checks:** breach rate `n/N`, incident
evidence coverage `n/N` (periods with downtime that export incidents),
claim recovery per currency `credited/owed` cents with percent, and a
skipped-check list with counts and reasons (declared values absent,
chronic terms absent, single-vendor currency, …). Skipped means "not
applicable / evidence absent" and is always listed, never silently
passed; missing evidence that matters (incidents, exclusion evidence,
claim evidence) additionally warns/fails as above.

**Money at risk per currency:** fee exposure, credit owed, credited,
unclaimed, lost (past-deadline unclaimed + denied owed + short-credit
shortfall), approved-uncredited, under-claimed shortfall, filed-pending.
The remediation plan is ordered by deadline urgency, then cents at risk,
with a concrete action per finding (file by date X for Y cents, appeal,
give renewal notice by date, demand exclusion evidence…). The tool never
sends anything.

## Policy

Embedded `policy` plus `--policy` file; external wins per field. Hard
floors/caps cannot be weakened by either source: an attempted weakening
is a `policy-weakening` FAIL and the effective value is clamped.
Stricter values are accepted. Unknown fields in the `--policy` file are
an input error (exit 2, field names never echoed); unknown embedded
fields are `unknown-policy-field` FAIL. Non-numeric external values are
exit 2; non-numeric embedded values are schema FAILs.

| field | default | hard bound | weakening direction |
|---|---|---|---|
| `max_export_age_days` | 7 | ≤30 | higher |
| `future_tolerance_hours` | 1 | ≤24 | higher |
| `total_minutes_tolerance` | 2 | ≤60 | higher |
| `incident_union_tolerance_minutes` | 2 | ≤60 | higher |
| `declared_availability_tolerance_percent` | 0.01 | ≤0.1 | higher |
| `exclusion_share_warn_percent` | 50 | ≤90 | higher |
| `exclusion_share_fail_percent` | 80 | ≤95 | higher |
| `material_exclusion_minutes` | 60 | ≤10080 | higher |
| `claim_warn_days` | 14 | ≥3 | lower |
| `claim_urgent_days` | 3 | ≥1 | lower |
| `stale_claim_days` | 30 | ≤90 | higher |
| `approved_uncredited_warn_days` | 14 | ≤60 | higher |
| `approved_uncredited_fail_days` | 45 | ≤90 | higher |
| `vendor_concentration_warn_percent` | 60 | ≤95 | higher |
| `renewal_buffer_days` | 7 | ≥0 | lower |
| `waiver_max_days` | 180 | ≤365 | higher |

Cross-field: `claim_urgent_days ≤ claim_warn_days`,
`exclusion_share_warn_percent ≤ exclusion_share_fail_percent`, and
`approved_uncredited_warn_days ≤ approved_uncredited_fail_days`;
violations clamp with a `policy-weakening` finding.

## Waivers

Scoped by rule plus optional vendor/period. Invalid (FAIL,
unwaivable): unknown rule, dangling vendor/period, expired, approved in
the future or at/after expiry, duration over `waiver_max_days`,
self-approved (approver matches requested_by under Unicode casefold,
diacritic stripping, punctuation/whitespace folding, initial forms
such as `S. Lee` vs `Sam Lee`, and **token-order-insensitive** matching
— `Lee, Sam` and `Lee Sam` are `Sam Lee`, `Blair, E.` is `Emma Blair` —
while distinct people sharing a surname and first initial, e.g. Emma
Blair vs Ethan Blair, are not merged; full given names must match
exactly, so Ann/Anna and Chris/Christopher stay distinct, and
nicknames/diminutives are a known limitation that is deliberately not
folded: `Samuel Lee` vs `Sam Lee` do **not** match, so approver and
requester must be recorded under the same name form for the check to
catch them),
filler reason (<12 chars, generic phrases, single repeated word).
Waiving an integrity finding is `waiver-integrity-attempt` FAIL and the
finding stays. Waived findings never yield a clean PASS: verdict is
`PASS_WITH_WAIVERS` (exit 1) when only waived/warning findings remain.
A valid waiver matching nothing is `unused-waiver` WARN.

## Hostile input (exit 2, clean error)

Invalid JSON, duplicate object keys, `NaN`/`Infinity` (including
`1e999`), lone surrogates, invalid UTF-8, input over 5 MB, nesting over
100 levels, and plausibility-cap violations: >1000 vendors, >10000
periods, >10000 incidents/period or >50000 total, >1000
exclusions/period, >100 tiers or allowed reasons, >1000 waivers, cents
>10^15, minutes beyond ten years, strings over caps, JSON integers over
18 digits. Booleans are never numbers. Present-but-null is allowed only
where the schema says nullable. Schema-valid extreme dates (years
0001 and 9999, cap-length `claim_deadline_days`/`renewal_notice_days`,
huge policy day counts) are **not** hostile: they evaluate to a verdict
with proleptic deadline dates, never a traceback (see Recomputation
semantics).

## Masked report

`--masked` pseudonymizes vendor ids/names/services, owners, period and
incident ids, evidence refs, denial reasons, exclusion reasons, waiver
people/reasons, and unknown field names — including dotted and
repr/JSON-escaped forms inside messages — to `redacted-N`. Rule ids,
severities, counts, currencies, amounts, and dates stay. Structural
keys and protected enum values (verdict, rule, severity, currency,
status…) are never corrupted, even if an id equals one. The masked
fingerprint is salted per run, so it cannot be used to confirm guesses
about the unmasked export.

## Fingerprint

Canonical SHA-256 over the export with `generated_at` excluded:
vendors/periods/incidents sorted by id, tiers/exclusions/waivers sorted
by content, allowed reasons sorted; int and float values are
distinguished (`1` ≠ `1.0`); effective and attempted policy are both
bound in, so weakening attempts change the fingerprint even though they
are clamped. Because the **attempted** policy is bound, explicitly
supplying a field at its default value (embedded
`"policy": {"max_export_age_days": 7}` or the same via `--policy`)
changes the fingerprint versus omitting the policy entirely, even
though the effective policy is identical. Reordering entities does not
change it.
