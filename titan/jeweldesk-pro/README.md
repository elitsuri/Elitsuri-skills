# JewelDesk Pro

Local-first management software for a **jewellery repair studio** —
ring resizing, stone replacement and resetting, prong retipping,
chain repair and soldering, clasp replacement, polishing and
rhodium plating, engraving, restringing, custom commissions and
written valuations. One SQLite file, Python standard library only,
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
python3 launcher.py --help        # all 151 CLI commands
```

Try the demo: `demo-seed` loads a fictional studio (Hartley
Jewellery Studio) with customers, staff, a service catalog,
materials inventory (gold wire and sheet by the milligram, stones,
clasps, chains), four registered pieces with their stones, and
three repair jobs. Seeding needs an empty database and is a no-op
when the demo is already loaded.

## What it does

### Piece registry and stones
Every piece gets a permanent tag (`JWL-000001`, never reused):
type (ring, necklace, bracelet, earrings, pendant, brooch, …),
brand, hallmark year and hallmark, metal and purity (9k/14k/18k/
22k/24k gold, 800/925/999 silver, 850/900/950 platinum, palladium,
titanium, steel — a purity is only valid for its metal), weight in
integer milligrams, ring size (US half sizes), identifying marks
(unique among active pieces), provenance, declared/insurance
value, condition grade and report, and photo filename references.
Stones set in a piece are their own records: type, carat weight in
hundredths, count, setting (prong, bezel, pavé, channel, …),
colour and clarity. Full history per piece, insurance-expiry
warnings, and valuations with a valuation history per currency.
While a job is open on a piece, its weight, metal and purity are
frozen and stones can neither be added nor removed, so the piece
record cannot diverge from the intake snapshot QC compares
against.

### Repair jobs with a guarded pipeline
Eleven job kinds on one guarded pipeline:

```
intake → assessment → estimate approved → bench work
       → quality check → ready → collected
```

plus `on_hold` (resumes where it left off), `cancelled` (only
before bench work starts, and only once collected money is
refunded), `unclaimed` and `disposed`. Stages cannot be skipped.
Work cannot start until the customer has **approved the estimate**
and the **deposit** (configurable percent) is collected. The
estimate and the approved amount can never undercut the job total,
so a nominal approval cannot shrink the deposit gate. Lines or
materials added after approval raise the deposit due in step, and
the deposit gate is re-checked at quality check, ready and on
resume from hold — a refund after bench work starts (including
while the job is on hold from bench work) cannot drop held money
below the deposit due. Intake freezes the piece's weight and stone
count onto the job, so QC always compares against what came in.

### Quality-control gate
Log each QC check: weight variance vs intake (mg), finish score
(0–100), stone-count variance, and sizing verified. Each check's
verdict and the thresholds it was judged under are frozen on the
check itself, so changing QC settings later can neither retro-pass
a failed check nor retro-fail a passing one. A job cannot
be marked ready until the latest check in the current epoch
passes (defaults: weight variance ≤ 100 mg, stone variance 0,
finish ≥ 80, sizing verified; minimum passing checks configurable,
default 1). Sending a job back to the bench for rework is counted
and **invalidates any earlier QC pass, even one logged the same
day** — only checks from the new epoch can pass the gate. The
thresholds a job passes under are frozen onto it. Valuation jobs
are exempt: nothing was touched.

### Ring sizes, metal and stone pricing (integer math only)
Exact ring-size conversion between US half sizes, UK letters, EU
sizes and inside circumference in tenths of a millimetre
(US 7 = UK N = EU 54 = 54.4 mm). Metal value from weight, purity
(fineness permille) and a pure-metal spot price per gram; stone
pricing from carat hundredths, count and a per-carat price.

**Worked example.** An 18k gold ring weighs 4,200 mg. 18k is
750 permille, so it holds 4,200 × 750 / 1,000 = **3,150 mg** of
pure gold. At a spot price of 6,000 cents per gram of pure gold,
the metal value is 3,150 × 6,000 / 1,000 = **18,900 cents**
(189.00), and the 18k alloy price is 6,000 × 750 / 1,000 =
**4,500 cents per gram**. A 0.50 ct diamond (50 hundredths) at
400,000 cents per carat is 50 × 400,000 / 100 = **200,000 cents**.
Every step is integer arithmetic, rounded half up to the cent —
no float ever touches money, weight or size.

```bash
python3 launcher.py metal-quote 4200 gold 18k 6000
python3 launcher.py stone-quote 50 1 400000
python3 launcher.py ring-size --uk N
```

### Materials inventory
Metal wire, sheet, grain and solder by the milligram; stones by
the piece with type/carat attributes; findings, clasps and chains
by the piece; consumables and packaging. Every change is a logged
stock move; reorder levels drive low-stock alerts; physical stock
counts reconcile through the ledger. Materials can only be fitted
or consumed once bench work has legitimately started (bench work
or quality check — never in assessment, before the deposit, or
while on hold). Materials fitted to a job
decrement stock exactly once (idempotency keys; a retry returns
the original result) while billing the
job, and `materials-consume` consumes several lines
all-or-nothing: if any line is short, nothing is consumed.

### Money — integer cents, always
No floats anywhere. Deposits, payments and refunds are capped at
the balance; idempotency keys make retries safe, and concurrent
payments cannot over-collect. Customers can have credit accounts
with limits, settled on account. Gift cards / store credit use an
exactly-once ledger with expiry; gift-card refunds go back onto a
live same-currency card. Sequential VAT invoices (`INV-000001`,
numbers never reused — not after a void, not after restoring an
older backup) with supplementary and credit invoices; a credit
cannot take a total below the amount already paid (refund first),
and retail returns after invoicing issue a credit invoice
automatically so invoiced gross always equals what the customer
kept. Currencies are never mixed or converted — a piece's
declared value must be in the job's currency — and every report
groups by currency.

### Retail, claims, unclaimed pieces
Sell finished jewellery and materials, with returns refunding each
line's exact discounted share to the cent. Damage/loss claims
freeze the piece's declared value (with its currency, the initial
job total and the cap multiplier) and enforce one aggregate
liability cap across all claims on a job — including the zero-cap
case (a zero cap multiplier), which stays zero rather than
falling back to the declared value. Ready pieces accrue storage fees after a
free period (accrual is idempotent per day, and a future `as_of`
date can never invent fees or expire gift cards); only collection
warnings recorded after the free-storage period count toward
disposal, and disposal needs the notice period, the minimum
warnings and a final-warning grace period.

### Staff and payroll
Bench assignments by stage (design, casting, soldering, stone
setting, polishing, plating, engraving, restringing, quality
check, …) — a stage pays piece rate once per job unless declared
as rework, and only for bench-stage work: an assignment can
start only while the job is in bench work or quality check (or
on hold from one of those) — never before the job reaches bench
work, never once it is ready, collected or unclaimed, and never
after cancellation, so piece pay cannot be created entirely
after bench work is over. Finishing an assignment that was
started at the bench may still be recorded late, in ready,
collected or unclaimed. Shifts with overlap
protection (future shifts earn nothing until their day arrives),
and hourly + piece-rate + commission payroll, with commission
net of refunds and reversed on the balance paid out when a gift
card is cancelled. Every rate is snapshotted when
recorded, so later rate changes never rewrite history.
Certification (e.g. gemmology diploma) and insurance expiry
warnings included.

### Reports and data exchange
Summary, revenue, WIP/aging with overdue promises, piece registry,
inventory value, metal usage and waste (by metal and purity, with
pure-metal milligrams), stones, jeweller productivity, payroll,
gift cards, claims, unclaimed, invoices, customer balances,
expenses, QC, retail, service mix and end-of-day reconciliation —
all grouped by currency, never mixed. CSV export
(formula-injection safe) and all-or-nothing import for customers,
staff, services, inventory, pieces, stones and expenses. JSON
backup/restore is validated fail-closed with cross-table
reconciliation (gift payments against the gift ledger, claim caps
against the frozen declared value, invoice gross against job/sale
totals, stock ledger chains, QC epoch coherence, sequence
high-water marks merged, retired identifiers honoured, settings
replaced wholesale from a validated complete set — an incomplete
settings set is rejected, never merged with the target's policy):
corrupt, foreign or inconsistently tampered
backups are rejected before anything is written. Validation
catches inconsistency, not authorship: a backup is unsigned, so a
consistently rewritten backup cannot be told from a genuine one.
Protect the backup file like the database itself.

## CLI examples

```bash
python3 launcher.py customer-add "Eleanor Hart" --phone 555-0141 \
    --email eleanor@example.com --credit-limit-cents 200000
