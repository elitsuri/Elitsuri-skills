# ConstructionDesk Pro - Functional Specification

Version 1.0.0. This document is the contract the CLI, web dashboard and tests
are built against.

## 1. Conventions

- Console script: `constructiondesk`. Package: `constructiondesk-pro`, module
  `constructiondesk`, version 1.0.0, Python >= 3.11, standard library only.
- Global options come before the subcommand:
  - `--db PATH` - SQLite database file. Defaults to the `CONSTRUCTIONDESK_DB`
    environment variable, then to `constructiondesk.db` in the working folder.
  - `--json` - machine-readable JSON output instead of aligned text.
- Money is typed as a decimal in major currency units, for example `1250.50`,
  `900` or `0.99`. At most two decimal places are accepted. Internally every
  amount is stored and summed as integer cents; floats are never used for
  money. Negative money is accepted only where the rules below say so (change
  orders).
- Dates are ISO `YYYY-MM-DD`. Material quantities are decimals with at most three decimal places (for
  example `12.5` cubic metres), stored exactly as integer milli-units.
- IDs are positive integers assigned by the database, starting at 1 in a fresh
  database. Commands that act on one record take its ID as a positional
  argument.
- A refused operation exits non-zero, prints a plain-language reason, and
  leaves the database unchanged (single transaction per command).

## 2. Command reference

```text
constructiondesk [--db PATH] [--json] <command> ...

init                     Create the database and schema if needed (idempotent).
demo                     Seed fictional demo data into an empty database.

client add --name NAME [--contact NAME] [--email E] [--phone P] [--address A]
client list [--search TEXT]

project add --client ID --name NAME --contract AMOUNT
            [--site-address A] [--start-date D] [--end-date D]
            [--manager NAME]
project list [--status STATUS] [--client ID]
project show ID
project status ID STATUS

budget add --project ID --category NAME --planned AMOUNT [--notes TEXT]
budget list --project ID

task add --project ID --title TITLE [--due-date D] [--depends-on TASK_ID]
         [--milestone] [--assignee NAME]
task list --project ID
task progress ID --percent N

subcontractor add --name NAME [--trade T] [--contact NAME] [--phone P]
                  [--email E]
subcontractor list

subcontract add --project ID --subcontractor ID --trade T --agreed AMOUNT
                [--start-date D] [--end-date D]
subcontract list --project ID
subcontract status ID STATUS

material add --project ID --name NAME --unit UNIT --planned-qty QTY
             [--unit-cost AMOUNT] [--supplier NAME]
material list [--project ID] [--low-only]
material receive ID --quantity QTY
material use ID --quantity QTY

expense add --project ID --category NAME --amount AMOUNT
            [--date D] [--vendor NAME] [--budget-line BUDGET_LINE_ID]
            [--notes TEXT]
expense list [--project ID]
expense void ID --reason TEXT

change-order add --project ID --title TITLE --amount AMOUNT
                 [--description TEXT]
change-order list [--project ID] [--status STATUS]
change-order status ID STATUS

invoice add --project ID --amount AMOUNT --due-date D
            [--issue-date D] [--description TEXT]
invoice list [--project ID] [--status STATUS]
invoice void ID --reason TEXT

payment add --invoice ID --amount AMOUNT [--date D] [--method TEXT]
payment list [--invoice ID] [--project ID]

balance --project ID

safety add --project ID --inspector NAME --item TEXT
           --result pass|fail|na [--date D] [--corrective-due D]
           [--notes TEXT]
safety list [--project ID] [--open-only]
safety resolve ID [--date D]

log add --project ID [--date D] [--crew-count N] [--weather TEXT]
        [--work-done TEXT] [--delays TEXT]
log list [--project ID]

report dashboard
report budget --project ID
report arrears
report schedule [--project ID]
report shortages
report cashflow

export DIRECTORY
import PATH [--table TABLE] [--replace]

serve [--host HOST] [--port PORT] [--token TOKEN]
```

