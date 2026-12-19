"""Tests for bookdesk.services and bookdesk.reports (real Store)."""

from __future__ import annotations

import os
import tempfile
import unittest

from bookdesk import reports
from bookdesk.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from bookdesk.services import BookDeskService
from bookdesk.store import Store

MON = "2026-12-21"  # Monday
TUE = "2026-12-22"
WED = "2026-12-23"
SUN = "2026-12-27"
NEXT_MON = "2026-12-28"


class ServiceTestCase(unittest.TestCase):
    """Fresh store per test: 60-min service (buffer 15, deposit 1000),
    one staff resource working Mon-Fri 09:00-17:00, three customers."""

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.store = Store(self.db_path)
        self.svc = BookDeskService(self.store)
        self.alice = self.svc.create_customer("Alice Example")
        self.bob = self.svc.create_customer("Bob Example")
        self.cara = self.svc.create_customer("Cara Example")
        self.cut = self.svc.create_service(
            "Haircut", 60, 5000, buffer_minutes=15, deposit_cents=1000
        )
        self.staff = self.svc.create_resource("Stylist One")
        for weekday in range(5):
            self.svc.set_hours(self.staff.id, weekday, 540, 1020)

    def tearDown(self):
        self.store.close()
        os.unlink(self.db_path)

    def add_resource(self, name="Room One", kind="room"):
        resource = self.svc.create_resource(name, kind=kind)
        for weekday in range(5):
            self.svc.set_hours(resource.id, weekday, 540, 1020)
        return resource

    def book(self, customer=None, start=600, date=MON, resource=None,
             service=None):
        return self.svc.book(
            (customer or self.alice).id,
            (service or self.cut).id,
            (resource or self.staff).id,
            date,
            start,
        )


class FindSlotsTests(ServiceTestCase):
    def test_slots_span_working_hours_minus_duration_and_buffer(self):
        slots = self.svc.find_slots(self.cut.id, MON)
        self.assertEqual(slots[0].start_minute, 540)
        # Last start: 1020 closing - 60 duration - 15 buffer = 945.
        self.assertEqual(slots[-1].start_minute, 945)
        self.assertEqual(slots[-1].end_minute, 1005)
        self.assertEqual(len(slots), 28)  # every 15 min, 540..945
        self.assertTrue(all(s.resource_id == self.staff.id for s in slots))
        self.assertTrue(all(s.date == MON for s in slots))

    def test_step_grid_and_validation(self):
        slots = self.svc.find_slots(self.cut.id, MON, step_minutes=60)
        self.assertEqual(
            [s.start_minute for s in slots],
            [540, 600, 660, 720, 780, 840, 900],
        )
        for bad in (4, 121, True, "15"):
            with self.assertRaises(ValidationError):
                self.svc.find_slots(self.cut.id, MON, step_minutes=bad)

    def test_inactive_service_raises_state_error(self):
        self.store.set_service_active(self.cut.id, False)
        with self.assertRaises(StateError):
            self.svc.find_slots(self.cut.id, MON)

    def test_inactive_resource_excluded_and_explicit_raises(self):
        room = self.add_resource()
        self.store.set_resource_active(room.id, False)
        slots = self.svc.find_slots(self.cut.id, MON)
        self.assertTrue(all(s.resource_id == self.staff.id for s in slots))
        with self.assertRaises(StateError):
            self.svc.find_slots(self.cut.id, MON, resource_id=room.id)

    def test_no_working_hours_means_no_slots(self):
        self.assertEqual(self.svc.find_slots(self.cut.id, SUN), [])

    def test_slots_sorted_by_start_then_resource(self):
        room = self.add_resource()
        slots = self.svc.find_slots(self.cut.id, MON)
        keys = [(s.start_minute, s.resource_id) for s in slots]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(
            {s.resource_id for s in slots}, {self.staff.id, room.id}
        )

    def test_block_removes_overlapping_occupied_intervals(self):
        self.svc.add_block(self.staff.id, MON, 720, 780, reason="Lunch")
        starts = {
            s.start_minute for s in self.svc.find_slots(self.cut.id, MON)
        }
        self.assertIn(645, starts)       # occupied 645-720 touches block
        self.assertNotIn(660, starts)    # buffer runs into the block
        self.assertNotIn(765, starts)    # starts inside the block
        self.assertIn(780, starts)       # starts exactly at block end

    def test_existing_booking_buffer_blocks_following_slots(self):
        self.book(start=600)  # occupied 600-675 including buffer
        starts = {
            s.start_minute for s in self.svc.find_slots(self.cut.id, MON)
        }
        self.assertNotIn(660, starts)
        self.assertIn(675, starts)

    def test_candidate_buffer_blocks_slots_before_existing(self):
        self.book(start=720)
        starts = {
            s.start_minute for s in self.svc.find_slots(self.cut.id, MON)
        }
        self.assertIn(645, starts)       # occupied 645-720 touches
        self.assertNotIn(660, starts)    # occupied 660-735 overlaps

    def test_completed_booking_still_occupies_cancelled_frees(self):
        done = self.book(start=600)
        self.svc.complete(done.id)
        starts = {
            s.start_minute for s in self.svc.find_slots(self.cut.id, MON)
        }
        self.assertNotIn(600, starts)
        other = self.book(customer=self.bob, start=780)
        self.svc.cancel(other.id)
        starts = {
            s.start_minute for s in self.svc.find_slots(self.cut.id, MON)
        }
        self.assertIn(780, starts)


