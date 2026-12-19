# DentalDesk Pro - User Guide

This guide walks one fictional patient through a complete clinic flow:
setup, booking, treatment plan, billing, lab work, supplies, recall,
reports, and CSV export/import. Every name and figure below is a
fictional example, and every command below runs as written against a
fresh database. Commands assume `pip install .` has been run (see
README). Run `dentaldesk <command> --help` at any point for exact
flags. Amounts are major currency units on the command line (for
example `450.00`) and are stored as integer cents.

## 1. First run: demo or empty clinic

Explore safely with fictional data:

```bash
export DENTALDESK_DB=./demo.db
dentaldesk demo
dentaldesk dashboard
dentaldesk patient-list
```

Start your real clinic in a separate file:

```bash
export DENTALDESK_DB=./clinic.db
dentaldesk init
dentaldesk dashboard
```

Keeping demo and real databases in different files (selected by
`DENTALDESK_DB` or `--db`) prevents fictional records mixing with real
ones. `demo` refuses to seed a database that already has patients.
The rest of this guide uses `./clinic.db` and assumes it is fresh, so
the first dentist, patient, appointment, plan, and so on all get ID 1.
Always check the IDs your own database prints.

## 2. Add dentists and a patient

```bash
dentaldesk dentist-add --name "Dr. Maya Levi" --specialty "General dentistry"
dentaldesk dentist-add --name "Dr. Noam Bar" --specialty "Endodontics"
dentaldesk dentist-list

dentaldesk patient-add --name "Fictional Patient A" \
  --phone "050-0000001" --email "patient-a@example.invalid" \
  --allergies "Penicillin" --notes "Prefers morning appointments"
dentaldesk patient-list
```

## 3. Book an appointment (conflict-safe)

```bash
dentaldesk appointment-book --patient 1 --dentist 1 \
  --start 2026-12-21T09:00 --end 2026-12-21T09:45 \
  --reason "Checkup and cleaning"
dentaldesk appointment-list --date 2026-12-21
dentaldesk appointment-status 1 confirmed
```

Booking dentist 1 (or patient 1) again at an overlapping time fails
with a conflict error and nothing is written; a booking starting at
09:45 exactly is fine, because touching appointments do not conflict.
Scheduled and confirmed appointments block their slot. Cancelling
frees it:

```bash
dentaldesk appointment-book --patient 1 --dentist 1 \
  --start 2026-12-22T09:00 --end 2026-12-22T09:30 \
  --reason "Follow-up"
dentaldesk appointment-status 2 cancelled
```

Valid statuses are `scheduled`, `confirmed`, `completed`,
`cancelled`, and `no_show` (the spelling `no-show` is also accepted
and stored as `no_show`). The lifecycle is scheduled -> confirmed ->
completed, and scheduled or confirmed -> cancelled or no-show.
Completed, cancelled, and no-show are final.

## 4. Build and approve a treatment plan

Plans use FDI tooth numbers (11-48 permanent, 51-85 deciduous) and
surface letters (M, O, D, B, L, I, V, F; duplicates are rejected).

```bash
dentaldesk plan-create --patient 1 --dentist 1 --title "Restorative plan"
dentaldesk plan-item-add 1 --tooth 26 --surfaces MOD \
  --procedure "Composite filling" --price 450.00
dentaldesk plan-item-add 1 --tooth 36 --surfaces O \
  --procedure "Composite filling" --price 320.00
dentaldesk plan-show 1
dentaldesk plan-approve 1
```

Items can be added only while the plan is a draft. Approval requires
at least one non-cancelled item and locks the agreed scope: no items
can be added to an approved plan. Discuss the plan and its total with
the patient before approving.

## 5. Complete work; the charge creates itself

```bash
dentaldesk plan-item-complete 1 --date 2026-12-21
dentaldesk plan-show 1
dentaldesk balance --patient 1
```

