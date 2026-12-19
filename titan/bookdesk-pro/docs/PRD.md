# BookDesk Pro — Product Requirements Document

Version 1.0.0. This document describes what BookDesk Pro must do and
why. The precise integration contract (signatures, bounds, invariants)
is in `SPEC.md`; this PRD is the product-level view.

## Problem

Small service businesses — salons, clinics, repair shops, studios —
run their appointment book on paper, chat threads, or spreadsheets.
That breaks in predictable ways:

- Double bookings, because nobody checks buffers, breaks, and time off
  consistently.
- Empty chairs after a cancellation, because the waitlist (if any) is
  a sticky note nobody works through in time.
- Money confusion: deposits taken, no-show fees owed, and balances are
  tracked from memory, so they are wrong.
- No view of utilization or revenue per staff member/room, so staffing
  and pricing decisions are guesses.

Hosted booking platforms solve some of this but add subscriptions,
accounts, data leaving the premises, and a public booking page many
small businesses do not want. BookDesk Pro is the local-first
alternative: one file, no account, no subscription, runs on the shop
computer.

## Target users

- **Owner-operator** of a small service business who takes bookings by
  phone/walk-in and wants a reliable book, a waitlist that fills
  cancellations, and exact money tracking.
- **Front-desk staff** who need today's schedule, reminders list, and
  fast booking/cancellation from a browser on the local network.
- **Technical operator** who wants a scriptable CLI, CSV interchange,
  and a database file they can back up by copying it.

Out of scope for v1: public self-service booking pages, online
payments, SMS/email sending, multi-business tenancy, recurring
appointments, and staff payroll. Reminders are produced as a list for
the operator to act on, not sent automatically.

## Core concepts

- **Customer** — name, optional email/phone/notes.
- **Service** — duration, price, cleanup buffer after each appointment,
  optional required deposit; can be deactivated.
- **Resource** — a bookable staff member, room, or piece of equipment;
  can be deactivated.
- **Working hours** — one weekly window per resource per weekday.
- **Block** — a dated exception (break, time off, maintenance) that
  removes time from a resource's day.
- **Booking** — customer + service + resource + date + start, with
  price/deposit snapshotted from the service at booking time; status
  confirmed / completed / cancelled / no-show.
- **Waitlist entry** — customer + service + date + acceptable start
  window, optionally pinned to a resource.
- **Ledger entry** — deposit paid/refunded, payment, refund, no-show
  fee; the source of truth for balances alongside completed bookings.

## Functional requirements

### Catalogue and schedule setup
1. Create/list customers, services, resources via CLI and web UI.
2. Set/replace weekly working hours per resource and weekday.
3. Add/list/delete dated blocks per resource.

### Availability and booking
4. List available slots for a service on a date (optionally one
   resource) on a configurable step grid (default 15 minutes).
5. A slot is available only if start + duration + buffer fits before
   closing, overlaps no block, and overlaps no occupying booking
   including that booking's buffer and the candidate's own buffer.
   Buffers therefore consume bookable time; a 10:00 finish with a
   10-minute buffer blocks a 10:00 start.
6. Booking revalidates everything slot search checks (the exact start
   need not be on the grid) and additionally forbids the same customer
   holding two overlapping confirmed bookings that day.
7. Booking is atomic: concurrent attempts for the same slot produce
   exactly one winner and a clean conflict error for the rest.
8. Reschedule validates the target exactly like a new booking
   (excluding the booking itself) and is atomic — on failure the
   original booking is unchanged.

### Cancellation and waitlist
9. Only confirmed bookings can be cancelled, completed, marked
   no-show, or rescheduled; other transitions are state errors.
10. On cancellation, the earliest-created waiting waitlist entry for
    the same date and service, whose resource matches (or is "any")
    and whose window contains a feasible start at or after the freed
    start, is booked automatically and marked booked. The operator is
    told who was promoted. If promotion hits a conflict, the entry
    stays waiting and the cancellation still succeeds.
11. Waitlist entries can be added, listed, and cancelled manually.

### Money
12. All money is integer cents (0..100,000,000). No floats anywhere.
13. Record deposits (default: the booking's deposit), payments, and
    refunds, optionally tied to a booking.
14. Marking a no-show charges a fee (default: the booking deposit) as
    a ledger entry, atomically with the status change.
15. Customer balance = completed-booking prices + no-show fees
    − payments − deposits paid + deposits refunded + refunds.
    Future confirmed bookings do not count until completed. A negative
    balance is customer credit.

### Reporting and interchange
16. Dashboard: counts, today's bookings, next-7-days volume, all-time
    completed revenue, no-show rate, waiting count.
17. Markdown reports: day schedule, per-resource utilization
    (working minutes minus blocks vs booked minutes, revenue, booking
    count; range at most 366 days), customer statement, waitlist.
18. Reminders list: confirmed bookings for a date.
19. CSV export/import of customers and services with exact headers,
    bounded parsing, good rows imported and bad rows reported, and a
    spreadsheet formula-injection guard that round-trips.
20. Fictional, labelled demo data seeding that is idempotent.

### Interfaces
21. CLI covering every operation, strict `HH:MM` times and
    `YYYY-MM-DD` dates, integer-cent flags, exit 0/2, `Error: ...`
    with no tracebacks.
22. Local web UI with the same core operations, mandatory token auth
    (environment variable only), CSRF protection, and a Host
    allowlist. See `SECURITY.md`.

## Non-functional requirements

- **Zero dependencies.** Python 3.11+ standard library only; SQLite
  single file. Install is copying a folder; backup is copying a file.
- **Strict validation everywhere.** Types are never coerced (`bool` is
  not an `int`, strings are not numbers); every public function
  validates bounds; the database mirrors the rules with CHECK
  constraints and foreign keys.
- **Security by default.** Parameterized SQL only, escaped HTML and
  Markdown output, bounded inputs, no secrets in code/URLs/argv/logs.
- **English-only documentation and UI strings.** No personal data
  anywhere; demo data is fictional and labelled.
- **Testability.** Every layer has unit/integration tests runnable
  with `python -m unittest` and no network.

## Success criteria for v1

- A shop can set up services/resources/hours, book a full day without
  double-booking (including buffers and blocks), cancel and see the
  waitlist backfill, charge a no-show, and read an exact balance —
  from CLI or web UI — with every error explained in one line.
- The full test suite passes on Python 3.11 and 3.12 in CI.
- No operation requires network access, an account, or a paid service.
