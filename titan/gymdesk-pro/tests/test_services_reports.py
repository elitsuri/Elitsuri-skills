"""Tests for gymdesk.services and gymdesk.reports.

Money expectations are hand-checked in integer cents in the comments
next to each assertion.  Dates are fixed; nothing here depends on
today except one explicit default-joined_on smoke check.
"""

import os
import tempfile
import unittest

from gymdesk import reports
from gymdesk.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from gymdesk.services import GymService
from gymdesk.store import Store


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "gym.db"))
        self.store.init_schema()
        self.addCleanup(self.store.close)
        self.svc = GymService(self.store)
        self._member_seq = 0
        self._plan_seq = 0

    # -- helpers -----------------------------------------------------

    def member(self, name=None, **kwargs):
        self._member_seq += 1
        kwargs.setdefault("joined_on", "2026-01-05")
        return self.svc.create_member(
            name or f"Member {self._member_seq}", **kwargs
        )

    def plan(self, name=None, duration_days=30, price_cents=19900,
             max_checkins=0, **kwargs):
        self._plan_seq += 1
        return self.svc.create_plan(
            name or f"Plan {self._plan_seq}",
            duration_days=duration_days,
            price_cents=price_cents,
            max_checkins=max_checkins,
            **kwargs,
        )

    def subscribed_member(self, start_on="2026-06-01", **plan_kwargs):
        member = self.member()
        plan = self.plan(**plan_kwargs)
        sub = self.svc.create_subscription(member.id, plan.id, start_on)
        return member, plan, sub

    def trainer(self, name="Trainer One", **kwargs):
        return self.svc.create_trainer(name, **kwargs)

    def session(self, trainer_id, session_on="2026-06-16",
                start_time="07:00", duration_min=60, capacity=2,
                title="Yoga", room="Studio A"):
        return self.svc.create_session(
            trainer_id, title, session_on, start_time,
            duration_min=duration_min, capacity=capacity, room=room,
        )


class CreatePassthroughTests(ServiceTestCase):
    def test_create_member_plan_trainer(self):
        member = self.member("Ada Example", email="ada@example.com")
        self.assertEqual(member.status, "active")
        self.assertEqual(member.joined_on, "2026-01-05")
        plan = self.plan("Monthly", duration_days=30, price_cents=19900)
        self.assertEqual(plan.max_checkins, 0)
        trainer = self.trainer(specialty="Yoga")
        self.assertEqual(trainer.specialty, "Yoga")

    def test_create_with_archived_status_is_atomic(self):
        member = self.member(status="archived")
        self.assertEqual(member.status, "archived")
        plan = self.plan(status="archived")
        self.assertEqual(plan.status, "archived")
        trainer = self.trainer(status="archived")
        self.assertEqual(trainer.status, "archived")

    def test_invalid_status_validated_before_creation(self):
        for create in (
            lambda: self.svc.create_member(
                "X", joined_on="2026-01-05", status="bogus"),
            lambda: self.svc.create_plan(
                "X", duration_days=30, price_cents=100, status="bogus"),
            lambda: self.svc.create_trainer("X", status="bogus"),
        ):
            with self.assertRaises(ValidationError):
                create()
        counts = self.store.counts()
        self.assertEqual(counts["members"], 0)
        self.assertEqual(counts["plans"], 0)
        self.assertEqual(counts["trainers"], 0)

    def test_create_member_defaults_joined_on(self):
        member = self.svc.create_member("No Date")
        self.assertRegex(member.joined_on, r"^\d{4}-\d{2}-\d{2}$")


class SubscriptionCreationTests(ServiceTestCase):
    def test_end_date_and_price_snapshot(self):
        # 30-day plan starting 2026-06-01: start day is day 1, so
        # end = 2026-06-01 + 29 days = 2026-06-30.
        member, plan, sub = self.subscribed_member()
        self.assertEqual(sub.start_on, "2026-06-01")
        self.assertEqual(sub.end_on, "2026-06-30")
        self.assertEqual(sub.price_cents, 19900)
        self.assertEqual(sub.status, "active")
        self.assertEqual(sub.frozen_days_total, 0)

    def test_end_date_across_leap_february(self):
        # 2024 is a leap year: 2024-02-10 + 29 days = 2024-03-10
        # (19 days to 2024-02-29, then 10 more).
        _, _, sub = self.subscribed_member(start_on="2024-02-10")
        self.assertEqual(sub.end_on, "2024-03-10")

    def test_one_day_plan_ends_same_day(self):
        _, _, sub = self.subscribed_member(duration_days=1)
        self.assertEqual(sub.end_on, sub.start_on)

    def test_overlap_variants_conflict(self):
        member, plan, _ = self.subscribed_member()  # 06-01..06-30
        other_plan = self.plan(duration_days=90)
        for start in ("2026-06-01",   # identical start
                      "2026-06-15",   # inside
                      "2026-06-30",   # starts on last day (inclusive)
                      "2026-05-15"):  # encloses (90 days from May 15)
            with self.assertRaises(ConflictError, msg=start):
                self.svc.create_subscription(
                    member.id, other_plan.id, start)

    def test_day_after_end_is_allowed(self):
        member, plan, _ = self.subscribed_member()
        sub2 = self.svc.create_subscription(
            member.id, plan.id, "2026-07-01")
        self.assertEqual(sub2.end_on, "2026-07-30")

    def test_cancelled_and_expired_do_not_block(self):
        member, plan, sub = self.subscribed_member()
        self.svc.cancel_subscription(sub.id)
        sub2 = self.svc.create_subscription(
            member.id, plan.id, "2026-06-10")
        self.store.update_subscription(sub2.id, status="expired")
        sub3 = self.svc.create_subscription(
            member.id, plan.id, "2026-06-20")
        self.assertEqual(sub3.status, "active")

    def test_frozen_blocks_overlap(self):
        member, plan, sub = self.subscribed_member()
        self.svc.freeze_subscription(sub.id, 10)  # end -> 2026-07-10
        with self.assertRaises(ConflictError):
            self.svc.create_subscription(member.id, plan.id, "2026-07-05")

    def test_archived_member_and_plan_rejected(self):
        archived_member = self.member(status="archived")
        plan = self.plan()
        with self.assertRaises(StateError):
            self.svc.create_subscription(
                archived_member.id, plan.id, "2026-06-01")
        member = self.member()
        archived_plan = self.plan(status="archived")
        with self.assertRaises(StateError):
            self.svc.create_subscription(
                member.id, archived_plan.id, "2026-06-01")

    def test_missing_member_or_plan(self):
        plan = self.plan()
        with self.assertRaises(NotFoundError):
            self.svc.create_subscription(9999, plan.id, "2026-06-01")
        member = self.member()
        with self.assertRaises(NotFoundError):
            self.svc.create_subscription(member.id, 9999, "2026-06-01")

    def test_invalid_inputs(self):
        member, plan, _ = self.subscribed_member()
        for args in ((True, plan.id, "2026-07-01"),
                     (member.id, "1", "2026-07-01"),
                     (member.id, plan.id, "2026-02-30"),
                     (member.id, plan.id, "not-a-date"),
                     (member.id, plan.id, None),
                     (0, plan.id, "2026-07-01"),
                     (-1, plan.id, "2026-07-01")):
            with self.assertRaises(ValidationError, msg=repr(args)):
                self.svc.create_subscription(*args)


