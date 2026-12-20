import unittest

from helpers import DanceTestCase
from dancedesk.errors import ConflictError, ValidationError


class EdgeCaseTests(DanceTestCase):
    def test_cancel_enrollment_cancels_future_bookings_no_makeup(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.cancel_enrollment(e["id"], now="2026-02-01T10:00")
        settled = self.svc.get_booking(booking["id"])
        self.assertEqual(settled["status"], "cancelled")
        self.assertEqual(self.svc.list_makeups(
            student_id=student["id"], status="available"), [])

    def test_cancel_enrollment_voids_makeups(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        self.svc.cancel_enrollment(e["id"])
        makeups = self.svc.list_makeups(student_id=student["id"])
        self.assertEqual(makeups[0]["status"], "void")

    def test_expire_enrollment_voids_makeups(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        self.svc.set_enrollment_status(e["id"], "expired")
        makeups = self.svc.list_makeups(student_id=student["id"])
        self.assertEqual(makeups[0]["status"], "void")

    def test_adjust_credits_on_expired_rejected(self):
        _, e = self.enrolled_student()
        self.svc.set_enrollment_status(e["id"], "expired")
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(e["id"], 1)

    def test_adjust_credits_on_completed_rejected(self):
        _, e = self.enrolled_student()
        self.svc.set_enrollment_status(e["id"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(e["id"], 1)

    def test_makeup_preferred_over_enrollment_credit(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        second = self.session(starts_at="2026-02-09T17:00")
        rebooked = self.svc.book(second["id"], student["id"])
        self.assertEqual(rebooked["credit_source"], "makeup")
        self.assertEqual(
            self.svc.get_enrollment(e["id"])["credits_remaining"], 9)

    def test_explicit_enrollment_bypasses_makeup(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.cancel_booking(booking["id"], now="2026-02-01T17:00")
        second = self.session(starts_at="2026-02-09T17:00")
        rebooked = self.svc.book(second["id"], student["id"],
                                 enrollment_id=e["id"])
        self.assertEqual(rebooked["credit_source"], "enrollment")

    def test_both_credit_sources_rejected(self):
        student, e = self.enrolled_student()
        with self.assertRaises(ValidationError):
            self.svc.book(self.session()["id"], student["id"],
                          enrollment_id=e["id"], makeup_id=1)

    def test_other_students_enrollment_rejected(self):
        student, _ = self.enrolled_student()
        _, other_e = self.enrolled_student()
        with self.assertRaises(ConflictError):
            self.svc.book(self.session()["id"], student["id"],
                          enrollment_id=other_e["id"])

    def test_session_spanning_midnight_rejected(self):
        self.svc.update_settings({"close_time": "23:59"})
        with self.assertRaises((ConflictError, ValidationError)):
            self.session(starts_at="2026-02-02T23:30",
                         duration_minutes=60)

    def test_zero_duration_rejected(self):
        with self.assertRaises(ValidationError):
            self.session(duration_minutes=0)

    def test_free_invoice_auto_paid(self):
        plan = self.svc.add_plan("Free Intro", "trial", 0,
                                 credits_included=1,
                                 validity_days=30)
        student = self.student()
        enrollment = self.svc.enroll(student["id"], plan["id"],
                                     starts_on="2026-01-01")
        self.assertEqual(enrollment["invoice"]["status"], "paid")

    def test_waitlist_expired_entry_not_promoted(self):
        session = self.session(capacity=1)
        first, _ = self.enrolled_student()
        booking = self.svc.book(session["id"], first["id"])
        waiter, _ = self.enrolled_student()
        self.svc.join_waitlist(session["id"], waiter["id"],
                               expires_at="2026-02-01T00:00",
                               now="2026-01-20T10:00")
        result = self.svc.cancel_booking(booking["id"],
                                         now="2026-02-01T17:00")
        self.assertEqual(result["promoted"], [])
        entries = self.svc.list_waitlist(session_id=session["id"])
        self.assertEqual(entries[0]["status"], "expired")

    def test_roster_includes_names_and_waitlist(self):
        session = self.session(capacity=1)
        first, _ = self.enrolled_student()
        self.svc.book(session["id"], first["id"])
        waiter, _ = self.enrolled_student()
        self.svc.join_waitlist(session["id"], waiter["id"])
        roster = self.svc.class_roster(session["id"])
        self.assertEqual(len(roster["bookings"]), 1)
        self.assertEqual(len(roster["waitlist"]), 1)
        self.assertIn("student_name", roster["bookings"][0])

    def test_deposit_not_counted_as_revenue(self):
        student = self.student()
        costume = self.svc.add_costume("Tutu", quantity=1,
                                       deposit_cents=20000,
                                       rental_cents=5000)
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        self.svc.record_payment(loan["rental_invoice_id"], 5000,
                                paid_on="2026-02-01")
        report = self.reports.revenue_by_month()
        self.assertEqual(report["total_cents"], 5000)
        summary = self.reports.summary(today="2026-02-05")
        self.assertEqual(summary["deposits_held_cents"], 20000)

    def test_foreign_keys_clean_after_full_flow(self):
        student, e = self.enrolled_student()
        booking = self.svc.book(self.session()["id"], student["id"])
        self.svc.mark_attendance(booking["id"], "present",
                                 now="2026-02-02T18:00")
        self.svc.record_payment(e["invoice_id"], 32000)
        self.assertEqual(self.svc.store.foreign_key_violations(), [])

    def test_seed_demo_counts(self):
        import json
        import os
        path = os.path.join(os.path.dirname(__file__), "..",
                            "examples", "demo-data.json")
        from dancedesk import DanceService
        fresh = DanceService(":memory:")
        try:
            with open(path, encoding="utf-8") as fh:
                counts = fresh.seed_demo(json.load(fh))
        finally:
            fresh.close()
        self.assertEqual(counts["students"], 5)
        self.assertEqual(counts["timetable_slots"], 5)


if __name__ == "__main__":
    unittest.main()
