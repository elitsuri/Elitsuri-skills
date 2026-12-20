# BakeryDesk Pro — Team Meeting Transcript

**Date:** 2026-12-20
**Attendees:** Product Lead (PL), Domain Engineer (DE), QA Engineer (QA),
Packaging Engineer (PE)
**Subject:** Scope and design decisions for BakeryDesk Pro 1.0.0, a
local-first bakery / pastry-shop management product in the TITAN
Software Labs line, following the established single-file SQLite,
stdlib-only pattern.

---

**PL:** The brief is a serious bakery product, not a renamed catering
tool. A bakery's day revolves around perishable stock and a bake
schedule. What are the non-negotiable domain pieces?

**DE:** Five. One, ingredient inventory with units, cost, low-stock
thresholds, expiry dates and an audited movement ledger — stock never
goes negative. Two, recipes as a bill of materials per batch with
yield, allergens, shelf life, food-cost percent and margin, plus
repricing when ingredient costs move. Three, production planning:
orders with a guarded lifecycle, ingredient reservation at plan time
and consumption at start, oven/station capacity conflict checks over
time windows, scaled requirements, and waste recording with waste
percent. Four, customers — retail and wholesale with discount tiers —
and custom cake orders with a deposit gate, pickup/delivery, flavor,
size, inscription, and cancellation fee tiers. Five, money: daily
POS-lite sales and wholesale invoices that decrement finished goods,
payments, arrears aging, and an exact revenue/VAT split.

**QA:** Money conventions? Catering quoted net of VAT because event
quotes are "+ VAT". A bakery shelf price is gross. If we copy the
catering convention we will confuse every user.

**DE:** Agreed — shelf prices, cake prices, sale lines and invoice
lines are gross. Every document splits gross into net plus exactly
18% VAT with integer math, so net + VAT always equals gross. Food
cost is measured against the net price, which is how bakery targets
are set. All money is integer cents; ingredient quantities are
integer milli-units so 0.35 kg per batch scales exactly.

**PL:** Finished goods. How do sales know what is on the shelf?

**DE:** Completing a production order creates a finished batch with an
expiry derived from shelf life. Sales, invoices and waste all take
stock FEFO — earliest expiry first — and record allocations per
batch, so voiding a sale or invoice restores the exact batches.
Selling more than was produced is a hard conflict, checked inside
the write transaction.

**QA:** Reservation semantics are the classic race: two planned orders
both assuming the same flour. And station capacity.

**DE:** Planning reserves: availability equals stock minus other
planned orders. Starting production consumes and re-checks physical
stock, so even an order planned with an explicit shortage override
cannot over-consume. Station capacity sums overlapping
planned/in-production quantities per window; back-to-back windows do
not conflict. All writes run under `BEGIN IMMEDIATE` with checks
repeated inside the transaction, same discipline as the rest of the
line.

**PL:** Cake orders — deposit and cancellation policy?

**DE:** Default deposit 50% of gross, configurable per order and by
setting; confirmation is blocked until paid. Cancellation tiers by
whole days before pickup: a week or more free, 3–6 days 25%, 1–2
days 50%, same day 100% — a custom cake is perishable and made to
order, so late tiers are steep. Money paid above the fee stays as a
refundable balance; we never auto-refund, the operator records it.

**QA:** Wholesale: tiers standard/silver/gold/platinum at
10/15/20/25%, explicit discount overrides, credit limit enforced
across invoices, unpaid sales and cake balances. Retail customers
cannot carry a tier. Duplicate phone/email detection formatting-
insensitive.

**PL:** Staff?

**DE:** Simple but real: roles, hourly rates, shift assignment with
per-person overlap protection, station tagging, exact labor cost,
staff-hours report. No payroll, no tax — out of scope.

**QA:** Import/export is where these products usually lose trust.
Requirements: CSV per table with formula-injection protection that
round-trips, JSON snapshot of the whole database, both
all-or-nothing with validation — types, ranges, choice fields, exact
money recomputation, foreign keys, and whole-database invariants
(station capacity, shift overlaps, payment ceilings, deposit gate).
A tampered or partial snapshot must change nothing.

**PE:** Packaging follows the line: `install.bat`, `run.bat`,
`build-exe.bat` (PyInstaller), `launcher.py`, `pyproject.toml`,
English README and LICENSE, demo data snapshot under `examples/`,
dashboard on 127.0.0.1 with a mandatory token. No network calls in
the product, no personal data anywhere, English only.

**PL:** Scope cuts for 1.0?

**DE:** No multi-location, no barcode hardware, no online ordering,
no payment processing, no ingredient lot-level tracking — one expiry
date per ingredient, refreshed on receipt. Finished batches are
lot-tracked, which is where FEFO matters most. Those limits go in
the report honestly.

**QA:** Test target: 200+ unittest cases — domain math, stock
invariants, production lifecycle, capacity, deposit gate,
cancellation tiers, FEFO sales, arrears, reports, CSV/snapshot
round-trips and tamper rejection, CLI end to end, web escaping.

**PL:** Decisions recorded. Build it.
