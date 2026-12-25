# SkiDesk Pro — Product Meeting Transcript

**Attendees:** Product lead, Lead engineer, QA engineer, Shop-operations advisor
**Topic:** Scope and design decisions for SkiDesk Pro 1.0

---

**Product lead:** The target is a single-location ski and snowboard
rental shop that also runs a tuning bench and a small retail wall.
It must work offline on one counter computer, install with no
downloads, and keep every record in one file the owner can back up.

**Operations advisor:** The counter workflow is: fit the customer
(height, weight, boot size, ability), check the waiver, pick gear,
take the deposit, hand it over. Returns are where money leaks —
late fees, damage, deposits released without checking the balance.
The system has to make the honest path the easy path.

**Lead engineer:** Then checkout is gated twice: waiver signed and
deposit collected, both configurable only where shops genuinely
differ — the deposit policy is a setting, the waiver is not.
Double-booking is the other hard rule: an asset cannot be promised
to two customers for overlapping periods, whether the first booking
is a reservation or gear already out. Half-open intervals, so a
9:00 return can go out again at 9:00.

**QA engineer:** Pricing needs to be boring and exact. Rate plans
are half-day, day, weekend, week; billing units are the ceiling of
duration over plan length. Integer cents everywhere, tax in basis
points snapshotted at creation so a rate change never rewrites an
old contract. Discounts capped by configuration with a mandatory
reason — that is the anti-shrinkage control owners ask for.

**Operations advisor:** Workshop jobs: wax, edges, full tune,
binding mount and release test, base repair. Fleet gear going on
the bench must disappear from availability and come back with its
service counter reset. Customer gear just needs a description.
Pickup only when paid — no exceptions in the UI.

**Product lead:** Retail and gift cards are secondary but expected.
Sales decrement stock, returns restock and refund the proportional
share including discount and tax, capped at what was collected.
Gift cards get a ledger; every cent in and out is traceable.

**Lead engineer:** Invoices are sequential and never reused — not
after a void, and not after restoring an older backup; counter
high-water marks only move forward. Backup is checksummed JSON,
restore validates shape and references before touching anything.
CSV import is all-or-nothing with row numbers in the error.

**QA engineer:** Test plan: domain math matrices (plans, tax,
discount caps, late-fee caps), the full job-transition truth table,
overlap truth table, concurrency — eight simultaneous payments
against one balance must collect exactly once — plus CLI and live
web smoke tests. Target: 300+ tests, all green before packaging.

**Product lead:** Reports the owner actually opens: daily revenue
by category with deposits kept out of revenue, fleet utilization,
overdue list with phone numbers, maintenance due by rental count,
technician workload and payroll, outstanding balances and deposits
held. Ship it.
