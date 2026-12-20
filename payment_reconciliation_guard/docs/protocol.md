# Protocol: normalized payment reconciliation export

One JSON object. All money is **integer cents** — floats anywhere in the
file are an input error. Currencies are uppercase ISO 4217 codes from an embedded
current-code list (incl. fund/metal codes and a few recently withdrawn
codes; invented codes such as `ZZZ` FAIL) and are never mixed or
converted. Invalid enum/currency values are never quoted in findings. Timestamps are ISO-8601 with time and UTC offset
(date-only/naive values are findings, never assumed UTC). Unknown fields,
missing required fields, wrong types (booleans are not integers) and
present-but-null objects/lists are FAIL findings; only the nullable scalars
marked `?` below may be `null`. Structurally invalid entities are excluded
from dependent math (counted in `checks_skipped_missing_data`); duplicate
ids keep the first copy only.

## Export

```json
{"schema_version": 1, "generated_at": "2026-12-20T12:00:00Z",
 "environment": "prod", "policy": { "...": "optional, see Policy" },
 "orders": [], "payments": [], "refunds": [], "chargebacks": [],
 "fees": [], "payouts": []}
```

`schema_version` must be the integer `1` (else input error, exit 2).
`environment` is `prod|staging|test`. Plausibility caps (input error,
exit 2, never a hang/traceback): file ≤ 5 MB, nesting ≤ 100, ≤ 20,000
entries per list, ≤ 50,000 entities total, |amount| ≤ 10^12 cents, strings
≤ 256 chars, bps ≤ 10,000, years 2000–2100. Duplicate JSON keys, NaN/
Infinity, floats, huge integers, lone surrogates and invalid UTF-8 are
input errors. An export with no valid orders and no valid payments FAILs
(`empty-export`). `generated_at` older than `max_export_age_hours` FAILs
(`stale-export`); in the future FAILs (`future-export`, 5-minute skew).

### Order
`id`, `total_cents` ≥ 0, `currency`,
`status` ∈ `open|paid|fulfilled|cancelled|refunded|partially_refunded`,
`created_at`, `customer_ref?`.

### Payment
`id`, `order_id`, `processor_txn_id?`, `idempotency_key?`, `currency`,
`authorized_cents` ≥ 0, `captured_cents` ≥ 0,
`status` ∈ `authorized|captured|partially_captured|failed|cancelled|voided`,
`authorized_at?`, `captured_at?`. Direct capture is `authorized == captured`.
`captured` requires `captured_cents > 0` and `captured_at`;
`partially_captured` requires `0 < captured < authorized`;
`authorized|failed|cancelled|voided` require `captured_cents == 0` and no
`captured_at` for terminal states. Captured > authorized FAILs.

### Refund
`id`, `payment_id`, `processor_txn_id?`, `idempotency_key?`,
`amount_cents` > 0, `currency`, `status` ∈ `pending|succeeded|failed|cancelled`,
`created_at`, `completed_at?` (required iff `succeeded`, else must be null).

### Chargeback
`id`, `payment_id`, `processor_dispute_id?`, `amount_cents` > 0, `currency`,
`status` ∈ `open|won|lost`, `opened_at`, `evidence_due_at?`,
`representment_amount_cents?`, `fee_cents` ≥ 0 (what the processor charged),
`resolved_at?` (required iff `won|lost`, else must be null).

### Fee
`id`, `subject_kind` ∈ `capture|refund|chargeback`, `subject_id`
(payment/refund/chargeback id respectively), `processor_txn_id?`,
`amount_cents` signed (positive = charged to merchant, negative = returned),
`currency`, `charged_at`. Multiple records per subject are summed and
flagged (`duplicate-fee`).

