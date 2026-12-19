# RepairDesk Pro — User Guide

RepairDesk Pro keeps one SQLite file per shop. Every command takes
`--db PATH` (default behavior per `--help`); examples below use
`shop.db`. Amounts are typed as decimals (`49.90`) and stored exactly
as cents. Dates are `YYYY-MM-DD`.

## First run

```bash
export PYTHONPATH=src
python -m repairdesk --db shop.db init
python -m repairdesk --db shop.db demo     # optional fictional data
python -m repairdesk --db shop.db dashboard
```

The demo data is entirely fictional and `DEMO`-prefixed, and the
command refuses to run if customers (or demo entities) already exist,
so it can never mix into real records. Seeding is atomic: if it
fails, the database is left exactly as it was and can be retried.
Use a throwaway database file to explore.

## Daily workflow

### 1. Intake
```bash
python -m repairdesk --db shop.db customer-add "DEMO Customer" --phone 050-0000000
python -m repairdesk --db shop.db device-add 1 --kind phone --brand DEMO --model X1
python -m repairdesk --db shop.db ticket-open 1 "Cracked screen" --priority high
```
The due date is set from priority (urgent +1d, high +3d, normal +7d,
low +14d) unless you pass an explicit due date. Assign a technician
with `ticket-assign`; the system refuses if that technician is at
their open-ticket capacity.

### 2. Diagnosis and estimate
```bash
python -m repairdesk --db shop.db ticket-status 1 diagnosing
python -m repairdesk --db shop.db ticket-estimate 1 149.90
python -m repairdesk --db shop.db ticket-status 1 awaiting_approval
# after the customer agrees:
python -m repairdesk --db shop.db ticket-estimate-approve 1
python -m repairdesk --db shop.db ticket-status 1 in_repair
```
Repair cannot start from `awaiting_approval` without approval, and
changing the estimate afterwards resets the approval — so the customer
always approves the number that is actually charged against. If no
estimate is needed, `diagnosing → in_repair` is allowed directly.

### 3. Repair: parts and labor
```bash
python -m repairdesk --db shop.db part-add DEMO-SCR-1 "Screen" 49.90 --stock 5
python -m repairdesk --db shop.db ticket-part-add 1 1 1
python -m repairdesk --db shop.db ticket-labor 1 80.00
```
Adding a part decrements stock immediately and snapshots the price, so
later price changes never rewrite an existing ticket. If stock cannot
cover the quantity, the command fails and nothing changes.
`ticket-part-remove` returns the stock. `part-low-stock` lists parts
at or below their reorder level; `part-restock` adds stock.

### 4. Quality check, pickup, payment
```bash
python -m repairdesk --db shop.db ticket-status 1 quality_check
python -m repairdesk --db shop.db ticket-status 1 ready
python -m repairdesk --db shop.db ticket-pay 1 129.90 --method card
python -m repairdesk --db shop.db ticket-status 1 delivered
python -m repairdesk --db shop.db ticket-show 1
```
`ticket-show` prints the full picture: device, customer, parts,
payments, balance, and the audit history of every status change.
Overpayment is allowed and shows as credit. Delivering stamps the
delivery date, which starts the warranty clock (default 90 days).

### 5. Cancellation
Cancelling a ticket returns its parts to stock exactly once. The part
lines stay visible on the ticket, flagged as returned, and are
excluded from charges. A cancelled ticket cannot change state again.

### 6. Warranty returns
```bash
python -m repairdesk --db shop.db ticket-warranty-claim 1
```
From a delivered ticket still inside its warranty window this creates
a high-priority claim ticket on the same device. Labor is forced to 0
and parts are charged 0, so the claim balance is always 0. Outside the
window — or on a ticket that is itself a claim — the command errors.
There is no limit on the number of claims per original ticket inside
the warranty window; each claim is its own zero-charge ticket.
Payments are not accepted on warranty tickets (they are zero-charge),
and a claim is refused if the device or customer has been archived.

## Staying on top of the shop

```bash
python -m repairdesk --db shop.db dashboard    # counts, arrears total, revenue this month
python -m repairdesk --db shop.db overdue      # past due, most overdue first
python -m repairdesk --db shop.db arrears      # who still owes, largest first
python -m repairdesk --db shop.db workload     # open tickets vs capacity per technician
python -m repairdesk --db shop.db revenue 2026-12
python -m repairdesk --db shop.db turnaround 2026-12
python -m repairdesk --db shop.db report arrears  # one Markdown report per kind: dashboard|arrears|overdue|workload|low-stock
```

Arrears means non-cancelled tickets past intake (`received`) with a
balance above 0 — work you have started or finished that is not fully
paid. Turnaround shows the average days from received to delivered
*together with how many tickets it is based on*; with no delivered
tickets in the period it says so instead of inventing a number.

## Web UI

```bash
python -m repairdesk --db shop.db serve
```

Open `http://127.0.0.1:8765/`. If you did not set a token, one is
printed once in the terminal at startup — paste it into the login
page. The UI covers the dashboard, ticket list and detail (including
status changes), customers, parts, arrears, and overdue. For a
counter tablet on your own network, set `REPAIRDESK_TOKEN` to a long
random value (at least 12 characters; shorter tokens are refused) and
bind your LAN address explicitly; binding beyond loopback without a
token is refused. Logging in again invalidates the previous browser
session. See SECURITY.md before exposing it further.

## Import and export

```bash
python -m repairdesk --db shop.db export customers --out customers.csv
python -m repairdesk --db shop.db import parts parts.csv
```

Customers, technicians, parts, and payments can be exported and
imported. Imports report row-level errors (bad rows are listed and
create nothing, good rows still load) and skip exact-duplicate
payments. Exports are safe to open in a spreadsheet: cells that could
be interpreted as formulas are neutralized, and re-importing an
export preserves the original values. Writing an export or report
over the database file itself is refused.

## Housekeeping

- **Archive, don't delete.** `customer-archive`, `device-archive`,
  `technician-archive`, `part-archive` retire records while keeping
  history. Archiving is refused while open tickets depend on the
  record (parts are the exception: existing ticket lines keep their
  snapshot price).
- **Backup** by copying the `.db` file while the program is not
  running, or on a schedule. Restoring is copying it back.
- **Errors** exit with code 2 and a plain-language message; nothing is
  half-saved when a command fails.
