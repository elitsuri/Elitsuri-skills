# ConstructionDesk Pro - Product Requirements Document

Version 1.0.0. Price: $49 one-time. Publisher: TITAN Software Labs.

## 1. Problem

Small contractors run several sites at once with spreadsheets, paper delivery
notes and memory. The costly questions are simple but hard to answer from
scattered files:

- What is this job actually worth now, after approved changes?
- How much have we invoiced, how much has been paid, and who is late?
- Are we inside budget on foundations, framing and finishes?
- What material still has to arrive before the crew runs out?
- Which task is blocking the next trade?
- What did the safety walk find, and was it fixed?

Cloud construction suites answer these questions but charge per user per month,
require accounts and connectivity, and hold the contractor's commercial data on
someone else's servers. ConstructionDesk Pro is the opposite trade: one local
program, one database file, no account, no subscription.

## 2. Target user

- Owner-operators and small firms (roughly 1-20 people) doing residential
  builds, renovations, fit-outs and small commercial work.
- Comfortable with a terminal or willing to use the local web dashboard for
  reading, with data entry through the CLI.
- Works from an office PC or a site laptop, often with poor connectivity.

Out of scope for this user: multi-company accounting, payroll, tax filing,
permit management, CAD/BIM, and multi-user concurrent editing.

## 3. Product principles

1. **Local-first, no cloud.** All data stays in a single SQLite file the user
   owns. No accounts, telemetry, license server or phone-home behaviour.
2. **Money is exact.** All amounts are integer cents internally. Users type
   decimals such as `1250.50`; floating point never touches money.
3. **The contract is a ceiling, not a suggestion.** Invoicing can never exceed
   the revised contract value, and payments can never exceed an invoice.
4. **Nothing is silently deleted.** Expenses and invoices are voided with a
   recorded reason, so the audit trail survives mistakes.
5. **Zero runtime dependencies.** Python 3.11+ standard library only, so the
   product installs anywhere Python runs and stays auditable.
6. **Honest packaging.** Windows users get install/run/build scripts; no
   unverified prebuilt executable is shipped from a Linux build machine.

## 4. Scope for version 1.0

### 4.1 Clients and projects

- Clients with name, contact details, address and notes.
- Projects (sites) linked to a client, with site address, contract value,
  planned dates and a status workflow: planned, active, on_hold, completed,
  cancelled. Invalid transitions are refused.

### 4.2 Budget and expenses

- Budget lines per project and category.
- Expenses with vendor, category, date and amount, optionally linked to a
  budget line.
- Budget-vs-actual reporting per category and per project, excluding voided
  expenses.
- Voiding an expense requires a reason and keeps the row visible as voided.

### 4.3 Schedule

- Tasks and milestones with due dates, assignees and percent-complete progress.
- A task may depend on one earlier task in the same project. Progress above 0%
  is refused until the dependency reaches 100%.
- Schedule report ordered by due date, showing blocked, in-progress, complete
  and overdue work.

### 4.4 Subcontractors

- Subcontractor directory with trade and contact details.
- Subcontracts per project with trade, agreed amount, dates and status
  (draft, active, completed, cancelled).

### 4.5 Materials

- Per-project materials with unit, planned quantity, received quantity, used
  quantity and unit cost.
- Receive and use operations with guards: you cannot use more than is on hand.
- Shortage report: planned versus received, on hand, still needed and still to
  receive.

### 4.6 Commercials

- Change orders with a draft, submitted, approved, rejected workflow. Only
  approved change orders adjust the revised contract value. A change order may
  be negative (a deduction), but approval is refused if it would push the
  revised contract below zero or below what has already been invoiced.
- Progress invoices with automatic sequential numbers. The sum of non-voided
  invoices for a project may never exceed the revised contract value.
- Payments recorded against a specific invoice; overpayment is refused.
- Balance view per project and across projects; arrears report listing unpaid
  amounts past their due date, oldest first.

### 4.7 Site records

- Safety checks with inspector, item and pass/fail/na result, a
  corrective-action due date for failures, and resolution recorded with its
  date.
- Daily site logs: date, crew count, weather, work done and delays.

### 4.8 Reporting and interchange

- Reports: dashboard, budget vs actual, arrears, schedule, shortages and
  monthly cashflow (invoiced, paid and expenses per month).
- `--json` output for scripting.
- CSV export of every table and CSV import into a fresh or replaced database,
  with spreadsheet formula escaping on export.
- Demo seed with fictional data.

### 4.9 Interfaces

- CLI (`constructiondesk`) covering every workflow.
- Local web dashboard for project status and everyday data entry (clients,
  projects, tasks, expenses, change orders, invoices, payments, safety
  checks, daily logs), protected by a token, binding to localhost by
  default, enforcing the same service-layer guards as the CLI. See
  SECURITY.md.

## 5. Non-goals

- No cloud sync, mobile app, multi-user roles or permissions system.
- No general ledger, VAT/tax computation, payroll or bank feeds.
- No document storage, photos, drawings or e-signature.
- No automatic reminders or email sending; reports surface what is late, the
  contractor decides what to do.
- No estimating/takeoff engine; budget lines are entered, not calculated.

## 6. Success criteria

- A contractor can go from an empty database to a project with budget, tasks,
  materials, an approved change order, a progress invoice and a payment in one
  sitting, following only the user guide.
- Every money total in every report reconciles exactly to the underlying rows.
- The four hard guards (invoice cap, no overpayment, dependency gating,
  material on-hand) refuse invalid operations with a clear message and leave
  data unchanged.
- Installs with `pip install .` on Python 3.11+ with nothing else to download.

## 7. Pricing and packaging

- $49 one-time, sold as a zip containing the source package, documentation,
  examples and Windows `install.bat`, `run.bat` and `build-exe.bat` scripts.
- MIT license. The buyer owns their data file outright and can export CSV at
  any time; there is no lock-in to exit from.
