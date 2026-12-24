# FrameDesk Pro

Local-first management software for a **picture framing studio** —
custom framing, reframing, mat cutting, glazing, mounting, shadow
boxes, canvas stretching and installation. One SQLite file, Python
standard library only, no accounts, no cloud, no network calls.
Your studio data never leaves your computer.

## Quick start

**Windows:** double-click `install.bat` once, then `run.bat`. The
dashboard opens in your browser at `http://127.0.0.1:8765/`
(localhost only).

**Any platform with Python 3.11+:**

```bash
python3 launcher.py demo-seed     # optional: load demo data
python3 launcher.py serve --open  # dashboard
python3 launcher.py --help        # all 148 CLI commands
```

Try the demo: `demo-seed` loads a fictional studio (Atelier Frame
Studio) with customers, staff, a service catalog, materials
inventory, four artworks and three framing jobs.

## What it does

### Artwork registry
Every artwork gets a permanent tag (`ART-000001`, never reused):
title, artist, medium (oil, watercolor, photograph, textile,
mirror, …), year, dimensions in millimetres, declared/insurance
value, condition grade and report, provenance notes, and photo
filename references. Full job history per artwork and
insurance-expiry warnings included. Dimensions freeze while a
framing job is open — the cut list depends on them.

### Exact framing geometry
All dimensions are integer millimetres and areas integer mm², so
cut lists are exact — no floats anywhere. From artwork size, mat
border and moulding width the studio gets:

- mat window (artwork minus the overlap lip on every side),
- mat outer / rabbet size (artwork plus border),
- glass and backing cut size (rabbet minus clearance),
- frame outer size (rabbet plus visible moulding width),
- the four mitred moulding pieces (long points = outer sides),
- total moulding length including saw kerf and waste allowance,
- material areas, diagonal and aspect ratio.

Impossible geometry (overlap swallowing the artwork, a piece
larger than the stocked sheet in both orientations, oversize
frames) is rejected before an estimate is ever written. Helpers:
`geometry`, `cut-list`, `price-quote`, `mat-suggest` (standard /
wide / narrow / bottom-weighted borders), `standard-fit` (smallest
ready-made size), and `sheets-plan` (sheets, waste area and
utilisation for a piece from sheet stock, rotation allowed).

### Framing jobs with a guarded pipeline
Ten job kinds — custom frame, reframe, mat only, glass
replacement, mount only, frame repair, shadow box, canvas
stretch, conservation mount, installation — on one guarded
pipeline:

```
intake → design → estimate approved → cutting → assembly
       → quality check → ready → delivered
```

plus `on_hold` (resumes where it left off), `cancelled` (only
before cutting, and only once collected money is refunded) and
`unclaimed`. Stages cannot be skipped. Cutting cannot start until
the customer has **approved the estimate** and the **deposit**
(configurable percent) is collected. The deposit gate is
net-of-refund and is re-checked at every production stage: a
deposit refunded after cutting blocks assembly until the
shortfall is topped up. Chosen cut materials must actually be
cut before assembly (no-cut job kinds such as installation and
mount-only are exempt and cannot choose cut materials).

### Materials priced, then cut from stock
Moulding is stocked by the millimetre and priced per metre; mat
board, glass and backing are stocked by the sheet and priced per
square metre (or per sheet). Choosing materials on a job prices
them into the estimate from the geometry (required length with
kerf and waste; piece area or sheets needed), snapshotted so later
price changes never rewrite an approved estimate. Saw kerf and
waste allowance are frozen into the job plan at intake — the same
values the materials were priced with — so a later settings
change can never make a cut consume more stock than the estimate
priced. In the cutting stage, `job-cut-materials` decrements
stock exactly once (idempotency keys) and records every cut with
its waste millimetres / waste area and utilisation —
all-or-nothing, so short glass never leaves the moulding already
cut. Hardware is fitted into the estimate before approval (stock
down and billed in one transaction), so the approved total and
deposit always cover it; after approval, extra charges go through
a supplementary invoice instead.

### Quality-check gate
Log the diagonal difference (square check) plus corners, glass
cleanliness, mat alignment, backing seal and hardware. A job
cannot be marked ready until the latest check passes (default
diagonal tolerance 3 mm, configurable). A failed check sends the
job back to assembly and counts the rework — and returning to
assembly invalidates any earlier pass, so reworked work always
needs a fresh passing check before it can be ready.

### Money — integer cents, always
No floats anywhere. Deposits, payments and refunds are capped at
the balance; idempotency keys make retries safe. Customers can
have credit accounts with limits, settled on account; an account
balance freezes its currency when it first arises, and the shop
currency itself can only be set before prices, rates or balances
exist, so money is never silently re-denominated. Gift cards /
store credit use an exactly-once ledger with expiry; gift-card
refunds go back onto a card and an expired balance cannot be
cashed out — except that a retail return is never stranded:
if the original card has expired or been cancelled the refund
is rerouted onto a live same-currency card you name, or out by
a recorded cash/card/bank tender, and an on-account return
whose charge was already settled refunds the still-open part
to the account and the remainder by a recorded tender. Sequential VAT invoices
(`INV-000001`, numbers never reused — not after a void, not after
restoring an older backup) with supplementary and credit
invoices. A credit invoice can never push what is owed below
what was paid net of refunds (below that, refund the payment),
a retail return automatically credits any live invoice in the
same transaction, and invoices that mirror a storage fee or a
return cannot be voided back into divergence from the total.
Currencies are never mixed or converted; every report groups by
currency. Future-dated operations (`as_of` accrual/expiry,
expenses, shifts, assignments) are rejected.