`serve` defaults to host `127.0.0.1` and port `8765`. Prefer supplying the
token via the `CONSTRUCTIONDESK_TOKEN` environment variable (`--token` is
visible in the process list). Binding a non-loopback host with a weak
supplied token is refused: at least 24 characters with at least 8 distinct
characters are required. `CONSTRUCTIONDESK_COOKIE_SECURE=1` adds `Secure`
to cookies for TLS reverse-proxy deployments.

## 3. Domain rules

### 3.1 Projects

- Statuses: `planned`, `active`, `on_hold`, `completed`, `cancelled`.
- Allowed transitions: planned to active, on_hold or cancelled; active to
  on_hold, completed or cancelled; on_hold to active or cancelled. Completed
  and cancelled are terminal.
- Contract value must be zero or greater. End date, if given, must not precede
  start date.
- Revised contract value = contract value + sum of approved change orders.
  It is always derived, never typed in directly.
- Completed and cancelled projects are closed for operations: no new tasks,
  budget lines, materials, expenses, subcontracts, change orders, safety
  checks or daily logs. Settling up remains possible: a completed project
  may still be invoiced (final billing) and paid, safety checks may still
  be resolved, and records may still be voided. A cancelled project may
  not be invoiced, though payments against its existing invoices remain
  recordable.

### 3.2 Budget and expenses

- Budget line planned amount must be zero or greater.
- Expense amount must be greater than zero. An expense may link to a budget
  line of the same project; a cross-project link is refused.
- Voiding requires a non-empty reason. A voided expense stays listed, marked
  voided with its reason, and is excluded from every actuals total. Voiding an
  already voided expense is refused.

### 3.3 Tasks

- Progress is an integer percent from 0 to 100.
- A dependency must be a task in the same project, must not be the task itself,
  and must not create a cycle.
- Dependency gating: a task cannot start (status in_progress/done, or
  blocked with progress above 0) while its dependency is not done (100%).
  Blocked or pending at progress 0, and cancelling, are always allowed
  while waiting on a dependency.
- Task statuses: `pending`, `in_progress`, `done`, `blocked`, `cancelled`.
  Progress 100 means done and done means progress 100; pending means
  progress 0; positive progress moves a pending or blocked task to
  in_progress; dropping a done task below 100 reopens it. Reopening or
  cancelling a task whose dependent has already started (in_progress,
  done, or blocked with progress above 0) is refused. Cancelled tasks are
  terminal. A task past its due date and not done is flagged overdue in
  reports.

### 3.4 Subcontracts

- Statuses: `draft`, `active`, `completed`, `cancelled`. Allowed transitions:
  draft to active or cancelled; active to completed or cancelled. Completed
  and cancelled are terminal.
- Agreed amount must be zero or greater.

### 3.5 Materials

- Planned quantity must be greater than zero; received and used start at 0.
  Quantities allow up to three decimal places and are stored as integer
  milli-units, so fractional units (cubic metres, tonnes) stay exact.
- `receive` adds to received. `use` adds to used and is refused when the
  quantity exceeds on hand (received minus used).
- Derived values: on hand = received - used; still needed =
  max(planned - used, 0); still to receive = max(planned - received, 0).
  A material is short when still to receive is greater than 0.

### 3.6 Change orders

- Statuses: `draft`, `submitted`, `approved`, `rejected`. Allowed transitions:
  draft to submitted or rejected; submitted to approved or rejected. Approved
  and rejected are terminal, so an approved change order cannot be un-approved;
  correct it with a new, offsetting change order.
- Amount may be positive (extra work) or negative (deduction), but not zero.
- Approving is refused if the resulting revised contract would be below zero
  or below the total already invoiced (non-voided) for the project, or if
  the project is completed or cancelled.

### 3.7 Invoices and payments

- Invoice numbers are automatic and sequential per database: `INV-0001`,
  `INV-0002`, and so on. Numbers are never reused, including after a void.
- Invoice amount must be greater than zero.
- Invoice cap: total non-voided invoiced for a project, including the new
  invoice, must not exceed the revised contract value. The refusal message
  states the remaining amount that can still be invoiced.
