---
name: payment-reconciliation-guard
description: Gate month-end close / payout release offline by auditing a normalized JSON export of orders, payments (authorizations/captures), refunds, chargebacks/disputes, processor fees and payouts with deterministic integer-cent math (currencies never mixed or converted, floats rejected) — strict schema (unknown fields, present-but-null objects, booleans-as-ints, duplicate ids, dangling references, per-entity currency consistency, plausibility caps so hostile magnitudes are clean input errors, stale/future exports, empty export never clean-PASS), order tie-out (under/over capture, stale authorizations, partial captures, duplicate capture and idempotency conflicts, duplicate processor transaction ids), refunds (succeeded+pending reserved never exceed captured, refund-before-capture, pending-refund/chargeback in-flight exposure), chargebacks (customer recovery = succeeded refunds + open/lost chargebacks never exceeds captured, evidence deadlines, representment), fees recomputed from a per-currency schedule (bps + fixed cents, half-up rounding, refund fee return full/none/proportional, variance beyond tolerance, missing fees, fees on failed payments), payouts (net = lines + carryforward exact tie-out, line amount/sign mirroring, double-counted lines, only paid payouts settle, captures missing from paid payouts past settlement lag, evidenced adjustments/carryforward, negative-payout carryforward, bank deposit tie-out), timeline/status consistency with timezone-aware timestamps, money at risk per currency, policy hard floors the export cannot weaken, scoped audited expiring waivers that never yield a clean PASS and never waive integrity findings, a structurally masked shareable report (ids/customer refs/processor ids/waiver people masked even when they equal structural words), a canonical order-insensitive CI fingerprint, honest n/N metrics, policy_source reported (gate policy via --policy), and a remediation plan ordered by money at risk. Offline, read-only, no API keys, no network.
version: 1.1.1
---

# Payment Reconciliation Guard

Use this skill before month-end close or releasing a payout batch: given a
normalized JSON export of orders, payments, refunds, chargebacks, fees and
payouts, it decides whether the money ties out — using arithmetic, not
sampling. It never connects to a processor or bank, never moves money, and
never writes a file. The export schema is defined in `docs/protocol.md`;
`template` emits a healthy example that passes `check`.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is PASS (clean
  only), `1` is any findings verdict (FAIL, PASS_WITH_WARNINGS,
  PASS_WITH_WAIVERS), `2` is an input/usage error: invalid JSON, duplicate
  keys, NaN/Infinity, **any float** (money is integer cents), huge integers,
  nesting over 100 levels, lone surrogates, invalid UTF-8, input over 5 MB,
  malformed policy, amounts/counts/bps/dates beyond plausibility caps, and
  CLI usage errors — all as a clean error with no traceback.
- **Unknown/missing data fails closed.** An unknown field anywhere, a
  missing required field, a wrong type (booleans are not integers), or a
  present-but-null object/list is a FAIL finding, never silently ignored;
  only named nullable scalars may be `null`. Structurally broken entities
  are excluded from dependent math and those checks count in
  `checks_skipped_missing_data`; duplicate ids keep the first copy only.
  An export with no valid orders/payments FAILs (`empty-export`): empty
  proves nothing. Missing *critical evidence* (no fee schedule for a
  currency, no bank deposit on a paid payout, no evidence deadline on an
  open dispute) is a `missing-evidence` warning — a thin export cannot
  earn a clean PASS.
- **Currencies are never mixed or converted.** Every related pair (order↔
  payment↔refund/chargeback/fee, payout↔line target) must agree on a
  known uppercase ISO 4217 code (embedded current-code list; invented
  codes like `ZZZ` FAIL, invalid values never quoted); mismatch is an
  unwaivable FAIL. Money at risk
  and amount metrics are reported per currency, never summed across.