Completing item 1 (tooth 26 MOD, 450.00) on the approved plan
automatically creates a 450.00 charge linked to that item.
Completing the same item again is rejected, so double-charging
through the plan is not possible. Completing an item on a draft plan
is also rejected; approve first. Record the visit note while it is
fresh:

```bash
dentaldesk visit-add --patient 1 --dentist 1 --date 2026-12-21 \
  --summary "Tooth 26 MOD composite placed." \
  --diagnosis "Penicillin allergy noted; no antibiotic prescribed."
dentaldesk visit-list --patient 1
```

## 6. Take payment and check arrears

```bash
dentaldesk payment-add --patient 1 --amount 200.00 --method card \
  --date 2026-12-21
dentaldesk balance --patient 1
dentaldesk arrears
```

Balance is non-voided charges minus payments: 450.00 - 200.00 =
250.00 owed, so the patient appears in `arrears`. Overpaying is
allowed and shows as a negative balance (patient credit); credit
never offsets another patient's arrears. Ad-hoc charges and
corrections:

```bash
dentaldesk charge-add --patient 1 --description "X-ray" \
  --amount 80.00 --date 2026-12-21
dentaldesk charge-void 2 --reason "Charged in error, duplicate"
dentaldesk balance --patient 1
```

Voiding requires a `--reason`, which is stored for audit, and is
blocked if it would make the patient's balance negative (that would
erase history payments already cover). Voided charges remain in the
database, excluded from balances.

## 7. Lab orders

```bash
dentaldesk lab-add --patient 1 --lab-name "Precision Lab" \
  --work-type "Crown" --tooth 26 --due-date 2026-12-28 --cost 250.00
dentaldesk lab-status 1 sent
dentaldesk lab-list
dentaldesk lab-list --due
```

Status moves one step at a time: ordered, sent, received, fitted.
Skipping a step (for example ordered straight to received) is
rejected. Cancelling is allowed from any state except fitted.
`lab-list --due` shows open orders (not fitted or cancelled) sorted
by due date, earliest first.

## 8. Supplies and low stock

```bash
dentaldesk supply-add --name "Composite A2" --unit syringe \
  --quantity 4 --reorder-level 5
dentaldesk supply-list
dentaldesk supply-adjust 1 10 --reason "Restock delivery"
dentaldesk supply-adjust 1 -1 --reason "Used, tooth 26"
dentaldesk supply-list
```

Quantity at or below the reorder level counts as low stock on the
dashboard. Every adjustment requires a `--reason` and is written to
the append-only movement log; stock cannot go below zero.

## 9. Recalls

Recall types are `checkup` and `hygiene` only.

```bash
dentaldesk recall-set --patient 1 --kind hygiene --due 2027-06-21
dentaldesk recall-set --patient 1 --type checkup --due-date 2027-12-21
dentaldesk recall-list
dentaldesk recalls --today 2026-12-21 --within-days 400
```

(`--type`/`--due-date` and the aliases `--kind`/`--due` are both
accepted.) Setting a recall of a type the patient already has pending
replaces its due date instead of duplicating. `dentaldesk recalls`
lists pending recalls due within the next 30 days by default,
overdue included; `--within-days` widens the window. When the
patient comes in:

```bash
dentaldesk recall-complete 1 --date 2027-06-21
dentaldesk recall-list
```

Completion records the date and schedules the next hygiene recall
six months out (checkup defaults to twelve months), or pass
`--next-due YYYY-MM-DD` to choose the date explicitly.

## 10. Reports

```bash
dentaldesk dashboard --today 2026-12-21
dentaldesk arrears
dentaldesk recalls --today 2026-12-21
dentaldesk workload --from 2026-12-01 --to 2026-12-31
dentaldesk workload
dentaldesk revenue
dentaldesk lab-list --due
dentaldesk plan-show 1
```

