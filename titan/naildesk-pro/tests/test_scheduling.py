"""Scheduling, deposits, cancellation, recurring, waitlist, completion."""
import unittest
from datetime import datetime

from helpers import NailTestCase
from naildesk.errors import ConflictError, NotFoundError, ValidationError


class BookingTests(NailTestCase):
    def test_book_sets_end_with_buffer(self):
        appt = self.book()  # gel 60 + 10 buffer from 10:00
        self.assertEqual(appt["ends_at"], "2026-02-03 11:10")
        self.assertEqual(appt["duration_minutes"], 60)

    def test_book_deposit_required(self):
        appt = self.book()
        self.assertEqual(appt["deposit_required_cents"], 900)
        self.assertEqual(appt["deposit_paid_cents"], 0)

    def test_book_in_past_rejected(self):
        with self.assertRaises(ValidationError):
            self.book(starts="2026-02-02 08:00")

    def test_book_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_appointment(9999, self.mia["id"], self.gel["id"],
                                      "2026-02-03 10:00",
                                      station_id=self.table["id"])

    def test_technician_conflict(self):
        self.book()
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, station=self.table2,
                      starts="2026-02-03 10:30")

    def test_station_conflict(self):
        self.book()
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, technician=self.lena,
                      starts="2026-02-03 10:30")

    def test_client_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(technician=self.lena, station=self.table2,
                      starts="2026-02-03 10:30")

    def test_back_to_back_after_buffer_ok(self):
        self.book()  # occupies until 11:10 with buffer
        other = self.make_client()
        appt = self.book(client=other, starts="2026-02-03 11:10")
        self.assertEqual(appt["status"], "scheduled")

    def test_buffer_blocks_immediate_next(self):
        self.book()
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, starts="2026-02-03 11:00")

    def test_cancelled_slot_frees(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        other = self.make_client()
        rebooked = self.book(client=other)
        self.assertEqual(rebooked["status"], "scheduled")

    def test_completed_slot_still_occupied(self):
        appt = self.ready_appointment()
        self.complete(appt)
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, starts="2026-02-03 10:30")


class DepositTests(NailTestCase):
    def test_pay_deposit_partial_then_full(self):
        appt = self.book()
        appt = self.svc.pay_deposit(appt["id"], 400)
        self.assertEqual(appt["deposit_paid_cents"], 400)
        appt = self.svc.pay_deposit(appt["id"], 500)
        self.assertEqual(appt["deposit_paid_cents"], 900)

    def test_pay_deposit_overpay_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 901)

    def test_pay_deposit_twice_full_rejected(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 1)

    def test_pay_deposit_membership_method_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 100,
                                 method="membership-credit")

    def test_pay_deposit_with_gift_card(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        appt = self.book()
        appt = self.svc.pay_deposit(appt["id"], 900, method="gift-card",
                                    gift_card_code="GIFT-1")
        self.assertEqual(appt["deposit_paid_cents"], 900)
        card = self.svc.gift_card_by_code("GIFT-1")
        self.assertEqual(card["balance_cents"], 4100)

    def test_pay_deposit_gift_card_insufficient(self):
        self.svc.create_gift_card("GIFT-2", 100)
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 900, method="gift-card",
                                 gift_card_code="GIFT-2")
        # Nothing debited on failure.
        self.assertEqual(self.svc.gift_card_by_code("GIFT-2")
                         ["balance_cents"], 100)