- **Orders tie to captures.** Paid/fulfilled **and refunded/
  partially_refunded** orders must capture exactly their total (policy
  tolerance, hard-capped) — relabeling cannot hide under-capture; an open
  order captured in full is a status mismatch; over-capture and money held
  on a cancelled order are unwaivable. Partial captures flag unless policy
  explicitly allows them. Authorizations uncaptured past
  `auth_stale_days` (exact timedelta) warn, as do uncaptured
  authorizations above the order total. A thin export (orders only, no
  captured payments, nothing paid) is missing evidence, never clean PASS. Failed/cancelled/voided payments are excluded
  from tie-out — but if they carry `captured_cents != 0`, that is itself a
  FAIL. Same idempotency key + same parameters captured twice is
  `duplicate-capture`; same key with different order/amount is
  `idempotency-conflict`; duplicate processor transaction/dispute ids FAIL.
  All three are unwaivable.
- **Refunds never exceed captures.** Succeeded **plus pending** (reserved)
  refunds per payment must be ≤ captured; excess is unwaivable. Refunds
  before capture or against an uncaptured payment FAIL; a succeeded or
  pending refund issued after a chargeback opened warns for double-dip
  review, pending refunds that would push recovery past captured warn as
  in-flight exposure, and stale pending refunds warn.
- **Chargebacks use one precise recovery definition.** Customer recovery =
  succeeded refunds + open/lost chargebacks (won = funds returned,
  excluded). Recovery > captured is `chargeback-refund-double-recovery`,
  unwaivable. Open disputes past their evidence deadline FAIL, within
  48 hours warn, missing deadline is missing evidence. Representment must
  be in `(0, dispute amount]`.
- **Fees are recomputed, not trusted.** Expected capture fee =
  `round_half_up(captured_cents × bps / 10000) + fixed_cents` from the
  per-currency schedule. Refund fee returns are allocated per payment so
  the aggregate can never exceed the capture fee charged: `full` (first
  refund returns the whole fee, later refunds 0), `proportional`
  (cumulative half-up pro-rata, capped), or `none`. Chargeback
  `fee_cents` must match the schedule at every status; won chargebacks
  net to 0 unless the schedule sets `chargeback_fee_return_on_won:
  "kept"`. Variance beyond `fee_tolerance_cents` (hard cap 10), missing
  fee records, and fees on failed/pending money movement all FAIL.
  Multiple fee records per subject are summed and flagged. A missing or
  all-zero schedule is missing evidence, never a silent pass.
- **Payouts tie exactly.** `net = sum(lines) + carryforward`, per payout
  and currency, to the cent. Each line must mirror its entity exactly
  (capture `+captured`, refund `−amount`, chargeback `−amount`, fee
  `−fee_amount`); only captured payments, succeeded refunds, open/lost
  chargebacks and fees may settle. **Only a paid payout settles**: failed
  payouts settle nothing (no suppression, no double-count — retries may
  re-list), pending payouts reserve and warn when stale past
  `settlement_lag_days`, and a bank deposit on a pending/failed payout
  FAILs. The same entity in two non-failed lines is
  `payout-double-count`, unwaivable. Captures absent from every **paid**
  payout past `settlement_lag_days` FAIL with the amount at risk.
  Non-zero adjustment lines and carryforward need a substantive
  `reason` + `evidence_ref` (each at least 3 non-whitespace characters;
  whitespace-only or token values substantiate nothing). Unevidenced
  amounts warn, and FAIL when their aggregate magnitude per payout
  (adjustment lines + carryforward, absolute values — splitting into
  small lines or opposing signs cannot evade it) exceeds the payout's
  gross non-adjustment lines, so they cannot game the tie-out. Negative-net payouts must carry
  forward — marked paid, they FAIL. A paid payout's bank deposit must
  equal its net.
- **Timelines must be possible.** Timestamps require a UTC offset.
  Captured-before-authorized, refund-before-capture, payout-before-line,
  resolved-before-opened, fee-before-event, payment-before-order, and any
  already-happened event after `generated_at` (order/payment/refund/
  chargeback/fee/payout created, authorized, captured, completed, opened,
  resolved, charged, paid) all FAIL; `evidence_due_at` may be future.
