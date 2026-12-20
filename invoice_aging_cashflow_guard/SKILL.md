---
name: invoice-aging-cashflow-guard
description: Audit an accounts-receivable JSON export offline — who owes what per currency, exact aging buckets with honest denominators, status-vs-payments cross-checks, FIFO allocation of unallocated payments, customer concentration (top-1/top-3/HHI), honest DSO only from supplied period credit sales, a weekly cashflow forecast from promises/due dates and user-supplied collection rates (never invented), broken-promise detection, a ranked chase plan with disputed invoices frozen, stale-export and policy-weakening gates, audited expiring waivers, and a masked shareable report. Integer cents only, currencies never mixed, read-only, no API keys, no network, never sends reminders.
version: 1.1.0
---

# Invoice Aging & Cashflow Guard

Use this skill when a freelancer, SMB, or agency exports its receivables
(invoices, payments, credit notes) and needs honest answers before the
weekly money review: who owes what, how overdue is it *really*, what cash
is realistically landing in which week, and what to chase first. Accounting
tools show a balance; they rarely cross-check that the declared status
matches the money, that a "promise to pay Friday" was actually kept, or
that one customer is quietly 78% of everything owed. This skill audits one
JSON export, offline and read-only. It never connects to an accounting
system, never sends a reminder, never invents fees, interest, exchange
rates, or collection probabilities, and never writes a file.

## The hard gate: what is never done

- **No verdict on a malformed export.** `check` exit `0` is PASS, `2` is
  PASS_WITH_WARNINGS (including any waived finding — never a clean PASS),
  `3` is FAIL, `1` means the gate itself failed: duplicate JSON keys,
  unknown keys at any level, floats/strings/bools as cents, negative or
  absurd amounts, datetimes instead of ISO dates, duplicate invoice/payment/
  credit-note ids, secret-like keys, email-shaped customer ids, lowercase
  currency codes, payments referencing unknown invoices or mismatched
  customer/currency — all fail closed. Ids must match an opaque-id format
  (`cust-001`, `inv-1001`); emails/spaces are rejected. That check is
  format-only — a name-shaped token (`JohnSmith`) passes it, so the
  exporter must use genuinely opaque ids; the tool cannot detect names.
- **Money is integer cents, per currency, always.** Every total, aging
  bucket, concentration share, DSO, forecast week, and chase list is
  computed separately per currency. Nothing is ever summed, converted, or
  netted across currencies; a payment in EUR cannot settle a USD invoice
  (input error). Outstanding floors at 0: overpayment is reported as an
  excess customer credit, never as negative receivables.
- **Declared status must match the money.** Computed outstanding from
  payments + credit notes is cross-checked against `status`
  (`open` / `partially_paid` / `paid` / `void` / `written_off` /
  `disputed`). `paid` with money still owed, `open` fully covered, void or
  written-off invoices carrying payments, and credit notes exceeding the
  invoice are findings — the export is lying somewhere and the gate says so.
- **Future money is not counted.** Payments/credit notes dated after
  `as_of` are excluded from outstanding and reported as future-dated;
  invoices issued after `as_of` are excluded and reported. Backdating a
  payment before the invoice issue date is flagged (and still counted —
  the money arrived — but never silently).
- **Unallocated money follows one deterministic rule.** Customer-level
  payments/credits with no invoice reference are allocated FIFO within the
  same customer **and** currency only, oldest due date first (ties: issue
  date, then invoice id), skipping void/written-off **and disputed**
  invoices (unallocated money never silently settles a frozen invoice; a
  direct payment referencing a disputed invoice is still counted,
  explicitly). FIFO allocations get the same before-issue check as direct
  payments (`payment-before-issue` / `credit-before-issue`, non-waivable),
  so a backdated unallocated payment cannot produce a clean PASS. Whatever
  cannot be absorbed is reported as unallocated credit, not dropped; when
  a customer+currency remainder exceeds both the small-balance threshold
  and everything that customer still owes in that currency it escalates to
  `unallocated-credit-excess` FAIL (waivable — documented prepayment —
  unlike direct overpayment). Allocation is near-linear at the documented
  limits (targets grouped/sorted once, monotonic pointer).
- **DSO is honest or absent.** Days sales outstanding is computed only when
  the export supplies `period_credit_sales_cents` + `period_days` for that
  currency: `outstanding × period_days / period_credit_sales`, floored to
  0.01 day. Without it, DSO is reported *not computable* with the reason —
  never estimated from the invoice sum. Zero sales hit a denominator guard.
