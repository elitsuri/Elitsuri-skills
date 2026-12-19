# CleaningDesk Pro - Product Requirements

## Problem

Small cleaning companies (2-30 cleaners) run on phone calls, paper
rosters, and memory. The recurring pains:

- A cleaner is sent to two sites at the same time, or nobody is sent.
- Recurring contracts (office cleaned every 2 days, clinic weekly)
  are re-entered by hand and drift.
- Nobody knows whether a site is actually profitable once labor time
  and consumed supplies are counted.
- Completed work is billed late or not at all; arrears are discovered
  months later.
- Quality complaints have no record tied to the job, site, or cleaner.
- Supplies run out mid-job because consumption is never tracked.

Existing SaaS tools charge per user per month and hold the company's
client list in someone else's cloud. Many small operators want a
one-time purchase that runs on the office computer.

## Target user

Owner-operator of a small cleaning-services company who schedules
cleaners across client sites, bills monthly, and wants the whole
operation in one local tool. Price: $49 one-time.

## Scope (v1.0)

1. Clients, sites (with access notes), cleaners (hourly rate, daily
   minutes cap).
2. Recurring plans every N days with a checklist template; idempotent
   job generation over a date range.
3. Jobs with conflict-safe assignment (cleaner and site overlap,
   half-open intervals), lifecycle states, per-job checklist.
4. Supplies inventory with movements, per-job consumption, low-stock
   alerts, stock never negative.
5. Quality inspections (0-100) on completed jobs; client issues with
   severity and resolution.
6. Billing: charge per completed job or manual charge, discount,
   VAT (default 18%), payments with overpayment protection, void
   rules, arrears aging.
7. Reports: dashboard, schedule, workload/utilization, revenue by
   month, arrears, site profitability, quality, client statement.
8. CSV export/import per table and full snapshot restore, with
   formula-injection protection.
9. CLI for everything; local web dashboard with token auth.

## Non-goals

- No cloud sync, no mobile app, no GPS tracking of cleaners.
- No automatic messaging to clients or cleaners (the operator sends).
- No payroll calculation beyond labor-cost reporting.
- Not a tax invoice system; charges are internal billing records.

## Success criteria

- A demo database shows a realistic week of operations in one command.
- Double-booking a cleaner or site is impossible through any
  interface, including concurrent writes.
- Money math is exact integer cents and hand-verifiable.
- Full test suite passes; independent security/correctness review
  findings are fixed before release.