- **Policy cannot weaken the gate — and gate policy belongs in
  `--policy`.** An embedded policy is exporter-controlled; use it for
  convenience/demos only and pin the real schedule/tolerances in a
  `--policy` file the exporter cannot edit. Every report names its
  `policy_source`; a present-but-null policy (embedded or file) is an
  input error. Policy may be embedded in the export (`policy` object)
  and/or supplied with `--policy` (file fields override embedded ones);
  the effective policy is shown in every report. **When pinning
  `--policy` for a gate, also pin `"waivers": []` and
  `allow_partial_captures` explicitly** (to `false` unless partial
  captures are deliberately allowed): fields absent from the policy
  file merge in from the embedded, exporter-controlled policy, so an
  omitted `waivers` or `allow_partial_captures` would silently inherit
  the exporter's values. Hard
  floors clamp weakening attempts and FAIL: fee tolerance ≤ 10¢, order
  tolerance ≤ 100¢, settlement lag ≤ 30d, auth-stale ≤ 30d, export age
  ≤ 168h, waiver length ≤ 90d. Refund ceiling, duplicate detection and
  currency checks have no off switch at all. An `expected_environment`
  pin stops a prod export relabeled `staging` from passing as staging.
- **Waivers are audited and never clean.** A waiver scopes to one rule +
  one entity (global rules require `entity_id: null`; no blanket waivers),
  needs requester ≠ approver (NFKC/case/zero-width normalized), a reason
  of ≥ 10 chars, and expiry in the future within `max_waiver_days`.
  Expired waivers do not apply. Integrity findings (schema, duplicate
  ids/txn ids/captures, dangling refs, currency mismatch, over-capture,
  refund/chargeback excess and double recovery, payout net/line/double-
  count/bank mismatch, policy weakening, waiver abuse) can **never** be
  waived. Any waived finding caps the verdict at PASS_WITH_WAIVERS
  (exit 1).
- **Masked reports are safe to share.** `--masked` structurally
  pseudonymizes entity/order/customer/processor/idempotency ids,
  adjustment/carryforward reasons and evidence refs, unknown-field names,
  unknown waiver-rule names, waiver people and reasons, and replaces the
  fingerprint with `masked` — by walking the report with a linear-time
  Aho-Corasick scrub, so an id literally equal to `PASS` or `findings`
  cannot corrupt the verdict or keys, at fleet scale without quadratic
  blowup. Very short sensitive tokens (< 3 chars) are scrubbed from
  free text only as standalone words, so messages stay readable;
  exact structured field values are always masked. Masked input
  errors withhold detail.
- **Metrics carry honest denominators.** Reconciliation (eligible orders
  with no fail finding), capture-match, refund/dispute (per captured
  payment, can exceed 1 and says so), fee-accuracy (missing-schedule
  expectations in the denominator, never accurate) and payout tie-out
  (net ties, no fail finding) rates are `n/N`; a zero denominator is
  `n/a`, never 100%. `checks_run` includes per-field
  structural validation; skipped checks are counted, not hidden.

## Usage

```bash
python3 scripts/payment_reconciliation_guard.py template > export.json
python3 scripts/payment_reconciliation_guard.py check export.json \
    --as-of 2026-12-20T12:00:00Z --format md
python3 scripts/payment_reconciliation_guard.py check export.json \
    --policy policy.json --masked          # shareable report
python3 scripts/payment_reconciliation_guard.py summary export.json
python3 scripts/payment_reconciliation_guard.py plan export.json
python3 scripts/payment_reconciliation_guard.py fingerprint export.json
python3 scripts/payment_reconciliation_guard.py explain refund-exceeds-capture
```

Exit codes: `0` PASS · `1` FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS ·
`2` input/usage error. `--as-of` (alias `--now`) pins time for
deterministic CI. Subcommands: `check`, `summary`/`report`, `plan`,
`template [--policy]`, `fingerprint`, `explain [rule-id]`.

## Limits

The guard audits the export you give it; it cannot see money that never
entered the export (a capture missing from both payments and payouts is
invisible), and fee correctness is only as good as the schedule in policy.
It is a reconciliation gate, not accounting advice and not a substitute
for bank-statement reconciliation — it makes that reconciliation start
from numbers that already tie internally.
