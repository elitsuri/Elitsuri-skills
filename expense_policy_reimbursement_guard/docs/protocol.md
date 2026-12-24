# Expense Policy Reimbursement Guard — Protocol

Offline, read-only gate over a normalized JSON export of employees,
expense reports, expenses, and approvals. It recomputes totals,
per-diem, and mileage from raw evidence; catches duplicate receipts,
split transactions, self-approval, cap/evidence violations, and
exporter inconsistencies. It never writes files, never pays or
contacts anyone, uses no network and no API keys, and is **not legal
advice**: the expense policy in the export is user-supplied data taken
at face value.

Verdicts: `PASS` / `PASS_WITH_WARNINGS` / `PASS_WITH_WAIVERS` / `FAIL`.
Exit codes: `0` clean PASS only; `1` FAIL, PASS_WITH_WARNINGS, or
PASS_WITH_WAIVERS; `2` input/usage error (clean message, never a
traceback).

```bash
python3 scripts/expense_guard.py check export.json [--policy policy.json] \
    [--now 2026-12-20T12:00:00+00:00] [--format text|json|md] [--masked|--shareable]
python3 scripts/expense_guard.py fingerprint export.json [--policy policy.json] [--masked]
python3 scripts/expense_guard.py explain <rule-id>
```

`--now` is the evaluation instant (staleness, aging, future-dated
checks). It must be timezone-aware. Default: current UTC time. Pin
`--now` in CI for reproducible runs.

## Export schema

Top level (unknown fields fail; only these are allowed):

| field | required | type |
|---|---|---|
| `generated_at` | yes | timezone-aware ISO timestamp |
| `employees` | yes | list of employee objects |
| `reports` | yes | list of report objects |
| `expenses` | yes | list of expense objects |
| `approvals` | yes | list of approval objects |
| `holidays` | no | list of `{date, name}` |
| `category_caps` | no | list of cap objects (below) |
| `approval_tiers` | no | list of `{min_amount_cents, required_level}` |
| `restricted_categories` | no | list of category names |
| `policy` | no | object (see Policy) |
| `waivers` | no | list of waiver objects |
| `declared_summary` | no | object (see below) |

Optional top-level sections (`holidays`, `category_caps`,
`approval_tiers`, `restricted_categories`, `policy`, `waivers`,
`declared_summary`) may be omitted but never present-but-null: a null
section is a `schema-validation` FAIL, since it would silently disable
the checks it feeds. Only fields documented nullable below may be null.

Missing/invalid/naive `generated_at`, or `employees`/`reports`/
`expenses`/`approvals` missing or not lists, is an input error
(exit 2). Everything else malformed is a `schema-validation` FAIL
finding (fail closed, evaluation continues on the valid subset).
Empty employees, reports, or expenses is `empty-export` FAIL: empty
proves nothing. All object fields below are required; nullable only
where stated. Unknown fields anywhere fail.

### Employee

| field | type | notes |
|---|---|---|
| `id` | string | unique, non-blank, ≤200 chars |
| `name` | string | used for self-approval folding |
| `manager_name` | string \| null | informational |
| `approval_level` | int | 0..10; authority this employee may exercise |
| `employment_start`, `employment_end` | date \| null | `YYYY-MM-DD`; end ≥ start |
| `home_currency` | string | 3-letter uppercase; format-only (`[A-Z]{3}`, not ISO-validated, so `ZZZ` is its own bucket) |

### Report

| field | type | notes |
|---|---|---|
| `id` | string | unique |
| `employee_id` | string | must reference an exported employee |
| `status` | enum | `draft\|submitted\|approved\|rejected\|reimbursed` |
| `submitted_at` | timestamp \| null | timezone-aware |
| `currency` | string | report currency; expenses must match |
| `declared_total_cents` | int \| null | exporter claim, cross-checked |
| `declared_category_totals` | object \| null | `{category: int cents}`, cross-checked |
| `reimbursement` | object \| null | `{paid_at, amount_cents, payment_ref}`, each nullable |

