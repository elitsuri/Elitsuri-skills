# InvoiceDesk Pro — User Guide

Version 1.0.0. This guide walks through the everyday tasks. For the
full command list run `invoicedesk --help` or
`invoicedesk <command> --help`.

## Conventions used everywhere

- **Money is integer cents.** `--amount-cents 16600` means 166.00 in the
  document's currency. There are no decimal amounts anywhere.
- **Rates are basis points.** `1000` = 10%, `2000` = 20%, `10000` = 100%.
- **Document lines** use one repeatable option:
  `--line "description|quantity|unit_price_cents[|discount_bps[|tax_bps]]"`.
  The last two fields are optional and default to 0. Quote the value so
  your shell does not split it.
- **Dates** are `YYYY-MM-DD`.
- **Database:** `--db PATH` selects the SQLite file (default
  `invoicedesk.db`) and may appear before or after the subcommand. It
  never consumes another option's value: `--name --db x` is a usage
  error, while `--name=--db` sets a name that literally starts with
  dashes.
- **Exit codes:** 0 success, 1 domain error (for example an illegal
  state change), 2 usage error (bad arguments or a malformed `--line`).
  Errors look like `Error: ...` and never show a traceback.

## Getting started

```bash
invoicedesk --db invoicedesk.db init
invoicedesk --db invoicedesk.db dashboard
```

To explore with fictional, labelled demo data instead:

```bash
invoicedesk --db demo.db seed-demo
invoicedesk --db demo.db dashboard
invoicedesk --db demo.db report aging
```

Seeding is idempotent: running it twice changes nothing the second
time. Keep demo data in its own database file, never mixed with real
billing.

## Clients

```bash
invoicedesk client add --name "Acme Example Ltd" \
    --email billing@example.com --payment-terms-days 30 \
    --tax-id "EXAMPLE-TAX-1" --address "1 Example Street"
invoicedesk client list
invoicedesk client show 1
invoicedesk client delete 1
```

Payment terms drive the default invoice due date. A client that has
documents or recurring templates cannot be deleted; the command fails
with a conflict error instead of orphaning billing history.

## Catalog items

```bash
invoicedesk item add --sku CONSULT-01 --name "Consulting hour" \
    --unit-price-cents 10000 --tax-bps 2000
invoicedesk item list
invoicedesk item list --active-only
invoicedesk item delete 1
```

SKUs are unique and may contain letters, digits, dot, underscore, and
hyphen. Add `--inactive` to retire an item without deleting it. The
catalog is a price reference; document lines always carry their own
description and price, so later catalog changes never rewrite issued
documents.

## Quotes

```bash
invoicedesk quote create --client-id 1 \
    --valid-until 2026-02-15 \
    --line "Consulting|2|10000|1000|2000" \
    --line "Hosting|1|5000"
invoicedesk quote send 1      # allocates QTE-YYYY-0001
invoicedesk quote accept 1    # or: quote reject 1
invoicedesk quote convert 1   # creates a new draft invoice
invoicedesk quote expire      # expire sent quotes past valid-until
```

Totals are computed per line with half-up rounding: discount first,
then tax on the discounted net. The example above totals net 23000c,
tax 3600c, gross 26600c.

Converting the same quote twice creates two draft invoices. That is
allowed deliberately (for example, split billing), but check before
issuing so a client is never billed twice by accident. The converted
draft has no issue/due date yet; both are set when you issue it, so
converting early never makes an invoice born overdue.

## Invoices and payments

```bash
invoicedesk invoice create --client-id 1 --line "Hosting|1|5000"
invoicedesk invoice issue 2                 # due date from client terms
invoicedesk invoice issue 3 --due-date 2026-03-01
invoicedesk invoice list
invoicedesk invoice list --status issued --client-id 1
invoicedesk invoice show 2
invoicedesk pay 2 --amount-cents 10000 --method bank_transfer \
    --reference REF-EXAMPLE-1
invoicedesk payments 2
invoicedesk invoice void 4
```

Invoice status is derived: `issued`, then `partially_paid` once money
or credit arrives, `paid` at zero balance, `overdue` when the due date
passes with the full balance outstanding. Payments cannot exceed the
current balance. An invoice can be voided only while it has no
payments and no issued credit notes; otherwise use a credit note.

