# InvoiceDesk Pro

InvoiceDesk Pro is a self-hosted invoicing system for freelancers and
small businesses: clients, a catalog, quotes, invoices, credit notes,
payments, recurring billing templates, receivables reports, and CSV
import/export — in one zero-dependency Python package with a
command-line interface and a local web UI.

It runs anywhere Python 3.11+ runs, stores everything in a single
SQLite file you own, and needs no account, no subscription, and no
network access. All money is integer cents and all rates are integer
basis points, so totals are exact and reproducible — never floating
point.

> Demo data shipped with the product is fictional and labelled as such.
> This README makes no claims about customers, revenue, or results.

## Features

- **Clients and catalog** — contact details, tax ids, per-client payment
  terms; SKUs with unit prices and tax rates.
- **Quotes** — draft, send (allocates `QTE-YYYY-NNNN`), accept, reject,
  expire, and convert an accepted or sent quote into a draft invoice.
- **Invoices** — draft, issue (allocates `INV-YYYY-NNNN`, due date from
  the client's payment terms), void under strict rules, and derived
  statuses: `paid`, `partially_paid`, `overdue`.
- **Credit notes** — issued against a specific invoice, capped at the
  invoice's current balance (total minus payments minus earlier
  credits); voiding frees the amount.
- **Payments** — cash, card, bank transfer, check, or other; overpayment
  beyond the current balance is rejected inside the transaction.
- **Recurring templates** — weekly or monthly; generation creates draft
  invoices for human review (never auto-issued) and is idempotent.
- **Reports (Markdown)** — dashboard, receivables aging buckets, dunning
  stages, revenue and tax by month, client statements, printable
  documents. Reports group by currency and never sum across currencies.
- **CSV import/export** — clients, items, and an invoice register, with
  spreadsheet formula-injection guards and row-numbered import errors.
- **Web UI** — token-authenticated local web interface with CSRF
  protection, login and Bearer-token throttling, security headers,
  and a Host allowlist.
- **Audit log** — table, record id, action, and timestamp for mutations;
  field values are never written to the audit log.

## Quick start

No installation is required to try it from a checkout:

```bash
export PYTHONPATH=src
python3 -m invoicedesk --db demo.db seed-demo   # fictional demo data
python3 -m invoicedesk --db demo.db dashboard
python3 -m invoicedesk --db demo.db report aging
```

Or install the console script:

```bash
pip install .
invoicedesk --db invoicedesk.db init
```

## A complete billing flow

```bash
# 1. Add a client (30-day payment terms by default)
invoicedesk client add --name "Acme Example Ltd" \
    --email billing@example.com

# 2. Create a quote. Lines are
#    description|quantity|unit_price_cents[|discount_bps[|tax_bps]]
#    Consulting: 2 x 10000c, 10% discount, 20% tax
#      -> net 18000c, tax 3600c, gross 21600c
#    Hosting:    1 x 5000c, no discount, no tax -> gross 5000c
#    Totals: net 23000c, tax 3600c, gross 26600c (USD 266.00)
invoicedesk quote create --client-id 1 \
    --line "Consulting|2|10000|1000|2000" \
    --line "Hosting|1|5000"

# 3. Send, accept, convert, issue
invoicedesk quote send 1        # allocates QTE-YYYY-0001
invoicedesk quote accept 1
invoicedesk quote convert 1     # creates draft invoice 2
invoicedesk invoice issue 2     # allocates INV-YYYY-0001, sets due date

# 4. Record payments until the balance reaches zero
invoicedesk pay 2 --amount-cents 10000 --method bank_transfer \
    --reference REF-EXAMPLE-1
invoicedesk invoice show 2      # status: partially_paid, balance 16600c
invoicedesk pay 2 --amount-cents 16600 --method card
invoicedesk invoice show 2      # status: paid, balance 0
```

Exit codes are stable for scripting: `0` success, `1` domain error,
`2` usage error. Errors print as `Error: ...` on stderr with no
traceback. The global `--db PATH` option (default `invoicedesk.db`) is
accepted before or after the subcommand.

## Web UI

The web token comes only from the environment — never from a flag, a
URL, or a config file:

```bash
export INVOICEDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
invoicedesk --db invoicedesk.db serve --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/` and log in with the token. Tokens shorter
than 16 characters are refused. Behind a TLS reverse proxy, set
`INVOICEDESK_SECURE_COOKIES=1` so session cookies carry `Secure`. See [docs/SECURITY.md](docs/SECURITY.md)
before exposing the server beyond your own machine; in particular the
Host-header allowlist only accepts loopback names.

## Docker

```bash
docker build -t invoicedesk-pro .
docker run --rm \
    -e INVOICEDESK_TOKEN='<at least 16 characters>' \
    -v invoicedesk-data:/data \
    -p 127.0.0.1:8000:8000 \
    invoicedesk-pro
```

The image runs as a non-root user, stores the database on the `/data`
volume, and refuses to start without `INVOICEDESK_TOKEN`. Publish the
port on the host loopback interface as shown; the Host allowlist
rejects non-loopback host names even in Docker.

## Money, rounding, and dates

- Amounts are integer cents (`unit_price_cents`, `amount_cents`, ...).
- Discount and tax rates are integer basis points (`10000` = 100%).
- Rounding is half-up, applied per line: discount first, then tax on the
  discounted net. Example: 1 x 333c at 50% tax gives tax of 167c
  (166.5 rounds up), gross 500c.
- Dates are ISO `YYYY-MM-DD`; timestamps are ISO-8601 UTC.
- Each document has one currency (3-letter code, default `USD`).
  Reports group by currency and never add different currencies
  together.

## Project layout

```
src/invoicedesk/
    domain.py     validated dataclasses and money arithmetic
    errors.py     exception hierarchy
    store.py      SQLite persistence (WAL, foreign keys, transactions)
    services.py   lifecycle rules, summaries, dashboard, demo seeding
    reports.py    Markdown reports with injection-safe escaping
    io_csv.py     CSV import/export with formula-injection guards
    web.py        token-authenticated local web UI
    cli.py        command-line interface
tests/            unittest suites (standard library only)
docs/             SPEC, PRD, architecture, security, user guide,
                  decision log, and verification report
examples/         fictional, labelled demo data
```

## Development

```bash
make test      # PYTHONPATH=src python3 -m unittest discover -s tests
make compile   # byte-compile sources and tests
make demo      # seed a demo database and print dashboard + aging
make serve     # requires INVOICEDESK_TOKEN in the environment
make clean
```

Continuous integration runs byte-compilation and the full test suite on
Python 3.11 and 3.12 with read-only repository permissions.

## Documentation

- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — task-by-task guide.
- [docs/PRD.md](docs/PRD.md) — product requirements and scope.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — layers and data model.
- [docs/SECURITY.md](docs/SECURITY.md) — threat model and controls.
- [docs/SPEC.md](docs/SPEC.md) — the frozen integration contract.
- [docs/MEETING.md](docs/MEETING.md) — team decision log.
- [docs/REPORT.md](docs/REPORT.md) — verification report.

## Limitations

- Single-operator design: one shared web token, no per-user accounts or
  roles. It is a local tool, not a multi-tenant SaaS.
- No payment gateway, email sending, or PDF generation. The dunning
  report suggests reminder stages but sends nothing.
- Recurring generation creates drafts for review; nothing is issued or
  charged automatically.
- Converting the same quote twice creates two draft invoices; check for
  duplicates before issuing.
- One SQLite file: back it up like any other important file. Stop the
  server (or use SQLite's online backup) before copying a live database.