### Expense

| field | type | notes |
|---|---|---|
| `id` | string | unique |
| `report_id` | string | must reference an exported report |
| `date` | date | `YYYY-MM-DD` incurred date |
| `category` | enum | `meals\|lodging\|travel\|transport\|mileage\|per_diem\|entertainment\|alcohol\|personal\|supplies\|software\|conference\|other` |
| `merchant` | string | normalized for duplicate/split matching |
| `amount_cents` | int | >0, ≤10^15; floats/booleans rejected |
| `currency` | string | must equal the report currency |
| `receipt` | object \| null | `{receipt_id\|null, receipt_hash\|null, amount_cents\|null, date\|null, itemized}`; at least one of id/hash; above the receipt threshold both `amount_cents` and `date` are required (`receipt-incomplete`) |
| `attendees` | list of strings | ≤100 |
| `business_purpose` | string \| null | |
| `per_diem` | object \| null | `{days 1..366, rate_cents}`; required for category `per_diem` |
| `mileage` | object \| null | `{distance_km, rate_cents_per_km, commute, odometer_start_km\|null, odometer_end_km\|null}`; required for category `mileage` |
| `description` | string \| null | |

### Approval

`{id, report_id, approver_name, approver_employee_id|null, level 0..10,
decision approved|rejected, decided_at}` — `report_id` and a non-null
`approver_employee_id` must reference exported records.

### Category caps and approval tiers (optional)

Cap: `{category, currency, daily_cap_cents|null,
monthly_cap_cents|null}` — at least one cap; one cap per
category+currency; applies per employee per day/month in that currency
only (other currencies are skipped and counted, never converted).
Tier: `{min_amount_cents, required_level}` — a report total at/above
`min_amount_cents` requires an approving approval at `required_level`
or higher (the maximum applicable tier binds). When `approval_tiers`
is supplied, only a *verified* approver — `approver_employee_id`
referencing an exported employee — can satisfy a tier; an approving
approval with a null/unknown `approver_employee_id` is
`approver-unverified` FAIL and its claimed level never counts, however
high. An `approver_name` that does not match the referenced employee
record warns under the same rule. Without tiers the level check is
skipped and counted (approver identity is then checked only for
self-approval).

### Declared summary (optional)

`{employee_count, report_count, expense_count,
total_cents_by_currency, reimbursed_cents_by_currency}` — each field
optional/nullable; unknown fields fail. Counts are of evaluated
(unique-id) records; totals are per currency. Any mismatch, including
omitting a currency with a non-zero recomputed value, is an unwaivable
integrity failure. Zero is symmetric: omitting a zero currency, or
adding one at zero, passes.

### Waiver

`{rule, employee_id|null, report_id|null, expense_id|null, approver,
requested_by, reason, expires_at, approved_at}` — all required. A null
scope matches all findings of that rule; a non-null scope must
reference an exported record and match the finding exactly.

## Recomputation semantics (exact)

- Report total = sum of `amount_cents` over its expenses (all
  statuses); category totals likewise. Summary total = sum over all
  expenses per currency; reimbursed = sum of reimbursement
  `amount_cents` over `reimbursed` reports per report currency.
- Per-diem expected = `days x rate_cents` exactly. Mileage expected =
  round-half-up(`distance_km x rate_cents_per_km`) in exact decimal
  arithmetic (JSON numbers are parsed as decimals, never binary
  floats). Money everywhere is integer cents.
- Duplicate/split/cap/concentration checks consider *active* expenses:
  those whose report is not `rejected`. Merchant normalization folds
  case, accents, homoglyphs, punctuation, parenthetical location
  suffixes, a leading `the`, trailing legal suffixes (`Inc`, `LLC`,
  `Ltd`, ...), generic store/branch words, store numbers (`#123`,
  trailing digit runs, pure-number tokens), and leetspeak digits
  inside mixed tokens (`0ffice Dep0t` → `office depot`). Receipt
  id/hash and payment_ref duplicate checks normalize strip+casefold.
