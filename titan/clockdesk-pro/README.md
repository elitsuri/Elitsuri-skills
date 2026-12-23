# ClockDesk Pro

Local-first management software for an **antique clock restoration
studio** — longcase (grandfather), wall, mantel, carriage, cuckoo
and tower clocks. One SQLite file, Python standard library only,
no accounts, no cloud, no network calls. Your studio data never
leaves your computer.

## Quick start

**Windows:** double-click `install.bat` once, then `run.bat`. The
dashboard opens in your browser at `http://127.0.0.1:8765/`
(localhost only).

**Any platform with Python 3.11+:**

```bash
python3 launcher.py demo-seed     # optional: load demo data
python3 launcher.py serve --open  # dashboard
python3 launcher.py --help        # all 141 CLI commands
```

Try the demo: `demo-seed` loads a fictional studio (Heritage Clock
Restoration) with customers, staff, a service catalog, parts
inventory, four clocks and three restoration jobs.

## What it does

### Clock registry
Every clock gets a permanent tag (`CLK-000001`, never reused):
type, maker, circa year, movement type (weight/spring/fusee/…),
serial and dial markings, provenance notes, declared/insurance
value, condition grade and report, and photo filename references.
Full service history per clock, insurance-expiry warnings, and
appraisals with a valuation history per currency.

### Restoration jobs with a guarded pipeline
Eight job kinds — full overhaul, movement service, case
restoration, dial restoration, pendulum/weight work, strike-train
repair, appraisal/valuation, and house calls (movement
removal/installation). Every job walks the same guarded pipeline:

```
intake → assessment → estimate approved → in workshop
       → testing/regulation → ready → delivered
```

plus `on_hold` (resumes where it left off), `cancelled` (only
before workshop work starts, and only once collected money is
refunded) and `unclaimed`. Stages cannot be skipped. Work cannot
start until the customer has **approved the estimate** and the
**deposit** (configurable percent) is collected.

### Regulation/testing gate
Log beat error (ms), amplitude (degrees) and rate deviation
(seconds/day) for each test day. A movement job cannot be marked
ready until it has the configured number of consecutive test days
(default 3) within tolerance (default ±30 s/day, beat error
≤ 50 ms, amplitude ≥ 180°). All thresholds are settings. Readings
cannot be dated before intake, and only readings from the
current testing period count toward the gate — workshop or
earlier-period readings are retained history — so a job can
never be ready on its intake day with the default three test
days; a failed run sends the job back to the workshop, counts
the rework, and restarts the testing period. The thresholds a
job passes under are frozen onto it, as are the disposal
parameters when an unclaimed clock is disposed of, so later
setting changes never rewrite either history.

### Parts inventory
Mainsprings, bushings, hands, dials, weights, pendulums, glass and
more, with a logged stock move for every change, reorder levels
and low-stock alerts, physical stock counts, and parts fitted to a
job decrementing stock exactly once (idempotency keys) while
billing the job.

### Money — integer cents, always
No floats anywhere. Deposits, payments and refunds are capped at
the balance; idempotency keys make retries safe. Customers can
have credit accounts with limits, settled on account. Gift cards /
store credit use an exactly-once ledger with expiry; gift-card
refunds go back onto a live card. Retail goods are always
returnable even when the original tender can no longer take
the refund — a gift card since expired or cancelled, or an
account charge already settled — in which case the refund is
rerouted (to a live same-currency card, the settlement tender,
or an explicit tender) and each leg is recorded. A disposed
job is final: its payments and invoices can no longer be
refunded or voided. Sequential VAT
invoices (`INV-000001`, numbers never reused — not after a void,
not after restoring an older backup) with supplementary and
credit invoices. A job with a live invoice cannot be cancelled
(void the invoice first), a credit cannot take a total below
the amount already paid (refund first), and retail returns
after invoicing issue a credit invoice automatically so the
net invoiced amount always equals what the customer kept;
supplementary/manual credit invoices are job-only, since a
retail sale has no payment path after the till. Currencies are
never mixed or converted — a clock's declared value must be in
the job's currency — and every report groups by currency,
including delivered jobs whose payment was later refunded.

