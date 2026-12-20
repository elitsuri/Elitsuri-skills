"""Booking conflicts, deposits, cancellation, design, completion, series."""
import unittest
from datetime import datetime

from helpers import TattooTestCase
from tattoodesk import TattooService
from tattoodesk.errors import ConflictError, NotFoundError, ValidationError


class BookingTests(TattooTestCase):
    def test_book_ok(self):
        appt = self.book()
        self.assertEqual(appt["status"], "scheduled")
        self.assertEqual(appt["ends_at"], "2026-02-03 11:00")
    def test_book_in_past_rejected(self):
        with self.assertRaises(ValidationError): self.book(starts="2026-02-01 10:00")
    def test_book_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_appointment(999, self.maya["id"], self.flash["id"],
                                      "2026-02-03 10:00",
                                      station_id=self.station["id"])
    def test_book_unknown_artist(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_appointment(self.client["id"], 999, self.flash["id"],
                                      "2026-02-03 10:00",
                                      station_id=self.station["id"])
    def test_book_unknown_service(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_appointment(self.client["id"], self.maya["id"], 999,
                                      "2026-02-03 10:00",
                                      station_id=self.station["id"])
    def test_station_required_for_tattoo(self):
        with self.assertRaises(ValidationError):
            self.svc.book_appointment(self.client["id"], self.maya["id"],
                                      self.flash["id"], "2026-02-03 10:00")
    def test_consultation_needs_no_station(self):
        appt = self.book(service=self.consult, station=None)
        self.assertIsNone(appt["station_id"])
    def test_deposit_computed_on_booking(self):
        self.assertEqual(self.book()["deposit_required_cents"], 3000)
    def test_design_starts_as_sketch(self):
        self.assertEqual(self.book()["design_status"], "sketch")
    def test_piercing_design_not_required(self):
        appt = self.book(service=self.piercing, artist=self.nora)
        self.assertEqual(appt["design_status"], "not_required")
    def test_custom_duration(self):
        appt = self.book(duration_minutes=90)
        self.assertEqual(appt["ends_at"], "2026-02-03 11:30")
    def test_bad_duration(self):
        with self.assertRaises(ValidationError): self.book(duration_minutes=2)


class ConflictTests(TattooTestCase):
    def test_artist_overlap_blocked(self):
        self.book()
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, station=self.station2,
                      starts="2026-02-03 10:30")
    def test_station_overlap_blocked(self):
        self.book()
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, artist=self.leo, starts="2026-02-03 10:30")
    def test_client_overlap_blocked(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(artist=self.leo, station=self.station2,
                      starts="2026-02-03 10:30")
    def test_back_to_back_allowed(self):
        self.book()
        other = self.make_client()
        appt = self.book(client=other, starts="2026-02-03 11:00")
        self.assertEqual(appt["status"], "scheduled")
    def test_different_time_allowed(self):
        self.book()
        self.assertEqual(self.book(starts="2026-02-03 13:00")["status"],
                         "scheduled")
    def test_cancelled_frees_slot(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        self.assertEqual(self.book()["status"], "scheduled")
    def test_completed_slot_stays_occupied(self):
        # Review M3: a completed appointment still occupies its slot;
        # it must not free the slot for double-booking.
        from helpers import ConflictError
        appt = self.ready_appointment()
        self.complete(appt)
        other = self.make_client()
        self._now = self._now.replace(hour=9)  # back before the slot
        with self.assertRaises(ConflictError):
            self.book(client=other, artist=self.leo)


class DepositTests(TattooTestCase):
    def test_pay_deposit_full(self):
        appt = self.book()
        paid = self.svc.pay_deposit(appt["id"], 3000)
        self.assertEqual(paid["deposit_paid_cents"], 3000)
    def test_pay_deposit_partial(self):
        appt = self.book()
        self.svc.pay_deposit(appt["id"], 1000)
        paid = self.svc.pay_deposit(appt["id"], 2000)
        self.assertEqual(paid["deposit_paid_cents"], 3000)
    def test_deposit_overpayment_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 3001)
    def test_deposit_zero_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 0)
    def test_deposit_twice_full_rejected(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 1)
    def test_deposit_ledger_recorded(self):
        appt = self.book()
        self.svc.pay_deposit(appt["id"], 3000)
        rows = self.svc.store.all("deposit_ledger")
        self.assertEqual(len(rows), 1); self.assertEqual(rows[0]["kind"], "paid")
    def test_deposit_bad_method(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 100, method="barter")
    def test_deposit_on_cancelled_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 100)