- Split detection: per employee+merchant+currency, rolling windows
  whose expense dates are at most `split_window_days` apart (date
  difference ≤ window; with the default 3, Dec 7 and Dec 10 are in one
  window, Dec 6 and Dec 10 are not); a window of ≥2 items each
  at/below `approval_required_above_cents` summing strictly above it
  fails. A window of identical same-day same-amount items is reported
  as duplicates only, not also as a split. Per-diem/mileage are exempt
  from this same-merchant fail (rate-based, recomputed). Separately, a
  same-day cross-merchant aggregate warns: one employee's sub-threshold
  items at ≥2 merchants in one currency summing above the threshold
  (`split-transaction` warn, money at risk = excess over threshold);
  mileage/per-diem *are* included in this aggregate. Currencies are
  never summed: mixed-currency employee-days are aggregated per
  currency and the cross-currency part is reported as a skipped check.
- Near-duplicates warn: same employee+amount+merchant+currency on
  different dates within `near_duplicate_window_days` (inclusive);
  same employee/amount/currency within that window at merchant-name
  variants that match only by token subset or joined words
  (`Office Depot Downtown`, `OfficeDepot` vs `Office Depot`); and same
  employee/merchant/day/currency with amounts differing by at most
  1 cent or 0.5%.
- Identity folding (self-approval, waiver approver): homoglyphs
  (Cyrillic/Greek lookalikes), accents, case, punctuation,
  `Surname, First` order, single-letter initials, a bounded nickname
  map (Sam/Samuel, Bob/Robert, ...), leading titles (`Dr`, `Mrs`,
  `Prof`, ...), trailing suffixes/credentials (`Jr`, `Sr`, `II`, `MD`,
  `PhD`, `Esq`, ...), parenthetical suffixes (`Dana Levi (Manager)`),
  and comma role suffixes (`Dana Levi, Manager`). Subset-token
  matching then pairs every token of the shorter name (≥2 tokens) with
  a distinct token of the longer, so `Dana Levi` matches
  `Dana Levi Cohen`; full given names must still match exactly after
  folding, so Emma Blair ≠ Ethan Blair, Ann Lee ≠ Anna Lee, and a
  single common token (`Levi`) never matches.
- Approval state: the latest decision wins. An approved/reimbursed (or
  submitted) report whose latest decision is rejected is
  `approval-state-inconsistent` FAIL even when an earlier approval
  exists; a rejection decided after reimbursement also fails
  `approval-after-reimbursement`. A submitted report above the approval
  threshold with no approving approval fails `missing-approval`
  (below-threshold submitted and rejected reports need none).
- Restricted categories: no category is restricted by default;
  `alcohol`/`entertainment` fail only when listed in
  `restricted_categories`. `personal` is always restricted. Without
  `category_caps` the cap checks are skipped and counted, never
  silently passed.
- Late submission = submission date − expense date >
  `late_submission_days` (warn; fail beyond twice). Stale approved =
  evaluation − latest approving decision > `stale_approved_days`
  (warn; fail beyond twice). Pending approval = submitted with no
  decision for > `pending_approval_days` (warn).
- Receipt coverage denominator: expenses above the receipt threshold
  excluding mileage/per-diem; the numerator counts only complete
  receipts (non-null `amount_cents` and `date`). Approval coverage
  denominator: approved/reimbursed reports.

## Checks