class BookTests(ServiceTestCase):
    def test_book_snapshots_price_and_deposit(self):
        booking = self.book(start=600)
        self.assertEqual(booking.end_minute, 660)
        self.assertEqual(booking.price_cents, 5000)
        self.assertEqual(booking.deposit_cents, 1000)
        self.assertEqual(booking.status, "confirmed")

    def test_book_exact_start_need_not_be_on_grid(self):
        booking = self.book(start=607)
        self.assertEqual(booking.start_minute, 607)

    def test_book_overlap_conflicts(self):
        self.book(start=600)
        with self.assertRaises(ConflictError):
            self.book(customer=self.bob, start=630)

    def test_book_inside_previous_buffer_conflicts(self):
        self.book(start=600)  # buffer until 675
        with self.assertRaises(ConflictError):
            self.book(customer=self.bob, start=660)
        self.book(customer=self.bob, start=675)  # exactly after buffer

    def test_book_buffer_into_next_booking_conflicts(self):
        self.book(start=720)
        with self.assertRaises(ConflictError):
            self.book(customer=self.bob, start=660)  # buffer to 735
        self.book(customer=self.bob, start=645)      # buffer ends 720

    def test_book_outside_working_hours_conflicts(self):
        with self.assertRaises(ConflictError):
            self.book(start=480)
        with self.assertRaises(ConflictError):
            self.book(start=960)  # 960+60+15 > 1020 closing
        self.book(start=945)      # buffer ends exactly at closing
        with self.assertRaises(ConflictError):
            self.book(customer=self.bob, date=SUN, start=600)

    def test_book_overlapping_block_conflicts(self):
        self.svc.add_block(self.staff.id, MON, 720, 780)
        with self.assertRaises(ConflictError):
            self.book(start=660)  # buffer runs into block
        self.book(start=645)

    def test_customer_double_booking_prevented_across_resources(self):
        room = self.add_resource()
        self.book(start=600)
        with self.assertRaises(ConflictError):
            self.book(start=630, resource=room)
        # Back-to-back for the same customer is fine.
        self.book(start=660, resource=room)
        # A different customer may use another resource meanwhile.
        other_room = self.add_resource("Room Two")
        self.book(customer=self.bob, start=600, resource=other_room)

    def test_book_inactive_service_or_resource(self):
        self.store.set_service_active(self.cut.id, False)
        with self.assertRaises(StateError):
            self.book()
        self.store.set_service_active(self.cut.id, True)
        self.store.set_resource_active(self.staff.id, False)
        with self.assertRaises(StateError):
            self.book()

    def test_book_unknown_ids_and_bad_types(self):
        with self.assertRaises(NotFoundError):
            self.svc.book(9999, self.cut.id, self.staff.id, MON, 600)
        with self.assertRaises(ValidationError):
            self.svc.book(True, self.cut.id, self.staff.id, MON, 600)
        with self.assertRaises(ValidationError):
            self.svc.book(self.alice.id, self.cut.id, self.staff.id,
                          "21-12-2026", 600)
        with self.assertRaises(ValidationError):
            self.svc.book(self.alice.id, self.cut.id, self.staff.id,
                          MON, 1440)
        with self.assertRaises(ValidationError):
            self.svc.book(self.alice.id, self.cut.id, self.staff.id,
                          MON, "600")