class FreezeTests(ServiceTestCase):
    def test_freeze_extends_end_and_total(self):
        _, _, sub = self.subscribed_member()  # ends 2026-06-30
        frozen = self.svc.freeze_subscription(sub.id, 14)
        self.assertEqual(frozen.status, "frozen")
        self.assertEqual(frozen.end_on, "2026-07-14")
        self.assertEqual(frozen.frozen_days_total, 14)

    def test_freeze_days_bounds(self):
        _, _, sub = self.subscribed_member()
        for days in (0, 91, -1, True, "10", 1.5):
            with self.assertRaises(ValidationError, msg=repr(days)):
                self.svc.freeze_subscription(sub.id, days)
        # Still active and unchanged after every rejected freeze.
        current = self.store.get_subscription(sub.id)
        self.assertEqual(current.status, "active")
        self.assertEqual(current.end_on, "2026-06-30")

    def test_freeze_total_cap_180(self):
        _, _, sub = self.subscribed_member(duration_days=365)
        self.svc.freeze_subscription(sub.id, 90)
        self.svc.unfreeze_subscription(sub.id)
        self.svc.freeze_subscription(sub.id, 90)  # total now 180
        self.svc.unfreeze_subscription(sub.id)
        with self.assertRaises(StateError):
            self.svc.freeze_subscription(sub.id, 1)
        current = self.store.get_subscription(sub.id)
        self.assertEqual(current.frozen_days_total, 180)
        self.assertEqual(current.status, "active")

    def test_freeze_non_active_rejected(self):
        _, _, sub = self.subscribed_member()
        self.svc.freeze_subscription(sub.id, 5)
        with self.assertRaises(StateError):  # already frozen
            self.svc.freeze_subscription(sub.id, 5)
        self.svc.cancel_subscription(sub.id)
        with self.assertRaises(StateError):  # cancelled
            self.svc.freeze_subscription(sub.id, 5)

    def test_freeze_overlap_conflict_no_partial_change(self):
        member, plan, sub = self.subscribed_member()  # 06-01..06-30
        # Next subscription starts 2026-07-11.
        self.svc.create_subscription(member.id, plan.id, "2026-07-11")
        # Freezing 11 days would extend end to 2026-07-11, touching
        # the next subscription's first day -> conflict.
        with self.assertRaises(ConflictError):
            self.svc.freeze_subscription(sub.id, 11)
        current = self.store.get_subscription(sub.id)
        self.assertEqual(current.status, "active")
        self.assertEqual(current.end_on, "2026-06-30")
        self.assertEqual(current.frozen_days_total, 0)
        # Freezing 10 days ends 2026-07-10, the day before -> fine.
        frozen = self.svc.freeze_subscription(sub.id, 10)
        self.assertEqual(frozen.end_on, "2026-07-10")

    def test_unfreeze_and_cancel_transitions(self):
        _, _, sub = self.subscribed_member()
        with self.assertRaises(StateError):  # not frozen
            self.svc.unfreeze_subscription(sub.id)
        self.svc.freeze_subscription(sub.id, 5)
        active = self.svc.unfreeze_subscription(sub.id)
        self.assertEqual(active.status, "active")
        self.assertEqual(active.end_on, "2026-07-05")  # extension kept
        cancelled = self.svc.cancel_subscription(sub.id)
        self.assertEqual(cancelled.status, "cancelled")
        with self.assertRaises(StateError):  # already cancelled
            self.svc.cancel_subscription(sub.id)
        with self.assertRaises(StateError):
            self.svc.unfreeze_subscription(sub.id)

    def test_cancel_frozen_allowed_expired_rejected(self):
        _, _, sub = self.subscribed_member()
        self.svc.freeze_subscription(sub.id, 5)
        self.assertEqual(
            self.svc.cancel_subscription(sub.id).status, "cancelled")
        _, _, sub2 = self.subscribed_member()
        self.store.update_subscription(sub2.id, status="expired")
        with self.assertRaises(StateError):
            self.svc.cancel_subscription(sub2.id)

    def test_missing_subscription(self):
        for call in (lambda: self.svc.freeze_subscription(9999, 5),
                     lambda: self.svc.unfreeze_subscription(9999),
                     lambda: self.svc.cancel_subscription(9999)):
            with self.assertRaises(NotFoundError):
                call()


