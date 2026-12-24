# BikeDesk Pro

Local-first management software for a **bicycle repair shop** —
tune-ups, brake and drivetrain service, wheel truing and building,
suspension service, e-bike diagnostics, custom builds and safety
checks. One SQLite file, Python standard library only, no accounts,
no cloud, no network calls. Your workshop data never leaves your
computer.

## Quick start

**Windows:** double-click `install.bat` once, then `run.bat`. The
dashboard opens in your browser at `http://127.0.0.1:8765/`
(localhost only).

**Any platform with Python 3.11+:**

```bash
python3 launcher.py demo-seed     # optional: load demo data
python3 launcher.py serve --open  # dashboard
python3 launcher.py --help        # all 132 CLI commands
```

Try the demo: `demo-seed` loads a fictional workshop (North Loop
Cycle Workshop) with customers, mechanics, a labor catalog, parts
inventory, three registered bikes and three repair jobs. Seeding
needs an empty database and is a no-op when the demo is already
loaded.

## What it does

### Bike registry

Every bike gets a permanent tag (`BIK-000001`, never reused) and a
unique serial number — padded or respelled variants (`WTU 123`,
`wtu-123`, `WTU0123456A` for `WTU123456A`) count as the same serial, and a retired serial can never
be registered again. Brand, model, type (road, mountain, hybrid,
e-bike, cargo, kids, BMX, gravel, touring, folding, track), frame
size, wheel size, colour, model year, declared/insurance value with
currency, condition grade and report, photo filename references,
owner (or shop-owned `for_sale`), and next-service-due date. While a
job is open on a bike, its owner, serial and declared value are
frozen and the bike cannot be marked sold, disposed or lost, so the
record cannot diverge from the intake snapshot that claims are
capped against; a bike also cannot be transferred to an inactive
customer. Full history per bike.

### Repair jobs with a guarded pipeline

Thirteen job kinds on one guarded pipeline:

```
intake → diagnosed → estimate approved → in repair
       → quality check → ready → delivered
```

plus `on_hold` (resumes where it left off), `cancelled` (only
before repair starts, and only once collected money is refunded),
`unclaimed` and `disposed`. Stages cannot be skipped. Event dates
(diagnosed, ready, delivered, collection warnings, unclaimed,
disposed) are recorded on the day they happen: an `--as-of` /
`--warned-on` date in the past is rejected just like a future one,
so a ready date can never be backdated to invent storage fees or
void the disposal protection. (Computation dates such as storage
accrual and reports may still look backwards.) The estimate
approver (`--approved-by`) is recorded on the job. Repair cannot
start until the customer has **approved the estimate** and the
**deposit** (configurable percent, rounded up) is collected. The
estimate and approved amount can never undercut the job total, so a
nominal approval cannot shrink the deposit gate. Labor lines or
parts added after approval raise the deposit due in step, and the
gate is re-checked entering quality check, at ready, and on resume
from hold — a refund after repair starts (including while on hold
from repair) cannot drop held money below the deposit due.

### Quality-control gate

Log each QC check: brakes, gears, wheels true, fasteners torqued,
test ride done, and a safety score (0–100). Each check's verdict
and the threshold it was judged under are frozen on the check
itself, so changing QC settings later can neither retro-pass a
failed check nor retro-fail a passing one. A job cannot be marked
ready until the latest check in the current epoch passes (default:
all five checks plus safety score ≥ 80; minimum passing checks
configurable). Sending a job back for rework is counted and
**invalidates any earlier QC pass, even one logged the same day** —
only checks from the new epoch can pass the gate.

### Labor and parts inventory

A labor catalog with flat rates (tune-up 85.00) and hourly rates
(e-bike diagnostics billed by the minute, rounded half up to the
cent). Parts inventory by SKU with stock, reorder point, cost and
price, supplier, and a logged stock move for every change
(opening, receive, consume, return, sale, adjustment, waste).
Parts can only be consumed once repair has legitimately started
(in repair or quality check — never before the deposit gate or
while on hold), decrement stock exactly once under idempotency
keys, and `job-consume-parts` consumes several lines
all-or-nothing: if any line is short, nothing is consumed. Stock
can never go negative. Low-stock alerts at the reorder point.