Payment methods: `cash`, `card`, `bank_transfer`, `check`, `other`.
`--paid-on YYYY-MM-DD` backdates a payment; it defaults to today.

## Credit notes

```bash
invoicedesk credit create --client-id 1 --source-document-id 2 \
    --line "Hosting credit|1|5000"
invoicedesk credit issue 5    # allocates CRN-YYYY-0001
invoicedesk credit void 5     # frees the credited amount again
```

A credit note targets one issued invoice for the same client; its
currency defaults to the invoice currency (`--invoice-id` is accepted
as an alias for `--source-document-id`). Issued credits against an
invoice may not exceed the invoice gross total. The invoice balance
drops by the credited amount, and a fully credited-and-paid invoice
shows as `paid`.

## Recurring billing

```bash
invoicedesk template create --client-id 1 --name "Monthly hosting" \
    --frequency monthly --next-run 2026-02-01 \
    --line "Managed hosting|1|5000"
invoicedesk template list
invoicedesk template generate
```

Generation creates one **draft** invoice per missed period up to today
(at most 24 per template per run) and advances the next run date.
Running it again creates no duplicates. Review each draft, then issue
it with `invoice issue`. Nothing is issued or charged automatically.
Monthly templates clamp to month end: a Jan 31 template runs Feb 28
(or 29), then Mar 28.

## Reports

All reports print Markdown to stdout; redirect to a file to keep or
share them.

```bash
invoicedesk report dashboard
invoicedesk report aging        # current / 1-30 / 31-60 / 61-90 / 91+
invoicedesk report dunning      # suggested reminder stage per invoice
invoicedesk report revenue --year 2026
invoicedesk report tax --year 2026
invoicedesk report statement 1  # one client's documents and balances
invoicedesk report document 2   # printable single-document view
```

Reports group by currency and never add different currencies together.
The dunning report only suggests stages (gentle reminder, firm
reminder, final notice); InvoiceDesk Pro sends no email or messages.

## CSV import and export

```bash
invoicedesk export clients > clients.csv
invoicedesk export items --output items.csv
invoicedesk export invoices > invoice-register.csv
invoicedesk import clients clients.csv
invoicedesk import items items.csv
```

Headers are exact: clients use
`name,email,phone,address,tax_id,payment_terms_days,notes`; items use
`sku,name,unit_price_cents,tax_bps,active`. Imports accept at most
1 MiB / 5000 rows. A wrong header fails the whole import; individual
bad rows are reported with row numbers while good rows import. This
partial import exits with code 1 (a clean import exits 0), so scripts
can tell that the file was not fully clean even though the good rows
landed. Cells that look like spreadsheet
formulas are quoted on export and unquoted on import, so round-trips
preserve values safely. Use `-` as the import path to read stdin.

## Web UI

```bash
export INVOICEDESK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
invoicedesk --db invoicedesk.db serve --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`, log in with the token, and use the
dashboard, clients, items, documents, and reports pages. The token is
read only from the environment and must be at least 16 characters;
without it the server refuses to start. Keep the server on loopback or
behind your own TLS reverse proxy, and note that non-loopback Host
names are rejected by design. Behind a TLS proxy, also set
`INVOICEDESK_SECURE_COOKIES=1` so session cookies carry the `Secure`
attribute (leave it unset for plain-HTTP loopback use). See
[SECURITY.md](SECURITY.md).

## Backup and moving data

Everything lives in the one SQLite file named by `--db`. To back up,
stop the server and copy the file, or use SQLite's online backup.
Treat backups as sensitive billing data. To move to another machine,
copy the file and point `--db` at it; there is no other state.

## Troubleshooting

- `Error: ... requires a subcommand` — add the missing action, for
  example `client list` rather than `client`.
- Exit code 2 with an `--line` message — check the pipe-separated
  format; quantities and prices are unsigned integers, so `1.5` and
  `-100` are rejected.
- Exit code 1 on issue/pay/void — the document is in the wrong state
  or the amount exceeds the balance; `invoice show ID` prints the
  current status and balance.
- `serve` exits immediately — `INVOICEDESK_TOKEN` is unset or shorter
  than 16 characters.
- Browser shows 403 — you browsed to a non-loopback host name; use
  `127.0.0.1` or `localhost`.
