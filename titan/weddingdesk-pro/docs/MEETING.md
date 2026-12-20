# WeddingDesk Pro — Product Meeting

Attendees: Product Manager (PM), Lead Developer (Dev), QA Lead (QA),
Sales Lead (Sales). All names are roles; no customer data discussed.

## Why a wedding-planning product

**PM:** Our desk-product line works because it is local-first: one
SQLite file, no subscription, the business owns its data. Wedding
studios are a strong next vertical — high value per client, long
planning horizons, dozens of vendors and hundreds of guests per
event, and most small studios still run on spreadsheets plus a
shared inbox.

**Sales:** Competing SaaS tools charge monthly per planner and hold
the guest list hostage in their cloud. A one-time license undercuts a
year of SaaS immediately. Price decision: **$49**, same as the rest
of the line, single-business use.

## Scope decisions

**Dev:** The rules that must be enforced in the service layer, not
left to the UI:

- A couple moves through a guarded pipeline (lead → consultation →
  booked → planning → final-week → completed/cancelled). No skipping
  to "planning" from a lead, no reopening a completed wedding, and a
  date is required before booking.
- The same vendor cannot be contracted for two weddings on the same
  date; cancelling a booking frees the date. Guest estimates cannot
  exceed venue capacity.
- Seating is capacity-enforced counting plus-ones as two seats;
  declining an RSVP frees the seat automatically, and growing a
  seated party past table capacity rolls back.
- Vendor insurance/license expiry surfaces as warnings before it
  becomes a day-of problem.
- The day-of run sheet warns on overlapping events, but parallel
  vendor logistics (setup, arrivals, teardown) are normal and do
  not warn.

**QA:** Money rules are where desk products lose trust. Integer cents
only, half-up rounding, exact payment-schedule splits with the
remainder in the final payment, VAT per invoice line, refunds capped
at client money actually held, and a fixed cancellation policy:
100/75/50/25/10/0 percent at 180/90/60/30/14 days before the event.
One currency per wedding, locked once payments exist.

**PM:** Checklists?

**Dev:** A 23-item months-before template (12 months out to final
week), applied idempotently so re-running never duplicates tasks.
Due dates are calendar months before the wedding date, day-clamped.

**Sales:** Payroll is what owners ask about after bookings.

**Dev:** Staff assignments carry day-of shifts (overlaps for the same
person rejected), hourly pay from shift length or entered hours, and
commission as basis points of the package price. Payroll aggregates
hours, hourly pay and commission per person.

**QA:** Reports must not flatter. Lead conversion and RSVP response
rate carry denominators and report `null` when there is nothing to
divide by. Per-guest cost states its basis (confirmed heads or the
estimate).

## Out of scope for v1

- Online RSVP collection / couple-facing portals (local-first is
  the point).
- Card processing integration (record payments; use your reader).
- Email/SMS reminders, multi-location sync, staff login roles.
- Currency conversion and multi-currency weddings.

## Pricing and packaging

**Sales:** $49 one-time, single studio, proprietary license. Windows
`install.bat` / `run.bat` / `build-exe.bat`, demo data seed so a
buyer sees a working studio in one command, README with CLI examples.