### Money — integer cents, always

No floats anywhere. Deposits, payments and refunds are capped at
the balance; idempotency keys make retries safe, and concurrent
payments cannot over-collect. Refunds respect method buckets: gift
money returns to a live same-currency gift card, account money
comes off the account, external money goes back externally.
Customers can have credit accounts with limits, settled on account
(including by gift card; an expired card can neither pay nor
settle). Gift cards use an exactly-once ledger with expiry — a
future `as_of` date can never expire a card, invent storage fees or
mark a bike unclaimed. Gift money is refunded only onto the very
card it was redeemed from, up to that card's net redemption, never
onto a fresher card; a stray `gift_card_id` on a non-gift payment,
refund or settlement is rejected. Sequential VAT
invoices (`INV-000001`) and credit notes (`CRN-000001`) — numbers
never reused, not after a void, not after restoring an older
backup. Supplementary invoices cover growth after first invoicing;
a credit note cannot take the invoiced total below money already
paid (refund first); retail returns after invoicing issue a credit
note automatically so invoiced gross always equals what the
customer kept. Currencies are never mixed or converted, and every
report groups by currency.

**Worked example.** A tune-up is 8,500 cents flat. The customer
approves an 8,500-cent estimate; at the default 30% deposit the
deposit due is 2,550 cents. During repair a chain at 3,499 cents
is fitted: the total becomes 11,999 cents and the deposit due
rises to ceil(30% × 11,999) = **3,600 cents**, so quality check is
blocked until the extra 1,050 cents is held. Hourly labor: 45
minutes of e-bike diagnostics at 9,000 cents/hour is
9,000 × 45 / 60 = **6,750 cents**. Every step is integer
arithmetic — no float ever touches money.

### Retail, claims, unclaimed bikes

Sell parts and accessories over the counter, with percentage or
fixed discounts allocated across lines by largest remainder, and
returns refunding each line's exact discounted share to the cent
(partial returns always sum to the line net). Damage/loss/theft
claims freeze the bike's declared value, currency and cap
multiplier at job intake and enforce one aggregate liability cap
across all claims on a job — including the zero-cap case (a zero
multiplier), which stays zero rather than falling back to the
declared value. Ready bikes accrue storage fees after a free
period (accrual is idempotent per day, the daily rate is frozen on
each accrual; the free period, disposal notice/warnings/grace and
QC minimum-checks policy are frozen onto the job when it becomes
ready, so later setting changes never rewrite them); only
collection warnings recorded after the free period count toward
disposal, and disposal needs the notice period, the minimum
warnings and a final-warning grace period, writing off the
remaining balance.

### Mechanics, shifts and payroll

Mechanic assignments by stage (diagnosis, brakes, drivetrain,
wheels, suspension, e-bike, assembly, finishing, quality check) —
a stage pays piece rate once per job, and a rework assignment
(which needs an actual rework cycle) pays once per stage per
rework cycle, and assignments can only
start while the job is in repair or quality check, so piece pay
cannot be created before the deposit gate or after the bike is
ready. Shifts have overlap protection and future shifts earn
nothing until their day arrives. Payroll is hourly + piece-rate +
commission, with every rate snapshotted when recorded so later
rate changes never rewrite history, commission net of refunds (a refund reverses
commission from whoever earned it on the original payments,
whatever staff id the refund was recorded with) — and a mechanic
never ultimately earns both piece rate and commission on the same
job: commission earned before a piece assignment finishes is paid
in its period and clawed back in the finishing period. Certification expiry warnings included. Delivery
automatically creates a next-service reminder (configurable
interval) and updates the bike's next-service-due date; due and
overdue reminders are listed by date.