- Voiding an invoice requires a reason, frees cap room, and is refused when
  payments have been recorded against it (the money trail must stay intact).
- Payment amount must be greater than zero and must not exceed the invoice's
  outstanding balance (amount minus payments already recorded). Overpayment
  is refused with the outstanding balance in the message.
- Invoice status is maintained with payments: `unpaid`, `partially_paid`,
  `paid`, or `void`. An unpaid or partially paid invoice past its due date is
  in arrears. Cancelled projects cannot be invoiced. The due date must not
  precede the issue date (issue date defaults to today).

### 3.8 Safety checks and site logs

- Each check records date, inspector, item and a result of `pass`, `fail` or
  `na`, with an optional corrective-action due date and notes.
- Only an unresolved failed check can be resolved, on or after the check
  date; resolving records the resolution date. Open-only listing shows
  unresolved failures.
- Site logs record date (default today), crew count (zero or greater),
  weather, work done and delays.

## 4. Reports

- **dashboard** - counts of clients and projects by status, total revised
  contract value, invoiced, paid, outstanding, arrears total, open safety
  checks, overdue tasks and material shortages. "Active projects" means
  planned or actively running (not completed, cancelled or on hold);
  total contract value includes on-hold and completed projects and
  excludes only cancelled ones.
- **budget** (per project) - per category and in total: budget, actual
  (non-voided expenses), remaining and percent of budget spent. Categories
  with expenses but no budget line still appear, with zero budget.
- **arrears** - every invoice with an outstanding balance past its due date:
  project, client, invoice number, due date, days overdue and amount owed,
  oldest first, with a total.
- **schedule** - tasks ordered by due date with project, progress, derived
  state, milestone flag and overdue flag.
- **shortages** - materials still to receive: project, material, unit, planned,
  received, used, on hand, still needed and still to receive.
- **cashflow** - per month: invoiced, payments received
  and expenses, plus net (payments minus expenses). Voided rows are excluded.
- **balance** (per project) - revised contract, invoiced, paid, outstanding
  and remaining to invoice.

All reports support `--json` with amounts as integer cents plus formatted
strings, so scripts never have to parse display text.

## 5. CSV export and import

- `export DIRECTORY` writes one CSV per table (clients, projects,
  budget_lines, tasks, subcontractors, subcontracts, materials, expenses,
  change_orders, invoices, payments, safety_checks, daily_logs) with a header
  row. Money columns are integer cents, named with a `_cents` suffix, so a
  round trip is exact.
- Text cells that could be interpreted as spreadsheet formulas (starting with
  `=`, `+`, `-`, `@`, tab or carriage return) are prefixed with a single quote
  on export.
- `import PATH` loads a directory of those CSVs (or one file with
  `--table`) into an empty database, preserving IDs and validating foreign
  keys, domain rules and cross-table invariants (payments vs invoice
  status, revised contract vs invoiced total, task dependency graph,
  expense budget-line project, material planned-cost cap; invoice numbers
  must be `INV-<1 to 12 digits>`). `--replace` clears existing data first,
  inside one transaction, so a failed import changes nothing. Export is
  staged and swapped into place only when complete, so a failed export
  leaves the previous backup intact; symlinked paths are refused.

## 6. Web dashboard

- Pages: dashboard totals with overdue tasks, open safety failures, arrears,
  shortages and projects at risk; project list and project detail; clients;
  subcontractors.
- Forms for everyday entry: clients, projects and project status, tasks and
  task progress, subcontractors, expenses, change orders and their status,
  invoices, payments, safety checks and resolution, and daily logs. Every
  form goes through the same service layer as the CLI, so the invoice cap,
  no-overpayment, dependency and void rules apply identically.
- Token authentication for every page except the sign-in page; see
  SECURITY.md for the session, CSRF, Host-header and header rules.

## 7. Demo data

`demo` seeds fictional clients, projects, budget lines, tasks, subcontractors,
materials, expenses, a change order, invoices, payments, a safety check and
site logs into an empty database, through the same service rules as the CLI.
Running it against a non-empty database is refused. The same fictional data is
shown in `examples/demo-data.json` for reading.
