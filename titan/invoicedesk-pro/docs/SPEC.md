# InvoiceDesk Pro — Integration Contract (SPEC)

Version 1.0.0. This contract is frozen before parallel implementation.
Builders code against these signatures exactly. All documentation,
code comments, and user-facing strings are English only. No personal
data anywhere; demo data is fictional and labelled as such.

## 1. Stack and conventions

- Python 3.11+, standard library only, zero dependencies.
- SQLite single file, WAL, `foreign_keys=ON`, parameterized SQL only.
- Package `invoicedesk` under `src/`, console script `invoicedesk`.
- Money is integer cents (`*_cents`). Rates are integer basis points
  (`*_bps`, 10000 = 100%). Quantities are integer units.
- Dates are ISO `YYYY-MM-DD` strings. Timestamps are ISO-8601 UTC.
- Rounding is half-up, applied per line (see section 4).
- `bool` is never accepted where `int` is required. No string coercion
  of numbers in the domain layer.
- Text fields reject control characters and bidi/format characters
  (U+202A–U+202E, U+2066–U+2069, U+200E, U+200F, U+FEFF) and are
  length-bounded. Names/titles: 1–200 chars after strip. Notes: 0–2000.
  Email (optional): 0 or a simple `local@domain.tld` shape, max 254.
  Currency code: exactly 3 uppercase ASCII letters, default `USD`.
  One currency per database is NOT enforced per document, but reports
  group by currency and never sum across currencies.

## 2. Errors (`errors.py`)

Hierarchy, all subclassing `InvoiceDeskError(Exception)`:
`ValidationError`, `NotFoundError`, `ConflictError`,
`InvalidTransitionError`, `StoreError`.
Each carries a human-readable English message. No tracebacks leak to
CLI/web users.

## 3. Domain (`domain.py`)

Frozen dataclasses with `__post_init__` validation raising
`ValidationError`:

- `Client(id: int|None, name, email="", phone="", address="",
  tax_id="", payment_terms_days: int = 30, notes="")`
  - `payment_terms_days` 0–365. `phone` max 40, `address` max 500,
    `tax_id` max 40.
- `CatalogItem(id, sku, name, unit_price_cents, tax_bps=0, active=True)`
  - `sku` 1–64 chars, `[A-Za-z0-9._-]` only. `unit_price_cents`
    0–10**12. `tax_bps` 0–10000.
- `LineInput(description, quantity, unit_price_cents, discount_bps=0,
  tax_bps=0)` — quantity 1–1_000_000, prices as above, bps 0–10000.
- `DocumentLine(id, document_id, position, description, quantity,
  unit_price_cents, discount_bps, tax_bps, net_cents, tax_cents,
  gross_cents)` — computed fields supplied by services/store.
- `Document(id, kind, status, client_id, number, currency,
  issue_date, due_date, valid_until, notes, source_document_id,
  recurring_template_id, period_start, created_at, updated_at)`
  - `kind` in `{"quote", "invoice", "credit_note"}`.
  - `status` in `{"draft", "sent", "accepted", "rejected", "expired",
    "issued", "void"}` (paid/partially_paid/overdue are derived, never
    stored).
  - `number` is `""` while draft, else e.g. `INV-2026-0001`,
    `QTE-2026-0001`, `CRN-2026-0001`.
  - Dates may be `""` where not applicable; if present must be valid
    ISO dates. `due_date >= issue_date` when both present.
- `Payment(id, document_id, amount_cents, method, paid_on, reference="")`
  - amount 1–10**12; method in
    `{"cash", "card", "bank_transfer", "check", "other"}`.
- `RecurringTemplate(id, client_id, name, frequency, next_run,
  currency, payment_terms_days=30, active=True, notes="")`
  - frequency in `{"weekly", "monthly"}`; `next_run` valid ISO date.
- `RecurringLine(id, template_id, position, description, quantity,
  unit_price_cents, discount_bps, tax_bps)`.

