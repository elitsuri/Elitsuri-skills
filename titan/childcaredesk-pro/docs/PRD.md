# ChildcareDesk Pro — Product Requirements Document

## 1. Product summary

ChildcareDesk Pro is a local-first operations tool for kindergartens,
nurseries, and after-school centers. It replaces scattered
spreadsheets and paper lists with one SQLite database on the center's
own computer, a command-line interface for administration and
reporting, and a token-protected local web interface for daily use.

- **Price:** $49 one-time. No subscription, no per-child fees.
- **Platform:** Windows-first packaging (`install.bat`, `run.bat`,
  `build-exe.bat`), also runs anywhere Python 3.11+ runs, plus Docker.
- **Dependencies:** Python 3.11+ standard library only. SQLite storage.

> ChildcareDesk Pro is an operations tool, not medical, legal, or
> regulatory advice. Centers must always follow local childcare
> regulations and licensing requirements.

## 2. Problem

Small centers typically juggle enrollment, waitlists, attendance
sheets, tuition billing, sibling discounts, late-pickup fees,
document expiry, and staff ratios across paper and spreadsheets.
Errors are common: over-capacity groups, missed document renewals,
duplicate tuition charges, pickups by unauthorized people, and
arrears nobody notices until month-end. Cloud childcare platforms
solve some of this but add subscriptions, accounts, and the risk of
sensitive child data leaving the building.

## 3. Target users

- Center directors and administrators (primary buyer).
- Lead teachers recording attendance, check-out, and daily notes.
- Bookkeepers generating monthly tuition and chasing arrears.

Single-center, single-machine use is the design center. Multi-site
sync, parent-facing apps, and online payments are out of scope.

## 4. Goals

1. One trustworthy record for children, guardians, groups, staff,
   attendance, billing, waitlist, incidents, documents, and notes.
2. Business rules enforced by the software, not by memory: capacity,
   age range, pickup authorization, duplicate tuition, overpayment.
3. Money exact to the cent: integer cents everywhere, no floats.
4. Daily work in under a minute per task via CLI or local web UI.
5. Data stays local; backup is copying one file; CSV export for
   accountants and migration.
6. Zero-dependency install that works offline.

## 5. Non-goals

- No cloud hosting, accounts, or telemetry.
- No online payment processing, payroll, or tax filing.
- No medical, legal, or regulatory advice or compliance guarantee.
- No parent messaging, photos, or curriculum planning.
- No multi-user permissions model beyond a single local access token.

## 6. Functional requirements

### 6.1 Setup and settings
Center name, currency, tax rate (basis points), closing time, late
grace minutes, late fee per 15 minutes, document warning window.
Settings persist in the database; only known keys can be changed and
every value is validated.

### 6.2 Groups, staff, assignments
Groups have a unique name, age range in months, capacity, and a
children-per-staff ratio target. Staff have roles (lead, assistant,
cook, admin, other) and certification expiry. Assignments are
date-ranged; overlapping assignments for the same staff member in the
same group are rejected. Inactive groups/staff cannot receive new
enrollments/assignments.

### 6.3 Children and guardians
Children start on the waitlist. Guardians link to children with a
relationship, at most one primary guardian per child, a pickup
authorization flag, and an emergency-contact order. Allergies and
medical notes are free-text operational fields.

### 6.4 Enrollment and waitlist
Enrollment requires: child in waitlist/withdrawn status, active
group, age in completed months within the group range on the
enrollment date, and free capacity — checked atomically. Optional
tuition plan starts the same day; open waitlist rows become accepted.
Waitlist entries are priority-ordered, can be offered with an expiry,
declined, expired in bulk, and promoted into the desired group under
the same enrollment rules. Withdrawal/graduation clears the group
and ends open plans.

### 6.5 Attendance and late pickup
One attendance row per child per day. Present requires a check-in
time; absent/sick/vacation forbid one. Check-out must be after
check-in and the picking-up guardian must be linked with pickup
authorization. Late minutes are measured past closing time plus
grace; the late fee is per started 15-minute block and cannot be
charged twice for the same attendance date.

### 6.6 Billing
Tuition plans carry monthly and registration amounts and a sibling
discount (basis points). Monthly tuition generation covers enrolled
children with a plan covering any day of the period, applies the
sibling discount to later siblings sharing a primary guardian
(first child by id pays full), skips children already billed or
without a covering plan, and is idempotent. Charges support discount
and tax; payments cannot exceed the balance; payment and charge
voids follow strict rules (a charge with payments cannot be voided;
a payment cannot be voided twice). Charge status is derived:
open / partially_paid / paid / voided.

### 6.7 Incidents, documents, daily notes
Incidents record type, severity, description, action taken, guardian
notification, and reporting staff member. Documents track issued and
expiry dates by type. Daily notes (nap minutes, meal quality, mood,
free text) upsert per child per day.

### 6.8 Reports
Dashboard (occupancy, ratio status, today's attendance, open and
overdue balances, waitlist depth, expiring/expired documents and
certifications, recent high-severity incidents, current-month
revenue), occupancy, ratio, attendance rates, arrears with primary
guardian contact, billing by period and kind, waitlist aging, expiry,
incidents, and enrolled-children roster with balances.

### 6.9 Data exchange
CSV export/import for every table. Export guards against spreadsheet
formula injection. Import validates headers exactly and is atomic:
any error rolls back everything.

### 6.10 Interfaces
- CLI: global `--db` before the subcommand; `CHILDCAREDESK_DB`
  fallback; errors as `Error: ...` on stderr with exit code 1.
- Web: local server on port 8772 by default, token authentication,
  CSRF-protected forms, security headers, no external resources.
  Pages: dashboard, groups, children, attendance, charges, waitlist,
  reports. Actions: check-out, record payment, generate tuition.

## 7. Non-functional requirements

- **Correctness:** all money integer cents; strict ISO dates/times/
  periods; validation rejects booleans/floats where numbers are
  expected; every service operation runs in a transaction.
- **Privacy/security:** local-only by default, token auth, constant-
  time token comparison, HTML escaping, bounded request bodies.
  See `SECURITY.md`.
- **Reliability:** SQLite foreign keys on, WAL for file databases,
  partial unique index preventing duplicate tuition at the database
  level as a backstop to service checks.
- **Portability:** stdlib only; Windows batch scripts; Dockerfile
  (python:3.11-slim, non-root).
- **Demoability:** fictional demo dataset loads only into an empty
  database; `examples/demo-data.json` documents its shape.

## 8. Success criteria

- A director can set up groups/plans, enroll children, take
  attendance, bill a month, record payments, and see arrears and
  ratio status without touching a spreadsheet.
- Re-running monthly billing never double-charges a family.
- No operation can enroll past capacity, check out to an unauthorized
  guardian, or overpay a charge.
- The full test suite passes; the packaged zip installs and runs on
  a clean Windows machine via the batch scripts.

## 9. Pricing and packaging

$49 one-time per center organization (see `LICENSE`). Delivered as a
zip containing the source, Windows `install.bat` / `run.bat` /
`build-exe.bat`, English README and docs, and fictional demo data.
