# HotelDesk Pro — Product Requirements Document

## 1. Problem

Independent hotels and guesthouses (roughly 3–50 rooms) are stuck
between two bad options:

- **Spreadsheets and paper diaries** — free, but double-bookings,
  forgotten deposits, stale room status, and end-of-month revenue
  arithmetic are constant sources of loss and stress.
- **Cloud property-management systems** — capable, but priced as a
  monthly subscription per room, dependent on internet access, and the
  property's guest data lives on someone else's servers.

HotelDesk Pro is the third option: a complete front-desk system that
runs entirely on the property's own computer, bought once, with the
data in a single file the owner controls.

## 2. Target users

- **Owner-operator** of a small hotel, guesthouse, or bed-and-breakfast
  who does bookings, check-ins, and billing personally.
- **Front-desk staff** (1–3 people) who need arrivals/departures,
  room status, and folios at a glance, possibly from a second computer
  on the local network.
- **Housekeeping / maintenance** — indirectly, via task lists and room
  status rather than their own accounts.

Users are not assumed to be technical. The web dashboard is the
primary surface; the CLI serves power users, scripting, and support.

## 3. Product principles

1. **Local-first.** All data in one SQLite file on the user's machine.
   No account, no cloud, no telemetry, no network requirement.
2. **Money is exact.** Integer cents everywhere; no floating point for
   money at any layer. Amounts are entered as decimal strings and
   parsed strictly (maximum two decimal places).
3. **Nights are half-open.** A stay occupies `[check_in, check_out)`.
   Check-out day is free for the next guest. Overlap checks, occupancy,
   and pricing all follow this one rule.
4. **No double-booking, ever.** Overlap and capacity checks run inside
   the same database transaction as the insert.
5. **Audit trail over deletion.** Charges and payments are voided, not
   deleted. Cancellation voids room/tax charges and records the fee as
   its own charge line.
6. **Standard library only.** Python 3.11+ with zero third-party
   dependencies, so installation is trivial and the supply chain is
   empty.
7. **Safe by default.** The web UI binds to localhost; exposing it
   requires a token. Dangerous configurations are refused, not warned
   about.

## 4. Scope — version 1.0

### 4.1 Property setup

- Settings: property name, currency code, tax rate in basis points
  (applied to the room total).
- Room types: name (unique, case-insensitive), capacity, base nightly
  rate, description.
- Rooms: number (unique, case-insensitive), type, floor, status
  (`clean`, `dirty`, `cleaning`, `out_of_order`), notes.
- Seasonal rate rules: per room type, inclusive date range, nightly
  rate, priority. Resolution: highest priority covering rule wins,
  ties broken by most recently created, otherwise base rate.

### 4.2 Guests

- Full name (required), email (optional, shape-validated), phone,
  country, notes. Search by substring.

### 4.3 Reservations

- Create for a guest + room + date range, with adults/children
  (sum must fit room-type capacity), channel (`direct`, `phone`,
  `walk_in`, `ota`, `other`), optional deposit, notes.
- Rejected: overlapping active reservation for the room,
  `out_of_order` room, over-capacity party, non-positive stay length.
- On creation: room charge and (if tax applies) tax charge are posted
  from the quote; a deposit posts as a payment.
- Lifecycle: `reserved -> checked_in -> checked_out`; `cancelled` and
  `no_show` from `reserved` only. Invalid transitions are errors.
- Check-out marks the room `dirty` and creates a housekeeping task.
- Cancellation fee policy:
  - 7+ days before check-in: no fee.
  - 2–6 days before: 50% of the room total (rounded half up).
  - 0–1 days before, or after check-in date: first night's rate.
  - No-show: first night's rate.
  - Room and tax charges are voided; the fee, if any, is posted as a
    `cancellation_fee` charge.

### 4.4 Folio (charges and payments)

- Charge kinds: `room`, `breakfast`, `minibar`, `laundry`, `parking`,
  `other`, `cancellation_fee`, `tax`. Amounts are non-zero; negative
  amounts are allowed for adjustments. No new charges on cancelled /
  no-show reservations except the cancellation fee itself.
