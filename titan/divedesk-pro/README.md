# DiveDesk Pro

Local-first management software for a **scuba diving shop** —
certification-aware equipment rental, tank fills with gas analysis
logs, a regulator/BCD service workshop, dive courses, guided dives
and boat trips, retail sales, gift cards, invoices and reports. One
SQLite file, Python standard library only, no accounts, no cloud,
no network calls. Your shop data never leaves your computer.

Safety gates live in the core logic, not just the screens: an
expired tank test, an uncertified renter, an over-depth plan, a
missing medical form or a failed QC pressure test is rejected no
matter which interface asks.

## Quick start

**Windows:** double-click `install.bat` once, then `run.bat`. The
dashboard opens in your browser at `http://127.0.0.1:8767/`
(localhost only).

**Any platform with Python 3.11+:**

```bash
python3 launcher.py demo-seed     # optional: load demo data
python3 launcher.py serve --open  # dashboard
python3 launcher.py --help        # all CLI commands
```

Try the demo: `demo-seed` loads a fictional shop (Blue Reef Dive
Center) with customers, staff, an eleven-item fleet, retail
products, one checked-out rental, one workshop job, one nitrox
fill, a course and a boat trip. Seeding needs an empty database
and is a no-op when data exists.

## What it does

### Customers and certification
Name, contact details, date of birth, certification level
(none / discover / open water / advanced / rescue / divemaster /
instructor), agency and card number, nitrox flag, logged dives,
suit size, medical-form date and liability-waiver flag. Each level
carries a recreational depth limit (12/18/30/40 m) that the system
enforces everywhere.

### Equipment fleet
BCDs, regulator sets, wetsuits, fins, masks, dive computers,
weights and tanks, each with a permanent unique tag and optional
unique serial number (both immutable once created), brand/model,
size, condition, status (available / rented / maintenance /
retired / lost), purchase cost, half-day / day / weekend / week
rates, deposit, annual-service due date, and for tanks the VIP
(visual inspection) and hydrostatic test expiry dates plus volume.
Rental counts drive the maintenance-due report.

### Equipment rental
Multi-item contracts (`RNT-000001`, never reused) with a rate plan
per item. The same asset can never be double-booked: overlapping
reservations and active rentals are rejected, back-to-back
bookings are fine, and availability search filters by type, size
and date range. Checkout is gated four ways, re-checked at the
counter: signed waiver, deposit collected (configurable),
certification/depth rules — life-support gear (BCD, regulator,
tank, computer) rents standalone only to open-water divers or
above, and the planned maximum depth may not exceed the customer's
certification limit (for a nitrox/trimix tank an explicit planned
depth is mandatory: 0/unspecified, the CLI default, cannot rent
enriched gas, so the MOD and certification gates cannot be
skipped by omitting the depth) — and equipment safety dates: a tank whose
VIP/hydro test, or a regulator/BCD/computer whose annual service
date, does not cover the **whole rental period** (or is
unrecorded) cannot go out, and damaged gear never rents.
Checkout is only possible inside the rental window
(`start_at` reached, `end_at` not passed). Partial returns,
extensions (unreturned items re-priced, conflict-checked, safety
gates re-run against the new end, and extending while overdue
keeps the late fee already accrued; returned items keep their
price), late fees per hour with a configurable cap, damage and
lost charges capped at replacement value, capped discounts with
a mandatory reason, partial payments and refunds — overpayment
is always rejected. Deposits are released after return (or
refunded in full after cancellation), back by the original
tender, with any unpaid balance deducted first on return.
Overdue rentals are flagged automatically, and damage/late
balances on returned rentals stay in the outstanding report
until paid.

