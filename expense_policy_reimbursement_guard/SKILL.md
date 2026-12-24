---
name: expense-policy-reimbursement-guard
description: Gate employee expense/reimbursement policy offline over a normalized JSON export of employees, reports, expenses, and approvals — recompute report, category, and summary totals plus per-diem (days x rate) and mileage (exact-decimal distance x rate, round-half-up) amounts from raw evidence, never trusting declared totals (mismatch is an unwaivable integrity failure), integer cents only with currencies never mixed or converted, catch duplicate expenses (same employee/amount/date/merchant, merchant-normalized incl. leading 'the', store numbers, parentheticals, leetspeak) and duplicate receipt id/hash reuse (NFKC/zero-width/whitespace/casefold-normalized) across reports and employees, near-duplicates within a policy window incl. merchant-name variants and near-amount (<=1 cent or 0.5%) same-day pairs, split transactions evading the approval threshold over a rolling window (date difference <= split_window_days) plus a same-day cross-merchant aggregate warning, self-approval with Unicode-aware identity folding (homoglyphs, accents, initials, nicknames, token order, titles/suffixes, parenthetical/comma suffixes, subset-token names; distinct full names never merged), approval before submission/after reimbursement, latest-decision-wins approval state, missing approval above threshold incl. submitted reports, approver level below the tier required for the report total, inflated approver levels, and unverified approvers who cannot satisfy a tier when tiers are supplied, per-category daily/monthly caps and single-item lodging/meals caps, per-diem rate caps and overlapping per-diem days, restricted categories (none restricted by default; alcohol/entertainment only when listed) and always-restricted personal, receipt required above threshold with hollow-receipt (missing amount/date) and amount/date mismatch checks, itemized meal receipts, attendees/business-purpose for entertainment and meals, weekend/holiday (supplied holidays), future-dated, outside-employment, after-submission and late-submission timing anomalies, stale approved-unreimbursed and pending-approval aging, reimbursement before approval, amount mismatch, and duplicate payment references (NFKC/zero-width/whitespace/casefold-normalized), mileage commute exclusion and odometer consistency, round/threshold-skirting amounts, employee concentration, honest n/N denominators (receipt coverage, approval coverage) and skipped-check accounting, strict schema (unknown fields anywhere, present-but-null only where nullable incl. optional top-level sections, float policy values rejected (including integral 2500.0), booleans and floats are not cents, duplicate ids, dangling references, hostile magnitudes, duplicate JSON keys, NaN/Infinity incl. 1e999, lone surrogates, invalid UTF-8, >5MB, nesting cap, stale/future/empty exports never clean-PASS, extreme dates without traceback), hard policy floors/caps the export cannot weaken (external --policy wins, attempted weakening reported and clamped), audited expiring waivers scoped by rule/employee/report/expense with independent approver (never the beneficiary/owner, checked against matched findings even when all scopes are null) and filler reasons rejected (integrity findings unwaivable, waived never clean PASS), a structurally masked shareable report (ids, names, merchants, receipt refs, payment refs, purposes, waiver people, and unknown fields pseudonymized; salted fingerprint), a canonical order-insensitive fingerprint binding effective and attempted policy, and a remediation plan ordered by money at risk. Offline, read-only, no API keys, no network, never pays or contacts anyone, not legal advice.
version: 1.1.1
---

# Expense Policy Reimbursement Guard

Use this skill when auditing employee expense reports before payment:
given a normalized JSON export (schema in `docs/protocol.md`), it
recomputes totals, per-diem, and mileage from raw evidence and decides
PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL. It never pays
anyone, never touches the network, and never writes a file. It is not
legal advice: the expense policy in the export is user-supplied data.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean PASS
  only; `1` is FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS; `2` is an
  input/usage error: invalid JSON, duplicate keys, NaN/Infinity
  (including `1e999`), nesting over 100 levels, lone surrogates, invalid
  UTF-8, input over 5 MB, plausibility-cap violations (entity counts,
  cents >10^15, hostile integer magnitudes), a malformed `--policy`
  file, missing/naive `generated_at`, naive `--now` — always a clean
  error, never a traceback.
- **Unknown or missing data fails closed.** An unknown field anywhere, a
  wrong type (booleans and floats are not cents), or a present-but-null
  value where the schema does not name it nullable is a FAIL finding
  (`schema-validation`). Duplicate ids keep the first copy and fail;
  dangling employee/report/approver references fail. Empty employees,
  reports, or expenses FAIL (`empty-export`). Stale or future exports
  FAIL, never clean-PASS.
