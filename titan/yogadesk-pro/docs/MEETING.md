# YogaDesk Pro — Team Meeting Transcript

Product planning and build review for YogaDesk Pro, a local-first
yoga/pilates studio management product. Attendees are roles on the
build team; all names, studios, and data discussed are fictional.

**Attendees:** Product Lead, Domain Engineer, QA Lead,
Studio Operations Advisor (former studio manager), Release Manager.

---

**Product Lead:** Goal for this build: a serious, complete,
fully-local product for a single yoga/pilates studio. No cloud, no
account, no subscription. One SQLite file, Python standard library
only, English documentation. It must be genuinely yoga-specific —
not a renamed generic booking tool.

**Studio Operations Advisor:** Then the differentiators have to be
the things studios actually get hurt by. Equipment: a reformer
class with eight students and six reformers is a safety incident,
not a rounding error. Aerial needs rigs. Hot yoga in an unheated
room is a refund queue. Prenatal with an uncertified instructor is
a liability problem.

**Domain Engineer:** Agreed. Those become hard rules, enforced at
scheduling, at timetable generation, on capacity changes, and again
at booking time — because rooms and instructors change after a
class is on the calendar. Capacity is capped by reformers for
reformer Pilates and by rigs for aerial, hot yoga requires a heated
room, prenatal requires an unexpired prenatal certification on
file.

**QA Lead:** And tests for the "changed after scheduling" path
specifically. That's where these products usually leak.

**Product Lead:** Memberships next. Studios sell three shapes:
unlimited monthly, class packs with credits and expiry, and intro
offers. Plus freeze — everyone asks to pause in August.

**Studio Operations Advisor:** Intro offers must be one per person,
or people farm them. Freeze needs an allowance per plan, and the
expiry should extend by the days actually frozen, not the days
requested. Credits need an audit trail — when a member says "I had
three classes left", the front desk needs the ledger, not an
argument.

**Domain Engineer:** Credit ledger it is: grant, consume, refund,
expire, forfeit, adjust, each with the running balance, and the
balance can never go negative. Booking spends the earliest-expiring
pack first, then unlimited. Cancellation: free inside the window
refunds the credit, late forfeits it and can add a fee, studio
cancellation refunds everyone, excused absence refunds, no-show
forfeits and can add a fee. One settlement per booking, ever.

**QA Lead:** What about reversing an excused absence after the
refunded credit was spent on another class?

**Domain Engineer:** Refused, with a clear error. Same spirit as
the money rules.

**Product Lead:** Money. Studios here quote prices net and add VAT
on the invoice. Configurable rate, exact rounding, integer cents
everywhere, basis points for percentages. No floats near money.

**Studio Operations Advisor:** Instructor pay is usually a flat
per-class fee, sometimes plus a percentage. The percentage needs a
revenue basis: pack credits have a per-credit value, private
sessions have a price, workshops have ticket value. Unlimited
visits are the fuzzy one.

**Domain Engineer:** We attribute a configurable
unlimited-visit value, default zero, documented in the README so
the studio chooses consciously. Payroll only counts completed
classes — a class can't be completed before it ends, so nobody
gets paid for a class that didn't happen.

**Product Lead:** Scheduling surface: weekly timetable generating
dated sessions, one-off classes, private sessions, workshops with
tickets. Conflicts across all three for instructor and room, and
member overlap for classes and privates. Booking window, waitlist
with ordered promotion that skips ineligible members.

**Studio Operations Advisor:** Waitlist promotion is where trust is
won or lost. If the first person in line has an expired waiver or
no credits, promote the next eligible person and keep the first
waiting — don't block the place and don't silently drop them.

**Domain Engineer:** That's the design. Retail and prop rentals:
mats, towels, bolsters with deposits held separately from revenue.
Late and damage fees come out of the deposit first; the applied
deposit settles the fee invoice but is never cash-refundable and
never counted as revenue.

**QA Lead:** Test plan: domain validation matrix, safety rules,
conflicts, credits and ledger invariants, freeze math,
cancellation/no-show, waitlist promotion and skipping, VAT
rounding edges, payroll math, reports, CSV import all-or-nothing
with row numbers, backup restore rejecting truncated/tampered/
broken-reference files, CLI end-to-end, dashboard escaping plus a
real HTTP smoke test, and two-connection concurrency for the last
credit, last place, invoice payment, and last stock item. Target
well over 220 tests.

**Release Manager:** Packaging: `install.bat`, `run.bat`,
`build-exe.bat`, README with a real workflow, demo data that seeds
idempotently, single-business license. No publishing in this build
step — review and release are separate gates.

**Product Lead:** Decisions locked. Build it.

---

## Decisions recorded

1. Equipment/certification safety rules are hard constraints,
   re-checked at booking time.
2. Credit ledger with running balance; balance never negative;
   earliest-expiring credits spent first.
3. Intro offers are one per member; freeze allowance per plan;
   unfreeze extends expiry by actual frozen days.
4. Prices are net of tax; configurable VAT in basis points; integer
   cents everywhere.
5. Payroll = per-class fee + revenue share, completed classes only,
   rounded half-up per class.
6. Waitlist promotion skips ineligible members without dropping
   them; deposits are never revenue and never cash-refundable.
7. Local-first: one SQLite file, stdlib only, read-only localhost
   dashboard, CSV + JSON backup with strict restore validation.