Helpers:
- `validate_text(value, field, *, min_len, max_len) -> str` (stripped)
- `validate_int(value, field, *, min_value, max_value) -> int`
- `validate_date(value, field, *, allow_empty=False) -> str`
- `compute_line(line: LineInput) -> tuple[int, int, int]`
  returning `(net_cents, tax_cents, gross_cents)`:
  `subtotal = quantity * unit_price_cents`;
  `discount = half_up(subtotal * discount_bps / 10000)`;
  `net = subtotal - discount`;
  `tax = half_up(net * tax_bps / 10000)`; `gross = net + tax`.
  Half-up on non-negative integers: `(a * bps + 5000) // 10000`.
- `add_period(date_str, frequency) -> str`: weekly = +7 days;
  monthly = same day next month, clamped to month end
  (Jan 31 -> Feb 28/29, then Feb 28 -> Mar 28; clamping is not sticky).

## 4. Store (`store.py`)

`class Store:` opened via `Store.open(path)` (classmethod) or
`Store(path)`; creates schema if absent; `close()`, context manager.
Thread-safe: one connection guarded by a re-entrant lock,
`check_same_thread=False`. On open, a file-backed database is
chmodded `0600` where the filesystem supports it (best effort).
Lookup ids outside `1..2**63-1` raise `NotFoundError` (they cannot
exist in SQLite); unhashable/wrong-typed `kind`/`status`/`frequency`
arguments raise `ValidationError`, never a raw `TypeError`. `transaction()` context manager:
`BEGIN IMMEDIATE`, nested via savepoints, rollback on exception.

Tables: `clients`, `catalog_items` (unique sku), `documents`,
`document_lines` (FK cascade), `payments`, `recurring_templates`,
`recurring_lines` (FK cascade), `sequences` (kind, year, next_value),
`audit_log` (id, table_name, record_id, action, created_at — field
names only, never values).
Unique partial index: `(recurring_template_id, period_start)` on
documents where template is not null (idempotent generation).
Unique index on `documents(number)` where number <> ''.

CRUD methods (return domain objects; raise `NotFoundError`):
- `add_client(client) -> Client`, `get_client(id)`, `list_clients()`,
  `update_client(client)`, `delete_client(id)` (ConflictError if any
  document or template references it).
- `add_item(item)`, `get_item(id)`, `get_item_by_sku(sku)`,
  `list_items(active_only=False)`, `update_item(item)`,
  `delete_item(id)`.
- `add_document(document, lines: list[LineInput]) -> Document`
  (computes line amounts, positions from 0),
  `get_document(id)`, `list_documents(kind=None, status=None,
  client_id=None)`, `get_lines(document_id) -> list[DocumentLine]`,
  `replace_lines(document_id, lines)` (store-level; service enforces
  draft-only), `update_document(document)`, `delete_document(id)`
  (store-level delete incl. lines/payments cascade where FK allows;
  service enforces rules).
- `add_payment(payment)`, `list_payments(document_id)`,
  `delete_payment(id)`.
- `add_template(template, lines)`, `get_template(id)`,
  `list_templates(active_only=False)`, `get_template_lines(id)`,
  `update_template(template)`, `delete_template(id)`.
- `credit_notes_for_source(source_document_id, status=None)` and
  `issued_credit_gross_cents(source_document_id) -> int`: targeted,
  indexed queries for the credit notes against one invoice (balance
  and void checks never scan unrelated credits).
- `allocate_number(kind, year) -> str`: inside caller's transaction;
  increments sequence, formats `INV/QTE/CRN-YYYY-NNNN` (zero-pad 4,
  grows beyond 9999 naturally), and writes an audit row
  (`sequences`, record id = allocated sequence value, action
  `allocate`) in the same transaction.
- `audit(table, record_id, action)`: called by mutating methods.

All SQL parameterized. CHECK constraints mirror domain bounds where
practical. No string interpolation of values into SQL.

## 5. Services (`services.py`)

