"""Edge cases and cross-cutting invariants."""
import unittest
from datetime import timedelta

from helpers import (book, future, future_date, make_enrolled,
                     make_plan, make_room, make_service, make_student,
                     make_teacher, past_date)

from musicdesk.errors import ConflictError, ValidationError


class EdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc)

    def test_credit_ledger_tracks_booking(self):
        book(self.svc, self.ctx, days=3)
        ledger = self.svc.credit_ledger(
            enrollment_id=self.ctx["enrollment"]["id"])
        self.assertEqual([row["delta"] for row in ledger], [10, -1])
        self.assertEqual(ledger[-1]["balance_after"], 9)

    def test_cancel_enrollment_with_future_lesson_blocked(self):
        book(self.svc, self.ctx, days=3)
        with self.assertRaises(ConflictError):
            self.svc.cancel_enrollment(self.ctx["enrollment"]["id"])

    def test_failed_booking_rolls_back_credit(self):
        book(self.svc, self.ctx, days=3, hour=16)
        # Same slot: conflict must not consume a second credit.
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx, days=3, hour=16)
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["credits_remaining"], 9)

    def test_group_booking_rolls_back_all_credits(self):
        other_ctx = make_enrolled(self.svc)
        book(self.svc, self.ctx, days=3, hour=16)
        with self.assertRaises(ConflictError):
            self.svc.create_lesson(
                other_ctx["teacher"]["id"], future(3, 16),
                student_ids=[other_ctx["student"]["id"],
                             self.ctx["student"]["id"]],
                enrollments={
                    other_ctx["student"]["id"]:
                        other_ctx["enrollment"]["id"],
                    self.ctx["student"]["id"]:
                        self.ctx["enrollment"]["id"]},
                room_id=make_room(self.svc, capacity=6)["id"],
                kind="group", capacity=4)
        self.assertEqual(
            self.svc.get_enrollment(
                other_ctx["enrollment"]["id"])["credits_remaining"], 10)

    def test_monthly_plan_flow(self):
        student = make_student(self.svc)
        teacher = make_teacher(self.svc)
        plan = make_plan(self.svc, kind="monthly", lessons_included=4,
                         validity_days=31, price_cents=64000)
        enrollment = self.svc.enroll(student["id"], plan["id"])
        for day in (2, 9, 16, 23):
            self.svc.create_lesson(
                teacher["id"], future(day, 15),
                student_ids=[student["id"]],
                enrollments={student["id"]: enrollment["id"]},
                room_id=make_room(self.svc)["id"])
        self.assertEqual(
            self.svc.get_enrollment(enrollment["id"])
            ["credits_remaining"], 0)

    def test_workshop_kind(self):
        students = [make_student(self.svc) for _ in range(5)]
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(4, 10),
            duration_minutes=120,
            student_ids=[s["id"] for s in students],
            room_id=make_room(self.svc, capacity=20)["id"],
            kind="workshop", capacity=10, title="Theory workshop")
        self.assertEqual(lesson["kind"], "workshop")

    def test_lesson_without_room(self):
        lesson = self.svc.create_lesson(
            self.ctx["teacher"]["id"], future(4, 16),
            student_ids=[self.ctx["student"]["id"]],
            enrollments={self.ctx["student"]["id"]:
                         self.ctx["enrollment"]["id"]})
        self.assertIsNone(lesson["room_id"])

    def test_inactive_room_rejected(self):
        room = make_room(self.svc)
        self.svc.update_room(room["id"], active=False)
        with self.assertRaises(ConflictError):
            book(self.svc, self.ctx, room_id=room["id"])

    def test_zero_price_enrollment_balance(self):
        ctx = make_enrolled(self.svc, price_cents=0)
        balance = self.svc.student_balance(ctx["student"]["id"])
        self.assertEqual(balance["balance_cents"], 0)

    def test_payment_for_other_students_invoice_mismatch(self):
        other = make_enrolled(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                1000, invoice_id=other["enrollment"]["invoice_id"],
                enrollment_id=self.ctx["enrollment"]["id"])

    def test_rental_due_before_rented(self):
        item = self.svc.add_rental_instrument("Flute",
                                              instrument="flute")
        with self.assertRaises(ValidationError):
            self.svc.rent_instrument(
                item["id"], self.ctx["student"]["id"],
                rented_on=future_date(5).isoformat(),
                due_on=future_date(1).isoformat())

    def test_sale_dict_items(self):
        product = self.svc.add_product("Reeds", price_cents=3000,
                                       stock_qty=5)
        sale = self.svc.sell_accessories(
            [{"product_id": product["id"], "qty": 2}])
        self.assertEqual(sale["total_cents"], 6000)

    def test_recurring_group_slot(self):
        students = [make_student(self.svc) for _ in range(2)]
        weekday = future_date(2).weekday()
        slot = self.svc.add_recurring_slot(
            self.ctx["teacher"]["id"], weekday, "18:00", "19:00",
            student_ids=[s["id"] for s in students],
            room_id=make_room(self.svc, capacity=8)["id"],
            kind="group", capacity=4)
        result = self.svc.generate_lessons(
            slot["id"], future_date(2),
            future_date(2) + timedelta(days=13))
        self.assertEqual(len(result["created_lesson_ids"]), 2)

    def test_settings_change_affects_cancellation(self):
        self.svc.set_setting("free_cancel_hours", "48")
        lesson = book(self.svc, self.ctx, days=2, hour=16)
        # 36 hours before: timely under 24h, late under 48h.
        result = self.svc.cancel_lesson(
            lesson["id"], cancelled_by="student",
            cancelled_at=future(1, 4))
        self.assertFalse(result["cancellation"]["outcome"]["timely"])

    def test_makeup_expiry_setting(self):
        self.svc.set_setting("makeup_expiry_days", "30")
        credit = self.svc.grant_makeup_credit(
            self.ctx["student"]["id"], "test")
        granted = future_date(0)
        self.assertEqual(
            credit["expires_on"],
            (granted + timedelta(days=30)).isoformat())

    def test_long_text_rejected(self):
        with self.assertRaises(ValidationError):
            make_student(self.svc, name="x" * 500)

    def test_student_progress_unknown_student(self):
        from helpers import make_reports
        with self.assertRaises(Exception):
            make_reports(self.svc).student_progress(999)

    def test_report_bad_range(self):
        from helpers import make_reports
        with self.assertRaises(ValidationError):
            make_reports(self.svc).teacher_payroll(
                start=future_date(5), end=past_date(5))


if __name__ == "__main__":
    unittest.main()
