# DiveDesk Pro — Product Meeting Transcript

**Attendees:** Product lead, Lead engineer, QA engineer, Dive-shop
operations advisor
**Topic:** Scope and design decisions for DiveDesk Pro 1.0

---

**Product lead:** The target is a single-location dive center that
rents gear, fills tanks, services regulators, teaches courses and
runs a boat. It must work offline on one counter computer, install
with no downloads, and keep every record in one file the owner can
back up.

**Operations advisor:** This is a safety business before it is a
retail business. A tank with an expired hydro test does not get
filled, full stop. An uncertified walk-in does not rent a regulator
set and wander off. A student without a current medical form does
not get in the pool. If the software makes those mistakes easy, it
is worse than paper.

**Lead engineer:** Then the gates live in the service core, not in
the screens. Tank VIP and hydro expiry block both fills and rental
checkout, and checkout re-checks them at the counter in case a test
expired between booking and pickup. Life-support gear — BCD,
regulator, tank, computer — rents standalone only to open-water
divers or above, and every rental and guided dive carries a planned
depth checked against the certification limit: discover 12 m, open
water 18, advanced 30, rescue and above 40. Regulator, BCD and
computer annual-service dates gate checkout the same way.

**Operations advisor:** Fills need the analysis log. Nitrox without
an analyzer reading is how people get hurt. Target mix, measured
mix, MOD on the record, and enriched gas only for nitrox-certified
customers. Trimix is advanced territory.

**QA engineer:** And the workshop: a regulator does not go back on
the rental shelf because someone dragged a card to "ready". The
pipeline forces a recorded QC pressure test — pass, with the test
pressure — before ready, and a fail loops back to rework and wipes
the record so the next test is a fresh one. Pickup only when paid.
Fleet gear comes back with its service, VIP or hydro clock reset by
whatever work was actually done.

**Product lead:** Courses and the boat are where capacity bites.
Enrollment checks waiver, medical form inside twelve months,
prerequisite certification, logged dives and age — divemaster
means rescue, forty dives, eighteen years old. Completion issues
the certification number only once the balance is paid, and
upgrades the customer's record. Trips cannot be created deeper
than their minimum certification allows, bookings check the
diver's own depth limit, the boat cannot be overbooked, and a
weather cancellation cancels every booking so refunds are clean.

**Lead engineer:** Money stays boring and exact. Integer cents,
tax in basis points snapshotted at creation, discounts capped with
a mandatory reason, damage and lost charges capped at replacement
value, late fees capped by configuration. One payment core serves
rentals, jobs, sales, enrollments, trip bookings and fills:
payments capped at the balance, refunds back by the original
tender only, gift-card money never cashed out while the card is
alive and never trapped when it dies. Invoices sequential, never
reused, no gaps on failure, frozen line snapshots.

**QA engineer:** Test plan: the gate matrices — every certification
level against depth, every gas mix against its bounds, the job
transition truth table with the QC gate, capacity edges for
courses and boats, tender-exact return splits, tampered backups
with recomputed checksums, and concurrency — eight simultaneous
payments against one balance collect exactly once. Target: 300+
tests, all green before packaging.

**Product lead:** Reports the owner actually opens: revenue by
category with deposits kept out of it, fleet utilization, overdue
gear with phone numbers, service-due and tank-test-due lists before
they become checkout surprises, the fill-station log, payroll,
outstanding balances and deposits held. Ship it.