- **Money is integer cents; currencies never mix.** An expense whose
  currency differs from its report fails (`currency-mismatch`); totals,
  caps, and concentration are per currency and never converted.
- **Declared values are cross-checked, never trusted.** Report totals,
  category totals, the declared summary, per-diem `days x rate`, and
  mileage `distance x rate` (exact decimal, round-half-up) are
  recomputed; disagreement is an unwaivable integrity failure.
- **Duplicates and splits are the fraud surface.** Exact duplicates
  (employee+amount+date+merchant, merchant-normalized incl. leading
  "the", store numbers, parentheticals, leetspeak), receipt id/hash
  reuse across reports or employees (NFKC/zero-width/whitespace/casefold-normalized),
  near-duplicates inside the policy window (incl. merchant-name
  variants and near-amount same-day pairs differing by ≤1 cent or
  0.5%), and split transactions whose rolling-window sum (expense
  dates at most `split_window_days` apart) crosses the approval
  threshold while each item stays at/below it all fail (exact
  duplicates are not double-reported as splits); a same-day
  cross-merchant sub-threshold aggregate crossing the threshold warns
  (mileage/per-diem included there; currencies never summed).
  Rejected reports are excluded from duplicate/split/cap checks.
- **Approval must be independent and sufficient.** Self-approval is
  caught by employee id and by Unicode-aware name folding (homoglyphs,
  accents, initials, nicknames, `Surname, First` order, titles and
  suffixes such as Dr/Mrs/Jr/MD, parenthetical/comma role suffixes,
  subset-token names; distinct full names such as Emma/Ethan or
  Ann/Anna never merge, and one common token never matches). Approval
  before submission or after reimbursement, a latest decision that
  contradicts the report status, missing approval above threshold
  (submitted reports included), approver level below the tier required
  for the report total, inflated approver levels, and — when tiers are
  supplied — unverified approvers (null/unknown
  `approver_employee_id`) whose claimed level cannot satisfy a tier
  all fail.
- **Evidence and caps.** Receipt required above threshold (mileage and
  per-diem exempt — they carry their own recomputation), hollow
  receipts missing amount/date, receipt amount/date mismatch,
  non-itemized meal receipts, missing attendees/business-purpose,
  per-category daily/monthly caps (skipped and counted when no caps
  are supplied), single-item lodging/meals cap breaches, per-diem rate
  cap and overlapping per-diem days, restricted categories (none by
  default — alcohol/entertainment only when listed; personal always),
  mileage commute and odometer inconsistency.
- **Timing.** Future-dated, outside-employment, after-submission
  (integrity), late submission (warn, fail at twice the limit),
  weekend/holiday (warn; lodging/per-diem/travel exempt), stale
  approved-unreimbursed, pending-approval aging, reimbursement before
  approval, reimbursement amount mismatch, duplicate payment refs.
- **Policy cannot be weakened by the export.** Every threshold has a
  hard floor/cap; attempted weakening is a finding and the effective
  value is clamped. The receipt threshold is additionally clamped to
  the approval threshold. Unknown `--policy` fields are exit 2 and
  never echoed; unknown embedded fields fail. Policy values must be JSON integers: floats, including integral `2500.0`, fail (embedded) or exit 2 (external).
- **Waivers are audited.** Scoped by rule/employee/report/expense,
  expiring, independently approved (same identity folding; the approver
  must differ from the scoped employee, the report/expense owner, and the owner of every matched finding — null-scope waivers included),
  substantive reason required. Integrity findings are unwaivable;
  waived findings never yield a clean PASS.
- **Honest denominators and skipped checks.** Receipt coverage and
  approval coverage ship as n/N; checks that could not run (no caps,
  no tiers, no declared summary, cap currency absent) are listed with
  counts and reasons, never silently passed.

## Workflow

1. Export employees + reports + expenses + approvals to the schema in
   `docs/protocol.md` (start from `templates/export-template.json`).
2. Run `check` (pin `--now` for reproducibility); fix FAILs in
   remediation-plan order (money at risk, descending).
3. Use `--masked`/`--shareable` for shareable reports and `fingerprint`
   to bind a reviewed export + policy in CI (`templates/ci-workflow.yml`).
4. `explain <rule-id>` documents any finding.

See `examples/walkthrough.md` for a worked healthy/breaking pair.
