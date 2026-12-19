# InvoiceDesk Pro — Architecture

Version 1.0.0. The frozen interface contract is [SPEC.md](SPEC.md);
this document explains how the pieces fit together and why.

## 1. Shape of the system

InvoiceDesk Pro is a layered, zero-dependency Python application.
Dependencies point one way: interfaces (CLI, web) call services and
reports; services call the store; everything validates through the
domain layer. No layer reaches around the one below it.

```
        CLI (cli.py)            Web UI (web.py)
             \                       /
              \                     /
        Services (services.py)   Reports (reports.py)
              |                       |
              +-----------+-----------+
                          |
                  Store (store.py)      CSV (io_csv.py)
                          |                  |
                    SQLite file        Store / Services
                          |
              Domain (domain.py) + Errors (errors.py)
              (validation and money math used by all layers)
```

## 2. Layers

### Domain (`domain.py`, `errors.py`)

Frozen dataclasses — `Client`, `CatalogItem`, `LineInput`,
`DocumentLine`, `Document`, `Payment`, `RecurringTemplate`,
`RecurringLine` — validate in `__post_init__` and raise
`ValidationError`. Money is integer cents, rates are integer basis
points, quantities are integers, dates are ISO strings. `bool` is
rejected where `int` is required, and numbers are never coerced from
strings. Text fields reject control and bidirectional/format
characters and are length-bounded.

`compute_line` is the single place line arithmetic happens:
subtotal, then half-up discount, then half-up tax on the discounted
net. `add_period` implements weekly/monthly recurrence with
non-sticky month-end clamping.

The error hierarchy — `ValidationError`, `NotFoundError`,
`ConflictError`, `InvalidTransitionError`, `StoreError`, all under
`InvoiceDeskError` — lets interfaces map failures to exit codes or
friendly pages without inspecting message text.

### Store (`store.py`)

One SQLite connection (`check_same_thread=False`) guarded by a
re-entrant lock, WAL journaling, `foreign_keys=ON`, parameterized SQL
only. `transaction()` issues `BEGIN IMMEDIATE` and nests via savepoints,
rolling back on exception. CHECK constraints mirror domain bounds where
practical, so the database defends itself even against a buggy caller.

Tables: `clients`, `catalog_items` (unique SKU), `documents`,
`document_lines`, `payments`, `recurring_templates`, `recurring_lines`,
`sequences` (per kind/year document numbering), and `audit_log`
(table, record id, action, timestamp — never values). Two indexes carry
real invariants: a unique partial index on
`(recurring_template_id, period_start)` makes recurring generation
idempotent at the database level, and a unique index on non-empty
document numbers makes duplicate numbers impossible.

### Services (`services.py`)

`InvoiceService` owns every multi-step rule and runs each operation in
one store transaction: document creation, draft editing, the quote /
invoice / credit-note lifecycles, payment recording with an in-
transaction balance check, recurring generation (capped at 24 periods
per template per call), demo seeding, and the dashboard aggregates.

`DocumentSummary` is the derived view: stored document plus lines,
net/tax/gross, paid, credited, balance, derived status, and an overdue
flag. Paid / partially paid / overdue are computed here and never
stored, eliminating a whole class of inconsistency.

"Today" is always a parameter, so tests are deterministic and the CLI
and web layers are the only places that read the real clock.

### Reports (`reports.py`)

Pure functions from service/store state to Markdown strings: dashboard,
aging, dunning, revenue, tax, client statement, document view, plus
`format_money`. Every user-controlled string is Markdown-escaped
(backslash-escaping the punctuation set and flattening newlines), so a
client named like a link cannot inject one. Reports group by currency
and never sum across currencies.

### CSV (`io_csv.py`)

Exact-header export/import for clients and items and an invoice
register export. Imports are size- and row-bounded, collect row errors
instead of failing the whole file, and import good rows in one
transaction. Exports prefix formula-like cells (`= + - @ | %`, tab, CR)
with a quote; imports strip that quote, preserving round-trips.

### Web (`web.py`)

A `ThreadingHTTPServer` with a semaphore-capped handler pool. Token
authentication (Bearer header or login form -> session cookie), CSRF
tokens on every POST, per-IP login and Bearer throttling with
exponential delay (atomic check-and-record), a connection read
timeout, separate anonymous/authenticated session caps,
Host allowlist, body-size and Content-Length strictness, GET/POST only,
HTML escaping, and a fixed set of security headers. Mutations follow
redirect-after-POST. `make_server` exists so tests can run the real
server on an ephemeral port. Details: [SECURITY.md](SECURITY.md).

### CLI (`cli.py`, `__main__.py`, `__init__.py`)

An `argparse` front end with one subcommand tree mirroring the service
operations. It parses `--line` values strictly, maps usage errors to
exit code 2 and domain errors to exit code 1, prefixes errors with
`Error:`, and never prints a traceback. The web token is read only from
`INVOICEDESK_TOKEN`. The CLI holds no business rules; the one place it
touches the store directly (recurring template creation) does so
because the frozen contract fixes the store signature
`add_template(template, lines)` while the service-level
`create_template` signature was left unspecified — domain validation
still runs in the dataclasses either way.

## 3. Data flow examples

**Issuing an invoice.** CLI/web -> `issue_invoice(id, today)` -> one
transaction: verify draft invoice, allocate the next `INV-YYYY-NNNN`
from `sequences`, set issue/due dates, update the row, write the audit
entry. Either all of it commits or none of it does, so a crash cannot
burn a number or leave a half-issued invoice.

**Recording a payment.** Inside one transaction the service recomputes
the balance from lines, payments, and issued credits, rejects amounts
above it, then inserts the payment. Two simultaneous payments cannot
both pass the check against the same stale balance.

**Recurring generation.** For each due active template, generate one
draft per missed period (cap 24), relying on the unique
`(template, period_start)` index for idempotency, then advance
`next_run`. Drafts wait for human review; generation never issues.

## 4. Concurrency and durability

The store serializes access through one locked connection; the web
server caps handler threads and returns 503 beyond the cap rather than
queueing unboundedly. WAL mode gives readers and the single writer
reasonable behavior for a local tool. The database is one file:
backups are file copies taken with the server stopped or via SQLite's
online backup API.

## 5. Packaging

`pyproject.toml` uses the setuptools src layout with zero dependencies
and registers the `invoicedesk` console script. The Dockerfile builds on
`python:3.12-slim`, runs as a non-root user, keeps data on a `/data`
volume, requires `INVOICEDESK_TOKEN` at runtime, and binds `0.0.0.0`
inside the container only. CI byte-compiles and runs the `unittest`
suite on Python 3.11 and 3.12 with read-only permissions.

## 6. Testing strategy

Each module ships `unittest` tests using temporary directories,
deterministic dates, and hand-checked money arithmetic, covering error
paths as well as happy paths. The CLI suite drives `main()` in-process
and asserts exit codes, stderr prefixes, and exact cent totals through
the full quote -> convert -> issue -> pay and credit-note flows. The
web suite exercises the real HTTP server via `make_server`.
