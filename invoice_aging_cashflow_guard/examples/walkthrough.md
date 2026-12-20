# Walkthrough — hand-verified arithmetic

Both examples use `as_of = 2026-12-20`. All amounts are integer cents.
Every number below was computed by hand and then confirmed by running
`python3 scripts/invoice_guard.py check examples/<file>` (exit 0 healthy,
exit 3 unhealthy); the same numbers are asserted in
`tests/test_invoice_guard.py::TestMaskingFingerprintCli`.

## Healthy (`receivables-healthy.json`) → PASS, exit 0

Four open USD invoices of 100,000 each (inv-a/b/d due 2026-12-27;
inv-c issued 2026-12-04 with `terms_days: 30` → due 2027-01-03), one paid
invoice (inv-e 50,000, payment 50,000 on 2026-11-20, status consistent).

- Outstanding: 4 × 100,000 = **400,000**, all `current` (due after as_of),
  share 400,000 × 10000 / 400,000 = **10000 bps**; overdue 0.
- Concentration: 4 customers × 100,000 → top-1 = 100,000/400,000 =
  **2500 bps**, top-3 = 300,000/400,000 = **7500 bps**,
  HHI = 4 × 100,000² × 10000 / 400,000² = **2500**. All within policy
  (5000 / 8000 / 3500).
- DSO: period sales supplied → 400,000 × 30 / 1,200,000 = **10.00 days**.
- Forecast (no collection rates; nothing overdue): week 1
  (2026-12-21…27) gets inv-a/b/d = **300,000**; week 2 (12-28…01-03)
  gets inv-c = **100,000**; unscheduled 0, beyond horizon 0.
- Export age 1 day ≤ 7. No findings → **PASS**.
- Lifecycle: paid 50,000 (n=1), void 0, written-off 0; gross issued
  450,000, void+written-off share 0.00% of gross. Text header shows
  `Verdict: PASS`, the findings summary, and the effective `policy:` line.

## Unhealthy (`receivables-unhealthy.json`) → FAIL, exit 3

Exported 2026-11-01 → age 49 days > 2 × 7 → `stale-export` FAIL.
Collection rates supplied: 8000/6000/4000/2000/1000 bps (monotonic).

Outstanding by invoice:

| Invoice | Math | Outstanding | Days overdue | Bucket |
|---|---|---|---|---|
| inv-1 cust-x USD | 200,000 − 0 | 200,000 | 2026-08-31→12-20 = 111 | d91_180 |
| inv-2 cust-x USD | 100,000 − 40,000 paid | 60,000 | 19 | d1_30 |
| inv-3 cust-y USD disputed | 50,000 | 50,000 | 50 | d31_60 |
| inv-4 cust-z USD | 30,000 − 5,000 unallocated FIFO | 25,000 | due 12-25 | current |
| inv-5 cust-y USD paid | 20,000 − 25,000 paid → floor 0, excess 5,000 | 0 | — | `overpayment` FAIL |
| inv-6 cust-x EUR | 80,000 | 80,000 | 10 | d1_30 |

- USD total **335,000**; buckets current 25,000 (7.46%), d1_30 60,000
  (17.91%), d31_60 50,000 (14.92%), d91_180 200,000 (59.70%) — shares are
  floored bps of the 335,000 denominator. Overdue 310,000 = 92.53% >
  50% policy → `overdue-share-high`. EUR total **80,000**, never added
  to USD.
- Concentration USD: cust-x 260,000 (inv-1+inv-2 aggregated), cust-y
  50,000, cust-z 25,000 → top-1 = 260,000/335,000 = **7761 bps** > 5000
  → FAIL. HHI = (260² + 50² + 25²) × 10000 / 335² (thousands cancel)
  = 70,725 × 10000 / 112,225 = **6302** > 3500 → warn. EUR: one customer
  → top-1 10000 bps FAIL, HHI 10000.
- DSO USD: 335,000 × 30 / 670,000 = **15.00 days**. EUR: no period sales
  → **not computable** (never estimated).
- Promises: inv-1 promised 50,000 on 2026-11-01, no payments after that
  date → `broken-promise`, short 50,000. inv-4 promises 40,000 on
  2026-12-24 > invoice 30,000 → `promise-exceeds-outstanding`, capped.
- Forecast USD: week 1 scheduled = capped promise **25,000**; expected
  overdue week 1 = inv-2 60,000 × 80% = **48,000** → week 1 total
  **73,000**. inv-1 expected 200,000 × 20% = **40,000** at lag week 4.
  Unscheduled = inv-2 remainder 12,000 + inv-1 remainder 160,000 +
  disputed inv-3 frozen 50,000 = **222,000**.
  Check: 73,000 + 40,000 + 222,000 = 335,000 ✓.
  EUR: week 1 expected 80,000 × 80% = 64,000, unscheduled 16,000 ✓.
- Chase USD: inv-1 score = 200,000 × (10000 + 111×50 + 1×5000) / 10000
  = 200,000 × 20550 / 10000 = **411,000** (rank 1); inv-2 =
  60,000 × (10000 + 19×50) / 10000 = **65,700** (rank 2); inv-3 listed
  FROZEN (disputed). EUR inv-6 = 80,000 × 10500 / 10000 = 84,000.
- Lifecycle: USD paid 20,000 (n=1), void/written-off 0, gross issued
  400,000; EUR gross issued 80,000. Header: `Verdict: FAIL`, 4 fail /
  7 warn findings, effective `policy:` line.
- Verdict **FAIL** (stale export, concentration ×2, overpayment).