### Reports and data exchange

Summary, revenue by method, jobs, WIP/aging with overdue promises,
service mix, bike registry, inventory value and low stock,
technician productivity, payroll, gift cards, claims, unclaimed/
storage, invoices with VAT totals, customer balances, expenses,
QC/rework, retail, reminders and end-of-day reconciliation — all
grouped by currency, never mixed. CSV export (formula-injection
safe, active rows only, and the formula escape is undone on import
so an exported file round-trips exactly) and all-or-nothing import
for customers, staff, labor, parts, bikes and expenses. JSON backup/restore is validated
fail-closed with cross-table reconciliation (gift payments against
the gift ledger, claim caps against the frozen declared value,
invoice gross against job/sale totals, stock ledger chains, QC
epoch coherence, job totals against lines + parts + storage,
sequence high-water marks merged, retired identifiers honoured,
settings replaced wholesale from a validated complete set — an
incomplete settings set is rejected, never merged with the
target's policy): corrupt, foreign or inconsistently tampered
backups are rejected before anything is written. Validation
catches inconsistency, not authorship: a backup is unsigned, so a
consistently rewritten backup cannot be told from a genuine one.
Protect the backup file like the database itself.

## CLI examples

```bash
python3 launcher.py customer-add "Maya Chen" --phone 555-0111 \
    --email maya@example.com --credit-limit-cents 100000
python3 launcher.py bike-add --customer-id 1 --serial WTU123456A \
    --brand Trek --model "Domane AL 2" --type road \
    --declared-value-cents 120000
python3 launcher.py job-create 1 1 tune_up \
    '[{"service_code":"TUNE","quantity":1}]'
python3 launcher.py job-advance 1 diagnosed
python3 launcher.py job-set-estimate 1 8500
python3 launcher.py job-approve-estimate 1 --approved-by "Maya Chen"
python3 launcher.py job-collect-deposit 1
python3 launcher.py job-advance 1 in_repair
python3 launcher.py job-consume-parts 1 \
    '[{"sku":"CHAIN-11S","quantity":1}]'
python3 launcher.py job-advance 1 quality_check
python3 launcher.py job-qc-log 1 95
python3 launcher.py job-advance 1 ready
python3 launcher.py invoice-issue job 1
python3 launcher.py backup --out backup.json
```

Money arguments are integer cents (8500 = 85.00). Run
`python3 launcher.py --help` for all 132 commands.

## Settings

`settings` / `settings-set key=value`: shop name, currency, VAT
(bps), deposit percent, free storage days, storage fee per day,
disposal notice period, minimum warnings and grace days, claim cap
multiplier (bps), gift-card expiry days, QC minimum checks and
minimum safety score, next-service interval, reminder warning
horizon, timezone.

## Data and safety

- Single SQLite database (`bikedesk.db` by default; `--db` or
  `BIKEDESK_DB` to relocate). Back it up with the `backup` command
  or by copying the file.
- All mutations are transactional (`BEGIN IMMEDIATE`, one
  re-entrant lock): a rejected operation leaves no half-written
  records, and concurrent payments cannot over-collect a balance.
- The dashboard binds `127.0.0.1` only, rejects foreign `Host`
  headers, and is read-only.
- A corrupt or foreign database file is refused, never silently
  replaced.
- Backup validation catches inconsistency, not authorship (the
  backup is unsigned); protect the backup file like the database
  itself.
- Schema-1 database files and backups are migrated/restored
  automatically (storage-fee rate type, frozen policy columns,
  identifier folding); frozen-policy evidence checks that a
  schema-1 backup cannot evidence are skipped for those legacy
  jobs only, with every other check still applied.

## Development

```bash
python3 -m unittest discover -s tests -v   # 401 tests
```

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (needs internet once to download PyInstaller; the app
itself runs fully offline from source).

## License

Proprietary, single-business use — see `LICENSE`.
© TITAN Software Labs.