- Payments: positive amount, method (`cash`, `card`, `transfer`,
  `other`), date, reference.
- Charges and payments can be voided; voided lines are excluded from
  totals but retained.
- Folio view: reservation, active charges, active payments, totals,
  and balance (charges − payments).

### 4.5 Housekeeping and maintenance

- Housekeeping tasks: room, optional reservation link, date, status
  (`pending`, `in_progress`, `done`), assignee, notes. Completing a
  task returns a dirty/cleaning room to `clean`.
- Maintenance tickets: room, title, priority (`low`, `normal`,
  `high`, `urgent`), status (`open`, `in_progress`, `resolved`),
  reported/resolved dates, notes. Reopening clears the resolved date.

### 4.6 Reports

- **Dashboard** for a date: total rooms, occupied tonight, arrivals,
  departures, dirty rooms, open maintenance, pending housekeeping,
  month-to-date revenue (payments received), arrears total, plus
  arrival/departure lists.
- **Occupancy** per day over a range (max 366 days): rooms sold,
  occupancy %, room revenue (nightly rate recomputed per night), with
  totals for room-nights sold/available, occupancy, ADR, RevPAR.
- **Revenue by room type** and **channel mix** over a range.
- **Arrears**: checked-out reservations with a positive balance,
  largest first.
- **Housekeeping board**: every room with its status and pending tasks.

### 4.7 Interfaces

- **CLI** covering every operation (see USER_GUIDE.md), human-readable
  output, errors on stderr with exit code 1, `--db` path selection and
  `HOTELDESK_DB` environment override.
- **Web dashboard** (stdlib HTTP server): dashboard, rooms,
  reservations, guests, housekeeping, reports pages; forms for room
  status, reservation create/cancel/check-in/check-out, charge and
  payment entry, housekeeping/maintenance updates, guest and room
  creation. Token authentication (cookie, Bearer header, or one-time
  `?token=`), CSRF protection, Host allowlist, security headers,
  HTML escaping, 1 MB body cap.
- **CSV import/export** for all tables. Export guards against
  spreadsheet formula injection. Import is atomic — any error rolls
  back everything — and re-validates reservation overlaps/capacity.
- **Demo seed**: fictional property (3 room types, 8 rooms, 1 rate
  rule, 5 guests, reservations in checked-in / future / past states,
  housekeeping and maintenance samples), refused if data already
  exists.

### 4.8 Packaging

- Windows zip with `install.bat`, `run.bat`, `build-exe.bat`
  (PyInstaller single-file EXE), plus `pip install .` and Docker.
- One-time price $49; MIT license.

## 5. Non-goals (v1.0)

- Online booking engine, OTA/channel-manager synchronization, or
  payment-gateway processing (payments are recorded, not processed).
- Multi-property management, user accounts/roles, or audit logging
  beyond void-instead-of-delete.
- Guest-facing communications (email/SMS), invoicing PDFs, or
  accounting-system integration.
- Dynamic/revenue-management pricing beyond manual seasonal rules.
- Mobile apps; the web dashboard is responsive enough for a tablet at
  the desk.

These are deliberate exclusions to keep the product installable,
auditable, and supportable as a one-time-purchase local tool. CSV
export is the escape hatch for anything downstream.

## 6. Quality requirements

- Thorough automated tests (target 120+ cases) across domain rules,
  services, reports, CSV, CLI, and web, using temporary databases and
  localhost ephemeral ports only.
- All documentation and code comments in English.
- Fictional demo data only; no personal data anywhere in the package.
- Validation is strict and fail-closed: bad money strings, impossible
  dates, control characters in text, unknown enum values, and
  out-of-range integers are rejected with clear errors.

## 7. Success criteria

- A new user can unzip, install, seed the demo, and understand the
  dashboard in under five minutes without documentation.
- A property can run its full day — arrivals, check-ins, charges,
  payments, check-outs, housekeeping — without touching a spreadsheet.
- Month-end occupancy/ADR/RevPAR and arrears come from one command.
- No double-booking and no money-rounding discrepancy is reproducible.
