# FloristDesk Pro — Build Report

## What was built

A complete local-first flower shop / florist management product:
Python 3.11+ standard library only, single SQLite file, CLI plus a
token-guarded localhost web dashboard.

- Inventory: suppliers, varieties, dated batches (received date +
  shelf-life days, expiry inclusive), FEFO consumption, audited
  stock movements with running balance, waste/shrinkage with reason
  and cost, low-stock / expiring-soon / expired alerts, purchase
  orders with partial receiving that creates batches.
- Catalog: arrangements with stem recipes and addons (vase, card,
  chocolates, ...), computed cost, margin/markup % vs net price,
  stock availability. Addon prices are charged in the arrangement's
  effective unit price (base + qty x addon price).
- Customers: retail/corporate, credit limits enforced at order
  confirmation, on unpaid POS sales and at invoicing (corporate
  limit 0 = cash-only), discounts, payment terms, occasion
  reminders, weekly/biweekly/monthly subscriptions with idempotent
  due-order generation, monthly anchor-day preservation, and
  per-subscription failure isolation (failures reported, others
  still generate). Inactive customers/arrangements block new
  orders/sales/quotes/subscriptions; CLI deactivate commands cover
  suppliers, addons, arrangements, customers, zones and staff.
- Orders: pickup/delivery, zones (fee + minimum), slots with
  capacity and scheduled-time-in-window validation, driver capacity
  by actual delivery-window overlap (slots and unslotted one-hour
  windows symmetric) and florist per-day capacity, recipient
  + card message, substitution notes, full lifecycle, atomic FEFO
  production (future-dated batches not usable before receipt),
  event/wedding deposit gate (deposit/regular payments only),
  hour-tiered cancellation fees with refund-due calculation.
- Quotes: guaranteed minimum enforced at conversion, deposit
  tracking and carry-over to the converted order; only sent/accepted
  quotes convert, valid_until enforced, payments on
  converted/cancelled/expired quotes refused.
- Money: POS-lite sales, invoices (including from orders, with
  order payments carried over by linkage - no double-counted debt,
  no double-listed ledger rows), payments/refunds with
  overpayment guards and CLI refund paths for invoices and sales
  (void requires refund first), arrears aging across open
  invoices, unpaid sales and unpaid cancellation fees, exact 18%
  VAT in integer cents (round half up, net + VAT = gross).
- Staff/shifts with overlap checks and labor cost; reports (sales,
  daily, waste %, expiry risk value, delivery load, production
  sheet, top arrangements, arrears aging, subscriptions due, staff
  hours); CSV import/export (atomic, domain-validated on import -
  enums/ranges/dates/FK, extra fields rejected, formula-injection
  escaped on export) and JSON snapshot backup/restore (atomic,
  FK-checked, complete snapshots only, strict integer version).

## Verification

- Full unittest suite in `tests/` (domain/VAT/cancellation math,
  FEFO/expiry, purchase orders, arrangements, customers/occasions,
  order lifecycle, deposit/cancellation, capacity, quotes,
  subscriptions, sales/invoices/credit, reports, CSV/snapshot
  round-trips, CLI smoke + end-to-end flow, web pages/forms/token).
  Run: `python3 -m unittest discover -s tests -v`.
- `launcher.py --help` smoke-tested; README quickstart executed
  end-to-end on a temp database; `seed-demo` + dashboard verified.

## Design decisions

- Integer cents everywhere; gross prices; VAT split documented in
  README and domain.py.
- All writes in BEGIN IMMEDIATE transactions with state re-checked
  inside; multi-step operations never half-apply.
- Foreign keys enforced; snapshot restore defers FK checks to a
  single validation before commit.
- Dashboard binds loopback only (127.0.0.1/::1/localhost enforced,
  non-loopback hosts refused), requires a 16+ char token (non-ASCII
  token/cookie is a clean 401), escapes all HTML, sends
  no-store/CSP/X-Frame-Options headers. CLI errors are clean
  messages (bad port, port in use, empty --db, huge integers),
  never tracebacks.

## Independent-review fixes

An independent review reproduced defects that are now fixed and
pinned by `tests/test_review_fixes.py`: invoice-from-order
double-counted debt and ignored order payments; payments were
accepted on converted/cancelled quotes; one bad subscription
blocked all generation and monthly subscriptions drifted off their
anchor day; CSV/snapshot import accepted domain-invalid data and an
empty snapshot wiped the database; corporate credit was bypassable
via orders/unpaid sales, which (like cancellation fees) were
invisible to outstanding/arrears; driver capacity was bypassable
via overlapping slots; future-dated batches were consumable; the
dashboard accepted non-loopback hosts; and there was no CLI refund
path for invoices/sales while paid sales could be voided keeping
the money. Confirmed minors (slot-window times, quote expiry/draft
conversion, duplicate phone on update, deposit-gate payment kinds,
inactive entities, uncharged addon prices, low-stock threshold 0,
CSV extra fields/formula injection, quickstart friction) are fixed
in the same pass.

## Known limitations

- Single shop/currency, fixed 18% VAT; no online payments, messaging
  or routing; dashboard is local-only by design.
- Voiding a sale does not restore stems (explicit adjustment does).
- CSV import is per-table; parents must be imported before children.
- No prebuilt EXE ships; build-exe.bat optionally builds one with
  PyInstaller (needs internet for that step only).
