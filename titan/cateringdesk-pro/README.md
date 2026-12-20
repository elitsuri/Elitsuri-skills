# CateringDesk Pro

Local-first management software for a small catering / events
company. CateringDesk Pro runs entirely on your own computer: a
Python command-line tool plus a local web dashboard, backed by a
single SQLite database file. No cloud account, no subscription
service, and no client data leaving the machine unless you export it
yourself. The product makes no network calls.

Built by TITAN Software Labs. Python 3.11 or newer, standard library
only - there are no third-party runtime dependencies to install or
audit.

## Who it is for

- A single catering business (owner, chef, office manager) that wants
  clients, menus, venues, events, quotes, staffing, equipment,
  production prep, shopping lists, deposits and balances in one
  place.
- Operators who prefer owning their data in one file over renting a
  hosted service month after month.
- Office staff who like a browser dashboard, and owners who like a
  scriptable command line for reports and backups.

## Features

- **Clients** - name, phone, email, address, dietary notes and
  allergy notes (kept separate, because the kitchen treats them
  differently), active flag, search. A second client with the same
  phone (formatting ignored) or the same email is rejected.
- **Menus** - dishes/menu items with category (starter, salad, main,
  side, dessert, drink, bread, soup, station), per-guest price,
  minimum guests, allergens and dietary tags. Set-menu **packages**
  are composed of items with portions per guest; a package price is
  either explicit or the sum of its items. **Ingredients** (unit,
  supplier, unit cost) and per-dish **recipes** (quantity per guest)
  feed the shopping list.
- **Venues** - address, capacity (0 = unlimited/unknown), contact.
  Expected/final guest counts are checked against capacity, and two
  committed (confirmed or later) events can never overlap at the
  same venue. Back-to-back events are fine; inquiries do not block
  a venue.
- **Events** - client, optional venue, title, event type (wedding,
  bar/bat mitzvah, brit, birthday, corporate, conference, private
  party, holiday meal, funeral meal, other), date/time window, and
  three guest counts: expected, guaranteed minimum (never above
  expected) and final. Venue capacity is checked against the
  largest of the three. Moving an event shifts its staff
  assignments, equipment reservations and pending prep tasks by the
  same amount and re-checks staff/equipment overlaps atomically, so
  a move can never silently double-book. Guarded lifecycle:
  `inquiry -> quoted -> confirmed ->
  in_production -> completed`, with cancellation from any open
  state. Confirmation only happens through quote acceptance;
  cancellation only through the cancel command, so fees and
  releases are never skipped.
- **Quotes** - per-guest food pricing from a package (or an explicit
  per-guest price) plus extras (staff, rentals, transport, bar,
  dessert, other), minus discount, plus exact 18% VAT. Billing uses
  the **guaranteed-minimum rule**: before the event the quote bills
  `max(expected, guaranteed)`; afterwards `max(final, guaranteed)` -
  the balance re-prices automatically in both directions: a smaller
  final count bills fewer guests but never below the guarantee, a
  larger one is billed in full. If the client already paid more
  than the re-priced total, the balance shows a refund due, settled
  by recording a refund. Quotes can be sent, rejected and expired
  (`valid_until`), and accepting one rejects the event's other open
  quotes.
- **Deposit gate** - accepting a quote confirms the event atomically
  only when the required deposit (default 30% of gross, configurable
  per quote or via the `default_deposit_percent` setting) is covered
  by payments already recorded plus a deposit recorded at acceptance,
  and never more than the amount due - overpaying the deposit is
  blocked. Venue conflicts and capacity are re-checked in the same
  transaction, so two processes sharing the database cannot
  double-book.
- **Staff** - roster with role (chef, sous-chef, cook, waiter,
  bartender, host, driver, setup crew, cleaner, manager) and hourly
  rate, duplicate phone/email guard, and per-event shift assignments
  with labor cost. Overlapping shifts for the same person are
  blocked across all events; back-to-back shifts are allowed. A
  shift may start before the event and end after it (setup,
  teardown, travel) but must start within 7 days before the event
  start and end within 7 days after the event end.
- **Equipment / rentals** - inventory (tables, chairs, chafing
  dishes, ...) with quantity owned, rental price and replacement
  cost. Reservations per event are availability-checked across
  overlapping events and can never over-reserve. Check-out, return,
  damage, loss and repair are tracked; damage/loss charges (default:
  full replacement cost per unit; an explicit charge, including 0,
  is kept as recorded) join the event balance and stay owed after
  the units are returned or repaired. Damaged units are out of
  service - unavailable in every window - until the explicit
  `repaired` transition returns them to service; lost units reduce
  availability permanently.
