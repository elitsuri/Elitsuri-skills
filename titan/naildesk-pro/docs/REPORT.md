# NailDesk Pro — build report

Date: 2026-12-20. Builder stage only: no zip, no GitHub push, no
Payhip publish (later stages handle those). Price target: $49
one-time, single business.

## What was built

Local-first nail salon management (manicure / pedicure / gel polish /
acrylic full set / fill-in / nail art / soak-off removal /
consultation), Python 3.11+ standard library only, one SQLite file,
no network calls (the dashboard binds to 127.0.0.1). Layout matches
the BarberDesk/TattooDesk conventions: `src/naildesk/` with
`domain.py`, `services.py`, `store.py` (SQLite, `BEGIN IMMEDIATE`
transactions with nested savepoints, re-entrant lock), `cli.py`,
`web.py` (localhost dashboard with CSRF-protected POSTs),
`io_csv.py`, `reports.py`, `errors.py`, `__main__.py`; `tests/`
with a fixed-clock `helpers.py`; `launcher.py`, `pyproject.toml`,
`LICENSE`, English `README.md`, `install.bat`, `run.bat`,
`build-exe.bat`, `docs/MEETING.md`, `docs/REPORT.md`,
`examples/demo-data.json` (fictional, relative-dated, idempotent
seed).

Domain coverage, all enforced in the service layer:

- Clients: contact details, allergies (acrylate/HEMA/formaldehyde/
  latex/nickel/fragrance/acetone/…), medical flags, diabetes /
  neuropathy / poor-circulation pedicure clearance gate, fungal
  infection and open-wound refusal gate, shape/color/technician
  preferences, consent forms with expiry, under-16 acrylic/gel
  guardian-consent policy plus an absolute chemical age floor.
- Technicians: skills, license + hygiene certification expiry,
  hourly rate + commission bps, weekly availability, days off.
- Stations: manicure tables, pedicure chairs, UV/LED lamps,
  ventilation; lamp bulb-hour tracking with maintenance-due
  blocking (lamp-cured work only), filter maintenance, autoclave
  sterilization freshness blocking.
- Services: full catalog kinds with durations, cleanup buffers,
  per-service deposit percent, chemical lists driving allergy
  gates, fill-in cycle weeks.
- Scheduling: technician/station/client conflict safety including
  buffers, atomic recurring fill-ins (2/3-week), waitlist with
  offer/book, cancellation/no-show policy with deposit forfeiture.
- Memberships: prepaid packs with credit ledger, exactly-once
  debit per visit (redeem-then-complete and invoice-apply tested),
  cancel-restore, no-show-consume, expiry, freeze/unfreeze.
- Inventory: gel polishes (brand/color), acrylic powder/liquid,
  single-use stock, retail, lot + expiry tracking, low-stock and
  expiring alerts, expired stock blocked from sale/use.
- Money: VAT invoices (configurable bps), cash/card/transfer/
  gift-card/membership-credit payments, gift cards, refunds,
  deposits, void-with-reversal; commission payroll only on money
  actually collected (membership portion excluded, tested).
- Hygiene/compliance: sterilization log with cycle IDs, single-use
  confirmation gate at completion, incident log, compliance report.
- Reports: revenue, technician utilization, no-show/cancellation,
  membership liability, retail sales, rebooking, service mix,
  payroll, compliance, inventory, client balances — honest n/N.
- CSV import/export with row-level errors and formula-injection
  neutralization; atomic JSON backup/restore with full validation;
  CLI covering all major operations; localhost web dashboard.

## Verification

```
cd ~/workspace/software-upload/naildesk-pro
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 304 tests — OK
```

Deterministic unittest suite (fixed clock Monday 2026-02-02 09:00):
domain/people/safety gates, scheduling/deposits/recurring/waitlist/
completion, money/membership/inventory, reports/CSV/backup/CLI/web
(including a real localhost HTTP + CSRF round-trip), plus
`tests/test_review_regressions.py` (48 tests) covering every
finding of the independent adversarial review in `docs/REVIEW.md`.
CLI smoke test: `init`, `seed-demo` (twice — second run
`already_seeded`), `report summary/payroll/compliance` all clean
against a temp DB.

## Adversarial-review fixes (2026-12-20)

The independent review scored the first build 5/10 DO NOT SELL
(4 Critical, 9 Major, 11 Minor, all reproduced). All findings are
fixed in the service layer with regression tests; see the "Fixes
applied" section appended to `docs/REVIEW.md` for the per-finding
list. Headlines: kind-aware refund/void unwind (deposit ledger,
gift-card cancellation, membership-pack cancellation in the same
transaction), completed-visit same-pack membership application,
one live visit invoice per appointment (explicit extras-only
invoices excepted), product invoice lines decrement stock and
void restocks only ledgered decrements, restore works on
gift-card/preferred-technician/redeemed-membership data (deferred
foreign keys) and validates types/ranges/dates/booleans and
cross-field consistency, compliance-page XSS closed, dashboard
Host validation + non-loopback bind refusal, service-kind gate
recomputation, freeze extension by days actually frozen, waitlist
queue enforcement with explicit override, membership credit
reservation across booked visits, and gift-card-funded deposit
refunds re-crediting the card. One pre-existing test encoded the
freeze bug (`test_unfreeze_restores_and_extends_expiry` expected a
same-day freeze to extend expiry) and was corrected to advance
the clock while frozen. Schema gained `memberships.frozen_since`
and `invoices.extras_only` with in-place migration for existing
databases and default-filled restore of older backups.

## Known limitations (honest)

- Dashboard is read-mostly (add client, resolve incident); full
  data entry is via CLI, same as the reference products. It has no
  login: loopback-only by default with Host validation, and a
  non-loopback bind needs an explicit `--allow-remote`
  acknowledgement.
- Membership per-credit value is `price // credits` with the
  division remainder carried by the final credit; the pack price
  is pre-VAT (purchase invoice adds VAT, credit value derives
  from the pre-VAT price). A credit applied to an invoice smaller
  than its value loses the excess, as before.
- A technician with no availability windows recorded is bookable
  at any hour (documented in README and CLI help).
- Lamp bulb hours accumulate automatically at ceil(duration/60)
  per completed lamp-cured visit, which overstates short art
  sessions slightly; manual logging adds on top.
- Payroll period is by invoice issue date; a payment collected in a
  later period for an earlier invoice counts toward the invoice's
  period, not the cash date.
- Sterilization freshness is date-granular (whole days), not
  hour-granular; default requires a same-day autoclave log.
- No online booking, reminders, card processing, or multi-location
  sync (by design: fully local, no network calls).
- Windows `.bat` launchers and the PyInstaller EXE path follow the
  reference products but were not executed on Windows in this stage.
