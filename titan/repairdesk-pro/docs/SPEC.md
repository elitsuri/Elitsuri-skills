# RepairDesk Pro — Specification

Local repair-shop management for small businesses. Python 3.11+ standard
library only, single SQLite file, no network except the local web UI,
no telemetry. All documentation and code comments in English only.
No personal data anywhere; demo data is fictional and `DEMO`-prefixed.

## Money and dates
Money is integer cents everywhere (`*_cents`). CLI accepts decimal
strings like `49.90` and formats cents back. Dates are ISO `YYYY-MM-DD`;
timestamps ISO seconds. Bounds: money 0..100_000_000 cents per amount,
quantities 1..100000, text fields length-capped, no NUL/control,
lone-surrogate, or bidirectional-format characters. IDs are bounded
to int64. Formatting money is not capped per amount (report totals may
exceed the per-amount input bound).

## Entities
- Customer: id, name (required), email, phone, archived flag.
- Technician: id, name, specialty, max_open_tickets (1..200, default 20),
  archived flag.
- Device: id, customer_id, kind (e.g. phone/laptop), brand, model,
  serial (optional, unique among non-empty), archived flag.
- Part: id, sku (unique), name, unit_price_cents, stock_qty (>=0),
  reorder_level (>=0), archived flag.
- Ticket: id, device_id, technician_id (nullable), issue (required),
  priority (low/normal/high/urgent), status, received_on, due_on,
  estimate_cents (nullable), estimate_approved (bool), labor_cents,
  warranty_days (0..3650, default 90), delivered_on (nullable),
  warranty_of_ticket_id (nullable), created/updated timestamps.
- TicketPart: ticket_id, part_id, qty, unit_price_cents (snapshot).
- Payment: id, ticket_id, amount_cents (>0), paid_on, method
  (cash/card/transfer/other), note.
- TicketEvent: id, ticket_id, kind, detail, created_at (audit history).

## Ticket status workflow
Statuses: received, diagnosing, awaiting_approval, in_repair,
quality_check, ready, delivered, cancelled.
Allowed transitions:
- received -> diagnosing, cancelled
- diagnosing -> awaiting_approval, in_repair, cancelled
- awaiting_approval -> in_repair (requires estimate_approved), cancelled
- in_repair -> quality_check, awaiting_approval, cancelled
- quality_check -> ready, in_repair, cancelled
- ready -> delivered, in_repair
- delivered, cancelled are terminal.
Every transition appends a TicketEvent. Delivering sets delivered_on
(default today, must be >= received_on). Cancelling a ticket returns
its used parts to stock exactly once and records an event; a cancelled
ticket's parts stay listed but flagged returned (stock_returned flag on
TicketPart) so a second cancel is impossible (terminal) and reports
exclude returned parts from charges.

## Business rules
- due_on defaults by priority from received_on: urgent +1 day,
  high +3, normal +7, low +14. Explicit due_on must be >= received_on.
- Assigning a technician: technician must exist, not archived, and open
  (non-terminal) assigned tickets < max_open_tickets, else error.
  Reassignment allowed while non-terminal.
- Estimate: set estimate_cents (>=0) while non-terminal; approve only
  when an estimate exists; changing the estimate resets approval.
  Moving awaiting_approval -> in_repair requires approval. If no
  estimate was ever set, diagnosing -> in_repair is allowed directly.
- Parts usage: add part to non-terminal ticket; part not archived;
  stock must cover qty (atomic decrement, never negative); unit price
  snapshotted. Removing a part line returns stock. Same part twice on
  a ticket merges qty only if same snapshot price, else separate line
  is not possible (unique ticket+part) — raise error telling user to
  remove first. Simpler: unique (ticket_id, part_id).
- Ticket total = labor_cents + sum(non-returned parts qty*price).
  Labor settable while non-terminal (>=0).
