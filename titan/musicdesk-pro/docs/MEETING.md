# MusicDesk Pro — Design Meeting Transcript

**Date:** 2026-12-20
**Attendees:** Product lead (PL), Lead engineer (LE), QA lead (QA),
Studio operations advisor (OPS — runs a 4-teacher lessons studio)

---

**PL:** Goal: a serious, sellable, local-first product for music
schools and private-lesson studios. Same house rules as our other
desk products: Python 3.11+ standard library only, one SQLite file,
integer cents, no network except a localhost dashboard, English docs.

**OPS:** The daily pain is scheduling. A teacher, a student and a
room can each be double-booked, and the classic disaster is a piano
lesson in the room without a piano. All three conflicts plus that
one, please. And most lessons are recurring weekly — I need to set
"Mondays 16:00 with Maya" once and generate a month.

**LE:** Agreed. Booking checks teacher, student and room overlap
half-open, so back-to-back is fine. Working hours are settings
(08:00–21:00 default) with an explicit override flag. Recurring
slots check standing clashes against other slots on the same
weekday, and generation materializes dated lessons one transaction
at a time: clashing or credit-less weeks are skipped and reported,
and re-running generation never duplicates a week.

**OPS:** Money side: parents buy a 10-lesson pack or a monthly plan.
When someone cancels late, the credit is gone — that's the policy
that keeps the studio alive. When *we* cancel, or they cancel in
time, they get a make-up lesson. The thing I must never see is a
credit both refunded *and* turned into a make-up.

**LE:** That's the core invariant. Booking reserves one credit.
Teacher/school cancellation or a timely student cancellation
converts the reserved credit into a make-up credit with an expiry
(60 days default). Late cancellation keeps it consumed and can add
a fee invoice. Excused absence converts to make-up, once. If the
lesson itself was booked with a make-up credit and gets cancelled
in time, that same credit is released — no chains of new credits.
Free-cancel window, fee, and whether late cancels consume credit
are all settings, because every studio argues about these.

**QA:** And credits can never go negative, a pack can't be
over-booked because reservation happens at booking, and a failed
group booking rolls back every participant's credit. I'll test all
three, plus expired enrollments and expired make-up credits.

**OPS:** Group lessons — theory class, ensemble. Capacity, kids
joining and leaving individually. One kid leaving shouldn't cancel
the class.

**LE:** Group and workshop kinds with capacity; join/leave per
student under the same cancellation policy; the lesson itself only
cancels when the last student leaves. Private/make-up/trial stay
single-student.

**PL:** Payments?

**OPS:** Partial payments are normal — half now, half next month.
I need outstanding balances and who's overdue, per family. Also
recital fees and other one-off invoices.

**LE:** Enrollment creates its tuition invoice; payments can target
the enrollment or any invoice, overpayment is rejected, refunds are
negative payments with a floor. Manual invoices, voiding unpaid
ones, overdue list and arrears aging buckets.

**OPS:** We rent violins and guitars to beginners — deposit plus
monthly rent, and they come back late or scratched. We also sell
strings and rosin at the desk.

**LE:** Rental inventory with serials; rent + deposit on one
invoice; double-renting is impossible because status flips inside
the transaction; late fee per day and damage come out of the
deposit, excess gets its own fee invoice. Accessory sales decrement
stock atomically and can leave a balance only when there's a
student to bill.

**OPS:** Practice tracking is what parents actually ask about.
Minutes a day, and what was assigned last lesson.

**LE:** Practice log, one entry per student/instrument/day,
editable. Progress report: practice minutes and days, attendance
rate, credits and make-up credits left, balance, last practice
assignment. Leaderboard for the studio wall.

**PL:** Reports the owner runs monthly?

**OPS:** Payroll first — teachers are paid per lesson taught, and
yes, a late cancellation still pays the teacher; they kept the
slot. Timely cancels and our own cancels don't. Group class pays
once, not per kid. Then revenue — what actually came in, by month
and instrument — and whether rooms and teachers are utilized.

**LE:** Payroll: completed plus late student cancellations by
default, switchable; per-lesson minutes × hourly rate, rounded
half-up to cents per lesson so lines add up. Revenue by
month/instrument is cash received; revenue by teacher is earned
value (plan price ÷ credits) per completed place, labelled as such.
Utilization is booked minutes over working-hours minutes in the
range — documented that weekends count, so owners pick sensible
ranges.

**QA:** CSV import/export for the migration-from-spreadsheet crowd,
with row errors that don't abort the file. JSON backup/restore with
column-name validation so a corrupt snapshot can't inject SQL.
Dashboard read-only, localhost only, everything escaped. CLI JSON
out, cents everywhere, and a demo dataset so a buyer sees a living
studio in one command.

**PL:** Decisions locked. Build it, test it hard — scheduling
conflicts, credit policy, money, rentals, reports, CSV, CLI, web —
and write the report. No pricing in the product; packaging and
publishing are separate steps.