class CancelNoShowTests(NailTestCase):
    def test_early_cancel_refunds_deposit(self):
        appt = self.ready_appointment(starts="2026-02-10 10:00")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertFalse(result["late_cancel"])
        self.assertEqual(result["refunded_cents"], 900)
        self.assertEqual(result["forfeited_cents"], 0)

    def test_late_cancel_forfeits_deposit(self):
        appt = self.ready_appointment(starts="2026-02-03 10:00")
        # Clock is 2026-02-02 09:00, inside the 24h window? No:
        # 25h ahead, so move clock to inside the window.
        self._now = datetime(2026, 2, 2, 12, 0)
        result = self.svc.cancel_appointment(appt["id"])
        self.assertTrue(result["late_cancel"])
        self.assertEqual(result["forfeited_cents"], 900)
        self.assertEqual(result["refunded_cents"], 0)

    def test_late_cancel_partial_forfeit_percent(self):
        self.svc.set_setting("late_cancel_forfeit_percent", "50")
        appt = self.ready_appointment(starts="2026-02-03 10:00")
        self._now = datetime(2026, 2, 2, 12, 0)
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["forfeited_cents"], 450)
        self.assertEqual(result["refunded_cents"], 450)

    def test_cancel_without_deposit(self):
        appt = self.book(service=self.consult)
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["status"], "cancelled")

    def test_cancel_twice_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ValidationError):
            self.svc.cancel_appointment(appt["id"])

    def test_no_show_forfeits_deposit(self):
        appt = self.ready_appointment()
        self._now = datetime(2026, 2, 3, 10, 30)
        result = self.svc.mark_no_show(appt["id"])
        self.assertEqual(result["status"], "no-show")
        self.assertEqual(result["forfeited_cents"], 900)

    def test_no_show_before_start_rejected(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.mark_no_show(appt["id"])

    def test_no_show_partial_forfeit_refunds_rest(self):
        self.svc.set_setting("no_show_forfeit_percent", "50")
        appt = self.ready_appointment()
        self._now = datetime(2026, 2, 3, 10, 30)
        result = self.svc.mark_no_show(appt["id"])
        self.assertEqual(result["forfeited_cents"], 450)


class RescheduleTests(NailTestCase):
    def test_reschedule_moves_appointment(self):
        appt = self.book()
        moved = self.svc.reschedule_appointment(appt["id"],
                                                "2026-02-04 10:00")
        self.assertEqual(moved["starts_at"], "2026-02-04 10:00")
        self.assertEqual(moved["ends_at"], "2026-02-04 11:10")

    def test_reschedule_into_conflict_rejected(self):
        self.book()
        other = self.make_client()
        appt = self.book(client=other, starts="2026-02-03 13:00")
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(appt["id"], "2026-02-03 10:30")

    def test_reschedule_into_past_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"], "2026-02-01 10:00")

    def test_reschedule_cancelled_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"], "2026-02-04 10:00")

    def test_reschedule_to_day_off_rejected(self):
        self.svc.update_technician(self.mia["id"], days_off="2026-02-04")
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"], "2026-02-04 10:00")


class RecurringTests(NailTestCase):
    def test_book_recurring_fill_ins_two_week_cycle(self):
        booked = self.svc.book_recurring(
            self.client["id"], self.mia["id"], self.fill["id"],
            "2026-02-03 10:00", station_id=self.table["id"],
            occurrences=3)
        self.assertEqual(len(booked), 3)
        self.assertEqual(booked[1]["starts_at"], "2026-02-17 10:00")
        self.assertEqual(booked[2]["starts_at"], "2026-03-03 10:00")
        groups = {a["recurrence_group"] for a in booked}
        self.assertEqual(len(groups), 1)

    def test_book_recurring_three_week_cycle(self):
        booked = self.svc.book_recurring(
            self.client["id"], self.mia["id"], self.fill["id"],
            "2026-02-03 10:00", station_id=self.table["id"],
            occurrences=2, interval_weeks=3)
        self.assertEqual(booked[1]["starts_at"], "2026-02-24 10:00")

    def test_recurring_is_atomic_on_conflict(self):
        # Occupy the second occurrence slot first.
        other = self.make_client()
        self.book(client=other, service=self.fill,
                  starts="2026-02-17 10:00")
        with self.assertRaises(ConflictError):
            self.svc.book_recurring(
                self.client["id"], self.mia["id"], self.fill["id"],
                "2026-02-03 10:00", station_id=self.table["id"],
                occurrences=3)
        # First occurrence was rolled back too.
        mine = [a for a in self.svc.list_appointments()
                if a["client_id"] == self.client["id"]]
        self.assertEqual(mine, [])

    def test_recurring_occurrences_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.book_recurring(
                self.client["id"], self.mia["id"], self.fill["id"],
                "2026-02-03 10:00", station_id=self.table["id"],
                occurrences=0)


class WaitlistTests(NailTestCase):
    def test_add_and_list_waitlist(self):
        entry = self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                      "2026-02-05", window_start="10:00",
                                      window_end="14:00")
        self.assertEqual(entry["status"], "waiting")
        self.assertEqual(len(self.svc.list_waitlist("waiting")), 1)

    def test_waitlist_bad_window_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                  "2026-02-05", window_start="14:00",
                                  window_end="10:00")

    def test_waitlist_offer_then_book(self):
        entry = self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                      "2026-02-05")
        self.svc.set_waitlist_status(entry["id"], "offered")
        appt = self.svc.book_from_waitlist(
            entry["id"], self.mia["id"], "2026-02-05 10:00",
            station_id=self.table["id"])
        self.assertEqual(appt["status"], "scheduled")
        updated = self.svc.store.get("waitlist", entry["id"])
        self.assertEqual(updated["status"], "booked")
        self.assertEqual(updated["appointment_id"], appt["id"])

    def test_waitlist_book_twice_rejected(self):
        entry = self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                      "2026-02-05")
        self.svc.book_from_waitlist(entry["id"], self.mia["id"],
                                    "2026-02-05 10:00",
                                    station_id=self.table["id"])
        with self.assertRaises(ValidationError):
            self.svc.book_from_waitlist(entry["id"], self.mia["id"],
                                        "2026-02-06 10:00",
                                        station_id=self.table["id"])

    def test_waitlist_cancel(self):
        entry = self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                      "2026-02-05")
        updated = self.svc.set_waitlist_status(entry["id"], "cancelled")
        self.assertEqual(updated["status"], "cancelled")


