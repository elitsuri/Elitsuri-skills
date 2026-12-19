# DentalDesk Pro - Functional Specification

Version 1.0.0. This document is the contract the CLI, web dashboard,
and tests are built against. `docs/PRD.md` explains why; this explains
exactly what. Where this document and the code disagree, that is a
bug in one of them.

## 1. Conventions

- Program name: `dentaldesk`. Global options `--db PATH` and `--json`,
  accepted before or after the subcommand.
- Database path resolution: `--db` if given, else environment
  `DENTALDESK_DB`, else `./dentaldesk.db`.
- Web token environment: `DENTALDESK_TOKEN` (used exactly as set,
  never stripped; empty means unset). Extra allowed Host hostnames:
  `DENTALDESK_ALLOWED_HOSTS` (comma-separated).
- Money: stored and computed as integer cents, capped at
  100,000,000 cents per amount. CLI amounts are decimal major units
  (`250`, `250.5`, `250.50`) parsed exactly to cents; more than two
  decimal places is an error, never silently rounded. Each money
  option also has a `-cents` integer twin. Display format is
  `123.45` (no currency symbol baked into storage).
- Dates: `YYYY-MM-DD`, real calendar dates. Date-times:
  `YYYY-MM-DDTHH:MM` or with `:SS` (a space separator is accepted on
  input), normalized and stored as `YYYY-MM-DDTHH:MM:SS`, 24-hour
  local clinic time, no timezone conversion in v1.
- IDs: integer primary keys, shown in list output, accepted as
  arguments. Unknown IDs are errors, not empty results.
- Text fields are trimmed, length-capped, single-line (control
  characters, including ESC and embedded newlines, are rejected),
  and required text must be non-empty after trimming. Emails are
  stored trimmed and casefolded.
- Exit codes: `0` success; `2` for every expected failure, including
  CLI usage errors, validation errors, conflicts, unknown IDs, and
  refused `serve` binds, reported as `error: ...` on stderr with no
  stack trace and no partial writes.
- Every mutating operation runs in one SQLite transaction
  (`BEGIN IMMEDIATE`); state transitions additionally use conditional
  updates (`UPDATE ... WHERE status = <expected>`) with a rowcount
  check, so concurrent writers cannot double-charge, resurrect, or
  overwrite each other's transitions.

## 2. Entities and rules

Tables: `patients`, `dentists`, `appointments`, `treatment_plans`,
`plan_items`, `visits`, `lab_orders`, `supplies`,
`supply_movements`, `charges`, `payments`, `recalls`.

### 2.1 Patient
Fields: id, name (required), phone, email, birth_date (nullable),
allergies, notes, created_at. Name must be non-empty. Email, if
given, must match a basic `local@domain` shape, is stored casefolded,
and must be unique across patients case-insensitively. Birth date
cannot be in the future.

### 2.2 Dentist
Fields: id, name (required), specialty, phone, email, active,
created_at. Inactive dentists cannot take new appointments.

### 2.3 Appointment
Fields: id, patient_id, dentist_id, start_at, end_at, reason,
status, created_at.
- `end_at` must be after `start_at`; duration at most 8 hours.
- Conflict rule: a new appointment whose interval overlaps an
  existing appointment in status scheduled or confirmed, for the
  same dentist **or** the same patient, is rejected. Touching
  intervals (one ends exactly when the next starts) do not conflict.
  Cancelled, no-show, and completed appointments do not block.
- Status transitions: scheduled -> confirmed -> completed; scheduled
  -> completed directly; scheduled or confirmed -> cancelled or
  no_show. Completed, cancelled, and no_show are terminal. The input
  spelling `no-show` is accepted and stored as `no_show`. Other
  transitions are errors.

### 2.4 Treatment plan and items
Plan fields: id, patient_id, dentist_id, title, status (draft,
approved, completed, cancelled), created_at.
Item fields: id, plan_id, tooth, surfaces, procedure, price_cents
(>= 0), status (pending, completed, cancelled), completed_date,
charge_id (nullable).
- FDI tooth numbers: permanent 11-18, 21-28, 31-38, 41-48 and
  deciduous 51-55, 61-65, 71-75, 81-85. Invalid codes (for example
  19, 56, 99, 10) are rejected.
- Surfaces: any combination of M, O, D, B, L, I, V, F
  (case-insensitive input, stored upper-case in input order,
  duplicates rejected) or empty for whole-tooth procedures. Unknown
  letters are rejected.
- Items may be added only to a draft plan. Approving requires at
  least one non-cancelled item. Approval is draft -> approved only.
- Completing an item requires an approved plan and a pending item.
  On completion, exactly one charge is created for `price_cents`
  (skipped only if the price is zero, in which case no charge row is
  created and charge_id stays null), linked both ways
  (`plan_items.charge_id` and `charges.plan_item_id`), described
  with procedure, tooth, and surfaces. Re-completing a completed
  item is an error and never creates a second charge, including
  under concurrent completion attempts.
- Cancelling a pending item is allowed on draft or approved plans
  and creates no charge.
