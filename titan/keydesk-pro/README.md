# KeyDesk Pro

Local-first management software for locksmith and key-cutting shops:
key duplication and code cutting, emergency lockout callouts, lock
installation and rekeying, master-key systems, safe work, and
automotive transponder programming. One SQLite file, no
subscription, no cloud account, no network: your customers, jobs,
key registry and money stay on your computer.

Python 3.11+ standard library only. Version 1.0.0, by TITAN
Software Labs. Proprietary single-business license (see `LICENSE`).

## Quick start

Windows: run `install.bat` once, then `run.bat` — the dashboard
opens in your browser at `http://127.0.0.1:8774/`. To load the demo
shop first:

```
run.bat demo
run.bat report-summary
```

Any platform, from a terminal:

```
python3 launcher.py --db shop.db demo
python3 launcher.py --db shop.db serve --open
python3 launcher.py --db shop.db job-list --overdue
```

The database defaults to `keydesk.db` in the current folder
(override with `--db` or the `KEYDESK_DB` environment variable).
A corrupt, empty or non-KeyDesk file is refused with a clear error
instead of being silently replaced. Every mutation runs in one
SQLite transaction, so a rejected operation never leaves
half-written records.

## Features

- **Customers** — contact details (phone or email required, both
  unique among active customers, format-insensitive), address,
  source (including property managers and contract/fleet accounts),
  and a credit limit with an on-account balance that can never
  exceed it.
- **Eight kinds of jobs**, each with its own guarded pipeline and a
  ticket number (`J-000001…`) that is unique forever, even after
  cancellation, disposal or a backup restore:
  - *Key cutting* — key types (house, car, transponder, smart key,
    safe, padlock, mailbox, cabinet, restricted), blank SKU, and
    how the key is made: duplication, **code-cut**, decode, rekey
    or master system. Cutting by code or decoding a lock requires
    a recorded authorization note (ownership/authority).
  - *Emergency callouts* — dispatch → on site → entry, with travel
    fee, after-hours surcharge, callout reason, and an
    **ID-verification record (type + last 4) that must exist
    before entry is allowed** — the legally important step.
  - *Installation / rekeying* — scheduled site work, lock type,
    cylinder count.
  - *Master-key work* — tied to a master-key system (below).
  - *Safe opening/servicing* — opening method recorded;
    destructive methods (drilling) require recorded authorization.
  - *Automotive* — VIN required and shape-validated (17 chars, no
    I/O/Q), vehicle and immobilizer notes.
  - *Lock repair* — bench work with QC.
- **Guarded pipelines** — no skipped stages; cancellation only
  before work starts (and only after money held is refunded);
  quality check is explicit: pass makes the job ready, fail sends
  it back for **free rework** with a counter. Promised dates default
  from rush level and catalog turnaround; overdue jobs are flagged.
- **Service catalog with price codes** — per key, per lock, per
  visit, per hour or per item. Prices are snapshotted onto the job
  at booking, so later price changes never rewrite open jobs.
  One-off work can be priced inline without a code.
- **Rush and after-hours surcharges** — express +50%, same-day
  +100%, emergency +150% of the service subtotal; after-hours adds
  a configurable percentage (default +50%) and callouts carry a
  configurable travel fee. Discounts in money and/or basis points;
  an over-large discount is rejected, never silently capped.
- **Master-key systems and key control** — systems with a hierarchy
  (grand master → master → sub-master → change), restricted-blank
  flag, and a **key registry**: every issued key gets a tag
  (`KEY-000001…`, never reused), a level, a holder, and an
  issued/returned/lost/destroyed lifecycle. The same key code
  cannot be issued to two holders at once; lost keys are reported;
  a system cannot be retired while keys are still out.
- **Restricted blanks and key codes** — blanks carry keyway
  profiles (KW1, SC1, Yale, Medeco, dimple, tubular, automotive…)
  and a restricted flag: restricted blanks only leave the shelf
  against a master-key job or a recorded authorization, and are
  never sold retail. Key codes/bittings are stored masked and can
  be revealed only by a master locksmith or manager, with every
  reveal written to an access log.
