# FleetDesk Pro — Product Requirements Document

Version 1.0.0. This document describes what FleetDesk Pro is for, who
it serves, and what is in and out of scope for the 1.0 release. The
frozen technical contract is [SPEC.md](SPEC.md).

## Problem

Small businesses that run a handful of vehicles — delivery services,
trades, field-service teams — typically track them in spreadsheets or
on paper. The recurring failures are predictable:

- A service interval is missed because nobody noticed the odometer
  passed the due point, turning cheap preventive maintenance into an
  expensive repair.
- A driver's licence expires unnoticed, creating legal and insurance
  exposure.
- The same vehicle (or driver) is promised to two jobs at once.
- Fuel and repair receipts pile up unrecorded, so nobody knows what
  a vehicle actually costs per kilometre, or whether it should be
  replaced.
- Odometer readings are typed inconsistently, making every derived
  number untrustworthy.

Hosted fleet platforms solve some of this but add subscriptions,
accounts, telematics hardware, and data leaving the business. Many
small fleets need none of that; they need a dependable local record
with the handful of checks above done automatically.

## Target users

- Owner-operators and office managers of businesses with roughly
  1–50 vehicles.
- A single operator per database is the assumed model for 1.0: one
  person (or a small trusted team sharing one machine) maintains the
  records. There are no per-user accounts or roles.
- Comfortable with either a command line or a simple local web page;
  no programming knowledge required for normal use.

## Goals

1. One local SQLite file holds the complete fleet record: vehicles,
   drivers, assignments, maintenance plans and records, fuel logs,
   and expenses.
2. The system, not the operator's memory, surfaces what needs
   attention: maintenance due/overdue and licence expiries.
3. Invalid states are rejected at entry: overlapping assignments,
   backwards odometer readings, assignments a driver's licence does
   not cover (expiry before the start date, or before the end date
   when given), and malformed money/dates/plates never reach the
   database.
4. Costs are exact and explainable: integer cents everywhere,
   cost-per-kilometre and total cost per vehicle from recorded data.
5. Data is portable: CSV import/export for vehicles, drivers,
   fuel, and maintenance (assignments, plans, and expenses are out
   of CSV scope; the database file is the complete backup),
   Markdown reports that can be pasted anywhere.
6. Zero installation friction: Python 3.11+ standard library only,
   runs from a source checkout, via `pip install .`, or in Docker.

## Non-goals (1.0)

- GPS tracking, telematics, OBD integration, or live vehicle data.
- Multi-user accounts, roles, permissions, or audit of *who* changed
  a record (the audit log records table/record/action only).
- Cloud sync, mobile apps, push notifications, or email/SMS alerts.
  Alerts are pull-based: dashboard, `due`, and `licences` views.
- Invoicing, payroll, routing, scheduling of jobs, or customer data.
- Multi-currency support or tax calculation. Amounts are unitless
  integer cents in whatever single currency the operator uses.
- Editing or deleting historical records through the UI. Corrections
  are made by recording new data; the record stays append-mostly so
  derived numbers remain reproducible.

## Functional requirements

### Vehicles
Add vehicles with a unique plate (2–20 chars, letters/digits/dash,
stored upper-case), make, model, year (1950–2100), fuel type
(petrol/diesel/electric/hybrid/lpg/other), status
(active/maintenance/retired), odometer, optional purchase date and
price. List and filter by status; change status.

### Drivers
Add drivers with name, optional licence number/category/expiry,
email, and phone. Licence alerts list active drivers whose licence
expires within a configurable window (default 60 days), expired
licences first-class (negative days left).

### Assignments
Assign an active vehicle to an active driver from a start date,
optionally with an end date. Overlapping assignments for the same
vehicle *or* the same driver are rejected; open-ended assignments
count as extending indefinitely. A driver whose licence expiry is
set must be licensed on the start date and, when an end date is
given, on the end date too (open-ended assignments are checked at
the start; licence alerts cover expiry while one runs). Closing an
assignment records the end date and final odometer.

### Maintenance
Recurring plans per vehicle, by distance and/or time, with a
last-done baseline. Due status is one of ok / due soon (within
14 days or 500 km) / overdue / unknown (no baseline), computed
against a reference date the operator can override (`--today`) for
deterministic reporting. Recording maintenance against a plan
advances its baseline, never backwards.

### Fuel and expenses
Fuel logs record date, odometer, volume in millilitres, cost in
cents, optional driver, and a full-tank flag. Consumption uses the
full-tank to full-tank method. Expenses use fixed categories
(insurance, tax, toll, parking, repair, tyres, cleaning, fine,
other).

### Reporting
Dashboard counts and totals; due list sorted overdue first; licence
alerts; per-vehicle costs with category breakdown, distance, and
cost per kilometre; fleet cost report over an optional date range.
All reports are Markdown, escape user text, and state they were
generated locally.

### Interchange
CSV export/import for vehicles, drivers, fuel, and maintenance
only (not assignments, plans, or expenses; fuel driver and
maintenance plan links are not carried) with exact headers,
formula-injection guards, bounded input size, and row-level errors
that do not block good rows. Imports go through the same
validation as interactive entry. Exporting all four kinds and
importing them in order into a fresh database reproduces the
vehicles, drivers, fuel/maintenance history, totals, and fuel
efficiency exactly.

### Interfaces
A CLI (`fleetdesk`, exit 0 on success, 2 on user error) and a local
token-authenticated web UI with a JSON API. Both are thin adapters
over one service layer, so rules cannot diverge between interfaces.

### Demo data
One command seeds clearly labelled fictional data (DEMO plates,
"(fictional)" driver/vendor names, no email addresses) —
idempotently — so a new user can explore every view before
entering real data.

## Quality requirements

- Strict validation: `bool` is not an `int`, strings are never
  coerced to numbers, control/bidi characters are rejected in text.
- Money, volume, and distance bounds are enforced in both the domain
  layer and SQLite CHECK constraints.
- The database file is pre-created with owner-only permissions
  (0600) where the OS allows, as are CSV export files; SQL values
  are parameterized throughout (dynamic fragments are fixed
  strings from closed sets).
- The web UI requires a token (a non-loopback bind without
  `FLEETDESK_TOKEN` refuses to start), exchanges it at login for a
  derived expiring session cookie, throttles failed logins,
  rejects unexpected Host headers, enforces CSRF protection on
  cookie-authenticated writes, and sends strict security headers.
  See [SECURITY.md](SECURITY.md).
- The full test suite runs with the standard library alone on
  Python 3.11 and 3.12.

## Success criteria for 1.0

A new operator can, within minutes and without installing anything
beyond Python: seed the demo, see an overdue plan and a licence
alert, replace the demo with their own vehicles and drivers via CLI
or CSV, and produce a cost report — with every invalid entry
rejected with a clear message instead of corrupting the record.
