# RepairDesk Pro — Product Requirements

## Problem

Small repair shops (phones, laptops, appliances, bikes, instruments)
track jobs on paper, spreadsheets, or memory. The recurring failures
are predictable: a device sits unnoticed past its promised date, a
repair starts before the customer approved the estimate, a part is
used but never charged, a finished job is handed over with money still
owed, and a warranty return is handled as if it were a new paid job.

## Target user

An owner-operator or small team (1–10 people) running one shop on one
computer, possibly with a second screen at the counter. They are not
IT staff: installation must be trivial, the data must be obviously
theirs, and the tool must work offline.

## Product principles

1. **Local first.** One SQLite file, no account, no cloud, no
   telemetry. Backup = copy the file.
2. **Zero dependencies.** Python 3.11+ standard library only, so the
   product runs anywhere Python does and cannot break because a
   package disappeared.
3. **Guardrails over flexibility.** The status workflow, estimate
   approval, stock, and warranty rules are enforced by the system,
   not left to memory.
4. **Exact money.** Integer cents everywhere; no floating-point
   rounding in totals or balances.
5. **Honest reports.** Every aggregate that can mislead shows its
   denominator (for example turnaround shows the ticket count).

## Functional requirements

### Records
- Customers (name required; email unique when present, case-insensitive),
  technicians (specialty, max open tickets 1–200), devices (kind, brand,
  model, optional unique serial), parts (unique SKU, price, stock,
  reorder level). Records are archived, not deleted, and archive guards
  prevent archiving a customer/device/technician with open tickets.

### Tickets
- Statuses: `received`, `diagnosing`, `awaiting_approval`, `in_repair`,
  `quality_check`, `ready`, `delivered`, `cancelled`, with a fixed
  transition table; terminal states cannot change. Every transition
  appends an audit event.
- Priority (`low/normal/high/urgent`) drives the default due date
  (+14/+7/+3/+1 days). Explicit due dates must not precede receipt.
- Technician assignment respects capacity (open tickets <
  max_open_tickets) and rejects archived technicians.
- Estimates: settable while open; approval requires an existing
  estimate; editing resets approval; `awaiting_approval → in_repair`
  requires approval. With no estimate, diagnosis may go straight to
  repair.
- Parts: added only to open tickets, stock decremented atomically and
  never below zero, unit price snapshotted at time of use. Removing a
  line returns stock. Cancelling returns all parts exactly once and
  excludes them from charges while keeping them visible as returned.
- Labor charge settable while open. Ticket total = labor + non-returned
  parts. Payments only on non-cancelled tickets; overpayment is credit.
- Warranty: delivered tickets carry `warranty_days` (default 90). A
  claim inside the window creates a high-priority ticket on the same
  device with labor 0 and parts priced 0, so its balance is 0. A claim
  cannot spawn another claim; outside the window is an error.

### Reports
Dashboard (counts by status, ready, overdue, low stock, arrears total,
revenue this month), overdue (most overdue first), arrears
(non-cancelled, non-`received`, balance > 0, largest first), workload
per technician, monthly revenue, turnaround with denominator, low
stock, full ticket detail, and a combined Markdown report.

### Data exchange
CSV export/import for customers, technicians, parts, payments.
Exports neutralize spreadsheet formula injection. Imports validate
headers, collect row-level errors without aborting the whole file, and
detect exact-duplicate payments. File size and row count are bounded.

### Interfaces
- CLI covering every operation, `--json` on read commands where
  practical, exit code 2 with a clear message for domain errors.
- Local web UI (dashboard, tickets, ticket detail with status change,
  customers, parts, arrears, overdue) and a JSON API mirroring reads
  plus ticket status change.
- Fictional `DEMO`-prefixed seed data; refuses to seed over real data.

## Non-functional requirements

- **Security:** loopback bind by default; non-loopback requires a
  token; session cookie `HttpOnly` + `SameSite=Strict`; CSRF tokens on
  forms; Bearer token for the API; security headers; Host allowlist;
  failed-login throttling; 64 KB body cap; all user data HTML-escaped;
  tokens never in URLs or logs. See SECURITY.md.
- **Bounds:** money 0–100,000,000 cents per amount, quantities
  1–100,000, length-capped text, no NUL/control characters.
- **Reliability:** stock and status changes are transactional; a
  failed operation leaves no partial writes.

## Out of scope

Multi-shop sync, user accounts/roles, online payments, customer-facing
portal, notifications (SMS/email), invoicing/tax documents, and any
hosted service. These may be considered later; v1 is deliberately a
single-machine tool.

## Success criteria (product, not metrics claims)

A shop can run its whole day — intake, diagnosis, approval, repair,
pickup, payment, warranty return — from the CLI or web UI without a
spreadsheet, and can answer "what is overdue, what is owed, what is
running low" in one command each.
