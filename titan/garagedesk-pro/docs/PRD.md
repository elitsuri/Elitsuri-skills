# GarageDesk Pro - Product Requirements

## Problem

Small auto workshops run on paper job cards, whiteboards, and memory.
The recurring pains: double-booked lifts and mechanics, estimates
approved verbally and then disputed, parts taken from the shelf
without being billed, vehicles delivered with no warranty record,
customers who owe money with no aging view, and service reminders
that depend on someone remembering.

## Target user

Independent garages and small workshops (1-10 mechanics) that want
one local program, no subscription, no cloud account, and data that
stays on their own computer.

## Price

$49 one-time. Local-first, no subscription.

## Core workflows

1. Book an appointment for a vehicle with a mechanic and a bay;
   overlaps are impossible by construction.
2. Open a work order, diagnose, send an estimate, get approval,
   convert the estimate to billable lines atomically.
3. Add labor (fractional hours, per-mechanic rate) and parts
   (stock consumed and audited) as work proceeds.
4. Quality check, mark ready, bill with discount and VAT, take
   partial payments, chase arrears by days overdue.
5. Deliver: odometer recorded, warranty created for eligible lines,
   service-due dates set for the next visit.
6. Morning dashboard: today's appointments, pipeline by status,
   overdue money, low stock, service due, expiring warranties.

## Non-goals

- No cloud sync, multi-branch, or customer portal in v1.
- Not a certified tax-invoice system; charges are internal billing
  records. Workshops must issue legal invoices as required locally.
- No parts-supplier ordering integration; CSV import/export only.
- No OBD/diagnostics hardware integration.

## Quality bar

- Integer cents for all money; quantities in milli-units.
- Every multi-row write transactional; conflict and stock checks
  inside the transaction so concurrent use cannot double-book or
  oversell stock.
- Full unittest suite, independent security/correctness review,
  packaged-copy smoke test before release.
- English documentation and UI; fictional demo data only.
