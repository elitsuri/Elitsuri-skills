# Walkthrough

All output below is real, captured from the shipped script against the
shipped examples at `--as-of 2026-12-20T12:00:00Z`. The healthy export has
three orders (USD 100.00 paid, USD 50.00 partially refunded 10.00, EUR
20.00 fulfilled), fees at 290bps+30¢ USD / 150bps+25¢ EUR with proportional
refund-fee return, and two paid payouts whose nets tie to lines and bank
deposits (USD 13540¢ = 10000+5000−1000−320−175+35; EUR 1945¢ = 2000−55).
Note `policy source: embedded` — for a real close/payout gate, pin policy
with `--policy` (embedded policy is exporter-controlled), and pin
`"waivers": []` and `allow_partial_captures` explicitly in that file:
fields omitted from it merge in from the embedded policy.

## Healthy: PASS (exit 0)

```bash
python3 scripts/payment_reconciliation_guard.py check examples/healthy.json \
    --as-of 2026-12-20T12:00:00Z --format md
```

# Payment Reconciliation Guard — PASS

- as-of: 2026-12-20T12:00:00Z · environment: prod · policy source: embedded · fingerprint: 40d352e7bdf8daa7c8a9d8bf52b1361ea4dbffbb655e61c9b5b753606c92e85e
- checks run: 512 · skipped (missing data): 0
- failures: 0 · warnings: 0 · waived: 0

## Metrics (honest denominators)

- reconciliation_rate: 3/3 = 1.0000 (eligible orders with no fail finding on the order)
- capture_match_rate: 3/3 = 1.0000 (captured payments with captured_cents > 0)
- refund_rate: 1/3 = 0.3333 (succeeded refunds per captured payment (count; can exceed 1 when a payment is refunded in parts))
- dispute_rate: 0/3 = 0.0000 (chargebacks per captured payment (count; can exceed 1))
- fee_accuracy: 4/4 = 1.0000 (fee expectations within tolerance (missing-schedule expectations count in the denominator, never as accurate))
- payout_tie_out_rate: 2/2 = 1.0000 (payouts whose net ties to lines + carryforward with no fail finding on the payout)

## Findings

| severity | rule | entity | amount_cents | currency | waived | message |
|---|---|---|---|---|---|---|

## Remediation plan (money at risk first)

- Nothing to remediate.

exit=0
```

## Failing: FAIL (exit 1)

`examples/failing.json` mutates the healthy export: order total cut to
9000¢ (over-capture), a 11000¢ refund against a 10000¢ capture, an open
4500¢ chargeback on the partially-refunded payment (recovery
1000+4500 > 5000) with an overdue evidence deadline and no fee record, a
999¢ capture fee vs 320¢ expected, a duplicated payout line, and a payout
net that no longer ties. The refund-fee expectation is capped at the
999¢ capture fee actually charged (aggregate returns never exceed it).

```bash
python3 scripts/payment_reconciliation_guard.py check examples/failing.json \
    --as-of 2026-12-20T12:00:00Z --format md
