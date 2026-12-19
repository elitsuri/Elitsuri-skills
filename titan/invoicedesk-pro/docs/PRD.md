# InvoiceDesk Pro — Product Requirements Document

Version 1.0.0. This document describes what the product must do and,
just as explicitly, what it must not do. The frozen technical contract
is [SPEC.md](SPEC.md); where the two disagree, SPEC.md wins for
interfaces and this document wins for intent.

## 1. Problem

Freelancers and small businesses need to quote, invoice, credit, and
chase payment without renting their billing history from a SaaS
provider or maintaining a fragile spreadsheet. Spreadsheets silently
mis-round money, cannot enforce lifecycle rules (for example "do not
void an invoice that has payments"), and make receivables aging a
manual chore. Hosted invoicing tools solve those problems but add
accounts, subscriptions, and data-residency questions that a
single-operator business may not want.

## 2. Target user

One operator (or a very small team sharing one login token) billing
business clients in one or a few currencies, comfortable with either a
command line or a simple local web page, who wants the data in a single
file they can back up and move.

Explicitly not the target: multi-tenant SaaS operators, businesses
needing per-employee roles and approval chains, point-of-sale, payroll,
inventory, or double-entry bookkeeping.

## 3. Goals

1. Exact money: integer cents and basis points everywhere; half-up
   rounding per line; no floating point in any total.
2. Enforced lifecycle: quotes, invoices, and credit notes move through
   defined states; illegal transitions are rejected with clear errors.
3. Receivables visibility: dashboard, aging buckets, and dunning stages
   derived from the same numbers the operator sees on each invoice.
4. Portability: one SQLite file, CSV in/out, Markdown reports, zero
   third-party dependencies, Python 3.11+ standard library only.
5. Safe local web access: token authentication, CSRF protection, and
   conservative defaults suitable for a loopback or LAN deployment
   behind the operator's own controls.
6. Scriptability: stable CLI exit codes (0 success, 1 domain error,
   2 usage error) and machine-checkable output.

## 4. Functional requirements

### 4.1 Clients and catalog

- Create, list, show, and delete clients with name, email, phone,
  address, tax id, payment terms (0-365 days), and notes.
- A client referenced by any document or recurring template cannot be
  deleted.
- Catalog items have a unique SKU, name, unit price in cents, tax rate
  in basis points, and an active flag.

### 4.2 Documents

- Three kinds: quote, invoice, credit note. Each has at least one line;
  each line has description, quantity, unit price, discount rate, and
  tax rate.
- Drafts carry no number. Sending a quote allocates `QTE-YYYY-NNNN`;
  issuing an invoice or credit note allocates `INV-YYYY-NNNN` or
  `CRN-YYYY-NNNN`. Numbers are unique and allocated inside the same
  transaction as the state change.
- Quote lifecycle: draft -> sent -> accepted / rejected / expired /
  void. An accepted or sent quote converts to a new draft invoice that
  copies client, currency, lines, and notes and records its source.
  Converting twice is permitted and documented; each conversion is a
  separate draft the operator must review.
- Invoice lifecycle: draft -> issued -> void (only with no payments and
  no issued credits). Paid, partially paid, and overdue are derived
  from payments, credits, balance, and due date — never stored, so they
  can never disagree with the underlying records.
- Credit notes reference one issued invoice for the same client and
  currency. An issued credit may not exceed the invoice's current
  balance (gross minus payments minus earlier issued credits), so a
  balance never goes negative. Voiding an issued credit note frees
  the credited amount.
- Due date defaults to issue date plus the client's payment terms.

### 4.3 Payments

- Payments record amount, method (cash, card, bank transfer, check,
  other), date, and an optional reference.
- Only issued invoices accept payments, and a payment may not exceed
  the current balance (gross minus payments minus issued credits),
  checked inside the transaction so concurrent entries cannot overpay.

### 4.4 Recurring billing

- Weekly or monthly templates with lines, currency, and payment terms.
- Generation creates one draft invoice per missed period up to today,
  capped at 24 periods per template per run, and is idempotent:
  re-running creates no duplicates. Drafts require human review before
  issuing; nothing is auto-issued or auto-charged.
- Monthly recurrence clamps to month end (Jan 31 -> Feb 28/29, then
  Feb 28 -> Mar 28; clamping is not sticky).

### 4.5 Reports

Markdown reports, all grouping by currency and never summing across
currencies: dashboard, aging (current, 1-30, 31-60, 61-90, 91+ days),
dunning stages (1-7 gentle reminder, 8-30 firm reminder, 31+ final
notice — report only, sends nothing), revenue and tax by month,
client statement, and a printable single-document view. All
user-controlled text is escaped so it cannot inject links, images, or
raw HTML into a rendered report.

### 4.6 CSV

- Export and import clients and items with exact documented headers;
  export an invoice register.
- Imports are bounded (1 MiB, 5000 rows). A wrong header is a hard
  error; bad rows are collected with row numbers while good rows
  import in one transaction.
- Exports neutralize spreadsheet formula injection (leading `= + - @ | %`,
  tab, or CR); imports reverse that quoting so round-trips preserve
  values.

### 4.7 Interfaces

- CLI covering every operation, with repeatable
  `--line "description|quantity|unit_price_cents[|discount_bps[|tax_bps]]"`.
- Web UI for dashboard, clients, items, documents, reports, and the
  common mutations; single-line quick-create on the web is acceptable,
  full multi-line editing is a CLI strength.
- Demo seeding creates fictional, labelled data and is idempotent.

## 5. Non-functional requirements

- Python 3.11+, standard library only, zero install-time dependencies.
- SQLite with WAL and foreign keys on; parameterized SQL only;
  thread-safe store with transactional multi-step operations.
- Text validation rejects control and bidirectional/format characters
  and enforces length bounds; booleans are never accepted as integers;
  no silent string-to-number coercion in the domain layer.
- Web: token of at least 16 characters from the environment only,
  constant-time comparison, session cookies (`HttpOnly`,
  `SameSite=Strict`, 12-hour expiry, rotation on login), per-IP login
  throttling, CSRF tokens on every POST, Host allowlist, 256 KiB body
  cap, strict Content-Length handling, security headers, HTML escaping,
  no tracebacks or SQL in error pages.
- Audit log records table, record id, action, and timestamp only —
  never field values.
- Tests: `unittest`, temporary directories, deterministic dates,
  hand-checked money arithmetic, error paths covered. CI on Python
  3.11 and 3.12 with read-only permissions.

## 6. Out of scope for 1.0.0

- Payment gateways, card storage, bank feeds, and automatic charging.
- Sending email or messages of any kind (including dunning).
- PDF generation and print templates beyond the Markdown document view.
- Multi-user accounts, roles, and permissions.
- Double-entry accounting, tax filing, payroll, and inventory.
- Currency conversion; documents keep their own currency and reports
  never mix currencies.

## 7. Success criteria

The release is acceptable when: the full quote -> invoice -> payment
flow and the credit-note flow produce hand-checked totals; illegal
transitions and overpayments are rejected; recurring generation is
idempotent; CSV round-trips preserve data including formula-like
values; reports escape hostile text; the web UI refuses weak or
missing tokens and enforces its stated controls; and the automated
test suite passes on Python 3.11 and 3.12. Verified numbers belong in
[REPORT.md](REPORT.md), filled from actual runs — never estimated here.