- **Production / prep plan** - a standard timeline generated from
  the event start (confirm final count at -7 days, order ingredients
  -3d, marinades -2d, bake/chill -1d, pack -12h, load -6h, setup
  -3h, allergen briefing -1h, doors open), idempotent, plus custom
  tasks by due time or offset. Tasks are completed/skipped as a
  checklist.
- **Shopping list** - ingredient needs aggregated across confirmed
  events in a date range (optionally including quoted events), each
  scaled by its billable guest count and portions per guest, rounded
  up so the kitchen never under-orders, grouped by supplier with a
  cost estimate. Kitchen policy: when the final count is below the
  guaranteed minimum, the kitchen still orders for the guaranteed
  count - the client is billed for it, and ordering for fewer risks
  running short if extra guests arrive.
- **Payments, balances, arrears** - deposits, payments and refunds
  (capped at the amount paid); overpaying the amount due is blocked.
  Before acceptance a deposit can be recorded only against an open
  quote, capped at that quote's gross; with no open or accepted
  quote there is nothing to pay against and payments are blocked.
  Unpaid balances are aged from the event date into 0-30 / 31-60 /
  61-90 / 91+ day arrears buckets; balances for future events are
  reported as not-yet-due, not arrears, while a cancellation fee is
  due immediately even if the cancelled event date is still ahead.
- **Cancellation fees** - tiered by whole days before the event:
  31+ days free, 15-30 days 10%, 7-14 days 25%, 3-6 days 50%, under
  3 days 75% - of the accepted quote gross re-priced for the final
  guest count. Accrued equipment damage/loss charges are owed in
  full on top of the fee at every tier, including a free early
  cancellation; cancelling before acceptance has no percent fee but
  damage already incurred is still owed. Cancellation releases staff
  assignments, reserved equipment and pending prep tasks; equipment
  still checked out stays checked out (and is reported) until it is
  returned or marked damaged/lost, and any later damage charge joins
  the balance. The refund due or balance still owed is reported.
- **Money and VAT** - integer cents only (100 cents = 1 NIS).
  Catalog prices are net of VAT, as catering quotes are normally
  presented; a quote adds exactly 18% with integer math
  (`vat = round_half_up(net * 0.18)`, `gross = net + vat`), and the
  reverse split is exact too, so net + VAT always equals the gross
  to the cent. Discounts apply before VAT.
- **Owner reports** - dashboard, revenue by month and by event type
  (net of VAT, recognized on completed events, optionally including
  the confirmed pipeline), upcoming events with balances and prep
  progress, unpaid balances, arrears aging, staff hours and labor
  cost, equipment utilization, quote conversion rate (with its
  denominator shown), per-client statements and a VAT summary.
- **CSV export and import** - one table at a time, for spreadsheets
  and accountants. Import is all-or-nothing and validates every row
  (ranges, statuses/kinds, dates, contact formats, money caps) plus
  cross-field rules (a quote's money must match the exact 18%
  computation, extras must equal qty x unit price and sum to the
  quote total - including when the extras rows were deleted, event
  windows must be sane) and, after inserting, whole-database
  invariants such as staff/venue overlaps, equipment
  over-reservation, duplicate accepted quotes and overpayment; any
  violation rolls the import back. Duplicate headers, wrong column
  sets and control characters are rejected; a UTF-8 BOM is accepted.
  Quote extras for a quote must be imported in one file.
  Spreadsheet formula (DDE) injection is neutralized on export and
  export/import round-trips losslessly. For a full migration import
  parent tables first (clients, venues, catalog), then events, then
  quotes and payments - or use a snapshot instead.
- **Snapshot export and import** - the whole database as one JSON
  file, for backup and migration. Import requires exactly the full
  set of tables and columns, validates every row and the
  whole-database invariants, and swaps the contents atomically; a
  partial snapshot is rejected instead of wiping the tables it
  omits. Snapshots from before the damage-tracking columns existed
  are accepted, with those flags derived from status and charge.
- **Local web dashboard** - read-only pages (dashboard, upcoming
  events, clients, quotes, arrears, equipment, staff hours) on
  `127.0.0.1`, always behind an access token, HTML-escaped, no
  external assets, restrictive security headers.
- **Demo data** - one command seeds a fictional confirmed wedding
  (with quote, deposit, staff, equipment and prep plan) and a quoted
  company party, so every screen has something real to show.

## Install and run