class CancelWaitlistTests(ServiceTestCase):
    def test_cancel_only_from_confirmed(self):
        booking = self.book()
        cancelled, promoted = self.svc.cancel(booking.id)
        self.assertEqual(cancelled.status, "cancelled")
        self.assertIsNone(promoted)
        with self.assertRaises(StateError):
            self.svc.cancel(booking.id)
        done = self.book(customer=self.bob, start=780)
        self.svc.complete(done.id)
        with self.assertRaises(StateError):
            self.svc.cancel(done.id)

    def test_promotion_fifo_at_freed_start(self):
        booking = self.book(start=600)
        first = self.svc.join_waitlist(
            self.bob.id, self.cut.id, MON, 540, 720)
        second = self.svc.join_waitlist(
            self.cara.id, self.cut.id, MON, 540, 720)
        _, promoted = self.svc.cancel(booking.id)
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.customer_id, self.bob.id)
        self.assertEqual(promoted.start_minute, 600)  # not before freed
        self.assertEqual(promoted.resource_id, self.staff.id)
        self.assertEqual(self.store.get_waitlist(first.id).status, "booked")
        self.assertEqual(
            self.store.get_waitlist(second.id).status, "waiting")

    def test_promotion_skips_entry_whose_window_misses_freed_start(self):
        booking = self.book(start=600)
        early = self.svc.join_waitlist(
            self.bob.id, self.cut.id, MON, 540, 570)
        later = self.svc.join_waitlist(
            self.cara.id, self.cut.id, MON, 600, 720)
        _, promoted = self.svc.cancel(booking.id)
        self.assertEqual(promoted.customer_id, self.cara.id)
        self.assertEqual(self.store.get_waitlist(early.id).status, "waiting")
        self.assertEqual(self.store.get_waitlist(later.id).status, "booked")

    def test_promotion_resource_matching(self):
        room = self.add_resource()
        booking = self.book(start=600)
        wrong = self.svc.join_waitlist(
            self.bob.id, self.cut.id, MON, 540, 720,
            resource_id=room.id)
        _, promoted = self.svc.cancel(booking.id)
        self.assertIsNone(promoted)
        self.assertEqual(self.store.get_waitlist(wrong.id).status, "waiting")

    def test_promotion_finds_later_feasible_start_after_block(self):
        booking = self.book(start=600)
        self.svc.add_block(self.staff.id, MON, 600, 630)
        self.svc.join_waitlist(self.bob.id, self.cut.id, MON, 540, 720)
        _, promoted = self.svc.cancel(booking.id)
        self.assertEqual(promoted.start_minute, 630)

    def test_promotion_skips_customer_with_overlapping_booking(self):
        room = self.add_resource()
        booking = self.book(start=600)
        self.book(customer=self.bob, start=600, resource=room)
        blocked = self.svc.join_waitlist(
            self.bob.id, self.cut.id, MON, 600, 600 + 30)
        # Bob's window ends 630; his own booking runs to 660, so no
        # feasible start for him. Cara can take the freed slot.
        self.svc.join_waitlist(self.cara.id, self.cut.id, MON, 540, 720)
        _, promoted = self.svc.cancel(booking.id)
        self.assertEqual(promoted.customer_id, self.cara.id)
        self.assertEqual(
            self.store.get_waitlist(blocked.id).status, "waiting")

    def test_promotion_only_same_service_and_date(self):
        other = self.svc.create_service("Shave", 30, 2000)
        booking = self.book(start=600)
        self.svc.join_waitlist(self.bob.id, other.id, MON, 540, 720)
        self.svc.join_waitlist(self.cara.id, self.cut.id, TUE, 540, 720)
        _, promoted = self.svc.cancel(booking.id)
        self.assertIsNone(promoted)

    def test_join_waitlist_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.join_waitlist(self.bob.id, self.cut.id, MON, 720, 720)
        with self.assertRaises(NotFoundError):
            self.svc.join_waitlist(9999, self.cut.id, MON, 540, 720)
        self.store.set_service_active(self.cut.id, False)
        with self.assertRaises(StateError):
            self.svc.join_waitlist(self.bob.id, self.cut.id, MON, 540, 720)

    def test_cancel_waitlist(self):
        entry = self.svc.join_waitlist(
            self.bob.id, self.cut.id, MON, 540, 720)
        cancelled = self.svc.cancel_waitlist(entry.id)
        self.assertEqual(cancelled.status, "cancelled")
        with self.assertRaises(StateError):
            self.svc.cancel_waitlist(entry.id)


