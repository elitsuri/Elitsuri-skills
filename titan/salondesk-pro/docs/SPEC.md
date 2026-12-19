# SalonDesk Pro - Specification

This document is the contract: entities, fields, invariants, the
CLI and web surface, and error behaviour. The implementation, the
tests, and the user guide all answer to it.

## Conventions

- **Money** is integer cents everywhere: in the database, in flags,
  and in exports. No floating-point money anywhere.
- **Percentages are integer basis points** (bp): 10000 bp = 100%,
  so 1800 bp = 18% VAT and 3000 bp = 30% commission.
- **Prices are net of VAT.** Service, product, and package prices
  and manual-charge subtotals are net cents. When a charge is
  created, VAT is computed on the discounted subtotal as
  round-half-up(subtotal * vat_bp / 10000) with integer arithmetic,
  at the default 1800 bp (18%) unless a manual charge sets
  `--vat-bp`. The VAT and total are frozen on the charge; later
  price changes never rewrite history.
- **Payments and gift-card redemptions are gross amounts**: the
  cents actually handed over or redeemed against a charge's total.
- **Dates** are ISO `YYYY-MM-DD`; **datetimes** are local ISO
  `YYYY-MM-DDTHH:MM` (a space separator is also accepted). The
  salon's local clock is authoritative: stored times are local
  wall-clock, `created_at` uses local time, and an input carrying a
  UTC offset (or `Z`) is converted to local time before storage,
  never silently shifted to UTC.
- **IDs** are positive integers assigned by the database, starting
  at 1. Several commands take the ID as a positional argument
  (`complete 1`, `pay 1`, `statement 1`).
- **Global CLI option**: `--db PATH` comes before the subcommand,
  for example `salondesk --db salon.db dashboard`. If `--db` is
  omitted, `salondesk.db` in the current directory is used.
- **Exit codes**: 0 on success, non-zero on any refused operation,
  with a human-readable error and no partial writes.

## Entities and fields

### Client
`id`, `name` (required, non-empty), `phone`, `email`, `notes`,
`birthday` (optional date), `active`, `created_at`.

### Stylist
`id`, `name` (required), `role` (free text, default `stylist`),
`commission_bp` (default 3000), `active`.

### Service
`id`, `name` (required), `duration_min` (positive integer),
`price_cents` (net, non-negative), `category`, `active`.

### Station
`id`, `name` (required), `active`. Chairs and wash stations are
both stations; the name carries the distinction.

### Appointment
`id`, `client_id`, `stylist_id`, `service_id`, `station_id`,
`start_at`, `end_at` (start plus service duration, snapshotted at
booking), `duration_min` and `price_cents` (snapshots from the
service at booking), `status` (`scheduled`, `confirmed`,
`completed`, `cancelled`, `no_show`), `notes`, `package_id`
(nullable; set when completed against a package), `created_at`.

### Package
`id`, `client_id`, `name`, `total_sessions` (positive),
`used_sessions` (starts 0), `price_cents` (net), `expires_on`
(nullable), `active`. Remaining sessions are derived as total
minus used. A package is not tied to one service in the data
model; its name records what it was sold for, and any completed
appointment for the owning client may consume a session.

### Product
`id`, `sku` (required, unique), `name` (required), `stock`
(non-negative), `cost_cents` (net, informational), `price_cents`
(net), `reorder_level`, `active`.

### Stock movement
`id`, `product_id`, `delta`, `reason`, `created_at`. Append-only
audit trail: initial stock, sales, and manual adjustments each
write a row in the same transaction as the stock change. A reason
can be supplied with `--reason` and is strongly recommended for
manual adjustments.

### Charge
`id`, `client_id`, `appointment_id` (nullable), `description`,
`subtotal_cents` (net), `discount_cents`, `vat_cents`,
`total_cents` (subtotal - discount + VAT), `paid_cents`,
`status` (`open`, `partial`, `paid`, `void`), `due_on` (nullable),
`created_at`, `package_id` / `product_id` / `qty` (nullable; set
when the charge sold a package or a product, so voiding can reverse
the sale). Older databases gain these columns by an idempotent
migration on open.

### Payment
`id`, `charge_id`, `amount_cents` (gross, positive), `method`
(`cash`, `card`, `transfer`, `other` when recorded manually;
`gift_card` rows are created only by gift-card redemption),
`created_at`.

### Waitlist entry
`id`, `client_id`, `service_id`, `preferred_date` (required),
`notes`, `status` (`waiting`, `offered`, `booked`, `cancelled`,
`expired`, `done`), `created_at`. The CLI `waitlist` command lists
entries still `waiting`, earliest preferred date first.

### Gift card
`id`, `code` (unique, required), `client_id` (nullable; the buyer
or holder the card is associated with), `initial_cents` (gross),
`balance_cents` (gross, never negative), `active`. Issuing a card
does not by itself create a charge; record the sale with `charge`
if you want it in the books (see the user guide). Gift-card
amounts are gross: a card sold for 200.00 redeems 200.00.