class ExpireAndActiveOnTests(ServiceTestCase):
    def test_expire_boundaries_and_frozen_exempt(self):
        _, _, ending = self.subscribed_member()       # ends 06-30
        _, _, frozen = self.subscribed_member()
        self.svc.freeze_subscription(frozen.id, 5)    # frozen
        _, _, later = self.subscribed_member(start_on="2026-07-01")
        # On the end date itself nothing expires.
        self.assertEqual(self.svc.expire_subscriptions("2026-06-30"), 0)
        # The day after, only the active one ending 06-30 expires.
        self.assertEqual(self.svc.expire_subscriptions("2026-07-01"), 1)
        self.assertEqual(
            self.store.get_subscription(ending.id).status, "expired")
        self.assertEqual(
            self.store.get_subscription(frozen.id).status, "frozen")
        self.assertEqual(
            self.store.get_subscription(later.id).status, "active")
        # Idempotent.
        self.assertEqual(self.svc.expire_subscriptions("2026-07-01"), 0)

    def test_expire_invalid_date(self):
        with self.assertRaises(ValidationError):
            self.svc.expire_subscriptions("2026-13-01")

    def test_active_subscription_on(self):
        member, _, sub = self.subscribed_member()  # 06-01..06-30
        self.assertEqual(
            self.svc.active_subscription_on(member.id, "2026-06-01").id,
            sub.id)
        self.assertEqual(
            self.svc.active_subscription_on(member.id, "2026-06-30").id,
            sub.id)
        self.assertIsNone(
            self.svc.active_subscription_on(member.id, "2026-05-31"))
        self.assertIsNone(
            self.svc.active_subscription_on(member.id, "2026-07-01"))
        self.svc.freeze_subscription(sub.id, 5)
        self.assertIsNone(
            self.svc.active_subscription_on(member.id, "2026-06-15"))
        with self.assertRaises(NotFoundError):
            self.svc.active_subscription_on(9999, "2026-06-15")


class SessionTests(ServiceTestCase):
    def test_create_session(self):
        trainer = self.trainer()
        session = self.session(trainer.id)
        self.assertEqual(session.capacity, 2)
        self.assertEqual(session.room, "Studio A")

    def test_trainer_overlap_rules(self):
        trainer = self.trainer()
        self.session(trainer.id, start_time="07:00", duration_min=60)
        # Overlapping starts, contained, and enclosing all conflict.
        for start, duration in (("07:30", 60), ("07:15", 15),
                                ("06:30", 120), ("07:59", 5)):
            with self.assertRaises(ConflictError, msg=start):
                self.session(trainer.id, start_time=start,
                             duration_min=duration, title="Other")
        # Back-to-back on both sides is fine.
        self.session(trainer.id, start_time="08:00", title="After")
        self.session(trainer.id, start_time="06:00", title="Before")
        # Same time, different trainer or different date is fine.
        other = self.trainer("Trainer Two")
        self.session(other.id, start_time="07:00", title="Parallel")
        self.session(trainer.id, session_on="2026-06-17",
                     start_time="07:00", title="Next day")

    def test_archived_or_missing_trainer(self):
        archived = self.trainer(status="archived")
        with self.assertRaises(StateError):
            self.session(archived.id)
        with self.assertRaises(NotFoundError):
            self.session(9999)

    def test_session_validation(self):
        trainer = self.trainer()
        bad = (
            dict(start_time="24:00"),
            dict(start_time="7:00"),
            dict(start_time="07:60"),
            dict(duration_min=4),
            dict(duration_min=481),
            dict(duration_min=True),
            dict(capacity=0),
            dict(capacity=501),
            dict(session_on="2026-02-30"),
            dict(title=""),
            dict(title="   "),
        )
        for overrides in bad:
            with self.assertRaises(ValidationError, msg=repr(overrides)):
                self.session(trainer.id, **overrides)


class BookingTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.trainer = self.trainer()
        self.session_row = self.session(self.trainer.id, capacity=2)

    def bookable_member(self):
        member, _, _ = self.subscribed_member()
        return member

    def test_book_until_full_then_waitlist(self):
        m1, m2, m3, m4 = (self.bookable_member() for _ in range(4))
        b1 = self.svc.book_class(self.session_row.id, m1.id)
        b2 = self.svc.book_class(self.session_row.id, m2.id)
        b3 = self.svc.book_class(self.session_row.id, m3.id)
        b4 = self.svc.book_class(self.session_row.id, m4.id)
        self.assertEqual([b.status for b in (b1, b2, b3, b4)],
                         ["booked", "booked", "waitlisted", "waitlisted"])
        # booked_on defaults to the session date.
        self.assertEqual(b1.booked_on, "2026-06-16")

    def test_explicit_booked_on(self):
        member = self.bookable_member()
        booking = self.svc.book_class(
            self.session_row.id, member.id, booked_on="2026-06-10")
        self.assertEqual(booking.booked_on, "2026-06-10")

    def test_duplicate_booking_conflict_and_rebook_after_cancel(self):
        member = self.bookable_member()
        booking = self.svc.book_class(self.session_row.id, member.id)
        with self.assertRaises(ConflictError):
            self.svc.book_class(self.session_row.id, member.id)
        self.svc.cancel_booking(booking.id)
        rebooked = self.svc.book_class(self.session_row.id, member.id)
        self.assertEqual(rebooked.status, "booked")

    def test_duplicate_waitlisted_booking_conflict(self):
        small = self.session(self.trainer.id, start_time="09:00",
                             capacity=1, title="Small")
        m1, m2 = self.bookable_member(), self.bookable_member()
        self.svc.book_class(small.id, m1.id)
        waitlisted = self.svc.book_class(small.id, m2.id)
        self.assertEqual(waitlisted.status, "waitlisted")
        with self.assertRaises(ConflictError):
            self.svc.book_class(small.id, m2.id)

    def test_booking_requires_covering_active_subscription(self):
        no_sub = self.member()
        with self.assertRaises(StateError):
            self.svc.book_class(self.session_row.id, no_sub.id)
        # Subscription exists but does not cover the session date.
        late, _, _ = self.subscribed_member(start_on="2026-07-01")
        with self.assertRaises(StateError):
            self.svc.book_class(self.session_row.id, late.id)
        # Frozen subscription does not count.
        frozen_member, _, sub = self.subscribed_member()
        self.svc.freeze_subscription(sub.id, 5)
        with self.assertRaises(StateError):
            self.svc.book_class(self.session_row.id, frozen_member.id)

    def test_booking_archived_member_and_missing_rows(self):
        archived, _, _ = self.subscribed_member()
        self.store.set_member_status(archived.id, "archived")
        with self.assertRaises(StateError):
            self.svc.book_class(self.session_row.id, archived.id)
        member = self.bookable_member()
        with self.assertRaises(NotFoundError):
            self.svc.book_class(9999, member.id)
        with self.assertRaises(NotFoundError):
            self.svc.book_class(self.session_row.id, 9999)

    def test_cancel_promotes_earliest_waitlisted(self):
        m1, m2, m3, m4 = (self.bookable_member() for _ in range(4))
        b1 = self.svc.book_class(self.session_row.id, m1.id)
        self.svc.book_class(self.session_row.id, m2.id)
        b3 = self.svc.book_class(self.session_row.id, m3.id)
        b4 = self.svc.book_class(self.session_row.id, m4.id)
        cancelled = self.svc.cancel_booking(b1.id)
        self.assertEqual(cancelled.status, "cancelled")
        # Earliest waitlisted (b3) promoted, b4 still waiting.
        self.assertEqual(
            self.store.get_booking(b3.id).status, "booked")
        self.assertEqual(
            self.store.get_booking(b4.id).status, "waitlisted")
        # Cancelling the promoted booking promotes the next in line.
        self.svc.cancel_booking(b3.id)
        self.assertEqual(
            self.store.get_booking(b4.id).status, "booked")

    def test_cancel_waitlisted_promotes_nobody(self):
        small = self.session(self.trainer.id, start_time="09:00",
                             capacity=1, title="Small")
        m1, m2, m3 = (self.bookable_member() for _ in range(3))
        b1 = self.svc.book_class(small.id, m1.id)
        b2 = self.svc.book_class(small.id, m2.id)
        b3 = self.svc.book_class(small.id, m3.id)
        self.svc.cancel_booking(b2.id)  # waitlisted cancels
        self.assertEqual(self.store.get_booking(b1.id).status, "booked")
        self.assertEqual(
            self.store.get_booking(b3.id).status, "waitlisted")

    def test_cancel_terminal_states_rejected(self):
        member = self.bookable_member()
        booking = self.svc.book_class(self.session_row.id, member.id)
        self.svc.mark_attendance(booking.id, attended=True)
        with self.assertRaises(StateError):
            self.svc.cancel_booking(booking.id)
        member2 = self.bookable_member()
        booking2 = self.svc.book_class(self.session_row.id, member2.id)
        self.svc.cancel_booking(booking2.id)
        with self.assertRaises(StateError):
            self.svc.cancel_booking(booking2.id)
        with self.assertRaises(NotFoundError):
            self.svc.cancel_booking(9999)

    def test_mark_attendance(self):
        m1, m2 = self.bookable_member(), self.bookable_member()
        b1 = self.svc.book_class(self.session_row.id, m1.id)
        b2 = self.svc.book_class(self.session_row.id, m2.id)
        self.assertEqual(
            self.svc.mark_attendance(b1.id).status, "attended")
        self.assertEqual(
            self.svc.mark_attendance(b2.id, attended=False).status,
            "no_show")
        with self.assertRaises(StateError):  # already attended
            self.svc.mark_attendance(b1.id)
        with self.assertRaises(ValidationError):
            self.svc.mark_attendance(b2.id, attended="yes")

    def test_attended_holds_seat_no_show_frees_it(self):
        small = self.session(self.trainer.id, start_time="09:00",
                             capacity=1, title="Small")
        m1, m2, m3 = (self.bookable_member() for _ in range(3))
        b1 = self.svc.book_class(small.id, m1.id)
        self.svc.mark_attendance(b1.id, attended=True)
        # Attended still counts against capacity.
        self.assertEqual(
            self.svc.book_class(small.id, m2.id).status, "waitlisted")
        other = self.session(self.trainer.id, start_time="11:00",
                             capacity=1, title="Other")
        b3 = self.svc.book_class(other.id, m1.id)
        self.svc.mark_attendance(b3.id, attended=False)
        # No-show does not count against capacity (booked+attended).
        self.assertEqual(
            self.svc.book_class(other.id, m3.id).status, "booked")