- Payments: only on non-cancelled, non-warranty tickets; amount >0;
  overpayment
  allowed (credit). Balance = total - paid. Arrears = delivered or
  ready tickets with balance > 0 (also list any non-cancelled with
  balance>0 in arrears report, largest first — pick one rule and
  document it: arrears = non-cancelled, non-received tickets with
  balance > 0). Warranty tickets: total forced 0? No — warranty
  tickets have labor 0 enforced and parts charged 0 via snapshot price
  0, so balance is 0. Document this.
- Warranty claim: from a delivered ticket within warranty
  (delivered_on + warranty_days >= claim date), create a new ticket on
  same device, warranty_of_ticket_id set, priority high, issue prefixed
  "Warranty claim: ". Outside warranty -> error. A ticket that is
  itself a warranty claim cannot spawn another claim. No cap on the
  number of claims per original ticket within the window; a claim is
  refused if the device or customer is archived.
- Archive guards: customer with open tickets (via devices) cannot be
  archived; device with open ticket cannot be archived; technician
  with open tickets cannot be archived; part used on open ticket can
  be archived (existing lines keep snapshot) — document.
- Duplicate guards: customer email unique among non-empty, part sku
  unique, device serial unique among non-empty — all case-insensitive
  under Unicode casefolding (including non-ASCII), enforced inside
  the write transaction.
- Concurrency: every mutation reads and checks inside a
  `BEGIN IMMEDIATE` transaction; concurrent connections serialize.
  Stock cap applies to restock/add increases only; stock returns
  (line removal, cancellation) may exceed the cap.
- Restock: add stock qty >0 to part, event not required.
- Low stock: stock_qty <= reorder_level and not archived.

## Reports
- dashboard: counts (customers, open tickets by status, ready count,
  overdue count, low-stock count, arrears total cents, revenue this
  month cents).
- overdue(as_of): non-terminal tickets with due_on < as_of, most
  overdue first.
- arrears: as above.
- workload: per technician open count, capacity, overdue count.
- revenue(period YYYY-MM): payments sum in month, delivered count.
- turnaround: average days received->delivered for delivered tickets
  in a period, with count denominator; honest empty handling.
- low_stock list.
- ticket detail: ticket + device + customer + parts + payments +
  events + totals.

## CSV import/export
Customers, technicians, parts, payments export and import. Formula
injection guard on export (prefix `'` for cells starting with
= + - @ tab CR). Import: header validation, row-level errors collected
(not abort-all), exact-duplicate payment detection (same ticket,
amount, date, method, note) skipped/reported. Bounded file size/rows.

## CLI
`python -m repairdesk --db PATH <command>`. Commands: init, demo,
dashboard, customer-add/list/archive, technician-add/list/archive,
device-add/list/archive, part-add/list/archive/restock/low-stock,
ticket-open/list/show/assign/status/estimate/estimate-approve/labor/
part-add/part-remove/pay/warranty-claim, overdue, arrears, workload,
revenue, turnaround, report (markdown: dashboard/arrears/overdue/
workload/low-stock), export, import, serve.
Exit codes: 0 ok, 2 validation/domain error with message on stderr.
JSON output flag `--json` on list/dashboard/show commands where
practical.

## Web UI / API
Local only, default 127.0.0.1. Token auth: `--token` or env
REPAIRDESK_TOKEN; if binding non-loopback without token, refuse.
Login page + session cookie (HttpOnly, SameSite=Strict), CSRF token on
forms, Bearer token for JSON API, security headers, Host header check,
per-IP throttling of failed auth (while locked out, all auth from
that IP gets 429, correct token included), minimum configured token
length 12, new login invalidates prior sessions, request body size
cap, deeply nested JSON is a 400, no token in
URLs/links/logs. Pages: dashboard, tickets, ticket detail, customers,
parts, arrears, overdue. JSON API mirrors reads + ticket status change.

## Demo
`demo` seeds fictional DEMO data: customers, technicians, devices,
parts, tickets in several statuses incl. one overdue, one ready with
arrears, one delivered within warranty. Atomic single transaction:
refuse if customers or demo entities already exist; any failure
leaves the database unchanged and retryable.
