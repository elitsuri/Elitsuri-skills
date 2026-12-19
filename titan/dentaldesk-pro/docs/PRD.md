# DentalDesk Pro - Product Requirements Document

Version 1.0.0. Owner: TITAN Software Labs.

## 1. Problem

Small dental practices often run on a mix of paper diaries, spreadsheets,
and a billing tool that does not know what treatment was actually done.
The gaps are predictable: double-booked dentists, treatment plans that
never turn into charges, lab work that is forgotten, supplies that run
out mid-procedure, recalls that nobody tracks, and arrears discovered
months late. Hosted clinic SaaS solves some of this but moves patient
data to a third party, adds a subscription, and requires internet
access at the front desk.

## 2. Product in one paragraph

DentalDesk Pro is a local-first clinic management tool for small dental
practices. One SQLite database file on the clinic's own machine holds
patients, dentists, conflict-safe appointments, per-tooth treatment
plans, visits and medical notes, lab orders, supplies, charges,
payments, arrears, and recalls. Staff work through a CLI (`dentaldesk`)
or a token-authenticated local web dashboard. Completing a treatment
plan item automatically creates its charge, closing the loop between
clinical work and billing. Python standard library only.

## 3. Target users

- Practice owner / lead dentist: needs the dashboard, arrears, revenue,
  workload, and recall picture without asking staff to compile it.
- Front desk / reception: books appointments without double-booking,
  records payments, works the recall and lab-due lists.
- Dentists and hygienists: record visits, build and approve treatment
  plans, complete items as work is done.
- Clinic manager (often the owner wearing a second hat): supplies,
  low-stock alerts, CSV export for the accountant.

Out of scope for v1: multi-branch sync, insurance claim submission,
online patient booking, imaging/X-ray storage, e-prescriptions, and
payroll. These are listed so the boundary is explicit, not implied.

## 4. Goals and non-goals

Goals:

1. Zero double-booking: overlapping appointments for one dentist are
   rejected at write time, in both CLI and web paths.
2. No lost billing: every completed plan item produces exactly one
   charge; manual charges remain possible for ad-hoc work.
3. Money correctness: integer cents everywhere; balances and arrears
   always reconcile charges minus payments minus voids.
4. Nothing forgotten: lab orders due, recalls due, and low stock are
   first-class reports, not memory.
5. Local ownership: full function offline; data exportable as CSV and
   as the SQLite file itself.
6. Small footprint: stdlib only, one file database, runs on modest
   hardware and in a slim Docker image.

Non-goals: being a certified medical-record system, replacing clinical
judgement, sending messages to patients (no SMS/email sending in v1),
or supporting concurrent multi-site editing.

## 5. Functional requirements

### 5.1 Patients and dentists
- Add and list patients with name, phone, email, allergies, notes.
  Allergies are shown wherever the patient is shown in detail, because
  that is when they matter.
- Add and list dentists with name and specialty.

### 5.2 Appointments
- Book with patient, dentist, start, end, reason. Reject overlaps for
  the same dentist (cancelled/no-show appointments do not block).
- List by date and/or dentist. Status lifecycle: scheduled, confirmed,
  completed, cancelled, no-show. Invalid transitions are rejected.

### 5.3 Treatment plans
- Create a plan per patient (optionally owning dentist), add items
  with FDI tooth number, surfaces, procedure, and price.
- Plan lifecycle: draft, approved, completed/cancelled. Items can be
  added while draft; approval locks the agreed scope.
- Completing an item on an approved plan auto-creates a charge for the
  item price, linked back to the item. Completing twice must not
  double-charge. Cancelling an item creates no charge.

### 5.4 Visits and notes
- Record dated visits with notes, linked to patient and optionally
  dentist/appointment. List a patient's visit history.

### 5.5 Lab orders
- Create lab orders (patient, lab, work type, due date). Status flow
  is strictly ordered -> sent -> received -> fitted; skipping or
  going backwards is rejected, and cancelling is allowed from any
  non-fitted state. Open lab work is reportable by due date.

### 5.6 Supplies
- Supply items with quantity, unit, reorder level. Adjustments
  (restock, use, correction) are written to an append-only movement
  log with reason; quantity can never go negative. Low stock means
  quantity at or below reorder level.

### 5.7 Billing
- Charges (manual or auto-created), payments, per-patient balance,
  clinic arrears report. Void protection: a charge covered by payments
  cannot be voided in a way that makes the balance negative or erases
  paid history; voiding requires an explicit reason and is recorded,
  never a silent delete.

### 5.8 Recalls
- Recall records of type checkup or hygiene with due dates, one
  pending per patient and type (setting again replaces the due
  date). Completing a recall records completion and schedules the
  next one (explicit date, else 12 months for checkup / 6 months for
  hygiene). Due/overdue recalls are reportable.

### 5.9 Reports
Dashboard summary, arrears (positive balances only; patient credit
never offsets debt), recalls due, dentist workload (appointments,
completed/cancelled/no-show counts, and minutes per dentist over a
period, defaulting to the current month), monthly revenue (charged
and paid totals per month with net), lab orders due, plan progress
(completed vs total items and value).

### 5.10 Data exchange
CSV export and import for all tables (one file per table in a
directory), with headers, UTF-8, full domain validation, and errors
reported per file and row. Import is all-or-nothing; `--replace`
reloads a whole directory atomically.

### 5.11 Interfaces
- CLI `dentaldesk` covering every operation above; scriptable, stable
  exit codes (0 success, 2 with a clear `error: ...` on stderr).
- Local web dashboard: dashboard, patients, appointments, arrears,
  and recalls pages plus add-patient, book-appointment (never
  creates a charge), and record-payment actions; token
  authentication with server-side sessions, loopback by default.
- Demo mode seeding fictional data into a fresh database only.

## 6. Non-functional requirements

- Python >= 3.11, standard library only at runtime.
- SQLite via `sqlite3`; database path from `--db`, else
  `DENTALDESK_DB`, else `./dentaldesk.db`.
- Money as integer cents in storage and arithmetic; formatting only at
  display time.
- All writes transactional; a failed operation leaves no partial state.
- English UI and documentation in v1.
- No personal data in the shipped product or demo data; demo records
  are labeled fictional.

## 7. Success criteria for v1

- A new user can install, seed demo data, and see a meaningful
  dashboard in under five minutes using only the README.
- The full worked flow in `docs/USER_GUIDE.md` runs end to end:
  patient -> appointment -> plan -> approve -> complete item -> charge
  -> payment -> balance -> recall.
- Automated tests cover conflict detection, plan-to-charge creation,
  void protection, lab status order, stock movement, recall due logic,
  and money arithmetic.
- The web dashboard refuses non-loopback binding without a token.

## 8. Risks and mitigations

- Single-file database loss: document backup clearly; CSV export as a
  second path; Docker volume guidance.
- Shared LAN exposure: token auth, loopback default, SECURITY.md
  hardening, no public-internet positioning.
- Scope creep into clinical systems: explicit out-of-scope list above;
  notes are free text, not structured clinical records.
- Concurrent writers: SQLite locking is acceptable for one small
  practice; document the single-machine assumption.
