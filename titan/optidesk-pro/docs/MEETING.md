# OptiDesk Pro - Product Meeting Transcript

Date: 2026-12-20
Attendees (roles): Product Lead (TITAN Software Labs), Builder
(engineering), QA Reviewer, Optical Retail Advisor (domain),
Release Manager.

Note: this is the internal product meeting record for the build.
All customer names, figures and examples discussed are fictional.

---

**Product Lead:** We are building OptiDesk Pro, the optical-shop
sibling of PhysioDesk Pro. Same architecture, same quality bar:
stdlib-only Python 3.11+, single SQLite file, integer-agorot money,
CLI plus a localhost read-only dashboard, CSV and snapshot
import/export, demo seed. Fully local, no network, no personal data
in the package, documentation in English only.

**Optical Retail Advisor:** A small optical shop lives on four
things: prescriptions it can trust, frame stock it can count, orders
it can track through the lab, and recalls that bring customers back
when their prescription expires. If any of those is sloppy, the shop
loses money or a customer. Prescription entry must be strict: powers
in quarter-diopter steps, axis only makes sense with a cylinder, PD
in half-millimetre steps. Shops mistype these constantly.

**Builder:** Agreed. Powers are stored as integer quarter-diopter
units, never floats, so -2.50 is exactly -10 units and -2.30 is
rejected at the door. AXIS is required if and only if CYL is
non-zero, 0 to 180. ADD is non-negative. PD is stored in tenths of a
millimetre and must land on a 0.5 mm step between 40 and 80.

**QA Reviewer:** And the recall list must only look at each
customer's latest prescription. An old expired prescription that was
superseded by a new exam must not trigger a phone call. Also skip
inactive customers.

**Product Lead:** Orders. Lifecycle?

**Optical Retail Advisor:** Draft at the counter, sent to lab, in
production, ready, delivered. Cancellation only before "ready" -
once the pair is made, it is finished work. The frame comes off the
shelf when the order is created, not when it is delivered, or two
salespeople will sell the same last frame.

**Builder:** Reservation on creation with an audited stock movement,
release on cancellation. Cancellation is refused while a deposit is
still held; refund first. That keeps the books honest - no silent
kept deposits. Prices are snapshotted from the catalog at order
creation so a later price change never rewrites an open order.

**QA Reviewer:** Money. Catalog prices in Israel are quoted gross,
VAT included. But some B2B orders are quoted net. Support both?

**Builder:** Yes. Default gross with the exact 18% split
(net = round_half_up(gross / 1.18)); `--vat-exclusive` prices net
and adds VAT exactly (vat = round_half_up(net * 0.18)). Discount
applies before VAT either way. Integer agorot everywhere, and the
import validators re-check net + VAT = gross and the line-total
identity, so a hand-edited CSV cannot smuggle inconsistent money in.

**Optical Retail Advisor:** Warranty: frames typically 12 months,
lenses 24. Claims must be checked against the component expiry -
a frame claim at month 14 is not the shop's problem, a lens coating
claim at month 14 is.

**Builder:** Warranty record is created automatically on delivery
with configurable months; claims check expiry per component and
follow open -> approved -> resolved, or rejected.

**Product Lead:** Appointments and lab tracking?

**Builder:** Eye exams mirror the clinic scheduler: optometrists
with working hours, rooms, conflict-safe booking across
optometrist/room/customer, waitlist with offer-on-cancel and
one-command promotion. Lab orders are separate records per order and
supplier with sent/expected/received dates and an overdue report,
because "where are my glasses" is the shop's most common phone call.

**QA Reviewer:** Concurrency and import safety stay at the reference
bar: BEGIN IMMEDIATE transactions with checks repeated inside,
conditional updates, all-or-nothing CSV import with spreadsheet
formula-injection protection, snapshot import that validates the
full table/column set before atomically replacing anything. Test
target: at least 120 tests, covering validation edges, money/VAT,
lifecycle transitions including illegal ones, stock movements,
appointment conflicts, prescription rules, CSV/snapshot round-trips,
CLI smoke and web handler smoke.

**Release Manager:** Packaging: README with honest limits - no
prebuilt EXE, build-exe.bat makes it on Windows - LICENSE in the
reference style, pyproject, launcher, install/run/build-exe batch
files, fictional demo data. No zip, no publish, no GitHub push from
the builder; parent handles packaging after independent review.
Price positioning stays in the established 19-49 USD band per the
listings file; that decision is the parent's.

**Product Lead:** Scope cuts, explicitly: no prism/base-curve
modeling (notes field), no lens-blank stock (lenses are made to
order), one frame per order, read-only dashboard, no reminders, no
tax invoices. Document them as honest limitations.

**All:** Agreed. Build it.