- `dashboard`: patient and dentist counts, appointments today,
  upcoming scheduled/confirmed appointments, all-time charged and
  paid totals, arrears total and patient count, recalls due in the
  next 30 days and overdue, open and overdue lab orders, low-stock
  count, and open treatment plans.
- `workload`: per dentist over the range (default: the current
  month): counted appointments, completed, cancelled, and no-show
  counts, plus scheduled and completed minutes.
- `revenue`: per month (`YYYY-MM`), non-voided charges by charge
  month and payments by payment month, with net = paid - charged.
  It shows both money charged and money received; compare with
  `arrears` for money still owed.
- `arrears`: patients with a positive balance, largest first, with
  the oldest non-voided charge date. Patients in credit do not
  appear and do not offset anyone else's debt.

Add `--json` before or after the command for machine-readable output,
for example `dentaldesk --json dashboard`.

## 11. CSV export and import

Export writes one CSV per table (all twelve tables, including
`supply_movements`) into a directory; import reads a whole directory
back, all-or-nothing:

```bash
dentaldesk export ./csv-export
dentaldesk --db ./new-clinic.db init
dentaldesk --db ./new-clinic.db import ./csv-export
dentaldesk --db ./new-clinic.db dashboard
```

Headers must match the table columns exactly; money columns are
integer cents so a round-trip is exact. Import validates every row
against the same domain rules as the CLI (teeth, surfaces, amounts,
dates, statuses, email uniqueness, cross-references): one bad row
rolls everything back and the error names the file and row.
Importing into non-empty tables is refused unless `--replace` is
given, which clears the existing data and loads the files in the
same transaction; `--replace` requires every table file to be
present. Treat exported files as patient data (see
docs/SECURITY.md). Export refuses to write through symlinks, and
import refuses symlinked CSV files.

## 12. Web dashboard

```bash
dentaldesk serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/`. Pages: dashboard, patients,
appointments, arrears, and recalls. You can add patients, book
appointments, and record payments. Booking in the web UI never
creates a charge; billing happens when a treatment-plan item is
completed, or via a manual charge in the CLI. Patient and
appointment lists show at most 200 rows, with a note when truncated.
Stop the server with Ctrl+C.

For other machines on the clinic LAN, set a token first; without one
the server refuses non-loopback binds, and on a non-loopback bind
the token must be at least 16 characters (24 or more recommended).
The token is used exactly as set, including any surrounding
whitespace, so do not add spaces around it:

```bash
export DENTALDESK_TOKEN=replace-with-a-long-random-token
dentaldesk serve --host 0.0.0.0 --port 8765
```

Sign in with the token. Sessions are server-side, expire after 24
hours, and logout revokes them. The dashboard shows the same numbers
as the CLI because both use the same service layer and database.

## 13. Daily and weekly rhythm

- Morning: `dentaldesk dashboard`, `dentaldesk appointment-list` for
  today, `dentaldesk lab-list --due`.
- During the day: complete plan items as work finishes, record
  payments immediately, adjust supplies as they are used.
- Weekly: `dentaldesk recalls`, `dentaldesk arrears`, the low-stock
  list, back up the database file.
- Monthly: `dentaldesk revenue`, `dentaldesk workload`, export the
  CSV directory for the accountant.

## 14. Troubleshooting

- Exit code 2 with `error: ...` on stderr is a user/validation
  error (bad input, conflict, unknown ID, refused serve); nothing
  was written. Success exits 0.
- "demo data can only be seeded into an empty practice": you pointed
  demo at a real database. Use a fresh `--db` file; demo is
  protecting you.
- Appointment conflict: the dentist or patient already has a
  scheduled/confirmed appointment overlapping that time. List the
  day to see it.
- Token error on `serve`: set `DENTALDESK_TOKEN` (at least 16
  characters for non-loopback binds), or bind loopback.
- Wrong database: check `DENTALDESK_DB` and `--db`; `dashboard` on
  an empty clinic usually means a fresh file, not lost data.