- **The forecast never invents optimism.** Weekly buckets (default 8,
  hard cap 26) contain (a) *scheduled* cash: future promises (capped at
  outstanding) and not-yet-due invoices at their due date, and (b)
  *expected overdue* cash only when the user supplies collection rates per
  aging bucket (basis points, all five buckets, non-increasing with age or
  a warning). Overdue money is **not** assumed to arrive next week: each
  bucket lands at a documented lag week (1–30d → week 1, 31–60 → 2,
  61–90 → 3, 91–180 → 4, 181+ → 6), floored per invoice so the forecast
  can never exceed outstanding. No rates supplied → overdue is shown as
  *unscheduled*, labelled as such. Disputed invoices are frozen out of the
  forecast entirely.
- **Promises are audited, not trusted.** A promise whose date has passed
  is broken only if money is still outstanding at `as_of` and payments
  dated *on/after* the promise date do not cover it (sequential coverage
  across multiple promises; paying on the promise date counts). Settled by
  any means — paid in full before the promise date, or settled by credit
  note after it — means outstanding is 0 and never broken. The shortfall
  is a broken-promise finding and boosts chase priority. Promises
  exceeding the invoice or the outstanding are flagged and capped; a
  promise due today is scheduled cash in forecast week 1 (neither broken
  nor invisible).
- **Concentration aggregates by customer.** Splitting one customer's debt
  across many small invoices does not dodge the gate: top-1/top-3 shares
  and HHI are computed over per-customer totals per currency, with the
  customer count and denominator stated. Customer ids that differ only by
  case/separators (`cust-a` vs `Cust_A`) are flagged as near-duplicates —
  a possible split identity understating concentration. (A genuinely
  renamed customer is input dishonesty no offline gate can see; the flag
  is the honest signal.)
- **Policy has hard floors.** Thresholds in the export's `policy` object
  cannot be weakened past built-in limits (e.g. top-1 ceiling ≤ 8000 bps,
  forecast ≤ 26 weeks, export age ≤ 30 days, collection rates ≤ 100%).
  Attempting to is a `policy-weakening` FAIL finding and the effective
  value is clamped — never silently accepted.
- **Waivers are audited, expiring, and bounded.** A waiver names a finding
  code and a scope (invoice/customer/currency/global), a requester and a
  *different* approver, a reason code from a fixed enum (no free text),
  and an expiry after `as_of` and within 366 days of it (waivers are
  short-lived exceptions, not permanent policy). Requester/approver are
  compared after case/separator normalization (`alice` vs `Alice` is still
  self-approval), and waivers apply in canonical order so export ordering
  cannot change the outcome. Data-integrity findings (overpayment, status
  mismatch, void/written-off with payments, future-dated money,
  credit-exceeds-invoice, due-before-issue, terms/due mismatch,
  payment/credit before issue, policy weakening) can **never** be waived.
  Waived findings stay listed; the verdict is never clean PASS when a
  waiver was applied.
- **A stale export is a finding, not a footnote.** `exported_at` older than
  policy `max_export_age_days` (default 7) warns, and fails beyond
  `max(2×max, max+1)` days — so `max=0` means same-day only (age 1 warns,
  age ≥ 2 fails). Payments received since the export are invisible to any
  audit; the gate says so instead of pretending.
- **The whole book is visible, not just outstanding.** Per currency the
  report carries paid/void/written-off face-amount totals with counts and
  gross issued (all statuses, issued ≤ `as_of`); void+written-off share of
  gross above policy `void_written_off_share_max_bps` (default 2000 bps,
  hard cap 4000) warns, above twice that fails. An export with zero
  invoices is an `empty-export` warning — never a clean PASS. Effective
  terms over policy `terms_warn_days` (default 180, hard cap 365) warn as
  `extreme-terms`, so long terms cannot hide overdue debt as "current".
  Every text report discloses the effective policy thresholds, and every
  section report (`aging`/`forecast`/`chase`, text and JSON) carries the
  verdict + findings summary — a section is never caveat-free.
- **Shareable reports are masked.** `--masked` replaces **every** id —
  customer, invoice, payment/credit-note (unallocated remainder), waiver
  (`waived_by`) — with salted SHA-256 prefixes (salt from `--salt` or
  `INVOICE_GUARD_SALT`, never stored; unsalted masking is refused),
  replaces finding messages with their code, and scrubs input-error output
  to a generic code + count (raw ids/keys are never echoed under
  `--masked`). `--bucket-amounts` additionally floors amounts to the
  nearest 100.00 units with internally consistent derived values (week
  totals = bucketed components, aging total = sum of bucketed buckets,
  shares recomputed from bucketed amounts, chase scores floored to the
  same granularity, DSO to whole days, HHI to the nearest 500; policy
  thresholds are not bucketed — they are policy, not balances).
  `--masked` on `fingerprint`/`validate` is an error, never silently
  ignored.

## Input schema (summary)

