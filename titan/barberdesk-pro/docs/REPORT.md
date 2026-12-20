# BarberDesk Pro — Build Report

Author: TITAN Software Labs. Version 1.0.0. Price point: $49,
single-business proprietary license (see `LICENSE`).

## What was built

A complete local-first barbershop management product in pure Python
3.11+ standard library, single SQLite file, integer-cent money,
timezone-aware ISO timestamps, fail-closed validation.

- `src/barberdesk/domain.py` — constants, settings, validation,
  working-hours and money math.
- `src/barberdesk/store.py` — SQLite schema v2 (25 tables, including
  the booking-time `service_price_cents` snapshot with an additive
  migration), WAL, foreign keys, re-entrant `BEGIN IMMEDIATE`
  transactions, friendly constraint errors.
- `src/barberdesk/services.py` — all business rules: clients
  (guardian/consent/patch tests/no-show flag), barbers (license,
  specialties, hours, time off), chairs (sanitation blocking),
  services, conflict-safe appointments with buffers/add-ons/recurring,
  deposits with late-cancel/no-show forfeiture, walk-in queue with
  wait estimates, memberships (monthly fair-use, packs, family,
  freeze), retail inventory, invoices/VAT/payments/tips/gift
  cards/refunds/client credit, commission payroll on collected money.
- `src/barberdesk/reports.py` — daily revenue, revenue by
  barber/service/category, chair utilization, no-show and retention
  rates with denominators, top clients, low stock, expiring items,
  walk-in stats, tips.
- `src/barberdesk/io_csv.py` — CSV export/import (clients, barbers,
  services, appointments, inventory) with row-level errors; JSON
  backup/restore validated before an atomic replace.
- `src/barberdesk/cli.py` — argparse CLI (add/update/deactivate plus
  all workflow actions), `--json`, atomic idempotent demo seed.
- `src/barberdesk/web.py` — localhost dashboard (127.0.0.1 only,
  Host/Origin validation against DNS rebinding, POST-only mutations,
  CSRF token, HTML escaping, security headers, malformed requests
  get a clean 400).
- `examples/demo-data.json` — demo shop used by `seed-demo`.
- `install.bat`, `run.bat`, `build-exe.bat`, `launcher.py`,
  `pyproject.toml`, `README.md`, `LICENSE`, `docs/MEETING.md`.

## Verification

Test suite: **354 tests, all passing** (275 original + 79 review
regression tests in `tests/test_review_fixes.py`).

```bash
cd barberdesk-pro
PYTHONPATH=src python3 -m unittest discover -s tests
# Ran 354 tests ... OK
```

Coverage areas: domain validation and money math; settings; clients,
minors/guardians, consent and patch tests; barber license/specialty/
hours/time-off blocking; chair sanitation blocking at booking and
check-in; chemical-service rules; scheduling conflicts including
buffers; lifecycle transitions; deposits, late-cancel and no-show
fees; add-ons and reschedule; recurring series (including rollback on
conflict); walk-in queue/seat/leave; invoices, VAT, discount cap,
payments, tips; refunds capped at paid; gift cards and client credit
(including refund restoration); memberships (pack, monthly cap,
family, freeze/expiry, category restriction); retail stock and
restock-on-void; payroll (collected-only, refund-adjusted, VAT/discount
netting, retail/fee switches, scheduled base); reports with honest
denominators; CSV round-trips and bad rows; backup/restore validation
(wrong app/schema, bad types, bad foreign keys, bad settings, data
intact after failed restore); CLI seed/report/error paths; web
rendering, escaping, CSRF rejection, 404, non-loopback refusal.

Review fixes (`docs/REVIEW.md`, 2 Critical + 15 Major + minors, each
with regression tests): membership credit burned exactly once per
appointment and restored on cancel/no-show/void; payroll allocates
collected money across all lines including the membership-credit
line (membership-covered work earns no commission, never above
collected) with refunds clawed back in the refund period; deposit
gate enforced by the lifecycle, by add-on recomputation and by
no-show flags acquired after booking; voiding unwinds membership
sales and redeemed credits; gift-card/client-credit tips are debited
from their source; refunds return to spendable balances; check-in/
start re-validate sanitation (at the actual moment), barber
license/active, client and service eligibility; chemical gates cover
minors without DOB, future consent, allergy tokens and category
flips; main-service price snapshotted at booking; backup restore
range/date/enum/invariant-validates fail-closed; web Host/Origin
validation and malformed-request handling; walk-in finish completes
its appointment; CSV exports re-import without duplication (booked
appointments round-trip, BOM tolerated). Two pre-existing tests that
relied on creating an expired gift card / selling an expired
membership were updated to create valid records and let them expire,
since both creations are now rejected.

Manual smoke (fresh database):

```bash
PYTHONPATH=src python3 -m barberdesk --db /tmp/shop.db seed-demo
# seeded=True  barbers=3  chairs=4  services=7  clients=4
PYTHONPATH=src python3 -m barberdesk --db /tmp/shop.db chair list
PYTHONPATH=src python3 -m barberdesk --db /tmp/shop.db walkin add 1 --name "Smoke Walt"
PYTHONPATH=src python3 -m barberdesk --db /tmp/shop.db --json report summary
PYTHONPATH=src python3 -m barberdesk --db /tmp/shop.db backup /tmp/backup.json
```

## Known limitations (honest list)

- Sanitation booking rule: a chair whose disinfection is overdue
  *now* cannot take new bookings; future bookings are allowed while
  the chair is currently fresh, and check-in/start re-check freshness
  at the actual moment. This keeps advance booking usable while
  still blocking a dirty chair. Completion does not re-block on
  license/client/sanitation (the work is done; start already gated
  it), only on an unpaid required deposit.
- Naive timestamps are interpreted as shop-local wall time and stored
  with a +00:00 offset; there is no per-shop timezone conversion.
- Payroll allocates collected money to invoice lines proportionally;
  partial payments therefore earn partial commission, by design.
  Membership-covered services earn no commission. Deposits count as
  collected when applied to the invoice, not when first paid.
- Fees are quoted ex-VAT (VAT added on the fee invoice); cancelling
  exactly at the cancellation-window boundary is on time.
- Gift-card/client-credit issuance records no sale; revenue is
  recognized at spend. Demo seed includes a gift card with a known
  code — seed only into a throwaway database.
- Chair utilization capacity assumes 600 open minutes/day; the
  open-balance report figure is all-time, not per-period.
- A standard service can be booked without a chair; the cleanup
  buffer may extend past closing time.
- No online booking, card processing, SMS reminders, user roles, or
  multi-location sync (out of scope for v1, see `docs/MEETING.md`).
- The web dashboard is intentionally small: read views plus add
  client / book appointment / add walk-in / log sanitation forms.
  Everything else is in the CLI.
- Windows `.bat` files and the PyInstaller EXE build were authored to
  the same pattern as the existing product line but not executed on
  Windows in this build environment.