class CheckInTests(ServiceTestCase):
    def test_check_in_and_duplicate_conflict(self):
        member, _, _ = self.subscribed_member()
        entry = self.svc.check_in(member.id, "2026-06-10")
        self.assertEqual(entry.method, "manual")
        with self.assertRaises(ConflictError):
            self.svc.check_in(member.id, "2026-06-10", method="card")
        # A different day is fine.
        self.svc.check_in(member.id, "2026-06-11", method="app")

    def test_check_in_requires_covering_active_subscription(self):
        no_sub = self.member()
        with self.assertRaises(StateError):
            self.svc.check_in(no_sub.id, "2026-06-10")
        member, _, sub = self.subscribed_member()  # 06-01..06-30
        with self.assertRaises(StateError):  # before term
            self.svc.check_in(member.id, "2026-05-31")
        with self.assertRaises(StateError):  # after term
            self.svc.check_in(member.id, "2026-07-01")
        self.svc.check_in(member.id, "2026-06-01")  # first day ok
        self.svc.check_in(member.id, "2026-06-30")  # last day ok
        self.svc.freeze_subscription(sub.id, 5)
        with self.assertRaises(StateError):  # frozen
            self.svc.check_in(member.id, "2026-06-15")

    def test_check_in_archived_member_and_bad_method(self):
        member, _, _ = self.subscribed_member()
        self.store.set_member_status(member.id, "archived")
        with self.assertRaises(StateError):
            self.svc.check_in(member.id, "2026-06-10")
        member2, _, _ = self.subscribed_member()
        with self.assertRaises(ValidationError):
            self.svc.check_in(member2.id, "2026-06-10", method="retina")
        with self.assertRaises(NotFoundError):
            self.svc.check_in(9999, "2026-06-10")

    def test_max_checkins_limit(self):
        member, _, _ = self.subscribed_member(max_checkins=2)
        self.svc.check_in(member.id, "2026-06-01")
        self.svc.check_in(member.id, "2026-06-02")
        with self.assertRaises(StateError):
            self.svc.check_in(member.id, "2026-06-03")

    def test_max_checkins_counts_only_inside_term(self):
        member, _, _ = self.subscribed_member(max_checkins=2)
        # A check-in recorded directly in the store before the term
        # must not consume the allowance.
        self.store.add_checkin(member.id, "2026-05-31", "manual")
        self.svc.check_in(member.id, "2026-06-01")
        self.svc.check_in(member.id, "2026-06-02")
        with self.assertRaises(StateError):
            self.svc.check_in(member.id, "2026-06-03")

    def test_unlimited_plan_many_checkins(self):
        member, _, _ = self.subscribed_member(max_checkins=0)
        for day in range(1, 29):
            self.svc.check_in(member.id, f"2026-06-{day:02d}")
        self.assertEqual(
            len(self.store.list_checkins(member_id=member.id)), 28)


