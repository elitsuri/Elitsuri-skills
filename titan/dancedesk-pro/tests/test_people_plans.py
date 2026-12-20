import unittest

from helpers import DanceTestCase
from dancedesk.errors import ConflictError, NotFoundError, ValidationError


class StudentTests(DanceTestCase):
    def test_add_student_defaults(self):
        s = self.student()
        self.assertEqual(s["status"], "active")
        self.assertEqual(s["level"], "beginner")
        self.assertTrue(s["waiver_signed"])

    def test_student_styles_stored_sorted(self):
        s = self.student(styles=["jazz", "ballet"])
        self.assertEqual(s["styles"], ["ballet", "jazz"])

    def test_student_bad_level_rejected(self):
        with self.assertRaises(ValidationError):
            self.student(level="superstar")

    def test_student_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.student(email="not-an-email")

    def test_student_future_birthdate_rejected(self):
        with self.assertRaises(ValidationError):
            self.student(birthdate="2999-01-01")

    def test_minor_needs_guardian(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("Kid One", birthdate="2018-01-01",
                                 waiver_signed=True)

    def test_minor_with_guardian_ok(self):
        s = self.svc.add_student(
            "Kid Two", birthdate="2018-01-01", waiver_signed=True,
            guardian_name="Parent", guardian_phone="050-9999999")
        self.assertEqual(s["guardian_name"], "Parent")

    def test_waiver_expiry_without_signature_rejected(self):
        with self.assertRaises(ValidationError):
            self.student(waiver_signed=False,
                         waiver_expires="2027-01-01")

    def test_duplicate_name_email_rejected(self):
        self.student("Dup Name", email="dup@example.com")
        with self.assertRaises(ConflictError):
            self.student("dup name", email="DUP@example.com")

    def test_duplicate_name_phone_rejected(self):
        self.student("Dup Phone", phone="050-1234567")
        with self.assertRaises(ConflictError):
            self.student("Dup Phone", phone="050-1234567")

    def test_same_name_different_contact_ok(self):
        self.student("Same Name", email="a@example.com",
                     phone="050-1111111")
        other = self.student("Same Name", email="b@example.com",
                             phone="050-2222222")
        self.assertEqual(other["name"], "Same Name")

    def test_allow_duplicate_flag(self):
        self.student("Twins", email="t@example.com")
        twin = self.svc.add_student("Twins", email="t@example.com",
                                    allow_duplicate=True)
        self.assertNotEqual(twin["id"], 0)

    def test_update_student_level(self):
        s = self.student()
        updated = self.svc.update_student(s["id"], level="advanced")
        self.assertEqual(updated["level"], "advanced")

    def test_update_student_unknown_field(self):
        s = self.student()
        with self.assertRaises(ValidationError):
            self.svc.update_student(s["id"], nickname="x")

    def test_get_missing_student(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_student(9999)

    def test_list_students_by_style(self):
        self.student(styles=["tap"])
        self.student(styles=["ballet"])
        self.assertEqual(len(self.svc.list_students(style="tap")), 1)

    def test_list_students_search(self):
        self.student("Findable Person")
        self.student("Other Person")
        self.assertEqual(
            len(self.svc.list_students(search="findable")), 1)

    def test_list_students_by_status(self):
        self.student(status="paused")
        self.student()
        self.assertEqual(
            len(self.svc.list_students(status="paused")), 1)


class InstructorStudioTests(DanceTestCase):
    def test_instructor_requires_style(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("No Style", [])

    def test_instructor_unknown_style_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("X", ["breakdancing-ish"])

    def test_instructor_negative_rate_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("X", ["tap"],
                                    hourly_rate_cents=-1)

    def test_update_instructor_styles(self):
        updated = self.svc.update_instructor(
            self.marcus["id"], styles=["hip_hop", "jazz", "acro"])
        self.assertIn("acro", updated["styles"])

    def test_update_instructor_to_no_styles_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_instructor(self.marcus["id"], styles=[])

    def test_list_instructors_by_style(self):
        rows = self.svc.list_instructors(style="ballet")
        self.assertEqual([r["name"] for r in rows], ["Vera Lindqvist"])

    def test_studio_duplicate_name_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_studio("main studio", 5)

    def test_studio_capacity_positive(self):
        with self.assertRaises(ValidationError):
            self.svc.add_studio("Tiny", 0)

    def test_studio_bad_floor_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_studio("Ice Rink", 5, floor_type="ice")

    def test_update_studio_floor(self):
        updated = self.svc.update_studio(self.hall["id"],
                                         floor_type="marley")
        self.assertEqual(updated["floor_type"], "marley")


class PlanEnrollmentTests(DanceTestCase):
    def test_unlimited_plan_with_credits_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "monthly_unlimited", 100,
                              credits_included=5)

    def test_pack_without_credits_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "pack", 100, credits_included=0)

    def test_trial_must_be_one_credit(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "trial", 100, credits_included=2)

    def test_plan_bad_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "lifetime", 100)

    def test_enroll_creates_invoice_and_credits(self):
        student, enrollment = self.enrolled_student()
        self.assertEqual(enrollment["credits_remaining"], 10)
        self.assertEqual(enrollment["invoice"]["amount_cents"], 32000)
        self.assertEqual(enrollment["invoice"]["kind"], "tuition")

    def test_enroll_unlimited_has_no_credit_count(self):
        _, enrollment = self.enrolled_student(plan=self.unlimited)
        self.assertTrue(enrollment["unlimited"])
        self.assertIsNone(enrollment["credits_remaining"])

    def test_enroll_expiry_from_validity(self):
        _, enrollment = self.enrolled_student(starts_on="2026-01-01")
        self.assertEqual(enrollment["expires_on"], "2026-12-31")

    def test_enroll_left_student_rejected(self):
        s = self.student(status="left")
        with self.assertRaises(ConflictError):
            self.svc.enroll(s["id"], self.pack["id"])

    def test_enroll_inactive_plan_rejected(self):
        plan = self.svc.add_plan("Old", "pack", 100,
                                 credits_included=2, active=False)
        s = self.student()
        with self.assertRaises(ConflictError):
            self.svc.enroll(s["id"], plan["id"])

    def test_enroll_level_restriction(self):
        plan = self.svc.add_plan(
            "Company Only", "term", 100, credits_included=5,
            level_restriction="company")
        s = self.student(level="beginner")
        with self.assertRaises(ConflictError):
            self.svc.enroll(s["id"], plan["id"])

    def test_pause_and_resume_enrollment(self):
        _, e = self.enrolled_student()
        paused = self.svc.set_enrollment_status(e["id"], "paused")
        self.assertEqual(paused["status"], "paused")
        resumed = self.svc.set_enrollment_status(e["id"], "active")
        self.assertEqual(resumed["status"], "active")

    def test_completed_enrollment_is_terminal(self):
        _, e = self.enrolled_student()
        self.svc.set_enrollment_status(e["id"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.set_enrollment_status(e["id"], "active")

    def test_adjust_credits_up(self):
        _, e = self.enrolled_student()
        adjusted = self.svc.adjust_credits(e["id"], 2, reason="gift")
        self.assertEqual(adjusted["credits_remaining"], 12)

    def test_adjust_credits_zero_rejected(self):
        _, e = self.enrolled_student()
        with self.assertRaises(ValidationError):
            self.svc.adjust_credits(e["id"], 0)

    def test_adjust_credits_below_used_rejected(self):
        student, e = self.enrolled_student()
        session = self.session()
        self.svc.book(session["id"], student["id"])
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(e["id"], -10)

    def test_adjust_credits_on_cancelled_rejected(self):
        _, e = self.enrolled_student()
        self.svc.cancel_enrollment(e["id"])
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(e["id"], 1)

    def test_adjust_credits_on_unlimited_rejected(self):
        _, e = self.enrolled_student(plan=self.unlimited)
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(e["id"], 1)

    def test_cancel_enrollment_forfeits_and_voids_invoice(self):
        _, e = self.enrolled_student()
        cancelled = self.svc.cancel_enrollment(e["id"])
        self.assertEqual(cancelled["credits_remaining"], 0)
        self.assertEqual(cancelled["invoice"]["status"], "void")
        self.assertEqual(cancelled["invoice"]["balance_cents"], 0)

    def test_cancel_enrollment_partial_payment_written_off(self):
        _, e = self.enrolled_student()
        self.svc.record_payment(e["invoice_id"], 10000)
        cancelled = self.svc.cancel_enrollment(e["id"])
        self.assertEqual(cancelled["invoice"]["status"],
                         "written_off")
        self.assertEqual(cancelled["invoice"]["balance_cents"], 0)
        self.assertEqual(cancelled["invoice"]["paid_cents"], 10000)

    def test_cancel_enrollment_idempotent(self):
        _, e = self.enrolled_student()
        self.svc.cancel_enrollment(e["id"])
        again = self.svc.cancel_enrollment(e["id"])
        self.assertEqual(again["status"], "cancelled")


class SettingsTests(DanceTestCase):
    def test_default_free_cancel_twelve_hours(self):
        self.assertEqual(self.svc.get_settings()["free_cancel_hours"],
                         "12")

    def test_update_setting(self):
        updated = self.svc.update_settings({"free_cancel_hours": "24"})
        self.assertEqual(updated["free_cancel_hours"], "24")

    def test_open_before_close_enforced(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings({"open_time": "23:00"})

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings({"nope": "1"})


if __name__ == "__main__":
    unittest.main()