- When no item of an approved plan is pending and at least one item
  was completed, the plan becomes completed. `plan-show` reports
  total (non-cancelled), completed, and remaining cents.

### 2.5 Visit
Fields: id, patient_id, dentist_id, appointment_id (nullable),
visit_date, summary (required), diagnosis, created_at. Referenced
patient/dentist/appointment must exist; a linked appointment must
belong to the same patient and dentist.

### 2.6 Lab order
Fields: id, patient_id, lab_name (required), work_type (required),
tooth (nullable FDI), due_date, cost_cents (>= 0), status, created_at.
- Status order is strict: ordered -> sent -> received -> fitted.
  Only the next step is accepted; skipping, repeating, or reversing
  is an error. Fitted is terminal. Cancelling is allowed from any
  non-fitted, non-cancelled state (ordered, sent, or received).
- `lab-list --due` lists open orders (not fitted or cancelled)
  sorted by due date, earliest first.

### 2.7 Supply and movements
Supply fields: id, name (required, unique case-insensitively), unit,
quantity (>= 0), reorder_level (>= 0), unit_cost_cents, created_at.
Movement fields: id, supply_id, delta (non-zero integer), reason,
created_at. Movements are append-only; there is no edit/delete.
Quantities and adjustment magnitudes are capped at 10,000,000.
- `supply-adjust` applies a signed delta with a required non-empty
  reason and writes one movement row in the same transaction. A
  result below zero (or above the cap) is rejected and nothing is
  written. The opening-stock movement written by `supply-add` is
  the only movement without a user-supplied reason.
- Low stock: quantity <= reorder_level.

### 2.8 Charge, payment, balance, arrears
Charge fields: id, patient_id, visit_id (nullable), plan_item_id
(nullable), description (required), amount_cents (> 0), charge_date,
voided (0/1), void_reason, created_at.
Payment fields: id, patient_id, amount_cents (> 0), payment_date,
method (stored lower-case), created_at.
- A linked visit must belong to the charged patient; a linked plan
  item must belong to a plan of the charged patient.
- Balance(patient) = sum(non-voided charges) - sum(payments).
  Positive means the patient owes the clinic. Overpayment yields a
  negative balance (patient credit) and is allowed; credit is shown
  on the patient balance and never offsets another patient's debt.
- Arrears report: patients with balance > 0 only, largest first,
  with charged/paid totals and the oldest non-voided charge date.
- Void protection: voiding requires a non-empty reason, stored in
  `void_reason`. A charge cannot be voided if doing so would make
  the patient's balance negative. Voiding an already-void charge is
  an error. Voided charges stay in the database with `voided = 1`
  and their reason; they are excluded from balances. If a voided
  charge came from a plan item, the item stays completed (clinical
  fact) and both charge links remain for audit.

### 2.9 Recall
Fields: id, patient_id, recall_type (checkup or hygiene only,
case-insensitive input stored lower-case), due_date, completed_date
(nullable), status (pending, done), created_at.
- One pending recall per patient per type (enforced by a partial
  unique index): setting a new one replaces the pending due date
  and returns the same id rather than stacking duplicates.
- Completing records completed_date (CLI default today) and creates
  the next pending recall of the same type: explicit `--next-due`,
  else the completion date plus the default interval (checkup 12
  months, hygiene 6 months; calendar months, day clamped to the
  target month). Double completion is an error and cannot create
  two successors.
- `recall-list` lists pending recalls by due date (`--due-before`
  inclusive cutoff, `--include-done` to include completed).
  `recalls` reports pending recalls due on/before today plus
  `--within-days` (default 30), overdue included, with days_until.

## 3. Reports

Reports are read-only. They fetch whole tables and aggregate in
Python, which is deliberate at single-practice scale.

- `dashboard` (reference date `--today`, default today): patient
  count; active dentist count and total; appointments starting
  today that are not cancelled/no-show; upcoming appointments after
  today still scheduled/confirmed; all-time non-voided charged and
  paid cents; arrears cents (sum of positive balances only) and
  arrears patient count; open recalls due today..today+30 and
  overdue; open lab orders and the overdue subset; low-stock supply
  count; open (draft/approved) treatment plans. It does not include
  a revenue-this-month figure.
- `arrears`: as in 2.8.
- `recalls`: as in 2.9.
- `workload`: per dentist over `--from`/`--to` (inclusive; each
  omitted bound defaults to the current month's first/last day, or
  the given bound's month): counted appointments (scheduled,
  confirmed, and completed), completed count, cancelled count,
  no-show count, total minutes of counted appointments, and
  completed minutes. Every dentist appears, even with zero.
- `revenue`: per month (`YYYY-MM`, chronological), non-voided
  charged cents grouped by charge month, paid cents grouped by
  payment month, and net_cents = paid - charged. Months appearing
  on only one side still appear with zero for the other. Revenue is
  therefore both money charged and money received, labelled as
  such; it is not payments-only.