class PaymentArrearsTests(ServiceTestCase):
    def test_balance_and_arrears_hand_checked(self):
        # Price 19900. Payments 5000 + 4900 = 9900.
        # Balance = 9900 - 19900 = -10000. Arrears = 10000.
        _, _, sub = self.subscribed_member()
        self.svc.record_payment(sub.id, 5000, "2026-06-02")
        self.svc.record_payment(sub.id, 4900, "2026-06-05",
                                method="cash", reference="till-1")
        balance = self.svc.subscription_balance(sub.id)
        self.assertEqual(balance["price_cents"], 19900)
        self.assertEqual(balance["paid_cents"], 9900)
        self.assertEqual(balance["balance_cents"], -10000)
        self.assertEqual(balance["arrears_cents"], 10000)
        # Paying the remaining 10000 clears arrears exactly.
        self.svc.record_payment(sub.id, 10000, "2026-06-06")
        balance = self.svc.subscription_balance(sub.id)
        self.assertEqual(balance["balance_cents"], 0)
        self.assertEqual(balance["arrears_cents"], 0)

    def test_overpayment_is_credit(self):
        # Price 19900, pay 25000 -> balance +5100, arrears 0.
        _, _, sub = self.subscribed_member()
        self.svc.record_payment(sub.id, 25000, "2026-06-02")
        balance = self.svc.subscription_balance(sub.id)
        self.assertEqual(balance["balance_cents"], 5100)
        self.assertEqual(balance["arrears_cents"], 0)
        self.assertEqual(self.svc.arrears("2026-06-15"), [])

    def test_payment_rules(self):
        _, _, sub = self.subscribed_member()
        for amount in (0, -100, True, "5000", 10.5):
            with self.assertRaises(ValidationError, msg=repr(amount)):
                self.svc.record_payment(sub.id, amount, "2026-06-02")
        with self.assertRaises(ValidationError):
            self.svc.record_payment(sub.id, 100, "2026-06-02",
                                    method="barter")
        with self.assertRaises(NotFoundError):
            self.svc.record_payment(9999, 100, "2026-06-02")
        self.svc.cancel_subscription(sub.id)
        with self.assertRaises(StateError):  # cancelled
            self.svc.record_payment(sub.id, 100, "2026-06-02")

    def test_payment_allowed_on_frozen_and_expired(self):
        _, _, frozen = self.subscribed_member()
        self.svc.freeze_subscription(frozen.id, 5)
        self.svc.record_payment(frozen.id, 19900, "2026-06-03")
        _, _, expired = self.subscribed_member()
        self.store.update_subscription(expired.id, status="expired")
        self.svc.record_payment(expired.id, 19900, "2026-07-05")
        self.assertEqual(self.svc.arrears("2026-07-10"), [])

    def test_arrears_selection_sorting_and_names(self):
        # A: price 19900, paid 5000 -> arrears 14900.
        member_a, plan_a, sub_a = self.subscribed_member()
        self.svc.record_payment(sub_a.id, 5000, "2026-06-02")
        # B: price 49900, paid 0 -> arrears 49900 (largest, first).
        member_b, plan_b, sub_b = self.subscribed_member(
            duration_days=90, price_cents=49900)
        # C: paid in full -> excluded.
        _, _, sub_c = self.subscribed_member()
        self.svc.record_payment(sub_c.id, 19900, "2026-06-02")
        # D: cancelled with arrears -> excluded.
        _, _, sub_d = self.subscribed_member()
        self.svc.cancel_subscription(sub_d.id)
        # E: starts after as_of -> excluded.
        self.subscribed_member(start_on="2026-08-01")
        # F: expired, price 19900 paid 9900 -> arrears 10000.
        _, _, sub_f = self.subscribed_member()
        self.svc.record_payment(sub_f.id, 9900, "2026-06-02")
        self.store.update_subscription(sub_f.id, status="expired")
        # G: frozen, unpaid -> arrears 19900.
        _, _, sub_g = self.subscribed_member()
        self.svc.freeze_subscription(sub_g.id, 5)

        rows = self.svc.arrears("2026-06-15")
        self.assertEqual(
            [(r["subscription_id"], r["arrears_cents"]) for r in rows],
            [(sub_b.id, 49900), (sub_g.id, 19900),
             (sub_a.id, 14900), (sub_f.id, 10000)],
        )
        first = rows[0]
        self.assertEqual(first["member_name"], member_b.name)
        self.assertEqual(first["plan_name"], plan_b.name)
        self.assertEqual(first["paid_cents"], 0)
        self.assertEqual(first["balance_cents"], -49900)

    def test_arrears_as_of_ignores_future_payments(self):
        # Paid 19900 but dated after as_of: arrears at 2026-06-15
        # still show the full 19900; balance counts every payment.
        _, _, sub = self.subscribed_member()
        self.svc.record_payment(sub.id, 19900, "2026-06-20")
        rows = self.svc.arrears("2026-06-15")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["arrears_cents"], 19900)
        self.assertEqual(
            self.svc.subscription_balance(sub.id)["arrears_cents"], 0)
        self.assertEqual(self.svc.arrears("2026-06-20"), [])

    def test_arrears_before_start_and_bad_date(self):
        self.subscribed_member()
        self.assertEqual(self.svc.arrears("2026-05-31"), [])
        with self.assertRaises(ValidationError):
            self.svc.arrears("15/06/2026")