`class InvoiceService:` constructed with a `Store`. All multi-step
operations run in one `store.transaction()`. Dates that mean "today"
are parameters (`today: str`) so tests are deterministic; CLI/web pass
the real current date.

Derived document view: `DocumentSummary` frozen dataclass with
`document, lines, net_cents, tax_cents, gross_cents, paid_cents,
credited_cents, balance_cents, derived_status`.
`summary(document_id, today) -> DocumentSummary`:
- paid = sum of payments (invoices only; 0 otherwise).
- credited = sum of gross of issued credit notes whose
  `source_document_id` = this invoice (targeted store query).
- balance = gross - paid - credited (never negative by construction).
- derived_status: stored status, except issued invoice becomes
  `paid` (balance 0), `partially_paid` (paid+credited > 0, balance
  > 0), or `overdue` (balance > 0 and due_date < today and
  paid+credited == 0); if partially paid and past due, derived status
  is `partially_paid` and `is_overdue` logic lives in reports.
  Add field `overdue: bool` to the summary (issued invoice, balance
  > 0, due_date set and < today).

Lifecycle:
- `create_document(kind, client_id, lines, *, currency="USD",
  issue_date="", due_date="", valid_until="", notes="",
  source_document_id=None) -> Document` — draft, at least one line
  and at most 500 lines (the same cap applies to `update_draft` and
  `create_template`; `ValidationError` above it);
  credit note requires `source_document_id` of an issued invoice for
  the same client and currency; quote/invoice must not set source
  except invoice converted from quote (internal path).
- `update_draft(document_id, *, lines=None, currency=None,
  due_date=None, valid_until=None, notes=None) -> Document` —
  draft only, else InvalidTransitionError.
- `delete_draft(document_id)` — draft only.
- `send_quote(id, today)` draft->sent (allocates number if empty,
  sets issue_date=today if empty).
- `accept_quote(id)`, `reject_quote(id)` from sent;
  `expire_quotes(today) -> int` sent quotes with valid_until < today
  become expired.
- `convert_quote(id, today) -> Document`: accepted or sent quote ->
  new draft invoice copying client/currency/lines/notes,
  `source_document_id` = quote id; quote status unchanged. The
  draft's `issue_date`/`due_date` are empty — both are computed at
  issue time, never anchored at conversion. Converting twice is
  allowed (each is a new draft) but documented.
- `issue_invoice(id, today, *, due_date=None)`: draft invoice ->
  issued, allocates number, issue_date=today if empty, due_date from
  argument, else existing, else issue_date + client payment terms.
- `issue_credit_note(id, today)`: draft credit note -> issued,
  allocates number; its gross must not exceed the source invoice's
  current balance (gross minus payments minus already-issued
  credits, checked inside the transaction, so the balance can never
  go negative); source must still be issued.
- `void_document(id)`: issued invoice with no payments and no issued
  credits -> void (existence of any issued credit blocks, even a
  zero-gross one); issued credit note -> void (frees the credited
  amount); sent quote -> void. Anything else InvalidTransitionError.
- Send/issue transitions (`send_quote`, `issue_invoice`,
  `issue_credit_note`) reject zero-line documents.
- `record_payment(document_id, amount_cents, method, paid_on,
  reference="") -> Payment`: issued invoice only; amount must not
  exceed current balance (checked inside the transaction).
- `delete_payment(payment_id)`: only if invoice still issued.
- Recurring: `create_template(...)`, `generate_due(today) -> list[Document]`:
  for each active template with next_run <= today, generate one draft
  invoice per missed period up to and including today, capped at 24
  periods per template per call; each generated invoice has
  `recurring_template_id` and `period_start` set; unique index makes
  re-runs idempotent; advance `next_run` past today (or by the capped
  periods). Drafts, not auto-issued: a human reviews before issuing.
- `seed_demo(today) -> dict`: fictional labelled demo clients, items,
  quote, issued invoice with partial payment, overdue invoice,
  recurring template. Idempotent: second call changes nothing
  (detected via a demo client tax_id marker `DEMO-0001`).