class LifecycleMoneyTests(ServiceTestCase):
    def test_complete_only_from_confirmed(self):
        booking = self.book()
        self.assertEqual(self.svc.complete(booking.id).status, "completed")
        with self.assertRaises(StateError):
            self.svc.complete(booking.id)

    def test_no_show_default_fee_is_deposit(self):
        booking = self.book()
        updated = self.svc.no_show(booking.id)
        self.assertEqual(updated.status, "no_show")
        ledger = self.store.list_ledger(customer_id=self.alice.id)
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0].kind, "no_show_fee")
        self.assertEqual(ledger[0].amount_cents, 1000)
        self.assertEqual(ledger[0].booking_id, booking.id)

    def test_no_show_explicit_and_zero_fee(self):
        booking = self.book()
        self.svc.no_show(booking.id, fee_cents=2500)
        ledger = self.store.list_ledger(customer_id=self.alice.id)
        self.assertEqual([e.amount_cents for e in ledger], [2500])
        other = self.book(customer=self.bob, start=780)
        self.svc.no_show(other.id, fee_cents=0)
        self.assertEqual(
            self.store.list_ledger(customer_id=self.bob.id), [])

    def test_no_show_invalid_fee_leaves_booking_confirmed(self):
        booking = self.book()
        for bad in (-1, True, "100", 100_000_001):
            with self.assertRaises(ValidationError):
                self.svc.no_show(booking.id, fee_cents=bad)
        self.assertEqual(
            self.store.get_booking(booking.id).status, "confirmed")

    def test_reschedule_moves_booking(self):
        room = self.add_resource()
        booking = self.book(start=600)
        moved = self.svc.reschedule(
            booking.id, TUE, 780, resource_id=room.id)
        self.assertEqual(
            (moved.date, moved.start_minute, moved.end_minute,
             moved.resource_id),
            (TUE, 780, 840, room.id),
        )

    def test_reschedule_onto_own_slot_and_conflict_keeps_original(self):
        booking = self.book(start=600)
        same = self.svc.reschedule(booking.id, MON, 600)
        self.assertEqual(same.start_minute, 600)
        self.book(customer=self.bob, start=780)
        with self.assertRaises(ConflictError):
            self.svc.reschedule(booking.id, MON, 780)
        original = self.store.get_booking(booking.id)
        self.assertEqual(
            (original.date, original.start_minute), (MON, 600))

    def test_reschedule_state_and_customer_conflict(self):
        room = self.add_resource()
        self.book(start=600)
        other = self.book(start=780, resource=room)
        with self.assertRaises(ConflictError):
            self.svc.reschedule(other.id, MON, 630, resource_id=room.id)
        self.svc.complete(other.id)
        with self.assertRaises(StateError):
            self.svc.reschedule(other.id, TUE, 600)

    def test_record_deposit_default_explicit_and_errors(self):
        # Ledger-integrity cap: cumulative deposits may not exceed the
        # booking's 1000-cent deposit snapshot, so this test now pays
        # in two partial instalments (400 + 600) instead of the old
        # default-then-extra-500 flow, which the cap rejects.
        booking = self.book()
        entry = self.svc.record_deposit(booking.id, 400)
        self.assertEqual(
            (entry.kind, entry.amount_cents), ("deposit_paid", 400))
        entry = self.svc.record_deposit(booking.id, 600)
        self.assertEqual(entry.amount_cents, 600)
        with self.assertRaises(ValidationError):
            self.svc.record_deposit(booking.id, 1)  # over the cap
        with self.assertRaises(ValidationError):
            self.svc.record_deposit(booking.id, 0)
        free = self.svc.create_service("Free Consult", 30, 0)
        free_booking = self.book(customer=self.bob, start=780,
                                 service=free)
        with self.assertRaises(ValidationError):
            self.svc.record_deposit(free_booking.id)  # default is zero
        self.svc.cancel(booking.id)
        with self.assertRaises(StateError):
            self.svc.record_deposit(booking.id, 100)

    def test_payment_refund_and_ownership(self):
        booking = self.book()
        pay = self.svc.record_payment(
            self.alice.id, 3000, booking_id=booking.id, note="Part")
        self.assertEqual(pay.kind, "payment")
        refund = self.svc.record_refund(self.alice.id, 500)
        self.assertEqual(refund.kind, "refund")
        self.assertIsNone(refund.booking_id)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                self.bob.id, 100, booking_id=booking.id)
        for bad in (0, -5, True):
            with self.assertRaises(ValidationError):
                self.svc.record_payment(self.alice.id, bad)
        with self.assertRaises(NotFoundError):
            self.svc.record_payment(9999, 100)

    def test_customer_balance_formula(self):
        done = self.book(start=600)
        self.svc.record_deposit(done.id)          # -1000
        self.svc.complete(done.id)                # +5000 price
        self.svc.record_payment(self.alice.id, 3000)   # -3000
        self.svc.record_refund(self.alice.id, 200)     # +200
        self.store.add_ledger(
            self.alice.id, done.id, "deposit_refunded", 100)  # +100
        missed = self.book(start=780)
        self.svc.no_show(missed.id, fee_cents=700)     # +700
        self.book(date=TUE, start=600)  # confirmed: does not count
        self.assertEqual(self.svc.customer_balance(self.alice.id), 2000)

    def test_customer_balance_unknown_and_credit(self):
        with self.assertRaises(NotFoundError):
            self.svc.customer_balance(9999)
        self.svc.record_payment(self.bob.id, 1234)
        self.assertEqual(self.svc.customer_balance(self.bob.id), -1234)


