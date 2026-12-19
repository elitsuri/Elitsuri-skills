# SalonDesk Pro - Product Requirements

## Problem

Small salons and barbershops run on a paper diary, a spreadsheet, or
a hosted booking service that charges every month and holds the
client list on someone else's server. The daily failures are
concrete:

- Two clients booked onto the same stylist, or the same chair, at
  overlapping times, discovered only when both walk in.
- Prepaid packages tracked on index cards, so nobody knows how many
  sessions a client has left, or whether the package was paid for.
- Retail products sold from the shelf without stock ever being
  decremented, until the shelf is empty mid-sale.
- Money tracked loosely: prices quoted including VAT, totals worked
  out in floating point, partial payments forgotten, and no honest
  list of who still owes what.
- Gift cards sold with no balance record, so redemption is guesswork
  and double-spending is undetectable.
- Stylist commissions argued over at month end because the basis
  (booked, completed, or actually paid) was never written down.
  SalonDesk Pro defines it once: completed appointments at booked
  net price, times the stylist's rate.
- No backup story: the diary or the laptop is the single point of
  failure, and exporting data out of a hosted service is painful.

SalonDesk Pro solves these for one salon, on the salon's own
computer, with exact money math and rules enforced by the software
rather than by memory.

## Target users

- **Owner-operator**: runs the salon, works a chair, does the books.
  Needs arrears, revenue, commissions, and expenses without an
  accountant-grade system.
- **Front desk**: books, reschedules, cancels, sells products and
  packages, takes payments, manages the waitlist and gift cards.
  Uses the local web dashboard day to day.
- **Stylists and barbers**: check their daily schedule and their
  commission figure for the month.

Explicitly not the target: multi-location chains, marketplaces that
bring in new clients, and businesses that need online client
self-booking. Those need a hosted service; this product deliberately
is not one.

## Product shape

- Local-first: one SQLite database file on the salon's machine.
  No account, no subscription, no network dependency. The salon
  keeps working when the internet does not.
- Python 3.11+ standard library only. No third-party packages to
  install, audit, or break on upgrade.
- Two interfaces over the same database and the same rules: a
  scriptable CLI (`salondesk`) and a token-authenticated local web
  dashboard (default 127.0.0.1:8765).
- All money is integer cents and percentages are basis points.
  Prices are entered net of VAT; VAT is 18% (1800 bp) by default,
  with a per-charge override on manual charges. Totals are computed with integer arithmetic and a single
  documented rounding step.
- Windows-first packaging (unzip, `install.bat`, `run.bat`, optional
  self-built EXE via `build-exe.bat`), with the same package
  installable on Linux and macOS via pip, and a Dockerfile for
  owners who prefer a container.

## Scope

In scope for version 1.0.0:

- Clients, stylists (with commission rate), services (duration and
  net price), stations (chairs and wash stations).
- Conflict-safe appointments: a stylist and a station are both
  exclusive resources for overlapping scheduled appointments.
  Lifecycle: scheduled, completed, cancelled, no-show.
- No-show handling with an optional fee charged to the client.
- Prepaid session packages with remaining-session tracking and
  optional expiry.
- Retail products with SKU, price, cost, stock, reorder level, and
  an auditable stock-movement trail with recorded reasons.
- Charges, payments, voiding of unpaid charges, arrears, and
  per-client
  statements. Overpayment of a charge is impossible.
- Waitlist entries per client and service, with a preferred date.
- Gift cards with codes, balances, and an optional associated
  client;
  redemption against a specific charge.
- Categorised expenses.
- Reports: dashboard, schedule by date range, arrears, commissions
  by date range, monthly revenue, client statement, low stock.
- CSV export/import (one table at a time) and single-file JSON
  snapshot export/import, both all-or-nothing on import.
- Local web dashboard with token authentication, server-side
  sessions, and CSRF protection.
- Fictional demo data for safe exploration.

## Non-goals

- No online booking, client-facing pages, or marketplace presence.
- No payment processing: the software records that a payment
  happened (cash, card terminal, transfer, gift card); it never
  touches card numbers or moves money.
- No messaging: it does not send SMS, email, or chat reminders.
  Reminder workflows stay with the salon's existing tools.
- No payroll, tax filing, or statutory invoicing. Figures are
  management information the owner can hand to an accountant.
- No multi-location sync, no user accounts or roles beyond the
  single dashboard token, and no cloud backup. Backups are files
  the owner controls.
- No inventory purchasing or supplier management beyond stock
  levels and reorder alerts.

## Success criteria

The product is successful for a salon when, after a month of real
use:

1. No double-booking of a stylist or a station has occurred through
   the system; attempted conflicts are refused with a clear message.
2. Every completed appointment is either charged or consumed a
   package session - never both, never neither.
3. Stock on the shelf matches stock in the system, because every
   sale and adjustment is recorded and stock cannot go negative.
4. The arrears list is trusted: it equals charges minus payments,
   to the cent, with no overpayments hiding inside it.
5. Month-end commissions and revenue are produced in one command
   each, from completed appointments and recorded payments, and
   match the till.
6. A backup snapshot exists outside the salon machine, and restoring
   it into a fresh database reproduces the salon exactly.
7. The salon paid once and owes nothing monthly to keep using its
   own client list.

Engineering acceptance mirrors these: invariant tests for conflicts,
stock, overpay, package sessions, and gift-card balances; exact
integer-cent VAT tests; import/export round-trip tests; and web
auth/CSRF tests. See `docs/SPEC.md` for the invariants themselves.

## Pricing rationale

Positioning: a one-time price of $49 for a single business, sold as
a downloadable package. The reasoning:

- The buyer compares against hosted salon software at a recurring
  monthly fee per location, often per stylist. A single $49 payment
  is recovered in roughly the first month or two of avoided
  subscription, which makes the decision easy without discounting
  the product into toy territory.
- Local-first software has no per-user server cost, so a one-time
  price is honest: the seller is not renting back infrastructure.
- $49 sits above impulse-buy template pricing, signalling a serious
  tool with documentation, tests, and a real data model, while
  staying far below the cost of one lost day of double-bookings.
- One price, one business, no tiers: the feature set is the same
  for every buyer, which keeps support and documentation simple.

Price lives in the marketplace listing, not in the software; the
product itself contains no licensing server, activation check, or
phone-home behaviour.

## Roadmap

Candidate directions after 1.0.0, in rough priority order. None of
these change the local-first, no-subscription promise:

1. Printable day sheet and client statement (HTML print view).
2. Recurring appointments (for example every four weeks) with the
   same conflict rules applied per occurrence.
3. Waitlist matching helper: when an appointment is cancelled, list
   waitlist entries that fit the freed slot.
4. Per-stylist working hours and days off, checked at booking time.
5. Package expiry and gift-card liability reports.
6. Optional read-only second dashboard token for a waiting-area
   display of the day's schedule.
7. Localised interface packs, keeping data and money rules identical.

## Risks and mitigations

- **Single-machine data loss.** Mitigated by one-file snapshots, CSV
  export, and documentation that treats backup as a daily habit.
- **Owner edits the database by hand.** Imports validate fully and
  refuse inconsistent data; invariants are also enforced by schema
  constraints where SQLite allows.
- **VAT rate changes.** The rate is stored per charge at creation
  time, so history never changes when the default changes.
- **Dashboard exposed beyond the salon network.** The dashboard
  always requires a token (yours via `SALONDESK_TOKEN`, or a random
  one printed at startup), defaults to loopback, and documents the
  trusted-LAN boundary plainly. See `docs/SECURITY.md`.