- `dashboard(today) -> dict` with keys: `clients`, `items`,
  `open_quotes`, `issued_invoices`, `outstanding_by_currency`
  (dict currency -> balance cents), `overdue_count`,
  `overdue_by_currency`, `paid_this_month_by_currency`,
  `draft_count`, `active_templates`.

## 6. Reports (`reports.py`)

Pure functions over `InvoiceService`/`Store`, returning Markdown
strings. All user-controlled text is Markdown-escaped (backslash
escape of `\`*_{}[]()#+-.!|<>` and newline flattening) so links,
images, and raw HTML cannot be injected.
- `dashboard_report(service, today) -> str`
- `aging_report(service, today) -> str`: buckets current (not yet
  due), 1–30, 31–60, 61–90, 91+ days overdue; per currency totals and
  per-invoice rows.
- `dunning_report(service, today) -> str`: overdue invoices with days
  overdue and suggested stage: 1–7 `gentle reminder`, 8–30
  `firm reminder`, 31+ `final notice`. Report only; sends nothing.
- `revenue_report(service, year) -> str`: per month, per currency:
  issued invoice gross minus issued credit gross, payments received.
- `tax_report(service, year) -> str`: per month/currency net, tax,
  gross of issued invoices minus issued credits.
- `client_statement(service, client_id, today) -> str`: documents,
  payments, balances for one client.
- `document_report(service, document_id, today) -> str`: printable
  single-document view with lines and totals.
- `format_money(cents, currency) -> str`: e.g. `USD 1,234.56`;
  negative as `-USD 1,234.56`.

## 7. CSV (`io_csv.py`)

- `export_clients(store) -> str`, `import_clients(store, text) ->
  ImportResult`, same for items. `ImportResult` frozen dataclass:
  `imported: int`, `errors: list[str]` (row-numbered, English).
- Exact headers: clients `name,email,phone,address,tax_id,payment_terms_days,notes`;
  items `sku,name,unit_price_cents,tax_bps,active`.
- Bounded: max 1 MiB input, max 5000 rows; wrong header is a hard
  ValidationError; bad rows are collected, good rows imported, all in
  one transaction per file for the good rows.
- Formula-injection guard on export: cells starting with `= + - @ | %`
  or tab/CR are prefixed with `'`, as are cells starting with one or
  more `'` followed by one of those characters (so `'=SUM(A1)` keeps
  its quote). On import exactly one guard `'` is stripped
  (round-trip preservation). Numbers are never quoted-prefixed.
  Integer literals are digit-bounded; an absurd literal (e.g. 5000
  digits) is a row error, never a raw `ValueError` aborting the
  import.
- `export_invoices_csv(service, today) -> str`: one row per invoice
  with number, client, dates, status, gross/paid/balance cents.

## 8. Web (`web.py`)

`serve(store, host, port, token, **kwargs)` and
`make_server(store, host, port, token, *, max_threads=32,
request_timeout=10.0, max_anonymous_sessions=1000,
max_authenticated_sessions=10000, secure_cookies=False)
-> ThreadingHTTPServer` (for tests). IPv6 literal hosts bind with
`AF_INET6`. Rules, all mandatory:
- Token required: empty/short (<16 chars) token refuses to start.
  Auth via `Authorization: Bearer <token>` (constant-time compare) or
  login form -> session cookie (`HttpOnly`, `SameSite=Strict`,
  random session id, 12h expiry, rotated on login). Token never in
  URLs, links, or logs.
- Per-IP throttling with exponential delay for both login-form and
  failed Bearer attempts (separate buckets); the throttle check,
  credential comparison, and failure recording are atomic under one
  lock. Capped handler threads (semaphore, excess gets 503) and a
  per-connection read timeout (`request_timeout`, default 10s) drop
  slowloris clients.
- Separate anonymous/authenticated session caps: anonymous session
  creation can never evict an authenticated session.
