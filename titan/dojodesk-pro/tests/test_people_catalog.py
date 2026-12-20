"""Students, instructors, areas, class types, plans, settings."""
import unittest

from helpers import ConflictError, DojoTestCase, NotFoundError, \
    ValidationError


class TestStudents(DojoTestCase):
    def test_add_student_defaults(self):
        s = self.svc.add_student("New Person")
        self.assertEqual(s["rank"], "white")
        self.assertEqual(s["discipline"], "karate")
        self.assertEqual(s["status"], "active")

    def test_add_student_empty_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("  ")

    def test_add_student_bad_discipline(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", discipline="capoeira")

    def test_add_student_bad_rank(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", rank="pink")

    def test_add_student_bad_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", email="nope")

    def test_add_student_future_dob(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", date_of_birth="2030-01-01")

    def test_minor_requires_guardian(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("Kid", date_of_birth="2018-01-01")

    def test_minor_guardian_name_only_insufficient(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("Kid", date_of_birth="2018-01-01",
                                 guardian_name="Mom")

    def test_minor_with_guardian_phone_ok(self):
        s = self.svc.add_student("Kid", date_of_birth="2018-01-01",
                                 guardian_name="Mom",
                                 guardian_phone="050-1111111")
        self.assertEqual(s["guardian_name"], "Mom")

    def test_minor_with_guardian_email_ok(self):
        s = self.svc.add_student("Kid", date_of_birth="2018-01-01",
                                 guardian_name="Mom",
                                 guardian_email="mom@example.com")
        self.assertEqual(s["guardian_email"], "mom@example.com")

    def test_adult_no_guardian_ok(self):
        s = self.svc.add_student("Adult", date_of_birth="1990-01-01")
        self.assertEqual(s["guardian_name"], "")

    def test_health_flags_round_trip(self):
        s = self.student(health_flags=["asthma", "knee"])
        self.assertEqual(self.svc.get_student(s["id"])["health_flags"],
                         ["asthma", "knee"])

    def test_health_flags_bad_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", health_flags="asthma")

    def test_gear_must_be_bool(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", protective_gear=1)

    def test_waiver_expiry_before_signed(self):
        with self.assertRaises(ValidationError):
            self.svc.add_student("X", waiver_signed_on="2026-06-01",
                                 waiver_expires_on="2026-01-01")

    def test_get_student_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_student(9999)

    def test_get_student_bool_id(self):
        with self.assertRaises(ValidationError):
            self.svc.get_student(True)

    def test_list_students_filter_discipline(self):
        self.student(discipline="judo")
        self.student(discipline="karate")
        self.assertEqual(
            len(self.svc.list_students(discipline="judo")), 1)

    def test_update_student_rank(self):
        s = self.student()
        updated = self.svc.update_student(s["id"], rank="yellow")
        self.assertEqual(updated["rank"], "yellow")

    def test_update_student_gear(self):
        s = self.student(protective_gear=False)
        updated = self.svc.update_student(s["id"], protective_gear=True)
        self.assertTrue(updated["protective_gear"])

    def test_update_student_unknown_field(self):
        s = self.student()
        with self.assertRaises(ValidationError):
            self.svc.update_student(s["id"], password="x")

    def test_update_student_bad_status(self):
        s = self.student()
        with self.assertRaises(ValidationError):
            self.svc.update_student(s["id"], status="banned")

    def test_update_student_no_fields(self):
        s = self.student()
        with self.assertRaises(ValidationError):
            self.svc.update_student(s["id"])


class TestInstructors(DojoTestCase):
    def test_add_instructor_disciplines_sorted(self):
        ins = self.svc.add_instructor("Zed", ["judo", "karate"])
        self.assertEqual(ins["disciplines"], ["judo", "karate"])

    def test_add_instructor_no_disciplines(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("Zed", [])

    def test_add_instructor_bad_discipline(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("Zed", ["fencing"])

    def test_add_instructor_negative_fee(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("Zed", ["judo"],
                                    per_class_fee_cents=-1)

    def test_add_instructor_share_over_100(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("Zed", ["judo"],
                                    revenue_share_bps=10001)

    def test_add_certification(self):
        cert = self.svc.add_certification(
            self.maria["id"], "First Aid", cert_type="first-aid",
            expires_on="2028-01-01")
        self.assertEqual(cert["cert_type"], "first-aid")

    def test_add_certification_bad_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_certification(self.maria["id"], "X",
                                       cert_type="magic")

    def test_add_certification_expiry_before_issue(self):
        with self.assertRaises(ValidationError):
            self.svc.add_certification(
                self.maria["id"], "X", issued_on="2027-01-01",
                expires_on="2026-01-01")

    def test_list_certifications(self):
        certs = self.svc.list_certifications(self.akira["id"])
        self.assertEqual(len(certs), 2)

    def test_get_instructor_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_instructor(4242)


class TestCatalog(DojoTestCase):
    def test_add_area(self):
        area = self.svc.add_area("Cage Area", "cage", capacity=10)
        self.assertEqual(area["surface"], "cage")

    def test_add_area_duplicate_name(self):
        with self.assertRaises(ConflictError):
            self.svc.add_area("Main Tatami", "tatami")

    def test_add_area_bad_surface(self):
        with self.assertRaises(ValidationError):
            self.svc.add_area("Ice Rink", "ice")

    def test_add_area_zero_capacity(self):
        with self.assertRaises(ValidationError):
            self.svc.add_area("Tiny", "mats", capacity=0)

    def test_add_class_type(self):
        ct = self.svc.add_class_type("Boxing Basics", "boxing", 60)
        self.assertEqual(ct["credit_cost"], 1)

    def test_sparring_defaults_min_rank_yellow(self):
        ct = self.svc.add_class_type("MMA Sparring", "mma", 60,
                                     is_sparring=True)
        self.assertEqual(ct["min_rank"], "yellow")

    def test_weapons_defaults_cert(self):
        ct = self.svc.add_class_type("Nunchaku", "karate", 60,
                                     is_weapons=True)
        self.assertEqual(ct["required_certification"], "weapons")

    def test_class_type_duplicate(self):
        with self.assertRaises(ConflictError):
            self.svc.add_class_type("Karate Fundamentals", "karate", 60)

    def test_class_type_bad_duration(self):
        with self.assertRaises(ValidationError):
            self.svc.add_class_type("Blink", "karate", 1)

    def test_class_type_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.add_class_type("Free?", "karate", 60,
                                    price_cents=-5)

    def test_class_type_max_age_below_min(self):
        with self.assertRaises(ValidationError):
            self.svc.add_class_type("Odd", "karate", 60, min_age=10,
                                    max_age=5)

    def test_add_plan_pack(self):
        plan = self.svc.add_plan("5-Pack", kind="pack", credits=5,
                                 price_cents=9000)
        self.assertEqual(plan["credits"], 5)

    def test_pack_needs_credits(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Empty Pack", kind="pack", credits=0)

    def test_plan_bad_kind(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Weird", kind="subscription")

    def test_plan_duplicate(self):
        with self.assertRaises(ConflictError):
            self.svc.add_plan("10-Class Pack", kind="pack", credits=10)


class TestSettings(DojoTestCase):
    def test_defaults_present(self):
        settings = self.svc.get_settings()
        self.assertEqual(settings["cancellation_hours"], "24")
        self.assertEqual(settings["vat_bps"], "0")

    def test_set_vat(self):
        self.svc.set_setting("vat_bps", 1700)
        self.assertEqual(self.svc.get_settings()["vat_bps"], "1700")

    def test_set_vat_string_digits(self):
        self.svc.set_setting("vat_bps", "800")
        self.assertEqual(self.svc.get_settings()["vat_bps"], "800")

    def test_set_vat_out_of_range(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("vat_bps", 20000)

    def test_set_unknown_setting(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("theme", "dark")

    def test_set_business_name(self):
        self.svc.set_setting("business_name", "Tiger Dojo")
        self.assertEqual(self.svc.get_settings()["business_name"],
                         "Tiger Dojo")

    def test_set_bool_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("vat_bps", True)


if __name__ == "__main__":
    unittest.main()