Windows: run `install.bat` once (checks Python 3.11+, creates
`.venv`, verifies the launcher - fully offline, no downloads and no
pip upgrade, since the product uses only the standard library),
then `run.bat` to start the dashboard. `run.bat` passes
arguments through, so `run.bat dashboard` or `run.bat demo` work too.
`build-exe.bat` builds a single-file `dist\cateringdesk-pro.exe`
with PyInstaller (no prebuilt EXE is shipped; the build needs an
internet connection once to fetch PyInstaller).

Any platform with Python 3.11+ (note: `pip install .` may fetch
the setuptools build backend once if it is not already present;
running from the product folder needs no install at all):

```bash
python -m pip install .
cateringdesk --db cateringdesk.db demo
cateringdesk --db cateringdesk.db dashboard
cateringdesk --db cateringdesk.db serve        # http://127.0.0.1:8768
```

Without installing, from the product folder:
`PYTHONPATH=src python -m cateringdesk --help`, or
`python launcher.py` (starts the dashboard).

The database is a single SQLite file - `cateringdesk.db` in the
working directory by default, or wherever `--db` points. Back it up
by copying the file while the program is closed, or with
`export-snapshot`.

## CLI examples

Money arguments are integer cents, net of VAT.

```bash
# Client, venue, menu
cateringdesk add-client --name "Demo Client" --phone 050-0000001 \
  --allergy-notes "Two guests: peanut allergy"
cateringdesk add-venue --name "Garden Hall" --capacity 400
cateringdesk add-menu-item --name "Herb chicken" --category main \
  --price-per-guest-cents 6500 --dietary-tags gluten-free
cateringdesk add-ingredient --name "Chicken breast" --unit kg \
  --supplier "Demo Meats" --unit-cost-cents 4200
cateringdesk add-recipe-line 1 1 --qty-per-guest 0.25
cateringdesk add-package --name "Classic" --min-guests 50 --item-ids 1

# Event -> quote -> deposit gate -> confirmed
cateringdesk add-event --client-id 1 --venue-id 1 --event-type wedding \
  --start "2027-01-10 18:00" --end "2027-01-10 23:00" \
  --expected-guests 220 --guaranteed-guests 200
cateringdesk create-quote 1 --package-id 1 \
  --extra staff:"Wait staff":12:45000 \
  --extra transport:Truck:1:90000 --valid-until 2027-01-05
cateringdesk accept-quote 1 --deposit-cents 729240

# Staff, equipment, prep, shopping
cateringdesk add-staff --name "Demo Chef" --role chef \
  --hourly-rate-cents 12000
cateringdesk assign-staff 1 1
cateringdesk add-equipment --name "Round table" --quantity 40 \
  --replacement-cost-cents 45000
cateringdesk reserve-equipment 1 1 22
cateringdesk generate-prep-plan 1
cateringdesk shopping-list --from 2027-01-01 --to 2027-01-31

# Money and reports
cateringdesk record-payment 1 500000 --kind payment --method bank_transfer
cateringdesk event-balance 1
cateringdesk report revenue-by-month --include-confirmed
cateringdesk report arrears
cateringdesk report quote-conversion
cateringdesk cancel-event 1
```

Extras whose description contains a colon can be passed as JSON:
`--extra-json '{"kind": "bar", "description": "Wine: red", "qty": 10, "unit_price_cents": 8000}'`.

Run `cateringdesk --help` and `cateringdesk <command> --help` for
the full command list (50+ commands).

## Limitations (honest list)

- **Not a tax invoice system.** Quotes, balances and VAT figures
  are management numbers. Issue tax invoices/receipts with your
  licensed invoicing software or accountant, and verify figures
  before relying on them.
- One business, one database file. No multi-branch, no user
  accounts or permissions, no cloud sync. The dashboard is
  read-only and intended for localhost; do not expose it to the
  internet (plain HTTP, token in the URL).
- No automatic reminders (SMS/email/WhatsApp), no online booking
  page, no payment processing - payments are recorded, not taken.
- Recipes are per-dish quantities per guest; there is no warehouse
  stock ledger for ingredients (the shopping list is a needs list,
  not inventory), no supplier purchase orders, and no nutritional
  calculation. Allergen/dietary fields are notes for the kitchen,
  not a medical guarantee.
- Cancellation tiers and the default deposit percent are built-in
  policy (deposit percent is configurable; tiers are fixed in this
  version). Make sure they match your contract before quoting.
- No prebuilt EXE is included; `build-exe.bat` creates one on
  Windows.

## Support

CateringDesk Pro is a TITAN Software Labs product, licensed for a
single catering business (see `LICENSE`). Your data is yours: it
lives in your SQLite file and can be exported to CSV or a JSON
snapshot at any time. For support, contact the seller through the
marketplace where you purchased the product, and include the output
of `cateringdesk dashboard` (no client names) plus the exact error
message if something failed.