### Expense
`id`, `description` (required), `amount_cents` (positive),
`category`, `spent_on` (date, defaults to today).

## Invariants

These rules hold after every operation. An operation that would
break one is refused atomically: nothing is written.

1. **No double-booking.** For any two appointments in an active
   status (`scheduled` or `confirmed`) whose intervals
   [start_at, end_at) overlap, they may share neither the same
   stylist nor the same station. Back-to-back appointments do not
   overlap. Completed, cancelled, and no-show appointments never
   block a slot. Rescheduling re-checks, excluding itself.
   Inactive clients, stylists, services, or stations cannot be
   booked.
2. **Appointment lifecycle.** Only an active appointment can be
   rescheduled, cancelled, marked no-show, or completed.
   Completing twice fails atomically.
3. **Completion settles exactly once.** Completing either creates
   exactly one charge from the booked price snapshot, or, with
   `--package`, consumes exactly one package session and creates
   no charge. Never both, never neither.
4. **Package sessions.** `0 <= used_sessions <= total_sessions`.
   A package can only be consumed for its owning client, while
   active, with sessions left, and on or before its expiry date
   when one is set. Buying a package creates exactly one purchase
   charge.
5. **Stock never negative.** A sale or adjustment that would take
   stock below zero is refused in full. Every stock change writes
   a stock-movement row in the same transaction.
6. **No overpay.** Payments on a charge (including gift-card
   redemptions) never exceed `total_cents`. An excessive payment
   is refused, not clipped. Payments must be positive, and void
   or already-paid charges accept no payments.
7. **Void discipline.** Only a charge with no payments can be
   voided. Voiding a package charge deactivates the package (and is
   refused once any session has been used); voiding a product-sale
   charge restores the stock and logs a reversal movement. Void
   charges are excluded from arrears, charged revenue, client
   statement balances (shown as 0), and stylist commissions (an
   appointment whose only charge is void earns none).
8. **Gift-card balance.** `0 <= balance_cents <= initial_cents`.
   A redemption never exceeds the card balance or the outstanding
   amount on the target charge; with no `--amount-cents` it
   redeems the smaller of the two. Redemption decrements the
   balance and records a `gift_card` payment atomically. Cash
   reports (dashboard revenue, monthly payments, profit summary)
   exclude `gift_card` payments: the cash was counted when the
   card was sold, so redemption is never double-counted. A
   `gift_card` payment cannot be recorded manually.
9. **Money integrity.** All cent amounts are integers; a charge's
   total is subtotal minus discount plus VAT with the documented
   rounding; discount never exceeds subtotal.
10. **Referential integrity.** Every foreign key points at an
    existing row, including after a snapshot import (verified
    with a foreign-key check before commit).
11. **Arrears honesty.** Arrears lists exactly the open and
    partial charges with a balance, aged by due date, with exact
    outstanding cents.

## CLI surface

Global form: `salondesk --db PATH <command> [flags]`. Money flags
are integer cents; percentage flags are basis points.