### Payout
`id`, `currency`, `status` ∈ `pending|paid|failed`, `created_at`,
`paid_at?` (required iff `paid`), `net_cents` signed,
`carryforward_cents` signed (deficit/surplus carried in from before),
`bank_deposit_cents?`, `carryforward_reason?`,
`carryforward_evidence_ref?` (optional fields, may be absent or null),
`lines` (list, never null). Each line: `id` (globally unique),
`kind` ∈ `capture|refund|chargeback|fee|adjustment`, `ref_id?` (required
except `adjustment`, which requires null), `amount_cents` signed
non-zero, `reason?`, `evidence_ref?` (optional). A non-zero adjustment
line or `carryforward_cents` without a substantive reason+evidence
(each at least 3 non-whitespace characters; whitespace-only or token
values such as `"ok"` substantiate nothing) is
`payout-adjustment-unsubstantiated` (warning; FAIL when the aggregate
unevidenced magnitude per payout — adjustment lines plus carryforward,
absolute values, so splitting into small lines or opposing signs cannot
evade it — exceeds the payout's gross non-adjustment lines) — arbitrary
adjustments/carryforward can no longer game the tie-out into a clean
PASS. Evidenced amounts may exceed gross lines (e.g. reserve release)
and do not count toward the unevidenced aggregate.

## Math (deterministic, shown in every report)

- **Order tie-out / status semantics.** `captured(order) = Σ
  captured_cents` over its captured/partially_captured payments.
  `open`: captured 0 is fine; `0 < captured < total` is `partial-capture`
  unless `allow_partial_captures`; captured ≥ total is a status mismatch
  (it should be paid). `paid|fulfilled`: captured must equal `total_cents`
  within `order_tolerance_cents`; fully refunded is a status mismatch.
  `refunded|partially_refunded`: captured must still tie to the total
  (relabeling cannot hide under-capture), plus succeeded refunds ≥
  captured (`refunded`) or `0 < refunded < captured`
  (`partially_refunded`). `cancelled`: `captured − succeeded refunds >
  tolerance` FAILs. Over-capture FAILs at any status. An export with
  orders but no captured payments and no paid/fulfilled/refunded orders
  is thin evidence (`missing-evidence`, never a clean PASS). An
  uncaptured authorization above the order total warns
  (`authorization-exceeds-order`); stale authorizations use exact
  timedelta comparison against `auth_stale_days`.
- **Refund ceiling.** Per payment: `succeeded + pending ≤ captured`
  (pending reserves funds). Failed/cancelled refunds never count.
  Pending refunds older than `settlement_lag_days` warn
  (`stale-pending-refund`).
- **Chargeback recovery (precise definition).** Customer recovery =
  `succeeded refunds + Σ open/lost chargebacks`. Won chargebacks are
  excluded (funds returned to the merchant). Recovery must be ≤ captured;
  a single chargeback above captured FAILs separately. Pending refunds do
  not count toward recovery (they are not yet customer money) but do count
  toward the refund ceiling, and `recovery + pending > captured` warns as
  in-flight double recovery (`pending-refund-chargeback-exposure`).
  Succeeded **or pending** refunds created after the earliest open/lost
  chargeback opened warn (`refund-after-chargeback`).
- **Fees.** Expected capture fee =
  `round_half_up(captured_cents × capture_bps / 10000) + capture_fixed_cents`
  (half-up: `floor((2·n + d) / 2d)` on integers; e.g. 1550¢ at 290bps+30:
  44.95 → 45, fee 75¢; 5000¢ at 1bp: exactly 0.5 → 1¢).
  Refund fee expectations are allocated per payment in
  `(created_at, id)` order against the capture fee actually charged (or
  expected if no record), so aggregate returns can never exceed it:
  `none` → 0; `full` → the first succeeded refund returns the whole
  capture fee, later refunds return 0; `proportional` → cumulative
  half-up pro-rata `round_half_up(capture fee × cumulative refunded /
  captured)`, capped at the capture fee, each refund expecting the
  increment. Aggregate actual returns above the capture fee FAIL
  separately. Chargeback `fee_cents` must match the schedule at every
  status; fee records must sum to `fee_cents` (open/lost); won
  chargebacks net to 0 by default (`chargeback_fee_return_on_won:
  "returned"`, no record counts as 0) or to `fee_cents` when the schedule
  sets `"kept"`. |actual − expected| > `fee_tolerance_cents` FAILs. No
  schedule for a currency = `missing-evidence` warning (never a silent
  pass) and the expectation counts in the `fee_accuracy` denominator,
  never as accurate. An all-zero schedule with absent/zero fees is
  `missing-evidence` too. Fees on failed/cancelled/voided/authorized
  payments and non-succeeded refunds FAIL.
- **Payouts.** `net_cents = Σ lines + carryforward_cents` exactly. Lines
  mirror entities: capture `+captured_cents`, refund `−amount_cents`,
  chargeback `−amount_cents`, fee `−fee.amount_cents`. Only captured
  payments, succeeded refunds, open/lost chargebacks and fees may settle.
  **Only a `paid` payout settles money**: pending payouts reserve but do
  not settle, failed payouts settle nothing, do not suppress
  missing-from-payout, and do not double-count (a retry may re-list the
  same entity; the same `(kind, ref_id)` in two non-failed payouts is
  `payout-double-count`). A bank deposit on a pending/failed payout is a
  status mismatch FAIL. Pending payouts older than `settlement_lag_days`
  warn (`stale-pending-payout`). Captures with `captured_at +
  settlement_lag_days < as-of` and no line in a **paid** payout FAIL
  (`missing-from-payout`); succeeded refunds / open-lost chargebacks /
  fees likewise warn (`payout-line-missing`). Negative net + `paid`
  FAILs; negative + `pending` warns to carry forward. Paid payouts:
  `bank_deposit_cents` must equal net (missing = missing evidence).
  Payout created before any line event FAILs.
- **Idempotency.** Payments sharing a key: different order/authorized/
  currency → `idempotency-conflict`; identical and >1 captured →
  `duplicate-capture` (money at risk = captured sum beyond the first
  captured payment, by id); identical, ≤1 captured →
  `duplicate-authorization`. Refunds analogously (`duplicate-refund`).
  Duplicate processor txn/dispute ids within a kind FAIL.
- **Money at risk** is summed per currency by category (`unreconciled`,
  `over_captured`, `refund_excess`, `fee_variance`, `missing_from_payout`,
  `open_dispute_exposure`, `double_recovery`, `duplicate_capture`) from
  unwaived findings; categories can overlap, so the per-currency
  `total_upper_bound_cents` is an upper bound. Never summed across
  currencies.
- **Metrics** are honest `n/N`: reconciliation (eligible orders with no
  fail finding on the order), capture match, refund/dispute rates (count
  per captured payment; can exceed 1, noted as such), fee accuracy
  (within tolerance / all expectations incl. missing-schedule ones),
  payout tie-out (net ties and no fail finding on the payout). Zero
  denominator → `value: null`, note `n/a`. `checks_run` includes
  per-field structural validation; `checks_skipped_missing_data` counts
  dependent checks that could not run.
- **Timelines.** Every event that already happened (order/payment/
  refund/chargeback/fee/payout created, authorized, captured, completed,
  opened, resolved, charged, paid) must be ≤ `generated_at`;
  `evidence_due_at` is a deadline and may be in the future.

## Policy

> **Gate use: supply policy via `--policy`.** An embedded policy is
> exporter-controlled — whoever produced the export chose the fee
> schedule and tolerances. Embedded policy is supported for convenience
> and demos, every report names its `policy_source`
> (`embedded|file|embedded+file|defaults`), and an all-zero fee schedule
> with no fees charged can never clean-PASS, but a close/payout gate
> should pin policy in a file the exporter cannot edit. **When pinning
> `--policy` for a gate, also pin `"waivers": []` and
> `allow_partial_captures` explicitly** (`false` unless partial captures
> are deliberately allowed): fields absent from the policy file merge
> in from the embedded, exporter-controlled policy, so omitting them
> would silently inherit exporter-supplied waivers or a permissive
> `allow_partial_captures: true`.

Embedded as the export's `policy` object and/or supplied via `--policy`
(file fields override embedded fields; `fee_schedule` and `waivers` replace
wholesale; fields absent from the file merge in from the embedded
policy — see the pinning warning above). Malformed policy (unknown keys, nulls — including a
present-but-null `policy` itself, embedded or file — wrong types, bad
schedule, non-ISO schedule currency) is an input error. Policy may tighten but never weaken past the
hard floors — a weakening attempt is a FAIL finding and the value is
clamped. The effective policy is printed in every report.

| Key | Default | Hard floor |
|---|---|---|
| `fee_schedule` | `{}` | per-currency `{capture_bps ≤ 10000, capture_fixed_cents, refund_fee_return ∈ full/none/proportional, chargeback_fee_cents, chargeback_fee_return_on_won? ∈ returned/kept}` |
| `fee_tolerance_cents` | 1 | ≤ 10 |
| `order_tolerance_cents` | 0 | ≤ 100 |
| `settlement_lag_days` | 7 | ≤ 30 |
| `auth_stale_days` | 7 | ≤ 30 |
| `max_export_age_hours` | 48 | ≤ 168 |
| `max_waiver_days` | 90 | ≤ 90 |
| `allow_partial_captures` | false | — (tie-out still applies) |
| `expected_environment` | null | pin: mismatch FAILs, unwaivable |
| `waivers` | [] | see below |

There is deliberately no switch for the refund ceiling, duplicate
detection, currency consistency, or payout tie-out.

### Waivers

```json
{"rule": "stale-authorization", "entity_id": "pay-123",
 "requested_by": "eng-a", "approved_by": "lead-b",
 "reason": "processor migration, ticket PAY-123",
 "expires_at": "2027-01-15T00:00:00Z"}
```

Scoped to one rule + one entity; global rules (`stale-export`,
`future-export`) require `entity_id: null`, all others require a specific
entity (no blanket waivers). Approver must differ from requester after
NFKC-folding, stripping, case-folding and removing zero-width/format
characters. Reason ≥ 10 chars; expiry in the future and within
`max_waiver_days`. Expired waivers do not apply (`waiver-expired` warning,
finding stands); unused waivers warn. Malformed/hostile waiver shapes are
`waiver-invalid` findings, never tracebacks. **Unwaivable (integrity):**
all schema rules, `duplicate-id`, `dangling-reference`, `currency-mismatch`,
`empty-export`, `environment-mismatch`, `policy-weakening`,
`order-overcaptured`, `captured-on-cancelled-order`,
`capture-exceeds-authorization`, `payment-status-amount-mismatch`,
`duplicate-capture`, `idempotency-conflict`, `duplicate-processor-txn`,
`refund-exceeds-capture`, `refund-without-capture`, `refund-before-capture`,
`duplicate-refund`, `chargeback-exceeds-capture`,
`chargeback-refund-double-recovery`, `payout-net-mismatch`,
`payout-line-amount-mismatch`, `payout-double-count`,
`payout-line-ineligible`, `payout-before-line-event`,
`negative-payout-paid`, `bank-deposit-mismatch`, `timeline-violation`,
`waiver-invalid`, `waiver-expired`, `waiver-unused`. Any waived finding
caps the verdict at PASS_WITH_WAIVERS (exit 1) — never a clean PASS.

## Rules

| rule | severity | waivable | meaning |
|---|---|---|---|
| `authorization-exceeds-order` | warn | yes | Uncaptured authorization exceeds the order total |
| `bank-deposit-mismatch` | fail | **no** | Bank deposit amount differs from payout net |
| `capture-exceeds-authorization` | fail | **no** | Captured more than authorized |
| `captured-on-cancelled-order` | fail | **no** | Cancelled order still holds net captured money |
| `chargeback-exceeds-capture` | fail | **no** | Chargeback amount exceeds captured amount |
| `chargeback-refund-double-recovery` | fail | **no** | Refunds + open/lost chargebacks exceed captured amount |
| `chargeback-status-mismatch` | fail | yes | Chargeback status disagrees with resolved_at |
| `currency-mismatch` | fail | **no** | Related entities disagree on currency |
| `dangling-reference` | fail | **no** | Reference to an entity that does not exist |
| `duplicate-authorization` | warn | yes | Same idempotency key authorized twice with identical parameters |
| `duplicate-capture` | fail | **no** | Same order+amount+idempotency key captured twice |
| `duplicate-fee` | warn | yes | Multiple fee records for one subject (summed for variance) |
| `duplicate-id` | fail | **no** | Two entities of one kind share an id |
| `duplicate-processor-txn` | fail | **no** | Processor transaction/dispute id appears twice |
| `duplicate-refund` | fail | **no** | Same refund idempotency key used twice identically |
| `empty-export` | fail | **no** | Export contains no orders and no payments |
| `environment-mismatch` | fail | **no** | Export environment differs from the policy pin |
| `evidence-deadline-overdue` | fail | yes | Open dispute evidence deadline has passed |
| `evidence-deadline-soon` | warn | yes | Open dispute evidence deadline within 48 hours |
| `fee-on-failed-payment` | fail | yes | Fee charged on a payment/refund with no successful money movement |
| `fee-variance` | fail | yes | Actual fee differs from recomputed schedule fee beyond tolerance |
| `future-export` | fail | yes | generated_at is in the future |
| `idempotency-conflict` | fail | **no** | Idempotency key reused with different order/amount |
| `invalid-timestamp` | fail | **no** | Timestamp is not ISO-8601 with a UTC offset |
| `invalid-type` | fail | **no** | Field has the wrong JSON type (booleans are not integers; present-but-null objects/arrays are errors) |
| `invalid-value` | fail | **no** | Enum/range/currency-format violation |
| `missing-evidence` | warn | yes | Evidence needed for a clean PASS is absent (fee schedule, deposit, deadline, ...) |
| `missing-fee` | fail | yes | Expected fee record is absent |
| `missing-field` | fail | **no** | Required field absent |
| `missing-from-payout` | fail | yes | Settled capture absent from every payout past the settlement lag |
| `negative-payout-carryforward` | warn | yes | Negative-net payout pending; must carry forward |
| `negative-payout-paid` | fail | **no** | Negative-net payout marked paid |
| `order-overcaptured` | fail | **no** | Captures exceed the order total |
| `order-status-mismatch` | fail | yes | Order status disagrees with captured/refunded amounts |
| `order-undercaptured` | fail | yes | Paid/fulfilled order captured less than its total |
| `partial-capture` | warn | yes | Order only partially captured and policy disallows partial captures |
| `payment-status-amount-mismatch` | fail | **no** | Payment status disagrees with authorized/captured amounts or timestamps |
| `payout-adjustment-unsubstantiated` | warn/fail | yes | Adjustment/carryforward without substantive reason+evidence, or aggregate unevidenced magnitude beyond gross lines |
| `payout-before-line-event` | fail | **no** | Payout created before one of its line events |
| `payout-double-count` | fail | **no** | Same entity appears in payout lines more than once |
| `payout-line-amount-mismatch` | fail | **no** | Payout line amount/sign disagrees with its referenced entity |
| `payout-line-ineligible` | fail | **no** | Payout line references an entity in a non-payable state |
| `payout-line-missing` | warn | yes | Succeeded refund / open-lost chargeback / fee absent from payouts past lag |
| `payout-net-mismatch` | fail | **no** | Payout net != sum(lines) + carryforward |
| `payout-status-mismatch` | fail | yes | Payout status disagrees with paid_at/deposit |
| `pending-refund-chargeback-exposure` | warn | yes | Pending refunds + succeeded refunds + open/lost chargebacks exceed captured (in-flight double recovery) |
| `policy-weakening` | fail | **no** | Policy value exceeds a hard floor and was clamped |
| `refund-after-chargeback` | warn | yes | Refund issued after a chargeback opened (within captured total) |
| `refund-before-capture` | fail | **no** | Refund created before the capture |
| `refund-exceeds-capture` | fail | **no** | Succeeded+pending refunds exceed captured amount |
| `refund-status-mismatch` | fail | yes | Refund status disagrees with completed_at |
| `refund-without-capture` | fail | **no** | Refund against a payment with no capture |
| `representment-mismatch` | fail | yes | Representment amount exceeds dispute amount or is non-positive |
| `stale-authorization` | warn | yes | Authorization older than policy with no capture |
| `stale-pending-payout` | warn | yes | Pending payout older than the settlement lag |
| `stale-pending-refund` | warn | yes | Pending refund older than the settlement lag |
| `stale-export` | fail | yes | generated_at is older than policy allows |
| `timeline-violation` | fail | **no** | Events out of order or after the export was generated |
| `unknown-field` | fail | **no** | Field not in the schema |
| `waiver-expired` | warn | **no** | Waiver expired and therefore did not apply |
| `waiver-invalid` | fail | **no** | Waiver malformed, self-approved, over-long, unknown/unwaivable rule, or wrong scope |
| `waiver-unused` | warn | **no** | Waiver matches no finding |

## Verdicts and exit codes

`0` PASS (clean only) · `1` FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS
(any findings) · `2` input/usage error. Hostile input (duplicate keys,
NaN/Infinity, floats, huge ints, deep nesting, lone surrogates, invalid
UTF-8, > 5 MB, plausibility-cap breaches) is exit 2 with no traceback.

The report (JSON or `--format md`, ids escaped against pipe/newline
injection) carries counts, checks run/skipped, findings with evidence and
remediation, money at risk per currency, n/N metrics, the effective policy,
a remediation plan sorted by severity then money at risk, and a canonical
order-insensitive SHA-256 fingerprint of export + raw policy + effective
(clamped) policy + waivers (`generated_at` excluded: re-exporting the same
data is the same data; waivers and raw policy included: they change the
verdict, and a weakening attempt must not collide with compliance).
`--masked` structurally pseudonymizes entity/order/customer/processor/
idempotency ids, adjustment/carryforward reasons and evidence refs,
unknown-field and unknown waiver-rule names, waiver people/reasons, and
replaces the fingerprint with `masked` — by walking the report
(structural keys/values such as `verdict: "PASS"` or a `findings` key are
never renamed, even if an id equals them) with a linear-time
Aho-Corasick scrub. Very short sensitive tokens (< 3 chars) are scrubbed
from free text only as standalone words, so ordinary words containing
them stay readable; standalone occurrences and exact structured field
values are always masked. Masked input errors withhold detail. `--as-of`
(alias `--now`) pins time for CI; years outside 2000–2100 are a clean
input error (exit 2, no traceback).

## Subcommands

- `check <export> [--policy P] [--format json|md] [--masked] [--as-of ISO]`
- `summary|report <export> [...]` — verdict + metrics + money at risk.
- `plan <export> [...]` — prioritized remediation plan, same exit codes.
- `template [--policy] [--as-of ISO]` — healthy example export (passes
  `check`) or the template policy.
- `fingerprint <export> [--policy P]` — canonical fingerprint, exit 0.
- `explain [rule-id]` — rule catalogue / one rule's fix and waivability.