class ReportingTests(ServiceTestCase):
    def test_dashboard_figures(self):
        done = self.book(start=600)
        self.svc.complete(done.id)
        self.book(customer=self.bob, start=780)
        cancelled = self.book(customer=self.cara, start=900)
        self.svc.cancel(cancelled.id)
        missed = self.book(customer=self.bob, date=TUE, start=600)
        self.svc.no_show(missed.id)
        self.book(customer=self.cara, date=WED, start=600)
        self.svc.join_waitlist(self.cara.id, self.cut.id, MON, 540, 720)
        data = self.svc.dashboard(MON)
        self.assertEqual(data["customers"], 3)
        self.assertEqual(data["services"], 1)
        self.assertEqual(data["resources"], 1)
        self.assertEqual(data["bookings"], 5)
        self.assertEqual(data["bookings_today"], 2)  # cancelled excluded
        # Confirmed in [Mon, Mon+7): Bob Mon, Cara Wed.
        self.assertEqual(data["upcoming_7d"], 2)
        self.assertEqual(data["revenue_completed_cents"], 5000)
        self.assertAlmostEqual(data["no_show_rate"], 0.5)
        self.assertEqual(data["waitlist_waiting"], 1)

    def test_dashboard_empty_and_upcoming_boundary(self):
        data = self.svc.dashboard(MON)
        self.assertEqual(data["no_show_rate"], 0.0)
        self.assertEqual(data["upcoming_7d"], 0)
        self.book(date=NEXT_MON, start=600)  # today + 7: outside window
        self.assertEqual(self.svc.dashboard(MON)["upcoming_7d"], 0)
        self.book(customer=self.bob, date="2026-12-25", start=600)
        self.assertEqual(self.svc.dashboard(MON)["upcoming_7d"], 1)

    def test_utilization_basic_with_merged_blocks(self):
        self.svc.add_block(self.staff.id, MON, 720, 780)
        self.svc.add_block(self.staff.id, MON, 750, 810)  # overlaps
        done = self.book(start=600)
        self.svc.complete(done.id)
        self.book(customer=self.bob, start=840)
        self.book(customer=self.cara, start=915)
        cancelled = self.store.list_bookings(date=MON)[-1]
        self.svc.cancel(cancelled.id)
        rows = self.svc.utilization(MON, MON)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["working_minutes"], 480 - 90)
        self.assertEqual(row["booked_minutes"], 120)
        self.assertAlmostEqual(row["utilization"], 120 / 390)
        self.assertEqual(row["revenue_cents"], 5000)
        self.assertEqual(row["bookings"], 2)

    def test_utilization_range_validation_and_zero_hours(self):
        with self.assertRaises(ValidationError):
            self.svc.utilization(TUE, MON)
        with self.assertRaises(ValidationError):
            self.svc.utilization("2026-01-01", "2027-01-02")  # 367 days
        rows = self.svc.utilization(SUN, SUN)  # no Sunday hours
        self.assertEqual(rows[0]["working_minutes"], 0)
        self.assertEqual(rows[0]["utilization"], 0.0)
        # Exactly 366 days is allowed.
        rows = self.svc.utilization("2026-01-01", "2027-01-01")
        self.assertEqual(len(rows), 1)

    def test_utilization_capped_at_one(self):
        self.book(start=600)
        self.svc.set_hours(self.staff.id, 0, 600, 630)  # shrink Monday
        row = self.svc.utilization(MON, MON)[0]
        self.assertEqual(row["working_minutes"], 30)
        self.assertEqual(row["booked_minutes"], 60)
        self.assertEqual(row["utilization"], 1.0)

    def test_reminders_only_confirmed_in_order(self):
        late = self.book(customer=self.bob, start=780)
        early = self.book(start=600)
        done = self.book(customer=self.cara, start=900)
        self.svc.complete(done.id)
        self.assertEqual(
            [b.id for b in self.svc.reminders(MON)],
            [early.id, late.id],
        )
        self.assertEqual(self.svc.reminders(TUE), [])

    def test_wrappers_validate(self):
        with self.assertRaises(ValidationError):
            self.svc.set_hours(self.staff.id, 7, 540, 1020)
        with self.assertRaises(ValidationError):
            self.svc.set_hours(self.staff.id, 0, 1020, 540)
        with self.assertRaises(NotFoundError):
            self.svc.set_hours(9999, 0, 540, 1020)
        with self.assertRaises(NotFoundError):
            self.svc.add_block(9999, MON, 540, 600)
        # set_hours replaces the weekday row.
        self.svc.set_hours(self.staff.id, 0, 600, 900)
        hours = self.store.working_hours_for(self.staff.id, 0)
        self.assertEqual((hours.start_minute, hours.end_minute), (600, 900))