class CancellationTests(TattooTestCase):
    def test_early_cancel_full_refund(self):
        appt = self.ready_appointment(starts="2026-02-10 10:00")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertFalse(result["late_cancellation"])
        self.assertEqual(result["refunded_cents"], 3000)
        self.assertEqual(result["forfeited_cents"], 0)
    def test_late_cancel_forfeits(self):
        appt = self.ready_appointment(starts="2026-02-03 10:00")  # 25h ahead
        result = self.svc.cancel_appointment(appt["id"])
        self.assertTrue(result["late_cancellation"])
        self.assertEqual(result["forfeited_cents"], 3000)
        self.assertEqual(result["refunded_cents"], 0)
    def test_cancel_exactly_at_window_is_early(self):
        appt = self.ready_appointment(starts="2026-02-04 09:00")  # exactly 48h
        result = self.svc.cancel_appointment(appt["id"])
        self.assertFalse(result["late_cancellation"])
    def test_partial_forfeit_percent(self):
        self.svc.set_setting("late_cancel_forfeit_percent", "50")
        appt = self.ready_appointment()
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["forfeited_cents"], 1500)
        self.assertEqual(result["refunded_cents"], 1500)
    def test_cancel_unpaid_deposit(self):
        appt = self.book()
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["forfeited_cents"], 0)
    def test_cancel_twice_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ValidationError):
            self.svc.cancel_appointment(appt["id"])
    def test_no_show_forfeits(self):
        svc = TattooService(":memory:", clock=lambda: datetime(2026, 2, 2, 9))
        # Reuse main svc but book then move clock via cancelled_at trick:
        appt = self.ready_appointment(starts="2026-02-02 10:00")
        self.svc._clock = lambda: datetime(2026, 2, 2, 10, 30)
        result = self.svc.mark_no_show(appt["id"])
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(result["forfeited_cents"], 3000)
        svc.close()
    def test_no_show_before_start_rejected(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.mark_no_show(appt["id"])
    def test_reschedule_ok(self):
        appt = self.book()
        moved = self.svc.reschedule_appointment(appt["id"], "2026-02-05 14:00")
        self.assertEqual(moved["starts_at"], "2026-02-05 14:00")
        self.assertEqual(moved["ends_at"], "2026-02-05 15:00")
    def test_reschedule_into_conflict(self):
        self.book()
        other = self.make_client()
        appt2 = self.book(client=other, artist=self.maya,
                          station=self.station2, starts="2026-02-03 13:00")
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(appt2["id"], "2026-02-03 10:30")
    def test_reschedule_to_past_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"], "2026-01-01 10:00")
    def test_reschedule_cancelled_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"], "2026-02-05 10:00")


class DesignTests(TattooTestCase):
    def test_sketch_to_revision_to_approved(self):
        appt = self.book()
        self.svc.set_design_status(appt["id"], "revision")
        done = self.svc.set_design_status(appt["id"], "approved")
        self.assertEqual(done["design_status"], "approved")
    def test_approved_back_to_revision_allowed(self):
        appt = self.book()
        self.svc.set_design_status(appt["id"], "approved")
        back = self.svc.set_design_status(appt["id"], "revision")
        self.assertEqual(back["design_status"], "revision")
    def test_approved_back_to_sketch_rejected(self):
        appt = self.book()
        self.svc.set_design_status(appt["id"], "approved")
        with self.assertRaises(ValidationError):
            self.svc.set_design_status(appt["id"], "sketch")
    def test_design_bad_status(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.set_design_status(appt["id"], "final")
    def test_design_not_required_rejected(self):
        appt = self.book(service=self.piercing, artist=self.nora)
        with self.assertRaises(ValidationError):
            self.svc.set_design_status(appt["id"], "approved")


class CompletionTests(TattooTestCase):
    def test_complete_ok(self):
        done = self.complete()
        self.assertEqual(done["status"], "completed")
    def test_complete_requires_design_approved(self):
        appt = self.book()
        self.svc.pay_deposit(appt["id"], 3000)
        with self.assertRaises(ValidationError):
            self.complete(appt, needle_lot="L1")
    def test_complete_requires_deposit(self):
        appt = self.book()
        self.svc.set_design_status(appt["id"], "approved")
        with self.assertRaises(ValidationError):
            self.complete(appt, needle_lot="L1")
    def test_complete_requires_needle_lot(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.complete(appt, needle_lot="")
    def test_complete_records_traceability(self):
        appt = self.ready_appointment()
        self.complete(appt, needle_lot="NDL-9", ink_lots="BLK-1,RED-2")
        record = self.svc.store.all("session_records")[0]
        self.assertEqual(record["needle_lot"], "NDL-9")
        self.assertEqual(record["ink_lots"], "BLK-1,RED-2")
        self.assertEqual(record["aftercare_issued"], 1)
    def test_complete_schedules_followups(self):
        self.complete()
        followups = self.svc.store.all("followups", order="due_on")
        # Completion happens on the appointment day (2026-02-03)
        # since future completion is blocked (review M3).
        self.assertEqual([f["due_on"] for f in followups],
                         ["2026-02-17", "2026-03-17"])
    def test_consultation_completion_no_followups(self):
        appt = self.book(service=self.consult, station=None)
        self.complete(appt)
        self.assertEqual(self.svc.store.all("followups"), [])
    def test_piercing_completion_consumes_jewelry(self):
        before = self.svc.store.get("products", self.jewelry["id"])["stock_qty"]
        appt = self.ready_appointment(service=self.piercing, artist=self.nora)
        self.complete(appt)
        after = self.svc.store.get("products", self.jewelry["id"])["stock_qty"]
        self.assertEqual(after, before - 1)
    def test_piercing_unsterilized_jewelry_blocked(self):
        plain = self.svc.add_product("JWL-PLAIN", "Plain Ring",
                                     category="jewelry", material="gold-14k",
                                     price_cents=9000, stock_qty=3)
        appt = self.ready_appointment(service=self.piercing, artist=self.nora)
        with self.assertRaises(ValidationError):
            self.complete(appt, jewelry_product_id=plain["id"])
    def test_complete_twice_rejected(self):
        appt = self.ready_appointment()
        self.complete(appt)
        with self.assertRaises(ValidationError): self.complete(appt)
    def test_complete_cancelled_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ValidationError):
            self.complete(appt, needle_lot="L1")
    def test_followup_complete(self):
        self.complete()
        followup = self.svc.store.all("followups")[0]
        done = self.svc.complete_followup(followup["id"], notes="healing well")
        self.assertEqual(done["status"], "done")
    def test_followup_complete_twice_rejected(self):
        self.complete()
        followup = self.svc.store.all("followups")[0]
        self.svc.complete_followup(followup["id"])
        with self.assertRaises(ValidationError):
            self.svc.complete_followup(followup["id"])


class SeriesTests(TattooTestCase):
    def make_series(self, total=3):
        return self.svc.create_series(self.client["id"], self.maya["id"],
                                      "Full sleeve", total,
                                      service_id=self.hourly["id"])
    def test_create_series(self):
        series = self.make_series()
        self.assertEqual(series["status"], "active")
    def test_series_session_numbers(self):
        series = self.make_series()
        a1 = self.book(service=self.hourly, series_id=series["id"],
                       starts="2026-02-03 10:00")
        a2 = self.book(service=self.hourly, series_id=series["id"],
                       starts="2026-02-10 10:00")
        self.assertEqual((a1["session_number"], a2["session_number"]), (1, 2))
    def test_series_full_blocked(self):
        series = self.make_series(total=1)
        self.book(service=self.hourly, series_id=series["id"])
        with self.assertRaises(ValidationError):
            self.book(service=self.hourly, series_id=series["id"],
                      starts="2026-02-10 10:00")
    def test_series_client_mismatch(self):
        series = self.make_series()
        other = self.make_client()
        with self.assertRaises(ValidationError):
            self.book(client=other, service=self.hourly,
                      series_id=series["id"])
    def test_series_progress_updates(self):
        series = self.make_series()
        appt = self.ready_appointment(service=self.hourly,
                                      series_id=series["id"])
        self.complete(appt, progress_percent=40)
        progress = self.svc.series_progress(series["id"])
        self.assertEqual(progress["completed_sessions"], 1)
        self.assertEqual(progress["progress_percent"], 40)
    def test_series_completes_at_100(self):
        series = self.make_series()
        appt = self.ready_appointment(service=self.hourly,
                                      series_id=series["id"])
        self.complete(appt, progress_percent=100)
        self.assertEqual(self.svc.series_progress(series["id"])["status"],
                         "completed")


class TouchupTests(TattooTestCase):
    def test_free_within_window(self):
        appt = self.ready_appointment()
        self.complete(appt)
        result = self.svc.touchup_price_cents(self.client["id"], appt["id"],
                                              self.touchup["id"])
        self.assertTrue(result["free"]); self.assertEqual(result["price_cents"], 0)
    def test_paid_after_window(self):
        appt = self.ready_appointment()
        self.complete(appt)
        self.svc._clock = lambda: datetime(2026, 8, 1, 9)
        result = self.svc.touchup_price_cents(self.client["id"], appt["id"],
                                              self.touchup["id"])
        self.assertFalse(result["free"])
        self.assertEqual(result["price_cents"], 6000)
    def test_touchup_wrong_client(self):
        appt = self.ready_appointment()
        self.complete(appt)
        other = self.make_client()
        with self.assertRaises(ValidationError):
            self.svc.touchup_price_cents(other["id"], appt["id"],
                                         self.touchup["id"])
    def test_touchup_not_completed(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.touchup_price_cents(self.client["id"], appt["id"],
                                         self.touchup["id"])


class IncidentTests(TattooTestCase):
    def test_log_and_resolve(self):
        incident = self.svc.log_incident(self.client["id"], "Redness at site",
                                         severity="moderate")
        self.assertEqual(incident["resolved"], 0)
        self.assertEqual(self.svc.resolve_incident(incident["id"])["resolved"], 1)
    def test_bad_severity(self):
        with self.assertRaises(ValidationError):
            self.svc.log_incident(self.client["id"], "x", severity="fatal")
    def test_resolve_twice_rejected(self):
        incident = self.svc.log_incident(self.client["id"], "x")
        self.svc.resolve_incident(incident["id"])
        with self.assertRaises(ValidationError):
            self.svc.resolve_incident(incident["id"])


if __name__ == "__main__":
    unittest.main()