| rule | default severity | integrity (unwaivable) | meaning |
|---|---|---|---|
| `schema-validation` | fail | yes | Strict schema violation: unknown/missing field, wrong type (booleans are not numbers, floats are not cents), present-but-null where not nullable, or out-of-range value. |
| `empty-export` | fail | yes | Export has no employees, no reports, or no expenses; empty proves nothing. |
| `stale-export` | fail | yes | generated_at is older than the policy maximum export age. |
| `future-export` | fail | yes | generated_at is in the future beyond the policy tolerance. |
| `duplicate-id` | fail | yes | Duplicate employee, report, expense, or approval id; the first copy is kept. |
| `dangling-reference` | fail | yes | A report/expense/approval references an employee, report, or approver that does not exist. |
| `policy-weakening` | fail | yes | Policy attempted to weaken a threshold past its hard floor/cap; the effective value was clamped. |
| `unknown-policy-field` | fail | yes | Embedded policy contains an unknown field. |
| `currency-mismatch` | fail | yes | Expense currency differs from its report currency; currencies are never mixed or converted. |
| `declared-total-mismatch` | fail | yes | A report's declared_total_cents disagrees with the recomputed sum of its expenses. |
| `declared-category-mismatch` | fail | yes | A report's declared_category_totals disagrees with recomputed per-category sums. |
| `declared-summary-mismatch` | fail | yes | declared_summary disagrees with recomputed counts/totals. |
| `per-diem-mismatch` | fail | yes | Per-diem amount_cents does not equal days x rate_cents recomputed exactly. |
| `mileage-mismatch` | fail | yes | Mileage amount_cents does not equal round-half-up(distance_km x rate_cents_per_km). |
| `duplicate-expense` | fail | no | Same employee, amount, date, merchant, and currency claimed more than once in active reports. |
| `duplicate-receipt` | fail | yes | The same receipt id or receipt hash (NFKC/zero-width/whitespace/casefold-normalized) is attached to more than one expense (across reports or employees). |
| `near-duplicate-expense` | warn | no | Same employee, amount, merchant (incl. merchant-name variants), and currency within the near-duplicate window on different dates; or same employee/merchant/day/currency with amounts differing by at most 1 cent or 0.5%. |
| `split-transaction` | fail | no | Same employee and merchant with expense dates at most split_window_days apart: each item at/below the approval threshold but the sum crosses it, evading approval. A same-day cross-merchant aggregate of sub-threshold items crossing the threshold warns (mileage/per-diem included in that aggregate only; currencies never summed). |
| `self-approval` | fail | no | Approver is the submitting employee (Unicode-aware identity folding incl. initials, homoglyphs, nicknames, token order, titles/suffixes, parenthetical/comma suffixes, and subset-token names), or approver_employee_id equals the report employee. |
| `approval-before-submission` | fail | no | Approval decision predates the report submission. |
| `approval-after-reimbursement` | fail | no | Approval decision is after the reimbursement payment. |
| `missing-approval` | fail | no | Approved/reimbursed report above the approval threshold (or any approved report) has no approving approval; or a submitted report above threshold awaits approval. |
| `approver-level-insufficient` | fail | no | No verified approval at or above the level required by the approval tiers for the report total. |
| `approver-level-inflated` | fail | yes | Approval claims a level higher than the approver employee's recorded approval_level. |
| `approver-unverified` | fail | no | Approval tiers are supplied but an approving approval's approver_employee_id is null or unknown, so its claimed level cannot be verified and cannot satisfy a tier (fail); or the approver name does not match the approver employee record (warn). |
| `approval-state-inconsistent` | fail | no | Approval/report/reimbursement fields contradict the report status (e.g. the latest decision is rejected on an approved/reimbursed report, approval on a draft, payment on a non-reimbursed report). |
| `category-cap-exceeded` | fail | no | Per-employee category spend exceeds the daily or monthly category cap. |
| `per-diem-rate-exceeded` | fail | no | Per-diem rate_cents exceeds the policy maximum per-diem rate. |
| `per-diem-overlap` | warn | no | Two per-diem claims for one employee cover overlapping days. |
| `lodging-meals-cap` | fail | no | A single lodging or meals expense exceeds the category daily cap on its own (reported via category-cap-exceeded for aggregates; this rule is for single-item cap breaches). |
| `restricted-category` | fail | no | Expense in a category listed in the export's restricted_categories (no category is restricted by default; alcohol/entertainment fail only when listed), or a personal expense claimed for reimbursement (always restricted). |
| `receipt-missing` | fail | no | Expense above the receipt threshold has no receipt attached. |
| `receipt-incomplete` | fail | no | Expense above the receipt threshold has a receipt missing amount_cents or date; a hollow receipt shell is not evidence. |
| `receipt-mismatch` | fail | no | Receipt amount or date does not match the expense amount/date within tolerance. |
| `itemized-receipt-missing` | fail | no | Meals expense above the itemized threshold has a non-itemized receipt. |
| `attendees-purpose-missing` | fail | no | Entertainment/meals expense above the threshold lacks attendees or a business purpose. |
| `weekend-holiday-expense` | warn | no | Expense dated on a weekend or a supplied holiday (lodging/per-diem/travel exempt). |
| `future-expense` | fail | no | Expense date is after the evaluation date. |
| `expense-outside-employment` | fail | no | Expense date is before employment_start or after employment_end. |
| `expense-after-submission` | fail | yes | Expense date is after the report submission date. |
| `late-submission` | warn | no | Expense submitted more than the policy late-submission days after it was incurred (fail at twice the limit). |
| `stale-approved-unreimbursed` | warn | no | Approved report still unreimbursed beyond the policy stale limit (fail at twice the limit). |
| `pending-approval-stale` | warn | no | Submitted report awaiting a decision beyond the policy stale limit. |
| `reimbursement-before-approval` | fail | no | Reimbursement paid_at predates the approving approval (or no approval exists). |
| `reimbursement-amount-mismatch` | fail | no | Reimbursement amount differs from the recomputed report total (over- or under-payment). |
| `duplicate-payment-reference` | fail | yes | The same payment_ref (NFKC/zero-width/whitespace/casefold-normalized) is used for more than one reimbursement. |
| `mileage-commute` | fail | no | Mileage claim flagged as commute; commuting is not reimbursable. |
| `mileage-odometer-mismatch` | warn | no | Odometer end-start does not match claimed distance_km within 1 km, or odometer runs backwards. |
| `mileage-rate-exceeded` | fail | no | Mileage rate_cents_per_km exceeds the policy maximum mileage rate. |
| `round-amount` | warn | no | Suspiciously round amount at/above the policy round-amount floor with no receipt, or an exact threshold-skirting amount just below the approval threshold. |
| `empty-report` | fail | no | Report has no expenses (warn for drafts). |
| `employee-without-reports` | warn | no | Employee has no expense reports in the export (waivable). |
| `employee-concentration` | warn | no | One employee accounts for more than the policy share of spend in a currency. |
| `invalid-waiver` | fail | yes | Waiver is expired, self-approved (Unicode-aware folding; approver must also differ from the scoped employee, the report/expense owner, and the owner of every matched finding — including null-scope waivers), filler-reasoned, over-long, or references an unknown rule/employee/report/expense. |
| `waiver-integrity-attempt` | fail | yes | A waiver attempted to waive an integrity finding; integrity findings are unwaivable. |
| `unused-waiver` | warn | no | A valid waiver matched no finding. |

