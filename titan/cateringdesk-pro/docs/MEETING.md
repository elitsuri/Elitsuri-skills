# CateringDesk Pro - Product Meeting Transcript

Date: 2026-12-20
Attendees (roles): Product Lead (TITAN Software Labs), Builder
(engineering), QA Reviewer, Catering Operations Advisor (domain),
Release Manager.

Note: this is the internal product meeting record for the build.
All customer names, figures and examples discussed are fictional.

---

**Product Lead:** CateringDesk Pro is the catering sibling of the
existing Desk line. Same architecture and quality bar: stdlib-only
Python 3.11+, single SQLite file, integer-cents money, CLI plus a
localhost read-only dashboard, CSV and snapshot import/export, demo
seed. Fully local, no network, no personal data in the package,
documentation in English only.

**Catering Operations Advisor:** A small caterer loses money in
five places. One: the guest count shrinks after the food is bought,
so the guaranteed minimum has to be a billing floor, not a
suggestion. Two: events get "confirmed" on a handshake and then
cancel, so confirmation must sit behind a deposit. Three: the same
hall, the same waiter, or the same 20 tables get promised twice.
Four: prep starts too late because nobody worked backwards from
doors-open. Five: the shopping list is guessed instead of scaled
from recipes.

**Builder:** Then the model is: events carry expected, guaranteed
and final guest counts; billable guests are `max(expected,
guaranteed)` before the event and `max(final, guaranteed)` after.
Quotes price per guest from a set-menu package plus extras (staff,
rentals, transport), discount before VAT, exact 18% integer math.
Accepting a quote is the only road to `confirmed`, and it is atomic:
deposit gate (30% default, configurable), venue overlap and
capacity re-checked inside the same `BEGIN IMMEDIATE` transaction.

**QA Reviewer:** Venue conflicts only count committed events - an
inquiry must not block the hall. Back-to-back events at the same
venue are legal. Same half-open interval logic for staff shifts and
equipment windows.

**Catering Operations Advisor:** Equipment is where small caterers
bleed quietly. Tables and chafing dishes go out, some come back
broken, some never come back. Reservations must never exceed what
we own across overlapping events, damage and loss must land on the
client's balance, and lost units must shrink future availability
permanently.

**Builder:** Agreed. Availability = owned - lost - overlapping
reserved/checked-out. Damage/loss defaults to replacement cost per
unit, explicit charge overrides, and the charge joins the amount
due. Cancellation is tiered by days before the event - free over
30 days, then 10/25/50/75 percent - free before acceptance, and it
releases staff, equipment and prep in the same transaction with a
refund-due figure, never silently keeping a deposit.

**Catering Operations Advisor:** Prep timeline: confirm final count
a week out, order three days out, marinades two, bake and chill
one, pack twelve hours, load six, setup three, allergen briefing
one hour before doors. And allergy notes live on the client,
separate from dietary notes - the kitchen reads them differently.

**Builder:** The shopping list aggregates recipe quantities per
guest, scaled by billable guests and portions per guest, across
confirmed events in a range, rounded up in milli-units so we never
under-order, grouped by supplier with a cost estimate. Quoted
events are opt-in only.

**QA Reviewer:** Import safety at the reference bar: all-or-nothing
CSV with cross-field money validation (quote totals must match the
exact 18% computation), spreadsheet formula-injection protection
with lossless round-trip, snapshot import requiring the full table
and column set before an atomic swap. Test target 150+, covering
validation, lifecycle guards, venue/staff/equipment conflicts, quote
math and the guaranteed minimum, the deposit gate, cancellation
tiers, payments and arrears, prep timeline, shopping-list scaling,
CSV/snapshot round-trips, CLI smoke and web handler smoke.

**Release Manager:** Packaging: README with honest limits - not a
tax invoice system, no prebuilt EXE, build-exe.bat makes it on
Windows - LICENSE in the reference style, pyproject, launcher,
install/run/build-exe batch files, fictional demo data. No zip, no
publish, no GitHub push from the builder; parent handles packaging
after independent review. Price positioning stays in the established
19-49 USD band per the listings file; that decision is the parent's.

**Product Lead:** Scope cuts, explicitly: no ingredient stock
ledger or purchase orders (needs list only), no reminders, no
online booking or payment processing, read-only dashboard, fixed
cancellation tiers. Document them as honest limitations.

**All:** Agreed. Build it.