### Retail, claims, unclaimed clocks
Sell restored clocks and parts, with returns refunding each
line's exact discounted share. Damage/loss claims freeze the
clock's declared value (with its currency, the initial job
total and the cap multiplier) and enforce an aggregate
liability cap across all claims on a job. Ready clocks accrue
storage fees after a free period; only collection warnings
recorded after the free-storage period ended count toward
disposal, and disposal is blocked while a balance is open
unless it is explicitly written off
(`job-dispose --write-off-balance`), which records the
write-off and credits any live invoice.

### Staff and payroll
Bench assignments by stage (disassembly, bushing, regulation, …),
shifts with overlap protection, and hourly + piece-rate +
commission payroll — every rate is snapshotted when recorded, so
later rate changes never rewrite history. Certification and
insurance expiry warnings included.

### Reports and data exchange
Summary, revenue, WIP/aging with overdue promises, clock registry,
inventory value, technician productivity, payroll, gift cards,
claims, unclaimed, invoices, customer balances, expenses,
regulation, retail and end-of-day reconciliation. CSV export
(formula-injection safe) and import for customers, staff,
services, inventory, clocks and expenses. JSON backup/restore is
validated fail-closed: corrupt, foreign or inconsistent backups
are rejected before anything is written, and restore never
reissues invoice, ticket, gift-card or clock-tag numbers.
Validation catches inconsistency, not authorship: a backup is
unsigned, so a consistently rewritten backup cannot be told
from a genuine one. Protect the backup file like the database
itself.

## CLI examples

```bash
python3 launcher.py customer-add "Eleanor Hart" --phone 555-0141 \
    --email eleanor@example.com --credit-limit-cents 200000
python3 launcher.py clock-add --customer-id 1 --type longcase \
    --maker "Thomas Grignion" --circa-year 1765 \
    --declared-value-cents 1200000 --photos front.jpg,dial.jpg
python3 launcher.py job-create 1 1 full_overhaul \
    '[{"service_code":"OVERHAUL","quantity":1}]'
python3 launcher.py job-advance 1 assessment
python3 launcher.py job-approve-estimate 1 --approved-by "Eleanor Hart"
python3 launcher.py deposit-collect 1
python3 launcher.py job-advance 1 in_workshop
python3 launcher.py job-advance 1 testing
python3 launcher.py regulation-log 1 10 270 5
python3 launcher.py regulation-status 1
python3 launcher.py report-revenue
python3 launcher.py backup --out backup.json
```

Money arguments are integer cents (85000 = 850.00). Run
`python3 launcher.py --help` for all 141 commands.

## Settings

`settings` / `settings-set key=value`: shop name, currency, VAT
(bps), deposit percent, free storage days, storage fee per day,
disposal notice period and minimum warnings, claim cap
multiplier, gift-card expiry, regulation test days / rate
tolerance / beat-error and amplitude limits, appraisal and
insurance warning horizons, timezone.

## Data and safety

- Single SQLite database (`clockdesk.db` by default; `--db` or
  `CLOCKDESK_DB` to relocate). Back it up with the `backup`
  command or by copying the file.
- All mutations are transactional: a rejected operation leaves no
  half-written records, and concurrent payments cannot
  over-collect a balance.
- The dashboard binds `127.0.0.1` only and is read-only.
- A corrupt or foreign database file is refused, never silently
  replaced.
- Backup validation catches inconsistency, not authorship (the
  backup is unsigned); protect the backup file like the
  database itself.

## Development

```bash
python3 -m unittest discover -s tests -v   # 421 tests
```

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (needs internet once to download PyInstaller; the app
itself runs fully offline from source).

## License

Proprietary, single-business use — see `LICENSE`.
© TITAN Software Labs.