Severity can escalate per finding as noted in the rule text (e.g.
`late-submission` warn → fail at twice the limit;
`missing-approval` fail above threshold, warn below).

## Policy

Embedded `policy` and external `--policy` share one spec; external
wins per field. Every policy value must be an integer (cents, days,
percent, hours): any float value is rejected — fractional (`2500.5`) or integral (`2500.0`) alike —
embedded as a `schema-validation` FAIL with the default kept, external
as exit 2 — never rounded or truncated. Attempted weakening past a hard floor/cap is a
`policy-weakening` FAIL and the effective value is clamped; stricter
values are accepted. Unknown embedded fields fail
(`unknown-policy-field`); unknown external fields are exit 2 and are
never echoed. Non-numeric or negative values fail (embedded) or are
exit 2 (external). Additionally the receipt threshold is clamped to
the approval threshold (evidence must not be weaker than approval).

| field | default | hard bound |
|---|---|---|
| `max_export_age_days` | 7 | cap 30 |
| `future_tolerance_hours` | 1 | cap 24 |
| `receipt_required_above_cents` | 2500 | cap 25000 |
| `approval_required_above_cents` | 10000 | cap 100000 |
| `split_window_days` | 3 | floor 1 |
| `near_duplicate_window_days` | 7 | floor 1 |
| `late_submission_days` | 30 | cap 90 |
| `stale_approved_days` | 30 | cap 90 |
| `pending_approval_days` | 14 | cap 60 |
| `entertainment_attendee_above_cents` | 5000 | cap 50000 |
| `itemized_meal_above_cents` | 5000 | cap 50000 |
| `per_diem_max_rate_cents` | 15000 | cap 100000 |
| `mileage_max_rate_cents_per_km` | 100 | cap 1000 |
| `receipt_amount_tolerance_cents` | 0 | cap 100 |
| `receipt_date_tolerance_days` | 7 | cap 30 |
| `round_amount_floor_cents` | 10000 | cap 1000000 |
| `employee_concentration_warn_percent` | 60 | cap 95 |
| `waiver_max_days` | 180 | cap 365 |

