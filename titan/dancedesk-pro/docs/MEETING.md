# DanceDesk Pro — Product Meeting

Attendees: Product Lead, Lead Engineer, QA Engineer, Studio Operations
Advisor (former dance studio manager). All names and examples in this
document are fictional.

## Problem

Small and mid-size dance studios run on a spreadsheet, a paper
register and memory: who has credits left, whose waiver expired,
which room has a floor safe for pointe work, who is waitlisted for
the full Saturday class, which costumes are still out after the
recital, and what each instructor is owed at month end. Generic
booking tools do not model credits, make-ups, floors, cast lists or
costume deposits. DanceDesk Pro is a local-first desktop product for
one studio: one SQLite file, no account, no subscription.

## Discussion

**Operations Advisor:** The floor rule is non-negotiable. Ballet and
pointe on concrete or plain wood injures dancers. If the software
lets you schedule pointe in the wrong room, it is worse than paper.

**Lead Engineer:** Then it is a hard validation, not a warning: any
session whose style is ballet/pointe, or flagged pointe, requires a
sprung or marley floor — one-off classes, timetable slots and
generated sessions alike.

**Product Lead:** Credits are the heart of the business model:
monthly unlimited, class packs, trial, term. Booking reserves a
credit. What does cancellation do?

**Operations Advisor:** Timely cancellation earns a make-up credit
with an expiry — never cash back, and never both. Late cancellation
burns the credit; some studios also charge a fee. If we cancel the
class, everyone gets a make-up and nobody pays a fee. Excused
absence (illness, with notice) also earns a make-up.

**QA Engineer:** Attendance corrections happen constantly. Marking
excused twice must not mint two make-ups, and reversing an excused
absence after the make-up was spent must be refused, not silently
create a negative balance.

**Lead Engineer:** Settlement is idempotent per status, reversal
voids the issued make-up, and reversal is blocked when the make-up
is already used. Make-ups are single-use, style-restricted to the
original class style (or the plan restriction), and expire.

**Operations Advisor:** Waivers. No signed, in-date waiver means no
class — insurance depends on it. But some adult drop-in studios will
want it off.

**Product Lead:** Default on, one setting to turn off. Minors need a
guardian name plus phone or email at registration.

**Operations Advisor:** Recitals are where studios bleed time: cast
lists per piece, costume sizes per dancer, ticket inventory, and
costumes that never come back. Deposits must not be counted as
revenue — that mistake corrupts the books.

**Lead Engineer:** Costume loans keep the deposit on the loan record,
separate from the rental invoice. Late/damage fees are applied from
the deposit first; anything beyond it stays as an open invoice.
Ticket sales cannot oversell, and paid tickets need an explicit
refund to release seats.

**QA Engineer:** Waitlist promotion must respect the same rules as
booking — credits, waiver, overlaps — and skip someone who is no
longer eligible instead of blocking the queue forever.

**Product Lead:** Money is integer cents, payroll is per taught class
rounded half-up so lines add up, revenue reports exclude deposits,
and earned class value is reported separately from collected cash.

## Decisions

1. Python 3.11+ standard library only; single SQLite file; foreign
   keys on; every write in a `BEGIN IMMEDIATE` transaction.
2. Ballet/pointe requires sprung or marley floor — hard block.
3. Instructor can only teach styles on their record (≥1 required).
4. Plans: monthly unlimited (no credit count), pack, trial (exactly
   one credit), term; enrollment + credits + invoice atomically.
5. Cancellation: configurable free window (default 12h); timely →
   make-up with expiry (default 60 days); late → credit consumed +
   optional fee; studio/instructor cancel → make-up, no fee;
   excused → make-up. Never refund + make-up together.
6. Attendance settlement idempotent and reversible exactly through
   the make-up it issued; spent make-up blocks reversal.
7. Waiver enforcement on by default; guardian required for minors;
   age bands enforced when set on a class.
8. Weekly timetable generates dated sessions idempotently; cancelled
   occurrences are never recreated; conflicts are skipped and
   reported, not forced.
9. Waitlist promotion in order, eligibility-checked, skipping
   ineligible entries; expired entries are marked expired.
10. Enrollment cancel: credits forfeited, invoice voided/written
    off, make-ups voided, future bookings cancelled without make-up.
11. Costume deposits tracked separately, never revenue; fees applied
    from deposit first.
12. Read-only localhost dashboard, HTML-escaped; CLI with JSON output
    for every flow; CSV import all-or-nothing with row-numbered
    errors; versioned JSON backup/restore with FK validation.
13. Fictional demo data only; all documentation in English.