```

# Payment Reconciliation Guard — FAIL

- as-of: 2026-12-20T12:00:00Z · environment: prod · policy source: embedded · fingerprint: 9de7e0dd882a0d858f131a3d9b385a73afe705a487a09aaa36bf0340462843af
- checks run: 598 · skipped (missing data): 0
- failures: 12 · warnings: 0 · waived: 0

## Money at risk (integer cents, per currency, never summed across)

- USD: double_recovery=500, fee_variance=3178, open_dispute_exposure=4500, over_captured=1000, refund_excess=1000, total_upper_bound_cents=42937, unreconciled=32759

## Metrics (honest denominators)

- reconciliation_rate: 2/3 = 0.6667 (eligible orders with no fail finding on the order)
- capture_match_rate: 3/3 = 1.0000 (captured payments with captured_cents > 0)
- refund_rate: 2/3 = 0.6667 (succeeded refunds per captured payment (count; can exceed 1 when a payment is refunded in parts))
- dispute_rate: 1/3 = 0.3333 (chargebacks per captured payment (count; can exceed 1))
- fee_accuracy: 3/6 = 0.5000 (fee expectations within tolerance (missing-schedule expectations count in the denominator, never as accurate))
- payout_tie_out_rate: 1/2 = 0.5000 (payouts whose net ties to lines + carryforward with no fail finding on the payout)

## Findings

| severity | rule | entity | amount_cents | currency | waived | message |
|---|---|---|---|---|---|---|
| fail | order-status-mismatch | ord-1001 | 11000 | USD | no | order ord-1001 is paid but fully refunded (11000 of 10000) |
| fail | payout-net-mismatch | po-usd-1 | 10540 | USD | no | payout po-usd-1 lines sum 23540 + carryforward 0 != net 13000 USD |
| fail | payout-double-count | pay-1001 | 10000 | USD | no | capture pay-1001 appears in payout lines of po-usd-1 and po-usd-1 |
| fail | evidence-deadline-overdue | cb-1 | 4500 | USD | no | chargeback cb-1 evidence was due 2026-12-19T12:00:00Z |
| fail | missing-fee | cb-1 | 1500 | USD | no | no fee record for chargeback cb-1; fee_cents=1500 |
| fail | order-overcaptured | ord-1001 | 1000 | USD | no | order ord-1001 captured 10000 exceeds total 9000 |
| fail | refund-exceeds-capture | pay-1001 | 1000 | USD | no | payment pay-1001 refunds succeeded 11000 + pending 0 exceed captured 10000 |
| fail | missing-fee | ref-bad | 999 | USD | no | no fee record for refund ref-bad; expected -999 USD |
| fail | fee-variance | pay-1001 | 679 | USD | no | capture payment pay-1001 fee actual 999 vs expected 320 USD (tolerance 1) |
| fail | payout-line-amount-mismatch | line-4 | 679 | USD | no | payout line line-4 amount -320 != expected -999 for fee fee-1001 |
| fail | bank-deposit-mismatch | po-usd-1 | 540 | USD | no | payout po-usd-1 bank deposit 13540 != net 13000 USD |
| fail | chargeback-refund-double-recovery | pay-1002 | 500 | USD | no | payment pay-1002 customer recovery 5500 (refunds 1000 + open/lost chargebacks 4500) exceeds captured 5000 |

## Remediation plan (money at risk first)

1. [fail] order-status-mismatch ord-1001 — Reconcile order status with money movement.
2. [fail] payout-net-mismatch po-usd-1 — Do not release; find the missing/extra line.
3. [fail] payout-double-count pay-1001 — Remove the duplicate line before release.
4. [fail] evidence-deadline-overdue cb-1 — Submit evidence now or accept the loss.
5. [fail] missing-fee cb-1 — Export fee records or correct the schedule.
6. [fail] order-overcaptured ord-1001 — Refund the excess capture immediately.
7. [fail] refund-exceeds-capture pay-1001 — Cancel pending excess refunds; recover over-refunds.
8. [fail] missing-fee ref-bad — Export fee records or correct the schedule.
9. [fail] fee-variance pay-1001 — Claim the difference from the processor or fix the schedule.
10. [fail] payout-line-amount-mismatch line-4 — Correct the line; lines must mirror entity amounts exactly.
11. [fail] bank-deposit-mismatch po-usd-1 — Reconcile against the bank statement before close.
12. [fail] chargeback-refund-double-recovery pay-1002 — Customer recovered twice; represent or recover the excess.

exit=1
```

## Masked shareable report

Same failing export with `--masked`: ids/customer refs/processor ids are
pseudonymized structurally (linear-time scrub) and the fingerprint is
replaced, so the report can go to an external accountant or a CI artifact.

# Payment Reconciliation Guard — FAIL

- as-of: 2026-12-20T12:00:00Z · environment: prod · policy source: embedded · fingerprint: masked
- checks run: 598 · skipped (missing data): 0
- failures: 12 · warnings: 0 · waived: 0

## Money at risk (integer cents, per currency, never summed across)

- USD: double_recovery=500, fee_variance=3178, open_dispute_exposure=4500, over_captured=1000, refund_excess=1000, total_upper_bound_cents=42937, unreconciled=32759

## Metrics (honest denominators)

- reconciliation_rate: 2/3 = 0.6667 (eligible orders with no fail finding on the order)
- capture_match_rate: 3/3 = 1.0000 (captured payments with captured_cents > 0)
- refund_rate: 2/3 = 0.6667 (succeeded refunds per captured payment (count; can exceed 1 when a payment is refunded in parts))
- dispute_rate: 1/3 = 0.3333 (chargebacks per captured payment (count; can exceed 1))
```

## Explain a rule

```bash
python3 scripts/payment_reconciliation_guard.py explain refund-exceeds-capture
```

refund-exceeds-capture
severity: fail
waivable: False
money-at-risk category: refund_excess
Succeeded+pending refunds exceed captured amount
Fix: Cancel pending excess refunds; recover over-refunds.
```