### Tank fills
Air, nitrox and trimix fills logged at the fill station: target
and **analyzed** O2 (tenths of a percent), helium for trimix,
computed MOD at ppO2 1.4, start/end pressures, operator and
customer. Gates: tanks only, on the premises, VIP and hydro tests
current (expired or unrecorded means no fill), nitrox 22.1–40.0%
O2, trimix helium 5–70%, an analyzer reading within 1.0% O2 of
the target mix is mandatory for enriched gas, and nitrox/trimix
require both a nitrox-certified customer (trimix also advanced
certification) and a named fill operator — enriched gas is
never filled anonymously. A tank's contents are tracked from its
fill history: a nitrox/trimix-filled tank rents only to a diver
certified for that gas (and within its MOD, at an explicitly
declared planned depth) until a completed air fill resets it.
Cancelling a fill voids its charge but never erases the recorded
gas — the fill may physically have happened, so the contents stay
conservatively gated (a cancelled air refill after nitrox reverts
to nitrox) until a later completed fill resets them for certain.
Per-gas prices are settings; fills are billable and
invoicable like everything else.

### Service workshop
A service catalog (regulator annual service and overhaul, BCD
service, computer battery/pressure test, tank VIP, tank hydro,
O-ring kits, drysuit leak test — seed it with `service-seed`, then
edit freely). Jobs for customer or fleet equipment run a guarded
pipeline: `received → in_progress → quality_check → ready →
picked_up`. The `ready` step is blocked until a **QC pressure
test is recorded as passed** (at least 100 bar); a failed QC
loops back to rework and quarantines the gear. The quarantine is
equipment-level state from the whole job history: cancelling the
failed job — or creating and cancelling any later job, received
or in progress — leaves fleet equipment in maintenance, unflippable
to available and unrentable, until a later job passes QC **and is
picked up**. Technician
assignment (technician roles only), parts consumed from retail
stock, rush fees, promised dates with overdue flags, labor-minute
logging for payroll, and pickup blocked until the balance is
paid. Fleet equipment in the workshop is marked maintenance and
returns to available at pickup with its service/VIP/hydro clocks
reset according to the services performed. One open job per fleet
item; rented/retired/lost equipment cannot enter the workshop;
cancellation restocks parts.

### Courses
Open Water, Advanced, Rescue, Divemaster and Nitrox specialty
offerings with an assigned instructor (instructor role required),
capacity, price and dates, plus scheduled sessions
(classroom/pool/open water) with instructor double-booking
protection (including against the instructor guiding a trip at
the same time, and vice versa; inactive instructors cannot take
sessions or enrollments). Enrollment gates, all in the core:
signed waiver, medical form within 12 months **of today** (a
backdated course cannot launder a stale form; currency is
re-checked at completion), prerequisite certification, minimum
logged dives (Divemaster: rescue + 40 dives) and minimum age
from date of birth; capacity can never be overbooked and
duplicate enrollments are rejected. Completion requires the
balance paid, then issues a sequential certification number
(after which the enrollment payment can no longer be refunded)
(`CERT-000001`, never reused) and upgrades the customer's record
(nitrox grants the nitrox flag).

### Guided dives and boat trips
Trips with a guide (divemaster/instructor), departure/return,
capacity, seat price, site, maximum depth and minimum
certification (a trip deeper than its minimum level allows cannot
be created). Every seat is a named diver: seats beyond the
booker need `passenger_customer_ids`, and waiver, certification
and depth limit are checked for **each** diver at booking and
again at check-in; bookings can never overbook the boat or
double-book a diver. Manifest with each diver's certification
and depth limit, check-in, no-shows on completion, and weather
cancellation that cancels every live booking so payments become
refundable.

### Retail, gift cards, invoices
Products with stock levels, reorder points and low-stock alerts
(the same stock feeds workshop parts); sales decrement stock,
returns restock, reduce the amount owed by the proportional value
of the returned goods (discount and tax included, paid or not),
and refund only the excess actually collected — back to the
original tender, so gift-card money returns to the card and can
never be cashed out while the card is active or refunded twice; a
voided/expired card's share falls through to cash instead of being
trapped. Manual refunds likewise go back by the original tender
only, across rentals, jobs, sales, enrollments, trip bookings and
fills.
Gift cards issue, redeem partially against any billable record
(never a cancelled one), refund back to the card (never onto an
expired card), expire and void, with a full ledger. Expired card
value is reported as breakage, not liability.
Invoices (`INV-000001`, sequential, **never reused** — not after a
void, not after restoring an older backup, and a failed creation
leaves no gap) are generated from rentals, jobs, sales,
enrollments, trip bookings or fills (never a cancelled record or a
fully returned sale; a record with a live invoice must void it
before cancelling, returning sale items, adding job parts or
extending a rental — optional money movements never change a
total under a live invoice; a physical gear return is never
blocked, and its late/damage charges are invoiced by
void-and-reissue) with the tax snapshot from creation time and a
frozen snapshot of lines and header, so later fees or renames
never rewrite an issued invoice. They print as plain text
ready to email, and the printed lines always sum to the total.

