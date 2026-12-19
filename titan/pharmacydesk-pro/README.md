# PharmacyDesk Pro

Local-first management software for independent pharmacies: products,
batches with expiry tracking, customers, prescriptions, sales with
FEFO (first-expiry, first-out) stock allocation, payments, purchase
orders, recalls, stock counts, reports, CSV import/export, a command
line interface, and a small local web interface.

PharmacyDesk Pro runs entirely on your own computer. It uses Python
3.11+ standard library only and stores everything in a single SQLite
database file. No cloud account, no subscription server, and no
internet connection are required for day-to-day operation.

> PharmacyDesk Pro is an operations tool. It is not medical advice
> and it is not a substitute for regulated pharmacy systems where the
> law requires them. Always follow your local pharmacy regulations.

## Price

**$49** - one-time price for the packaged product.

## Features

- **Products and suppliers** - SKU-based catalogue (case-insensitive
  unique SKUs), categories (`otc`, `prescription`, `controlled`,
  `vitamin`, `personal_care`, `device`, `other`), reorder points,
  taxable / prescription-required / controlled flags. The
  `controlled` category always derives controlled +
  prescription-required, and the `prescription` category always
  derives prescription-required.
- **Batches and expiry** - lot and expiry tracking per batch. Stock is
  allocated FEFO: earliest expiry first. Expired, quarantined, and
  recalled batches are never sold. A batch that expires today is still
  sellable today; it becomes expired the next day.
- **Customers and prescriptions** - customer records with allergy
  notes, prescriptions with per-item quantities, dosage instructions,
  and refills. Dispensing is checked against the prescription:
  customer, validity dates, remaining quantity, and status.
- **Allergy guard** - if a customer's allergy text contains the
  product name or manufacturer as a whole word (ignoring case,
  accents, and zero-width characters), the sale is blocked with a
  clear error.
- **Sales and payments** - multi-item sales, tax in basis points,
  payments by cash, card, transfer, insurance, or other, balances and
  arrears tracking. Sales are voided, never deleted, so the audit
  trail survives.
- **Purchase orders** - draft, order, partial receipt, and full
  receipt, with batches created automatically on receipt.
- **Recalls and quarantine** - recall a batch so it can never be sold
  again, or quarantine it temporarily and release it later.
- **Stock counts** - snapshot expected quantities, record counted
  quantities, and apply variances with a movement trail. Counted
  batches are frozen for sales, receipts, adjustments, and void
  returns while the count is open.
- **Reports** - dashboard, low stock with suggested order quantities,
  expiry report, sales report by category and top products, arrears,
  prescriptions, suppliers, and stock movements.
- **CSV import/export** - every table can be exported and imported,
  with formula-injection protection on export and atomic,
  all-or-nothing validation on import.
- **Exact money** - all money is stored and calculated as integer
  cents. No floating-point money anywhere.
- **Local web interface** - dashboard, products, batches,
  prescriptions, sales, and reports in the browser, protected by a
  token, CSRF checks, and strict security headers.

## Requirements

- Python 3.11 or newer (standard library only; nothing to pip-install
  for the application itself).
- Windows, macOS, or Linux.

## Install on Windows

1. Install Python 3.11+ from <https://www.python.org/downloads/> and
   tick **"Add python.exe to PATH"** during setup.
2. Unzip the PharmacyDesk Pro package to a folder, for example
   `C:\PharmacyDeskPro`.
3. Double-click **`install.bat`** once. It creates a local virtual
   environment and installs the `pharmacydesk` command into it.
4. Double-click **`run.bat`** to start the local web interface, then
   open <http://127.0.0.1:8771/> in your browser.

To build a standalone Windows executable instead, double-click
**`build-exe.bat`**; it produces `dist\pharmacydesk.exe` using
PyInstaller (installed into the virtual environment by that script).

## Install on macOS / Linux

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install .
pharmacydesk --help
```

Or run without installing, from the project folder:

```bash
PYTHONPATH=src python3 -m pharmacydesk --help
```

## Quickstart

The global `--db` option goes **before** the subcommand. If you omit
it, PharmacyDesk Pro uses the `PHARMACYDESK_DB` environment variable,
or `pharmacydesk.db` in the current folder.

```bash
# 1. Create the database
pharmacydesk --db pharmacydesk.db init

# 2. Load fictional demo data (only works on an empty database)
pharmacydesk --db pharmacydesk.db demo

# 3. See the dashboard: stock, expiry warnings, sales, arrears
pharmacydesk --db pharmacydesk.db dashboard

# 4. Browse the catalogue and the key reports
pharmacydesk --db pharmacydesk.db product list
pharmacydesk --db pharmacydesk.db report low-stock
pharmacydesk --db pharmacydesk.db report expiry

# 5. Start the local web interface (default port 8771)
pharmacydesk --db pharmacydesk.db serve --host 127.0.0.1 --port 8771
```

Then open <http://127.0.0.1:8771/> in your browser.

Item syntax for sales, prescriptions, and purchase orders uses a
repeatable `--item` option:

```text
sale / dispense:   --item PRODUCT_ID:QTY
prescription:      --item PRODUCT_ID:QTY:REFILLS
purchase order:    --item PRODUCT_ID:QTY:COST
```

See [docs/USER_GUIDE.md](docs/USER_GUIDE.md) for every command.

## Configuration

| Environment variable   | Purpose                                             |
| ---------------------- | --------------------------------------------------- |
| `PHARMACYDESK_DB`      | Path to the SQLite database file.                   |
| `PHARMACYDESK_TOKEN`   | Access token for the web interface.                 |

Pharmacy name, currency, tax rate (basis points), and the expiry
warning window are stored in the database and managed with
`pharmacydesk settings show` and `pharmacydesk settings set`.

## Security

PharmacyDesk Pro is local-first: your data stays in one SQLite file
on your machine. The web interface binds to localhost by default,
refuses a non-localhost bind without a token (or with a token
shorter than 16 characters), strips the query token from the URL
with a 303 redirect after setting a 12-hour cookie, compares
tokens in constant time, requires a CSRF token on every form
submission, sets
`Content-Security-Policy: default-src 'self'`, `X-Content-Type-Options:
nosniff`, and `X-Frame-Options: DENY`, escapes all HTML output, and
caps request bodies at 1 MB. Back up the database file like any
important business document. Full details: [docs/SECURITY.md](docs/SECURITY.md).

## Documentation

- [docs/PRD.md](docs/PRD.md) - product requirements
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - technical design
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) - every command and workflow
- [docs/SECURITY.md](docs/SECURITY.md) - security model
- [docs/MEETING.md](docs/MEETING.md) - team design meeting transcript
- [docs/REPORT.md](docs/REPORT.md) - build report
- [examples/demo-data.json](examples/demo-data.json) - fictional demo data

## License

MIT License. Copyright (c) TITAN Software Labs. See [LICENSE](LICENSE).