class QueryTests(ServiceTestCase):
    def test_expiring_window_boundaries_and_sort(self):
        # Ends 2026-06-30 (30d from 06-01).
        _, _, sub_a = self.subscribed_member()
        # Ends 2026-06-18 (30d from 05-20).
        member_b, _, sub_b = self.subscribed_member(start_on="2026-05-20")
        # Ends 2026-07-30: outside a 30-day window from 06-15
        # (horizon 2026-07-15).
        self.subscribed_member(start_on="2026-07-01")
        # Frozen ending soon: excluded (only active).
        _, _, sub_frozen = self.subscribed_member(start_on="2026-05-25")
        self.svc.freeze_subscription(sub_frozen.id, 3)
        rows = self.svc.expiring("2026-06-15", within_days=30)
        self.assertEqual([r["subscription_id"] for r in rows],
                         [sub_b.id, sub_a.id])
        self.assertEqual(rows[0]["days_left"], 3)    # 06-15 -> 06-18
        self.assertEqual(rows[1]["days_left"], 15)   # 06-15 -> 06-30
        self.assertEqual(rows[0]["member_name"], member_b.name)
        # within_days=0: only subscriptions ending exactly on as_of.
        rows = self.svc.expiring("2026-06-18", within_days=0)
        self.assertEqual([r["subscription_id"] for r in rows], [sub_b.id])
        self.assertEqual(rows[0]["days_left"], 0)
        with self.assertRaises(ValidationError):
            self.svc.expiring("2026-06-15", within_days=-1)
        with self.assertRaises(ValidationError):
            self.svc.expiring("2026-06-15", within_days=True)

    def test_class_utilization_hand_checked(self):
        trainer = self.trainer()
        session = self.session(trainer.id, capacity=4)
        members = [self.subscribed_member()[0] for _ in range(5)]
        bookings = [self.svc.book_class(session.id, m.id)
                    for m in members]
        # bookings: 4 booked, 1 waitlisted. Then 1 attended, 1 no-show.
        # The no-show frees a seat and promotes the waitlisted member
        # (fix round: no-show promotion, eligibility re-checked).
        self.svc.mark_attendance(bookings[0].id, attended=True)
        self.svc.mark_attendance(bookings[1].id, attended=False)
        rows = self.svc.class_utilization(session_on="2026-06-16")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["capacity"], 4)
        self.assertEqual(row["booked"], 3)
        self.assertEqual(row["attended"], 1)
        self.assertEqual(row["no_show"], 1)
        self.assertEqual(row["waitlisted"], 0)
        # Fill = (booked 3 + attended 1) / capacity 4 = 100.0%.
        self.assertEqual(row["fill_pct"], 100.0)
        self.assertEqual(self.svc.class_utilization("2026-06-17"), [])

    def test_utilization_sorting(self):
        trainer = self.trainer()
        self.session(trainer.id, session_on="2026-06-17",
                     start_time="07:00", title="Later date")
        self.session(trainer.id, session_on="2026-06-16",
                     start_time="18:00", title="Evening")
        self.session(trainer.id, session_on="2026-06-16",
                     start_time="07:00", title="Morning")
        titles = [r["title"] for r in self.svc.class_utilization()]
        self.assertEqual(titles, ["Morning", "Evening", "Later date"])

    def test_inactive_members(self):
        as_of = "2026-06-15"
        # Recent check-in (window for days=7 is 06-09..06-15): active.
        recent, _, _ = self.subscribed_member()
        self.svc.check_in(recent.id, "2026-06-09")  # window start
        # Last check-in 06-08, just outside the window: inactive.
        stale, _, _ = self.subscribed_member()
        self.svc.check_in(stale.id, "2026-06-08")
        # Never checked in: inactive with last=None.
        never, _, _ = self.subscribed_member()
        # No covering subscription: excluded.
        self.member()
        # Archived member with subscription: excluded.
        archived, _, _ = self.subscribed_member()
        self.store.set_member_status(archived.id, "archived")

        rows = self.svc.inactive_members(as_of, days=7)
        by_id = {r["member_id"]: r for r in rows}
        self.assertEqual(set(by_id), {stale.id, never.id})
        self.assertEqual(by_id[stale.id]["last_checkin_on"], "2026-06-08")
        self.assertEqual(by_id[stale.id]["days_since_last_checkin"], 7)
        self.assertIsNone(by_id[never.id]["last_checkin_on"])
        self.assertIsNone(by_id[never.id]["days_since_last_checkin"])
        # Sorted by member name.
        names = [r["member_name"] for r in rows]
        self.assertEqual(names, sorted(names, key=str.lower))
        with self.assertRaises(ValidationError):
            self.svc.inactive_members(as_of, days=0)

    def test_revenue_hand_checked(self):
        # May: one subscription started (19900), paid 19900 in May.
        _, _, sub_may = self.subscribed_member(start_on="2026-05-20")
        self.svc.record_payment(sub_may.id, 19900, "2026-05-20")
        # June: two subscriptions started (19900 + 49900 = 69800
        # contracted). Payments in June: 5000 + 49900 = 54900.
        _, _, sub_jun_a = self.subscribed_member()
        self.svc.record_payment(sub_jun_a.id, 5000, "2026-06-02")
        _, _, sub_jun_b = self.subscribed_member(
            duration_days=90, price_cents=49900)
        self.svc.record_payment(sub_jun_b.id, 49900, "2026-06-03")
        # A June payment against the May subscription counts in June:
        # June collected becomes 54900 + 100 = 55000, 3 payments.
        self.svc.record_payment(sub_may.id, 100, "2026-06-10")
        # July activity is outside the range.
        _, _, sub_jul = self.subscribed_member(start_on="2026-07-01")
        self.svc.record_payment(sub_jul.id, 19900, "2026-07-01")

        data = self.svc.revenue("2026-05", "2026-06")
        self.assertEqual(data["collected_cents"], 19900 + 55000)
        self.assertEqual(data["payment_count"], 4)
        self.assertEqual(data["subscriptions_started"], 3)
        self.assertEqual(data["contracted_cents"], 19900 + 69800)
        may, june = data["by_period"]
        self.assertEqual(
            (may["period"], may["collected_cents"],
             may["payment_count"], may["subscriptions_started"],
             may["contracted_cents"]),
            ("2026-05", 19900, 1, 1, 19900))
        self.assertEqual(
            (june["period"], june["collected_cents"],
             june["payment_count"], june["subscriptions_started"],
             june["contracted_cents"]),
            ("2026-06", 55000, 3, 2, 69800))

    def test_revenue_empty_periods_and_validation(self):
        data = self.svc.revenue("2026-01", "2026-03")
        self.assertEqual(data["collected_cents"], 0)
        self.assertEqual(len(data["by_period"]), 3)
        with self.assertRaises(ValidationError):
            self.svc.revenue("2026-06", "2026-05")
        with self.assertRaises(ValidationError):
            self.svc.revenue("2026-13", "2026-14")
        with self.assertRaises(ValidationError):
            self.svc.revenue("2026-6", "2026-07")


class SeedDemoAndDashboardTests(ServiceTestCase):
    def test_seed_demo_shape(self):
        result = self.svc.seed_demo()
        self.assertEqual(result["plans"], 3)
        self.assertEqual(result["trainers"], 2)
        self.assertEqual(result["members"], 6)
        self.assertEqual(result["subscriptions"], 6)
        self.assertEqual(result["sessions"], 4)
        self.assertEqual(result["bookings"], 7)
        self.assertEqual(result["checkins"], 7)
        self.assertEqual(result["payments"], 6)
        for member in self.store.list_members():
            self.assertTrue(member.name.startswith("DEMO"))
        # One frozen, one full session with a waitlist, one in arrears.
        self.assertEqual(
            len(self.store.list_subscriptions(status="frozen")), 1)
        self.assertEqual(
            len(self.store.list_bookings(status="waitlisted")), 1)
        arrears = self.svc.arrears("2026-06-15")
        self.assertEqual(len(arrears), 1)
        self.assertEqual(arrears[0]["arrears_cents"], 14900)

    def test_seed_demo_refuses_nonempty_database(self):
        self.member()
        with self.assertRaises(StateError):
            self.svc.seed_demo()
        self.assertEqual(len(self.store.list_members()), 1)
        # And a second seed after a successful one also refuses.
        self.setUp()
        self.svc.seed_demo()
        with self.assertRaises(StateError):
            self.svc.seed_demo()
        self.assertEqual(len(self.store.list_members()), 6)

    def test_dashboard_hand_checked_on_demo(self):
        self.svc.seed_demo()
        data = self.svc.dashboard("2026-06-15")
        self.assertEqual(data["counts"]["members"], 6)
        self.assertEqual(data["active_subscriptions"], 5)
        self.assertEqual(data["frozen_count"], 1)
        # Ending in [06-15, 07-15]: 06-18 (x1) and 06-30 (x3) = 4.
        self.assertEqual(data["expiring_in_30_days"], 4)
        self.assertEqual(data["arrears_total_cents"], 14900)
        self.assertEqual(data["arrears_count"], 1)
        # Check-ins 06-09..06-15: 3 + 1 + 1 + 2 = 7.
        self.assertEqual(data["checkins_last_7_days"], 7)
        self.assertEqual(data["sessions_on_as_of"], 0)
        self.assertEqual(data["waitlisted_count"], 1)
        # Two sessions run on 2026-06-16.
        self.assertEqual(
            self.svc.dashboard("2026-06-16")["sessions_on_as_of"], 2)