class SeedDemoTests(ServiceTestCase):
    def test_seed_demo_creates_labelled_fictional_data(self):
        report = self.svc.seed_demo(MON)
        self.assertTrue(report["seeded"])
        self.assertEqual(report["customers"], 3)
        self.assertEqual(report["bookings"], 3)
        demo = [
            c for c in self.store.list_customers()
            if "(fictional)" in c.name
        ]
        self.assertEqual(len(demo), 3)
        self.assertEqual(self.store.counts()["waitlist_waiting"], 1)

    def test_seed_demo_idempotent(self):
        self.svc.seed_demo(MON)
        before = self.store.counts()
        report = self.svc.seed_demo(MON)
        self.assertFalse(report["seeded"])
        self.assertEqual(report["customers"], 0)
        self.assertEqual(self.store.counts(), before)

    def test_seed_demo_from_sunday(self):
        report = self.svc.seed_demo(SUN)
        self.assertTrue(report["seeded"])
        bookings = self.store.list_bookings()
        demo_bookings = [
            b for b in bookings if "Fictional" in b.notes
        ]
        self.assertEqual(len(demo_bookings), 3)
        self.assertTrue(all(b.date > SUN for b in demo_bookings))


class ReportsTests(ServiceTestCase):
    def test_format_money(self):
        self.assertEqual(reports.format_money(0), "0.00")
        self.assertEqual(reports.format_money(5), "0.05")
        self.assertEqual(reports.format_money(12345), "123.45")
        self.assertEqual(reports.format_money(-123), "-1.23")
        with self.assertRaises(ValidationError):
            reports.format_money(True)

    def test_escape_md(self):
        self.assertEqual(reports.escape_md("a|b"), "a\\|b")
        self.assertEqual(reports.escape_md("a`b"), "a\\`b")
        self.assertEqual(reports.escape_md("a\nb\rc"), "a b c")
        self.assertEqual(reports.escape_md("# head"), "\\# head")
        self.assertEqual(reports.escape_md("> quote"), "\\> quote")
        self.assertEqual(reports.escape_md("- item"), "\\- item")
        self.assertEqual(reports.escape_md("a\\b"), "a\\\\b")

    def test_dashboard_md(self):
        done = self.book(start=600)
        self.svc.complete(done.id)
        text = reports.dashboard_md(self.svc, MON)
        self.assertIn("# BookDesk Pro dashboard - 2026-12-21", text)
        self.assertIn("| Completed revenue | 50.00 |", text)
        self.assertIn("| No-show rate | 0.0% |", text)
        self.assertTrue(text.endswith("\n"))

    def test_day_schedule_md_escapes_names(self):
        tricky = self.svc.create_customer("#Evil | `Co`")
        self.book(customer=tricky, start=600)
        text = reports.day_schedule_md(self.svc, MON)
        self.assertIn("\\#Evil \\| \\`Co\\`", text)
        self.assertIn("10:00-11:00", text)
        self.assertIn("| confirmed | 50.00 |", text)

    def test_day_schedule_md_empty(self):
        text = reports.day_schedule_md(self.svc, TUE)
        self.assertIn("No bookings on this date.", text)

    def test_utilization_md(self):
        done = self.book(start=600)
        self.svc.complete(done.id)
        text = reports.utilization_md(self.svc, MON, MON)
        self.assertIn("# Utilization - 2026-12-21 to 2026-12-21", text)
        self.assertIn("| Stylist One | 480 | 60 | 12.5% | 50.00 | 1 |",
                      text)

    def test_customer_statement_md(self):
        booking = self.book(start=600)
        self.svc.record_deposit(booking.id)
        self.svc.complete(booking.id)
        text = reports.customer_statement_md(self.svc, self.alice.id)
        self.assertIn("# Statement - Alice Example", text)
        self.assertIn("- Balance owed: 40.00", text)  # 5000 - 1000
        self.assertIn("deposit_paid", text)
        self.assertIn("| 10.00 |", text)

    def test_customer_statement_credit_and_unknown(self):
        self.svc.record_payment(self.bob.id, 250)
        text = reports.customer_statement_md(self.svc, self.bob.id)
        self.assertIn("credit of 2.50", text)
        self.assertIn("No bookings.", text)
        with self.assertRaises(NotFoundError):
            reports.customer_statement_md(self.svc, 9999)

    def test_waitlist_md(self):
        self.assertIn("No one is waiting.",
                      reports.waitlist_md(self.svc))
        self.svc.join_waitlist(self.bob.id, self.cut.id, MON, 540, 720)
        room = self.add_resource()
        self.svc.join_waitlist(
            self.cara.id, self.cut.id, MON, 600, 780,
            resource_id=room.id)
        text = reports.waitlist_md(self.svc)
        self.assertIn("| Bob Example | Haircut | Any |", text)
        self.assertIn("| Cara Example | Haircut | Room One |", text)
        self.assertIn("09:00-12:00", text)


if __name__ == "__main__":
    unittest.main()
