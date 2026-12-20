"""Students, teachers, rooms, plans, enrollments."""
import unittest

from helpers import (future_date, make_enrolled, make_plan, make_room,
                     make_service, make_student, make_teacher,
                     past_date)

from musicdesk.errors import ConflictError, NotFoundError, ValidationError


class StudentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_and_get(self):
        student = make_student(self.svc, "Dana Levi",
                               guardian_name="Ruth Levi")
        self.assertEqual(student["instrument"], "piano")
        self.assertEqual(student["status"], "active")
        self.assertEqual(self.svc.get_student(student["id"])["name"],
                         "Dana Levi")

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("  ")

    def test_bad_level_rejected(self):
        with self.assertRaises(ValidationError):
            make_student(self.svc, level="virtuoso")

    def test_bad_status_rejected(self):
        with self.assertRaises(ValidationError):
            make_student(self.svc, status="graduated")

    def test_bad_guardian_email_rejected(self):
        with self.assertRaises(ValidationError):
            make_student(self.svc, guardian_email="nope")

    def test_future_birthdate_rejected(self):
        with self.assertRaises(ValidationError):
            make_student(self.svc,
                         birthdate=future_date(10).isoformat())

    def test_duplicate_student_rejected(self):
        make_student(self.svc, "Dana Levi",
                     guardian_phone="050-9999999")
        with self.assertRaises(ConflictError):
            make_student(self.svc, "dana levi",
                         guardian_phone="050-9999999")

    def test_same_name_different_phone_ok(self):
        make_student(self.svc, "Dana Levi",
                     guardian_phone="050-9999999")
        other = make_student(self.svc, "Dana Levi",
                             guardian_phone="050-8888888")
        self.assertIsNotNone(other["id"])

    def test_same_name_second_instrument_ok(self):
        make_student(self.svc, "Dana Levi", instrument="piano",
                     guardian_phone="050-9999999")
        other = make_student(self.svc, "Dana Levi", instrument="guitar",
                             guardian_phone="050-9999999")
        self.assertEqual(other["instrument"], "guitar")

    def test_list_filters(self):
        make_student(self.svc, instrument="piano")
        make_student(self.svc, instrument="guitar", status="paused")
        self.assertEqual(len(self.svc.list_students(
            instrument="piano")), 1)
        self.assertEqual(len(self.svc.list_students(
            status="paused")), 1)
        self.assertEqual(len(self.svc.list_students()), 2)

    def test_search(self):
        make_student(self.svc, "Dana Levi")
        make_student(self.svc, "Omar Haddad")
        self.assertEqual(len(self.svc.list_students(search="dana")), 1)

    def test_update_student(self):
        student = make_student(self.svc)
        updated = self.svc.update_student(student["id"],
                                          level="advanced")
        self.assertEqual(updated["level"], "advanced")

    def test_update_unknown_field(self):
        student = make_student(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_student(student["id"], nickname="D")

    def test_get_missing_student(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_student(999)

    def test_set_status(self):
        student = make_student(self.svc)
        self.assertEqual(
            self.svc.set_student_status(student["id"], "left")["status"],
            "left")


class TeacherTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_teacher_instruments_list(self):
        teacher = make_teacher(self.svc, instruments=("piano", "theory"))
        self.assertEqual(teacher["instruments_list"],
                         ["piano", "theory"])

    def test_negative_rate_rejected(self):
        with self.assertRaises(ValidationError):
            make_teacher(self.svc, hourly_rate_cents=-1)

    def test_duplicate_teacher_rejected(self):
        make_teacher(self.svc, "Maya Levi", phone="050-1111111")
        with self.assertRaises(ConflictError):
            make_teacher(self.svc, "Maya Levi", phone="050-1111111")

    def test_list_by_instrument(self):
        make_teacher(self.svc, instruments=("piano",))
        make_teacher(self.svc, instruments=("guitar",))
        self.assertEqual(len(self.svc.list_teachers(
            instrument="guitar")), 1)

    def test_deactivate(self):
        teacher = make_teacher(self.svc)
        self.svc.update_teacher(teacher["id"], active=False)
        self.assertEqual(
            len(self.svc.list_teachers(active_only=True)), 0)

    def test_update_rate(self):
        teacher = make_teacher(self.svc)
        updated = self.svc.update_teacher(teacher["id"],
                                          hourly_rate_cents=15000)
        self.assertEqual(updated["hourly_rate_cents"], 15000)


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_room(self):
        room = make_room(self.svc, "Studio 1", capacity=4)
        self.assertEqual(room["has_piano"], 1)

    def test_duplicate_room_name(self):
        make_room(self.svc, "Studio 1")
        with self.assertRaises(ConflictError):
            make_room(self.svc, "Studio 1")

    def test_zero_capacity_rejected(self):
        with self.assertRaises(ValidationError):
            make_room(self.svc, capacity=0)

    def test_update_room(self):
        room = make_room(self.svc)
        updated = self.svc.update_room(room["id"], capacity=10,
                                       has_drums=True)
        self.assertEqual(updated["capacity"], 10)
        self.assertEqual(updated["has_drums"], 1)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_plan(self):
        plan = make_plan(self.svc, kind="monthly", lessons_included=4)
        self.assertEqual(plan["kind"], "monthly")

    def test_bad_kind(self):
        with self.assertRaises(ValidationError):
            make_plan(self.svc, kind="yearly")

    def test_negative_price(self):
        with self.assertRaises(ValidationError):
            make_plan(self.svc, price_cents=-100)

    def test_zero_lessons(self):
        with self.assertRaises(ValidationError):
            make_plan(self.svc, lessons_included=0)

    def test_duplicate_plan_name(self):
        make_plan(self.svc, "Pack")
        with self.assertRaises(ConflictError):
            make_plan(self.svc, "Pack")

    def test_huge_lesson_minutes(self):
        with self.assertRaises(ValidationError):
            make_plan(self.svc, lesson_minutes=999)


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_enroll_creates_credits_and_invoice(self):
        ctx = make_enrolled(self.svc, credits=10, price_cents=150000)
        enrollment = ctx["enrollment"]
        self.assertEqual(enrollment["credits_remaining"], 10)
        self.assertEqual(enrollment["balance_cents"], 150000)
        self.assertIsNotNone(enrollment["invoice_id"])

    def test_enroll_expiry_math(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc, validity_days=31)
        enrollment = self.svc.enroll(student["id"], plan["id"],
                                     starts_on="2026-01-01")
        self.assertEqual(enrollment["expires_on"], "2026-01-31")

    def test_enroll_instrument_mismatch(self):
        student = make_student(self.svc, instrument="guitar")
        plan = make_plan(self.svc, instrument="piano")
        with self.assertRaises(ValidationError):
            self.svc.enroll(student["id"], plan["id"])

    def test_enroll_left_student(self):
        student = make_student(self.svc, status="left")
        plan = make_plan(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.enroll(student["id"], plan["id"])

    def test_enroll_inactive_plan(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc, active=False)
        with self.assertRaises(ConflictError):
            self.svc.enroll(student["id"], plan["id"])

    def test_enroll_price_override(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc, price_cents=150000)
        enrollment = self.svc.enroll(student["id"], plan["id"],
                                     price_cents=120000, credits=8)
        self.assertEqual(enrollment["price_cents"], 120000)
        self.assertEqual(enrollment["credits_total"], 8)

    def test_enroll_negative_override(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.enroll(student["id"], plan["id"], price_cents=-1)

    def test_free_plan_invoice_paid(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc, price_cents=0)
        enrollment = self.svc.enroll(student["id"], plan["id"])
        invoice = self.svc.get_invoice(enrollment["invoice_id"])
        self.assertEqual(invoice["status"], "paid")

    def test_credit_ledger_on_enroll(self):
        ctx = make_enrolled(self.svc, credits=6)
        ledger = self.svc.credit_ledger(
            enrollment_id=ctx["enrollment"]["id"])
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["delta"], 6)
        self.assertEqual(ledger[0]["balance_after"], 6)

    def test_adjust_credits(self):
        ctx = make_enrolled(self.svc, credits=4)
        updated = self.svc.adjust_credits(
            ctx["enrollment"]["id"], 2, "goodwill")
        self.assertEqual(updated["credits_remaining"], 6)

    def test_adjust_credits_below_zero(self):
        ctx = make_enrolled(self.svc, credits=2)
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(ctx["enrollment"]["id"], -3,
                                    "correction")

    def test_adjust_credits_needs_reason(self):
        ctx = make_enrolled(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.adjust_credits(ctx["enrollment"]["id"], 1, "")

    def test_pause_and_resume(self):
        ctx = make_enrolled(self.svc)
        paused = self.svc.set_enrollment_status(
            ctx["enrollment"]["id"], "paused")
        self.assertEqual(paused["status"], "paused")
        resumed = self.svc.set_enrollment_status(
            ctx["enrollment"]["id"], "active")
        self.assertEqual(resumed["status"], "active")

    def test_cancel_enrollment_writes_off_balance(self):
        ctx = make_enrolled(self.svc, price_cents=100000)
        self.svc.record_payment(40000,
                                enrollment_id=ctx["enrollment"]["id"])
        cancelled = self.svc.cancel_enrollment(ctx["enrollment"]["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["credits_remaining"], 0)
        self.assertEqual(cancelled["balance_cents"], 0)

    def test_cancel_twice_rejected(self):
        ctx = make_enrolled(self.svc)
        self.svc.cancel_enrollment(ctx["enrollment"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_enrollment(ctx["enrollment"]["id"])

    def test_expire_enrollments(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc, validity_days=10)
        enrollment = self.svc.enroll(
            student["id"], plan["id"],
            starts_on=past_date(30).isoformat())
        expired = self.svc.expire_enrollments()
        self.assertIn(enrollment["id"], expired)
        self.assertEqual(
            self.svc.get_enrollment(enrollment["id"])["status"],
            "expired")

    def test_expiring_enrollments_window(self):
        student = make_student(self.svc)
        plan = make_plan(self.svc, validity_days=10)
        self.svc.enroll(student["id"], plan["id"])
        self.assertEqual(len(self.svc.expiring_enrollments(14)), 1)
        self.assertEqual(len(self.svc.expiring_enrollments(3)), 0)

    def test_list_enrollments_by_student(self):
        ctx = make_enrolled(self.svc)
        rows = self.svc.list_enrollments(
            student_id=ctx["student"]["id"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["student_name"],
                         ctx["student"]["name"])


if __name__ == "__main__":
    unittest.main()