```json
{
  "schema_version": 1,
  "as_of": "2026-12-20",
  "exported_at": "2026-12-19",
  "invoices": [{"id": "inv-1", "customer_id": "cust-a", "currency": "USD",
                "amount_cents": 100000, "issue_date": "2026-11-20",
                "due_date": "2026-12-20", "status": "open",
                "promises": [{"id": "p1", "date": "2026-12-24",
                              "amount_cents": 100000}]}],
  "payments": [{"id": "pay-1", "customer_id": "cust-a", "currency": "USD",
                "amount_cents": 5000, "date": "2026-12-10",
                "invoice_id": null}],
  "credit_notes": [],
  "period_sales": [{"currency": "USD", "period_credit_sales_cents": 900000,
                    "period_days": 30}],
  "policy": {"collection_rates_bps": {"d1_30": 8000, "d31_60": 6000,
             "d61_90": 4000, "d91_180": 2000, "d181_plus": 1000}},
  "waivers": []
}
```

`due_date` may be replaced by `terms_days` (due = issue + terms); if both
are given they must agree. Full rules, finding codes, severities, policy
defaults/hard limits, and edge cases: `docs/protocol.md`. A ready template
is in `templates/receivables-template.json`; CI wiring in
`templates/ci-workflow.yml`.

## Commands

```bash
python3 scripts/invoice_guard.py check    receivables.json          # gate + full report
python3 scripts/invoice_guard.py check    --json receivables.json   # deterministic JSON
python3 scripts/invoice_guard.py aging    receivables.json          # buckets/concentration/DSO
python3 scripts/invoice_guard.py forecast receivables.json          # weekly cashflow
python3 scripts/invoice_guard.py chase    receivables.json          # ranked chase plan
python3 scripts/invoice_guard.py validate receivables.json          # schema only
python3 scripts/invoice_guard.py fingerprint receivables.json       # canonical SHA-256 for CI
python3 scripts/invoice_guard.py check --masked --bucket-amounts receivables.json
```

Exit codes: `check` → 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 input error
(including CLI usage errors — never 2). Report commands
(`aging`/`forecast`/`chase`/`validate`/`fingerprint`) → 0 on success, 1 on
input error; section output always carries the verdict header/summary
even though its exit code does not encode the verdict. Stdout only; the tool never writes files,
never touches the network, and needs no API keys (stdlib only, Python 3.10+).

Aging buckets: `current` (due today or later), `d1_30`, `d31_60`, `d61_90`,
`d91_180`, `d181_plus` days overdue, each with amount, invoice count, and
share of that currency's outstanding (denominator stated; zero outstanding
→ share `null`, never 0/NaN). Chase score:
`outstanding × (10000 + max(0,min(days_overdue,365))×50 + broken_promises×5000) // 10000`
(the overdue weight is floored at 0, so a not-yet-due invoice with a
broken promise stays listed but can never score negative),
ranked per currency with reason codes (`OVERDUE_90_PLUS`, `BROKEN_PROMISE`,
`LARGE_BALANCE_10PCT_PLUS`, …); disputed invoices are listed frozen,
balances at/below `small_balance_threshold_cents` (default 500) are
excluded but counted with their total, so tiny-invoice flooding cannot
hide in the counts.

## Worked numbers

`examples/receivables-healthy.json` → PASS: USD outstanding 400,000 cents
all current, top-1 25.00%, HHI 2500, DSO 10.00 days
(400,000 × 30 / 1,200,000), forecast week 1 = 300,000, week 2 = 100,000;
lifecycle paid 50,000 (n=1), void/written-off 0, gross issued 450,000.

`examples/receivables-unhealthy.json` → FAIL: USD outstanding 335,000
(overdue 310,000 = 92.53%), EUR 80,000 kept strictly separate, top customer
77.61% of USD, HHI 6302, DSO 15.00 days USD and *not computable* EUR,
forecast week 1 = 73,000 (25,000 scheduled promise capped from 40,000 +
48,000 expected at 80% of 60,000), week 4 = 40,000 (20% of the 111-day
invoice), 222,000 unscheduled including the frozen disputed invoice;
lifecycle USD paid 20,000 (n=1), gross issued 400,000 (EUR 80,000).
Full hand-verified arithmetic: `examples/walkthrough.md`.

## Limits (documented, not hidden)

Input ≤ 5 MB, ≤ 10,000 invoices, ≤ 20,000 payments/credit notes,
≤ 20 promises per invoice, amounts ≤ 10^15 cents, dates 2000–2100.
The tool audits one export snapshot; it cannot see payments, disputes, or
renamed customers that the export omits. Collection rates and promises are
user assumptions — the tool weights and audits them, it does not validate
that they are realistic. It computes no late fees, interest, tax, or FX.