python3 launcher.py piece-add --customer-id 1 --type ring \
    --metal gold --purity 18k --weight-mg 4200 \
    --ring-size-us-x2 14 --declared-value-cents 1200000 \
    --photos front.jpg,side.jpg
python3 launcher.py stone-add 1 diamond --carat-hundredths 50 \
    --setting prong --colour G --clarity VS1
python3 launcher.py job-create 1 1 prong_retipping \
    '[{"service_code":"PRONG","quantity":1}]'
python3 launcher.py job-advance 1 assessment
python3 launcher.py job-approve-estimate 1 --approved-by "Eleanor Hart"
python3 launcher.py deposit-collect 1
python3 launcher.py job-advance 1 bench_work
python3 launcher.py job-advance 1 quality_check
python3 launcher.py qc-log 1 10 95 0
python3 launcher.py job-advance 1 ready
python3 launcher.py report-metal-usage
python3 launcher.py backup --out backup.json
```

Money arguments are integer cents (85000 = 850.00). Run
`python3 launcher.py --help` for all 151 commands.

## Settings

`settings` / `settings-set key=value`: shop name, currency, VAT
(bps), deposit percent, free storage days, storage fee per day,
disposal notice period and minimum warnings, claim cap
multiplier, gift-card expiry, QC minimum checks / weight tolerance
(mg) / max stone variance / minimum finish score, valuation and
insurance warning horizons, timezone.

## Data and safety

- Single SQLite database (`jeweldesk.db` by default; `--db` or
  `JEWELDESK_DB` to relocate). Back it up with the `backup`
  command or by copying the file.
- All mutations are transactional (`BEGIN IMMEDIATE`, one
  re-entrant lock): a rejected operation leaves no half-written
  records, and concurrent payments cannot over-collect a balance.
- The dashboard binds `127.0.0.1` only and is read-only.
- A corrupt or foreign database file is refused, never silently
  replaced.
- Backup validation catches inconsistency, not authorship (the
  backup is unsigned); protect the backup file like the database
  itself.

## Development

```bash
python3 -m unittest discover -s tests -v   # 507 tests
```

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (needs internet once to download PyInstaller; the app
itself runs fully offline from source).

## License

Proprietary, single-business use — see `LICENSE`.
© TITAN Software Labs.