- **Deposits and payments** — a configurable deposit percentage is
  due at booking, collectible in parts, never re-collected once
  covered. Payments are capped at the balance due, serialized so
  concurrent payments cannot over-collect, and support idempotency
  keys scoped to the full operation. Refunds return by the route
  the money arrived: card to card, gift-card money back onto the
  card, and on-account charges reversed to the account while
  unsettled; once the account has been settled, that refund
  returns via the original settlement tender instead.
- **Handover** — nothing is completed before it is ready; an unpaid
  balance blocks handover unless explicitly put on the customer's
  account within their credit limit.
- **Inventory** — key blanks (with keyway profiles), cylinders,
  locksets, padlocks, smart locks, transponder chips, remote fobs,
  safes and hardware, with reorder levels, supplier and cost. Every
  stock change is a logged move (receive / consume on a job /
  adjust / retail sale / return / damage / count / key issued);
  stock can never go negative and low stock is flagged.
- **Retail sales** — padlocks, locksets, lubricant and other
  products from the same inventory, with discounts, gift-card and
  on-account tender, and returns that restock (optionally) and
  refund exactly the discounted share actually paid.
- **Staff, licensing and payroll** — roles from master locksmith to
  dispatcher, licence and insurance expiry dates with warnings
  (missing / expiring / expired), stage assignments
  (key cutting, programming, installation, safe work, callout, QC),
  hourly shifts (no overlaps, max 24h) plus piece rate on finished
  work plus commission on money collected net of refunds. Rates are
  snapshotted, so a raise never rewrites past payroll.
- **Gift cards and store credit** — sell cards (auto `GC-000001…`
  or your own codes), redeem on jobs and retail, refund onto them,
  cancel with payout of the unused balance, expire on schedule.
  Every movement is in an exactly-once ledger; the balance always
  equals the ledger sum. Currencies are never mixed or converted.
- **Damage claims** — claims against a job (damage, loss, wrong
  key, lock damage, vehicle damage) with a **liability cap**
  (default 10× the job charge or the declared value, whichever is
  higher). The cap is aggregate per job, so splitting one loss
  into several claims cannot multiply it.
- **Unclaimed items** — ready jobs past the free-storage window
  (default 14 days) accrue a per-day storage fee; accrual is
  idempotent and never runs into the future. Warnings are recorded,
  and disposal is allowed only after the policy period (default
  90 days) *and* the minimum recorded warnings.
- **Invoices with VAT** — sequential `INV-000001…`, VAT split
  snapshotted per invoice, supplementary and credit invoices
  referencing the original, voiding retires the number forever.
- **Reports (16)** — summary, revenue, jobs, callouts (including
  unverified-ID open callouts), service mix, inventory, master
  keys, staff, payroll, gift cards, claims, unclaimed, invoices,
  customer balances, expenses, and **end-of-day reconciliation**
  (drawer in/out by currency). Money is always grouped by currency.
- **CSV import/export** — customers, staff, services, inventory,
  jobs, payments, invoices, gift cards, key registry, claims and
  expenses; exports escape spreadsheet formula injection, imports
  are all-or-nothing.
- **Validated JSON backup/restore** — restore re-checks schema,
  types, enums, references, job totals, gift-card ledger sums,
  claim caps and VAT splits before writing anything, and merges
  high-water counters and retired identifiers so numbers are never
  reissued after restoring an older backup.
- **Localhost dashboard** — read-only, binds 127.0.0.1, strict Host
  validation, HTML escaping, no-store/nosniff/frame-deny headers:
  open jobs, low stock, licence warnings and keys currently issued.
- **126 CLI commands**, all printing JSON, so the shop is fully
  scriptable. Demo data seeds idempotently.

## Money and safety rules

Money is integer cents everywhere (never floats); percentages are
basis points. Every job, sale, card and invoice carries its own
currency and reports group by currency — amounts are never added
across currencies or converted.

## Development

```
PYTHONPATH=src python3 -m unittest discover -s tests
```

356 tests, standard library only. Layout: `src/keydesk/` (domain,
store, services, reports, io_csv, cli, web, errors), `tests/`,
`examples/demo-data.json`, `docs/`.

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (needs internet for that one download; KeyDesk Pro
itself runs from source, fully offline).