| Command | Arguments | Effect |
|---|---|---|
| `demo` | - | Seed fictional demo data; idempotent (does nothing if clients already exist) |
| `dashboard` | `--date` | Headline numbers for a day (default today) |
| `add-client` | `--name`, `--phone`, `--email`, `--notes`, `--birthday` | Create client |
| `clients` | - | List clients |
| `add-stylist` | `--name`, `--role`, `--commission-bp` | Create stylist |
| `stylists` | - | List stylists |
| `add-service` | `--name`, `--duration-min`, `--price-cents`, `--category` | Create service |
| `services` | - | List services |
| `add-station` | `--name` | Create station |
| `stations` | - | List stations |
| `book` | `--client`, `--stylist`, `--service`, `--station`, `--start`, `--notes` | Book, conflict-checked |
| `appointments` | `--from`, `--to`, `--status` | List appointments in a range |
| `reschedule` | `ID`, `--start` | Move, conflict-checked |
| `cancel` | `ID` | Cancel an active appointment |
| `no-show` | `ID`, `--fee-cents` | Mark no-show; a positive fee creates a charge |
| `complete` | `ID`, `--package ID` | Complete; charge, or consume package session |
| `buy-package` | `--client`, `--name`, `--sessions`, `--price-cents`, `--expires` | Sell package, create purchase charge |
| `packages` | `--client` | List packages |
| `add-product` | `--sku`, `--name`, `--stock`, `--cost-cents`, `--price-cents`, `--reorder-level` | Create product |
| `products` | - | List products and stock |
| `adjust-stock` | `ID`, `--delta`, `--reason` | Adjust stock, never below zero |
| `sell` | `--client`, `--product`, `--qty` | Sell retail: stock down, charge created |
| `charge` | `--client`, `--description`, `--subtotal-cents`, `--discount-cents`, `--vat-bp`, `--due` | Manual charge (subtotal is net) |
| `charges` | `--client`, `--status` | List charges |
| `pay` | `CHARGE_ID`, `--amount-cents`, `--method` | Record gross payment, no overpay |
| `void-charge` | `ID` | Void a charge with no payments |
| `waitlist-add` | `--client`, `--service`, `--date`, `--notes` | Add waitlist entry |
| `waitlist` | - | List waiting entries |
| `gift-card-issue` | `--code`, `--amount-cents`, `--client` | Issue a gift card (no charge created) |
| `gift-card-redeem` | `--code`, `--charge ID`, `--amount-cents` | Redeem against a charge |
| `add-expense` | `--description`, `--amount-cents`, `--category`, `--date` | Record expense |
| `expenses` | - | List expenses |
| `schedule` | `--from`, `--to` (both required) | Appointments in a date range with names |
| `arrears` | - | Open/partial charges with balances, aged |
| `commissions` | `--from`, `--to` | Per-stylist commission for a date range |
| `revenue` | - | Monthly charged, paid, expenses, net cash |
| `statement` | `CLIENT_ID` | Client charges, payments, and balance |
| `low-stock` | - | Products at or below reorder level |
| `export` | `TABLE`, `--out FILE` | Export one table as CSV (stdout without `--out`) |
| `import` | `TABLE`, `FILE` | Import CSV rows into one table, all-or-nothing |
| `snapshot-export` | `--out FILE` | Whole database as one JSON snapshot |
| `snapshot-import` | `FILE` | Replace all data from a JSON snapshot, all-or-nothing |
| `serve` | `--host`, `--port` | Web dashboard, default 127.0.0.1:8765 |

### Commission rule

For a date range, each stylist's commission is the sum of the
booked price snapshots (`price_cents`, net) of their completed
appointments in the range, multiplied by their `commission_bp`,
rounded half-up to whole cents. Package-session completions count
at the appointment's booked price, like any other completion.
Appointments whose only charge was voided are excluded.
The report shows completed count, service revenue, and commission
per stylist.

### Revenue rule

`revenue` reports one row per month: charged totals (non-void
charge totals created that month), cash payments received
(gift-card redemptions excluded; counted at card sale), expenses
spent, and net cash (payments minus expenses). Charged and paid
measure different things and are reported side by side.

### Web surface

`serve` exposes a local dashboard over the same database: dashboard,
clients, appointments (book, complete, cancel), charges (pay),
products, and reports pages. Every web mutation goes through the
same domain rules as the CLI. Authentication is a token: taken
from `SALONDESK_TOKEN` when set (minimum 16 characters), otherwise
generated at startup and printed by the `serve` command. Sign-in
POSTs the token to `/login` (never in a URL) and sets an
`HttpOnly`, `SameSite=Strict` cookie with a 12-hour expiry whose
value is an HMAC of the token; POST forms carry an HMAC-derived
CSRF token. Repeated failed sign-ins from one address are locked
out briefly. See `docs/SECURITY.md`.

### Import and export

- CSV export is per table: `export clients --out clients.csv`.
  Text cells that a spreadsheet would read as formulas are
  neutralised on export and restored on import (see
  `docs/SECURITY.md`). Only whitelisted tables and columns can be
  read or written.
- CSV import inserts rows into one table, all-or-nothing: the
  header must be a subset of the table's columns, and any failure
  writes nothing. It appends; it does not clear the table first.
  An empty cell becomes `''`/the column default for NOT NULL
  columns and null only for nullable columns, so an export imports
  back exactly, empty optional fields included.
- CSV and snapshot imports validate every row against the domain
  invariants (cent/basis-point ranges, status enums,
  discount <= subtotal, paid <= total, total = subtotal - discount
  + VAT, stock and balances in range, package sessions, duration
  1..1440, parseable local dates, `end_at` after `start_at`, text
  length/control-character limits) before writing; a rejection
  names the table, row and field and writes nothing. Import files
  are capped at 20 MB.
- A snapshot is the whole database as one JSON object of
  table-to-rows. Snapshot import replaces all data atomically:
  tables absent from the snapshot are emptied, foreign keys are
  checked before commit, and any failure leaves the database
  untouched. Treat it as a restore, not a merge.
- A snapshot exported from one database and imported into a fresh
  one reproduces the salon exactly, including IDs and balances.

## Error behaviour

- Refused operations exit non-zero, print a clear error naming the
  problem (which resource conflicts, how much stock exists, the
  outstanding amount a payment would exceed), and write nothing.
- Unknown IDs, malformed dates, negative amounts where forbidden,
  duplicate SKUs and gift-card codes, and missing required flags
  are errors, never silent defaults.
- The web dashboard returns domain refusals as an error page with
  the refusal message, not a stack trace.