- Lab due is `lab-list --due` (2.6); plan progress is `plan-show`
  (2.4). There are no separate CLI commands for those two reports.

## 4. CSV export and import

- `export <directory>`: writes one CSV per table for all twelve
  tables (including `supply_movements`), header row with exact
  column names, UTF-8, money as integer cents in `*_cents` columns.
  All tables are read in one snapshot transaction. Each file is
  written via a same-directory temp file plus atomic replace, and
  writing through a symlinked directory or target file is refused.
  Formula-like text cells are quote-escaped (OWASP: leading
  whitespace stripped for detection, then `= + - @ | %`).
- `import <directory> [--replace]`: reads one CSV per table.
  Headers must match the table columns exactly. Every cell is
  validated to the domain rules of section 2 (types, caps, teeth,
  surfaces, emails trimmed/casefolded with duplicate rejection,
  status/recall-type enums, datetimes normalized to
  `YYYY-MM-DDTHH:MM:SS` with date-only rejected for datetime
  fields, future birth dates rejected, movement delta/reason
  rules), plus cross-row checks (charge/visit/plan-item patient
  consistency and link agreement, completed-date consistency, one
  pending recall per patient+type). Symlinked CSV files are
  refused; invalid UTF-8 or malformed CSV is a clean validation
  error naming the file. Inserts run parents-first in one
  transaction with a final foreign-key check; any failure rolls
  everything back.
- Without `--replace`, missing table files are skipped (counted as
  0, at least one file required) and every target table with a file
  must be empty, checked inside the write transaction. With
  `--replace`, every table file must be present, and existing rows
  are cleared child-first inside the same transaction before
  loading; a failed replace import leaves the old data untouched.
  Import never merges or updates individual existing rows.

## 5. Web dashboard

- `dentaldesk serve --host H --port P` (defaults 127.0.0.1, 8765;
  port must be 1-65535). Refusals and bind failures are clean
  `error: ...` messages with exit code 2.
- If host is not loopback (127.0.0.1, ::1, localhost, or another
  loopback IP) and `DENTALDESK_TOKEN` is unset or empty, the server
  refuses to start. On a non-loopback bind the token must be at
  least 16 characters (24+ recommended). The token is compared
  exactly as set, whitespace included, in constant time.
- Authentication: token login creates a random server-side session
  (24-hour expiry) sent as an `HttpOnly`, `SameSite=Strict` cookie
  holding only the session id; logout revokes the session
  server-side; sessions die with the process. Bearer-token auth is
  also accepted. Unauthenticated page requests redirect to `/login`;
  unauthenticated POSTs get 401.
- CSRF: every POST requires a CSRF token. Cookie sessions use a
  per-session token; bearer and no-token loopback requests use a
  server-level token embedded in form pages (fetch a form page
  first). The login POST requires a pre-login cookie plus form
  token pair issued by `GET /login`.
- Host header: loopback names, the bind host, any IP-literal Host
  (IPv4/IPv6, including LAN addresses) when a token is configured,
  and hostnames in `DENTALDESK_ALLOWED_HOSTS` are accepted; other
  hostnames are rejected with 400. Duplicate Host or
  Content-Length headers are rejected; Content-Length must match
  `^[0-9]+$`; bodies are capped at 64 KiB; any response sent before
  the request body is consumed closes the connection
  (`Connection: close`). Login failures are throttled at 10 per
  5 minutes per IP and 50 per 5 minutes globally (429).
- Pages: dashboard (`/`), patients, appointments, arrears, recalls,
  login. Actions: add patient, book appointment, record payment,
  logout. Booking never creates a charge and there is no fee field.
  Patient/appointment lists and pickers show at most 200 rows, with
  a note when truncated. All user data is HTML-escaped on output;
  security headers are sent on every response.
- The web layer calls the same service functions as the CLI;
  business rules (conflicts, void protection, status order) cannot
  diverge. Database work runs on one bounded-queue worker thread;
  a timed-out job is cancelled and never executes later.

## 6. Demo mode and migrations

`dentaldesk demo` seeds fictional dentists, patients, appointments,
plans (one approved with a completed, charged item), visits, lab
orders, supplies, charges, payments, and recalls through the service
layer. It refuses to run against a database that already contains
patients. All demo records are fictional; `examples/demo-data.json`
is a fictional sample of the data shape.

Opening an older database migrates it in place, idempotently and
preserving data: charge audit columns (`plan_item_id`, `void_reason`)
are added when missing; an `appointments` table whose status CHECK
predates `confirmed` is rebuilt column-for-column with a
foreign-key check; duplicate pending recalls are de-duplicated
(keeping the latest due date per patient+type) before the partial
unique index is created. The database file (and WAL/SHM when
present) is restricted to owner-only permissions (0600).

## 7. Error handling

Expected errors (validation, conflicts, unknown IDs, illegal
transitions, refused binds) print one clear `error: ...` line to
stderr and exit 2, with no partial writes. CLI output sanitizes
control characters so stored text cannot inject terminal escapes.
Programming errors are not disguised as user errors.