class ReportTests(ServiceTestCase):
    def test_dashboard_and_arrears_reports(self):
        self.svc.seed_demo()
        text = reports.dashboard_report(self.svc, "2026-06-15")
        self.assertIn("# GymDesk Pro dashboard", text)
        self.assertIn("149.00", text)  # arrears total, formatted
        self.assertIn("generated locally", text)
        arrears = reports.arrears_report(self.svc, "2026-06-15")
        self.assertIn("DEMO Member 2", arrears)
        self.assertIn("199.00", arrears)   # price
        self.assertIn("50.00", arrears)    # paid
        self.assertIn("149.00", arrears)   # arrears
        self.assertIn("Total arrears: 149.00", arrears)

    def test_empty_reports(self):
        self.assertIn("No subscriptions are in arrears.",
                      reports.arrears_report(self.svc, "2026-06-15"))
        self.assertIn("No active subscriptions expire",
                      reports.expiring_report(self.svc, "2026-06-15"))
        self.assertIn("No class sessions found.",
                      reports.utilization_report(self.svc))
        self.assertIn("checked in recently",
                      reports.inactive_report(self.svc, "2026-06-15"))

    def test_expiring_utilization_inactive_reports(self):
        self.svc.seed_demo()
        expiring = reports.expiring_report(self.svc, "2026-06-15")
        self.assertIn("DEMO Member 3", expiring)
        self.assertIn("2026-06-18", expiring)
        utilization = reports.utilization_report(
            self.svc, session_on="2026-06-16")
        self.assertIn("DEMO Sunrise Yoga", utilization)
        self.assertIn("100.0%", utilization)
        inactive = reports.inactive_report(self.svc, "2026-06-15")
        self.assertIn("DEMO Member 6", inactive)
        self.assertIn("never", inactive)

    def test_revenue_report(self):
        self.svc.seed_demo()
        text = reports.revenue_report(self.svc, "2026-05", "2026-06")
        self.assertIn("2026-05", text)
        self.assertIn("2026-06", text)
        # Collected 19900 (May) + 79600 (June) = 99500 -> 995.00.
        self.assertIn("Total collected: 995.00", text)
        # Contracted 19900 + 94500 = 114400 -> 1144.00.
        self.assertIn("Total contracted: 1144.00", text)

    def test_member_report(self):
        self.svc.seed_demo()
        member = self.store.list_members()[1]  # DEMO Member 2, arrears
        text = reports.member_report(self.svc, member.id, "2026-06-15")
        self.assertIn("DEMO Member 2", text)
        self.assertIn("149.00", text)
        self.assertIn("Total check-ins: 1", text)
        self.assertIn("booked: 2", text)
        with self.assertRaises(NotFoundError):
            reports.member_report(self.svc, 9999, "2026-06-15")
        with self.assertRaises(ValidationError):
            reports.member_report(self.svc, True, "2026-06-15")

    def test_report_escapes_user_text(self):
        member = self.member("Evil | [click](https://example.com) *x*")
        plan = self.plan("Plan | One")
        sub = self.svc.create_subscription(
            member.id, plan.id, "2026-06-01")
        text = reports.arrears_report(self.svc, "2026-06-15")
        self.assertIn(r"Evil \| \[click\]\(https\://example.com\) \*x\*",
                      text)
        self.assertIn(r"Plan \| One", text)
        self.assertNotIn("[click](https://", text)
        member_text = reports.member_report(
            self.svc, member.id, "2026-06-15")
        self.assertIn(r"Evil \|", member_text)
        self.assertEqual(sub.price_cents, 19900)

    def test_escape_md_units(self):
        self.assertEqual(reports.escape_md("a|b"), r"a\|b")
        self.assertEqual(reports.escape_md("a\nb"), "a b")
        self.assertEqual(reports.escape_md("# head"), r"\# head")
        self.assertEqual(reports.escape_md(None), "")
        self.assertEqual(
            reports.escape_md("www.example.com"),
            r"www\.example.com")

    def test_report_input_validation(self):
        with self.assertRaises(ValidationError):
            reports.dashboard_report(self.svc, "not-a-date")
        with self.assertRaises(ValidationError):
            reports.revenue_report(self.svc, "2026-13", "2026-14")
        with self.assertRaises(ValidationError):
            reports.utilization_report(self.svc, session_on="2026-02-30")


if __name__ == "__main__":
    unittest.main()
