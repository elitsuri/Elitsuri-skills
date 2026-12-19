# GymDesk Pro — Product Requirements

Version 1.0.0.

## Problem

Small gyms and fitness studios run on a mix of spreadsheets, paper
sign-in sheets, and memory. The recurring questions are simple but
hard to answer from a spreadsheet: Who has a live subscription?
Who owes money? Whose subscription expires this month? Is tonight's
class full, and who is on the waitlist? Who has paid but stopped
showing up? Hosted gym platforms answer these, at the cost of a
monthly subscription, member data on someone else's servers, and
far more features than a single-site operator needs.

## Target user

The owner-operator or front-desk manager of a single-site gym or
studio (roughly tens to a few hundred members), comfortable running
a command or opening a local web page, who wants the data on their
own machine in a file they can back up.

## Goals

1. One-file, zero-dependency operation: Python 3.11+ standard
   library only, one SQLite database, no account, no telemetry.
2. Correct money and membership math: integer cents everywhere,
   price snapshots, no overlapping subscriptions, arrears that add
   up.
3. Front-desk speed: check-in, booking, and payment recording are
   single commands with clean errors, never tracebacks.
4. Retention visibility: expiring, arrears, utilization, and
   inactive-member views that turn directly into calls and renewals.
5. Safe interchange: CSV import/export that cannot silently double
   money or inject spreadsheet formulas.

## Scope (v1)

- Members, plans, trainers (create, list, archive).
- Subscriptions: start (price snapshot, computed end date, overlap
  protection), freeze/unfreeze (bounded, end date extends), cancel,
  bulk expire.
- Class sessions with trainer-overlap protection (including
  spill-over past midnight); bookings with capacity, waitlist,
  atomic eligibility-aware promotion when a seat is freed by a
  cancellation or a no-show, attendance and no-show marking.
- Daily check-ins gated on a covering active subscription and the
  plan's optional check-in cap.
- Payments, per-subscription balance, arrears list.
- Dashboard, revenue by period, class utilization, inactive-member
  retention list, Markdown reports.
- CSV import/export for members, plans, trainers, payments.
- CLI and a local token-authenticated web UI with a JSON API.
- Fictional demo seed for evaluation.

## Explicit non-goals (v1)

- No payment processing, card handling, or direct-debit collection;
  payments are recorded, not taken.
- No installment schedules: the full subscription price is due at
  the start date; partial payments reduce arrears. (Documented
  decision; see `docs/MEETING.md`.)
- No member-facing portal, mobile app, email/SMS sending, or
  marketing automation.
- No multi-site, multi-user roles, or permissions beyond the single
  web access token.
- No prorating, refunds workflow, tax/VAT handling, or accounting
  export beyond CSV.
- No cloud sync or hosted service.

## Key rules

- Money is integer cents, bounded, strictly positive for plan prices
  and payments. Floats never carry money; no currency is assumed.
- A member may not hold overlapping active/frozen subscriptions;
  freezing re-checks overlap after extending the end date.
- Booking and check-in require an active subscription covering the
  relevant date. Frozen subscriptions do not auto-expire.
- One check-in per member per day; plan check-in caps count
  check-ins inside the subscription term.
- A seat freed by cancelling a booked booking or marking it
  no-show promotes the earliest still-eligible waitlisted booking
  (active member, active subscription covering the session) in the
  same transaction; ineligible members are skipped and stay
  waitlisted, and newcomers cannot queue-jump eligible members.
- All check-then-write sequences are atomic across connections, so
  two front-desk terminals cannot double-book the last seat or
  double check-in a member.

## Success criteria

- The full unittest suite passes on Python 3.11 and 3.12 with no
  installs (`PYTHONPATH=src python3 -m unittest discover -s tests`).
- A new operator can seed the demo and answer the five questions in
  the problem statement from the CLI in under five minutes.
- Every operator-facing failure is a one-line `error: ...` message
  with a non-zero exit code; no tracebacks, no partial writes.
- The web UI is unusable without the token, and the token never
  appears in a URL, a log line, or a command-line argument.

## Future candidates (not committed)

Installment schedules, member self-service booking, reminder
exports, multi-branch support, and richer reporting. Each would
need its own contract revision; none is implied by v1 behavior.