### Money and configuration
Integer cents everywhere — no float ever touches money. Settings:
shop name, currency and symbol, tax rate (basis points), late-fee
rate and cap, deposit-required policy, maximum discount, fleet
maintenance interval, annual-service/VIP/hydro intervals, per-gas
fill prices, gift-card expiry, shop hours.

### Reports
Daily revenue by category — rentals, workshop, retail, courses,
trips, tank fills (cash collected; deposits are liabilities,
reported separately), fleet utilization % overall and per type,
overdue rentals with contact details, equipment due for service,
tank VIP/hydro tests due, fill-station log by gas, technician
workload and payroll (labor minutes × hourly rate, course sessions
and trips led), top customers, low stock, outstanding balances,
deposits held, gift-card liability, per-asset profitability,
course fill rates and trip occupancy.

### Data safety
CSV import/export for customers, fleet and products (imports are
all-or-nothing with row-numbered errors, accept Excel BOM/minimal
columns, and exports neutralize spreadsheet formula injection —
a literal leading quote is doubled, so `=cmd` and `'=cmd`
round-trip exactly; surrounding whitespace in imported cells is
normalized, as at record creation; imported gear that was rented
comes back as available, since a CSV cannot recreate a live
rental — likewise fleet CSV does not carry workshop/QC-quarantine
history or tank gas contents; use the JSON backup to move full
safety state).
Full JSON backup (format v2; v1 backups migrate on restore) with
a SHA-256 checksum; restore verifies the checksum and then
validates settings, types, ranges, enums, uniqueness, every
cross-table reference, counters, money consistency (record
totals recomputed from lines, tax/discount ranges, payments
capped at totals and tied by tender to the gift-card ledger,
gift balances never above the issued amount, stock moves tied
to the sales/jobs that caused them, issued invoices tied to
their record) and cross-entity state consistency (equipment
status vs checked-out rentals and open jobs, safety gates on
live rentals and trip bookings, QC state including picked-up
jobs, course/trip capacity, named passengers per seat, no
overlapping bookings or instructor/guide clashes) before
replacing data atomically — a tampered backup that the live
service could never have produced is rejected, even with a
recomputed checksum. Two exceptions are indistinguishable from
legitimate operator action and are documented as such: a stock
adjustment recorded as an adjustment, and trip seats in a v1
backup (booked before per-passenger records existed).
Every mutation runs inside one SQLite write transaction covering
its validation checks as well as its writes, so concurrent
payments, refunds, deposit releases, gift-card operations, job
cancellations and stock adjustments can never double-pay,
double-restock or lose an update, and a second checkout of the
same asset fails cleanly. A corrupt or foreign database file is
refused rather than replaced.

## Interfaces

- **Web dashboard** (localhost only, no external assets, all values
  HTML-escaped, cross-site POSTs refused): dashboard, customers,
  fleet, rentals, tank fills, workshop, courses, trips, sales,
  reports, with add-customer and add-equipment forms.
- **CLI**: 81 commands (`customer-add`, `rental-create`,
  `fill-create`, `job-advance`, `job-qc`, `enroll`,
  `enrollment-complete`, `trip-book`, `trip-manifest`,
  `sale-create`, `pay`, `gift-redeem`, `invoice-create`,
  `report …`, `backup`, `restore`, …). Money arguments are integer
  cents; output is JSON.
- **Python API**: `from divedesk import DiveService, Reports`.

## Development

```bash
python3 -m unittest discover -s tests -v   # 361 tests
```

`build-exe.bat` optionally builds a standalone Windows EXE with
PyInstaller (that step downloads PyInstaller; DiveDesk Pro itself
runs from source, fully offline).

## License

See `LICENSE`. Keep your own backups of your database file
(`backup` command) — it is the whole shop.