class CompletionTests(NailTestCase):
    def test_complete_happy_path(self):
        appt = self.ready_appointment()
        done = self.complete(appt, chemical_lots="LOT-G100")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["chemical_lots"], "LOT-G100")
        self.assertEqual(done["single_use_confirmed"], 1)

    def test_complete_requires_single_use_confirmation(self):
        appt = self.ready_appointment()
        self._now = datetime(2026, 2, 3, 10, 0)
        self.svc.log_sterilization(self.table["id"],
                                   performed_on="2026-02-03")
        with self.assertRaises(ValidationError):
            self.svc.complete_appointment(appt["id"])

    def test_complete_requires_deposit_paid(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.complete(appt)

    def test_complete_too_early_rejected(self):
        appt = self.ready_appointment(starts="2026-02-05 10:00")
        with self.assertRaises(ValidationError):
            self.svc.complete_appointment(appt["id"],
                                          single_use_confirmed=True)

    def test_complete_within_early_grace(self):
        appt = self.ready_appointment()
        self._now = datetime(2026, 2, 3, 9, 30)  # 30 min early
        self.svc.log_sterilization(self.table["id"],
                                   performed_on="2026-02-03")
        done = self.svc.complete_appointment(appt["id"],
                                             single_use_confirmed=True)
        self.assertEqual(done["status"], "completed")

    def test_complete_rechecks_sterilization_on_day(self):
        appt = self.ready_appointment()
        self._now = datetime(2026, 2, 3, 10, 0)
        # No fresh autoclave log for 2026-02-03.
        with self.assertRaises(ValidationError):
            self.svc.complete_appointment(appt["id"],
                                          single_use_confirmed=True)

    def test_complete_rechecks_allergy_added_later(self):
        appt = self.ready_appointment()
        self.svc.update_client(self.client["id"], allergies="hema")
        with self.assertRaises(ValidationError):
            self.complete(appt)

    def test_complete_consumes_products(self):
        appt = self.ready_appointment()
        self.complete(appt, consume_product_ids=[self.files["id"]])
        product = self.svc.store.get("products", self.files["id"])
        self.assertEqual(product["stock_qty"], 39)

    def test_complete_expired_product_blocked(self):
        expired = self.svc.add_product(
            "GEL-OLD", "Old Gel", category="gel-polish",
            expires_on="2026-01-01", stock_qty=5)
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.complete(appt, consume_product_ids=[expired["id"]])

    def test_complete_out_of_stock_blocked(self):
        empty = self.svc.add_product("FILE-0", "Files", category="single-use",
                                     stock_qty=0)
        appt = self.ready_appointment()
        with self.assertRaises(ConflictError):
            self.complete(appt, consume_product_ids=[empty["id"]])

    def test_complete_twice_rejected(self):
        appt = self.ready_appointment()
        self.complete(appt)
        with self.assertRaises(ValidationError):
            self.svc.complete_appointment(appt["id"],
                                          single_use_confirmed=True)

    def test_consultation_complete_without_single_use(self):
        appt = self.book(service=self.consult)
        done = self.complete(appt, single_use_confirmed=False)
        self.assertEqual(done["status"], "completed")


if __name__ == "__main__":
    unittest.main()