### Retail, claims, unclaimed artwork
Sell framed artwork, prints, hardware and moulding by the
millimetre, with returns refunding each line's exact discounted
share. A for-sale artwork cannot take a customer job before it is
sold and cannot be sold while a job on it is open; after a sale
it can come back for work for its recorded buyer. Damage/loss
claims freeze the declared value, its currency, the job-total
basis and the cap multiplier at intake (a declared value in
another currency never counts toward the cap, and a frozen zero
cap stays zero) and enforce an aggregate liability cap across
all claims on a job; a claim with money already paid cannot be
rejected or sent back to investigating.
Ready jobs accrue storage fees after a free period, collection
warnings are recorded, and disposal is only allowed after the
notice period, the minimum number of warnings, and a final-warning
grace period.

### Staff and payroll
Bench assignments by stage (design, cutting, joining, mounting,
glazing, finishing, quality check, installation), shifts with
overlap protection, and hourly + piece-rate + commission payroll —
every rate is snapshotted when recorded, so later rate changes
never rewrite history. One paid piece per job stage (extra work
is recorded as rework), commission is earned net of refunds,
cancelled jobs pay no piece rate, and future-dated work is
rejected. Certification and insurance expiry warnings included.

### Reports and data exchange
Summary, revenue, WIP/aging with overdue promises, artwork
registry, inventory value, cutting yield/waste, technician
productivity, payroll, gift cards, claims, unclaimed, invoices,
customer balances, expenses, quality checks, retail and end-of-day
reconciliation (delivered jobs with a balance still count as
receivable). CSV export (formula-injection safe) and import for
customers, staff, services, inventory, artworks and expenses.
JSON backup/restore is validated fail-closed before anything is
written: totals and ledgers reconcile, gift-card payments are
cross-checked against the gift ledger, claim caps are recomputed
from their frozen inputs, live invoice gross must equal the
job/sale total, account balances must derive from account
payments/refunds/settlements, and status/date coherence is
enforced. Restore replaces settings wholesale (missing keys fall
back to defaults, never to the target database), merges retired
identifiers and sequence high-water marks, and never reissues
invoice, ticket, gift-card or artwork-tag numbers. Backups are
unsigned: validation catches inconsistency, not authorship, so
protect a backup file like the database itself.

## CLI examples

```bash
python3 launcher.py customer-add "Eleanor Hart" --phone 555-0141 \
    --email eleanor@example.com --credit-limit-cents 200000
python3 launcher.py artwork-add --customer-id 1 \
    --title "Harbour at Dusk" --medium watercolor \
    --width-mm 400 --height-mm 300 \
    --declared-value-cents 80000 --photos front.jpg
python3 launcher.py geometry 400 300 --mat-border-mm 60 \
    --moulding-width-mm 30
python3 launcher.py price-quote 400 300 --mat-border-mm 60 \
    --moulding-price-per-meter-cents 1800 \
    --mat-price-per-sqm-cents 3000 \
    --glass-price-per-sqm-cents 4000 \
    --labor-minutes 90 --labor-rate-cents-per-hour 3000
python3 launcher.py job-create 1 1 custom_frame \
    '[{"service_code":"CUSTOM-FRAME"}]' \
    --mat-border-mm 60 --moulding-width-mm 30 \
    --moulding-item-id 1 --mat-item-id 4 --glass-item-id 6
python3 launcher.py job-advance 1 design
python3 launcher.py job-approve-estimate 1 --approved-by "Eleanor Hart"
python3 launcher.py deposit-collect 1
python3 launcher.py job-advance 1 cutting
python3 launcher.py job-cut-materials 1
python3 launcher.py report-materials
python3 launcher.py backup --out backup.json
```

Money arguments are integer cents (85000 = 850.00); dimensions are
integer millimetres. Run `python3 launcher.py --help` for all 148
commands.

## Settings

`settings` / `settings-set key=value`: shop name, currency, VAT
(bps), deposit percent, free storage days, storage fee per day,
disposal notice period and minimum warnings, claim cap
multiplier, gift-card expiry, quality-check diagonal tolerance,
default mat overlap / glass clearance / saw kerf / waste
allowance, insurance warning horizon, timezone.

## Data and safety

- Single SQLite database (`framedesk.db` by default; `--db` or
  `FRAMEDESK_DB` to relocate). Back it up with the `backup`
  command or by copying the file.
- All mutations are transactional: a rejected operation leaves no
  half-written records, and concurrent payments cannot
  over-collect a balance.
- The dashboard binds `127.0.0.1` only and is read-only.
- A corrupt or foreign database file is refused, never silently
  replaced.

## Development

```bash
python3 -m unittest discover -s tests -v   # 460 tests
```

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (needs internet once to download PyInstaller; the app
itself runs fully offline from source).

## License

Proprietary, single-business use — see `LICENSE`.
© TITAN Software Labs.