## Waivers

A waiver is valid only if: the rule exists; every non-null scope
references an exported record; approver and requested_by are present
and do not match under identity folding (no self-approval); the
approver also differs from the beneficiary — the scoped employee, the
owner of the scoped report/expense, and (checked after matching) the
owner of every matched finding, so a null-scope waiver can never waive
its approver's own finding; the reason
is substantive (≥12 chars, not filler, not one repeated word);
`approved_at` is timezone-aware, not in the future, before
`expires_at`; `expires_at` is after the evaluation instant; and the
duration is within `waiver_max_days`. Invalid waivers are
`invalid-waiver` integrity FAILs. A valid waiver waives matching
non-integrity findings; attempting to waive an integrity finding is
`waiver-integrity-attempt` FAIL. A valid waiver matching nothing is
`unused-waiver` WARN. Waived findings never yield a clean PASS
(verdict `PASS_WITH_WAIVERS`, exit 1).

## Hostile input (exit 2, clean error)

Invalid JSON, duplicate object keys, `NaN`/`Infinity`/`-Infinity`
(including overflow literals like `1e999`), integers over 18 digits,
nesting over 100 levels, lone surrogates, invalid UTF-8, input over
5 MB, entity-count/cents/distance/string-length plausibility caps,
missing or naive `generated_at`, missing required lists, malformed
`--policy`, naive `--now`, unreadable files. Extreme dates
(0001/9999) evaluate with ordinal arithmetic and never traceback.
Schema-level problems inside a parseable export are FAIL findings,
not exit 2, so one bad record cannot hide the rest.

## Masked report

`--masked` (alias `--shareable`) pseudonymizes sensitive values as
`redacted-N`: employee/report/expense/approval ids, names, merchants,
receipt ids/hashes, payment refs, attendees, purposes, descriptions,
holiday names, waiver people/reasons, and unknown field names —
including dotted and escaped forms inside messages. Structural keys,
rule ids, severities, currencies, categories, statuses, amounts, and
dates stay. The fingerprint is salted per run so masked reports
cannot be correlated by hash.

## Fingerprint

SHA-256 over a canonical, type-tagged (int ≠ float), order-insensitive
form of the export (entities sorted by id/content, `generated_at`
excluded) plus effective and attempted policy. Reordering entities or
regenerating the export does not change it; changing any amount,
record, or policy value does.