- Any response sent before the request body is fully read (405, bad
  Host, bad Content-Length, ...) carries `Connection: close` and
  closes the connection, so unread body bytes are never parsed as
  the next request. Base-class `send_error` responses carry the same
  security headers and close the connection.
- `secure_cookies=True` adds `Secure` to session cookies (CLI:
  `INVOICEDESK_SECURE_COOKIES=1`). Default off so plain-HTTP loopback
  login works; `X-Forwarded-Proto` is not trusted for this.
- CSRF token on every POST form (per-session, constant-time compare).
- `Host` header allowlist: `127.0.0.1`, `localhost`, `[::1]`, plus
  the bound host if not a wildcard; anything else 403. This applies
  in every mode, including Docker.
- Body cap 256 KiB; strict Content-Length (missing/invalid/negative
  on POST -> 400/411); GET/POST only (405 otherwise).
- HTML escaping everywhere; security headers: CSP `default-src
  'self'`, `X-Content-Type-Options: nosniff`, `X-Frame-Options:
  DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.
- Pages: `/` dashboard, `/clients`, `/items`, `/documents`
  (filter by kind), `/documents/<id>`, `/reports` (aging/dunning),
  `/login`, `/logout`. Forms to create client/item/document (single
  line quick-create is acceptable on web; full multi-line via CLI),
  issue, record payment, void, generate recurring. All mutations via
  POST + CSRF + redirect-after-POST.
- Errors render as friendly English pages, no tracebacks, no SQL.

## 9. CLI (`cli.py`, `__main__.py`, `__init__.py`)

`main(argv=None) -> int`. Global `--db PATH` (default
`invoicedesk.db`). Subcommands: `init`, `seed-demo`, `dashboard`,
`client add|list|show|delete`, `item add|list|delete`,
`quote create|send|accept|reject|convert|expire`,
`invoice create|issue|void|list|show`,
`credit create|issue|void`, `pay`, `payments`, `template create|list|generate`,
`report dashboard|aging|dunning|revenue|tax|statement|document`,
`export clients|items|invoices`, `import clients|items`, `serve`.
- Document creation takes repeatable `--line "description|quantity|unit_price_cents|discount_bps|tax_bps"`
  (last two optional). Strict parsing; bad input -> `Error: ...` on
  stderr, exit 2; domain errors exit 1; success exit 0.
- `--db` is a real argparse option (top level and every subcommand),
  so it is accepted before or after the subcommand but never hijacks
  another option's value (`--name --db x` is a usage error;
  `--name=--db` is the literal value; `--` ends option parsing).
- CSV import reads at most 1 MiB + 1 byte from file/stdin before
  rejecting oversized input. A partial import (some rows bad, good
  rows imported) exits 1; a clean import exits 0.
- Web token only from `INVOICEDESK_TOKEN` environment variable.
- `__init__.py` exposes `__version__ = "1.0.0"`.

## 10. Packaging and docs (Builder D)

`pyproject.toml` (setuptools src layout, zero deps, console script),
`Dockerfile` (python:3.12-slim, non-root, data volume, token required
at runtime, binds 0.0.0.0 inside container only via explicit host),
`.dockerignore`, `.gitignore`, `Makefile` (test/demo/serve/clean),
`.github/workflows/ci.yml` (Python 3.11/3.12, byte-compile + unittest,
read-only permissions), `examples/demo-data.json` (fictional, labelled),
`README.md`, `docs/PRD.md`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`,
`docs/USER_GUIDE.md`, `docs/MEETING.md` (team decision log, no invented
verbatim quotes), `docs/REPORT.md` (placeholder values clearly marked
until the lead fills verified numbers; never fabricate).

## 11. Tests

Each builder ships `unittest` tests for their modules under `tests/`,
runnable via `PYTHONPATH=src python3 -m unittest discover -s tests`.
Tests use temporary directories, deterministic dates, hand-checked
money arithmetic, and cover error paths, not only happy paths.
