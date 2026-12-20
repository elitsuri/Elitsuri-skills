"""Domain validation, clients, barbers, chairs, services, consent."""
from datetime import timedelta

from helpers import ALL_DAYS, NOW, BarberTestCase, ConflictError, \
    NotFoundError, ValidationError
from barberdesk.domain import (age_on, bps_of, money_str, parse_datetime,
                               percent_of, validate_working_hours,
                               within_working_hours)


class TestDomainMath(BarberTestCase):
    def test_percent_half_up(self):
        self.assertEqual(percent_of(105, 50), 53)

    def test_percent_zero(self):
        self.assertEqual(percent_of(1000, 0), 0)

    def test_percent_full(self):
        self.assertEqual(percent_of(1234, 100), 1234)

    def test_bps_half_up(self):
        self.assertEqual(bps_of(10000, 4500), 4500)
        self.assertEqual(bps_of(333, 1000), 33)

    def test_money_str(self):
        self.assertEqual(money_str(12345), "USD 123.45")
        self.assertEqual(money_str(-50, "EUR"), "-EUR 0.50")
        self.assertEqual(money_str(5), "USD 0.05")

    def test_age_on_birthday(self):
        from datetime import date
        self.assertEqual(age_on(date(2010, 2, 2), date(2026, 2, 2)), 16)
        self.assertEqual(age_on(date(2010, 2, 3), date(2026, 2, 2)), 15)
        self.assertIsNone(age_on(None, date(2026, 2, 2)))

    def test_parse_naive_gets_utc(self):
        parsed = parse_datetime("2026-02-03 10:00")
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(parsed.hour, 10)

    def test_parse_z_suffix(self):
        self.assertEqual(parse_datetime("2026-02-03T10:00:00Z").hour, 10)

    def test_parse_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            parse_datetime("next tuesday-ish")

    def test_working_hours_overlap_rejected(self):
        with self.assertRaises(ValidationError):
            validate_working_hours({"monday": [["09:00", "12:00"],
                                               ["11:00", "13:00"]]})

    def test_working_hours_bad_day(self):
        with self.assertRaises(ValidationError):
            validate_working_hours({"funday": [["09:00", "12:00"]]})

    def test_working_hours_inverted(self):
        with self.assertRaises(ValidationError):
            validate_working_hours({"monday": [["12:00", "09:00"]]})

    def test_within_hours_empty_schedule_allows(self):
        starts = NOW
        self.assertTrue(within_working_hours(
            {}, starts, starts + timedelta(hours=1)))

    def test_within_hours_closed_day_blocks(self):
        hours = {"tuesday": [["09:00", "17:00"]]}  # NOW is Monday
        self.assertFalse(within_working_hours(
            hours, NOW, NOW + timedelta(hours=1)))


class TestSettings(BarberTestCase):
    def test_defaults_present(self):
        settings = self.svc.get_settings()
        self.assertEqual(settings["sanitation_max_hours"], "24")
        self.assertEqual(settings["currency"], "USD")

    def test_set_int_setting(self):
        self.svc.set_setting("vat_bps", 2000)
        self.assertEqual(self.svc.setting_int("vat_bps"), 2000)

    def test_set_int_setting_from_string(self):
        self.svc.set_setting("vat_bps", "1500")
        self.assertEqual(self.svc.setting_int("vat_bps"), 1500)

    def test_setting_out_of_range(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("vat_bps", 10001)

    def test_setting_unknown(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("nonsense", 1)

    def test_setting_bool_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("vat_bps", True)

    def test_set_business_name(self):
        self.svc.set_setting("business_name", "Sharp Edge")
        self.assertEqual(self.svc.get_settings()["business_name"],
                         "Sharp Edge")


class TestClients(BarberTestCase):
    def test_add_client_defaults(self):
        client = self.make_client("Alex")
        self.assertEqual(client["no_show_count"], 0)
        self.assertTrue(client["active"])

    def test_client_name_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("  ")

    def test_client_bad_email(self):
        with self.assertRaises(ValidationError):
            self.make_client(email="not-an-email")

    def test_client_future_dob(self):
        with self.assertRaises(ValidationError):
            self.make_client(date_of_birth="2999-01-01")

    def test_minor_by_dob_needs_guardian(self):
        with self.assertRaises(ValidationError):
            self.make_client(date_of_birth="2015-06-15")

    def test_minor_with_guardian_ok(self):
        kid = self.make_client(date_of_birth="2015-06-15",
                               guardian_name="Pat", guardian_phone="555")
        self.assertEqual(kid["is_minor"], 1)

    def test_minor_flag_needs_guardian(self):
        with self.assertRaises(ValidationError):
            self.make_client(is_minor=True)

    def test_sixteen_year_old_not_minor(self):
        teen = self.make_client(date_of_birth="2010-02-02")
        self.assertEqual(teen["is_minor"], 0)

    def test_consent_expiry_computed(self):
        client = self.make_client(consent_signed_on="2026-01-01")
        self.assertEqual(client["consent_expires_on"], "2027-01-01")

    def test_sign_consent(self):
        client = self.make_client(consent_signed_on="")
        signed = self.svc.sign_consent(client["id"])
        self.assertEqual(signed["consent_signed_on"], "2026-02-02")
        self.assertTrue(self.svc.consent_valid(signed))

    def test_sign_consent_future_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sign_consent(self.client["id"], "2027-01-01")

    def test_consent_expired_invalid(self):
        client = self.make_client(consent_signed_on="2024-01-01")
        self.assertFalse(self.svc.consent_valid(client))

    def test_update_client(self):
        updated = self.svc.update_client(self.client["id"],
                                         style_notes="Buzz cut")
        self.assertEqual(updated["style_notes"], "Buzz cut")

    def test_update_client_unknown_field(self):
        with self.assertRaises(ValidationError):
            self.svc.update_client(self.client["id"], shoe_size=9)

    def test_update_client_to_minor_needs_guardian(self):
        with self.assertRaises(ValidationError):
            self.svc.update_client(self.client["id"],
                                   date_of_birth="2016-01-01")

    def test_preferred_barber_must_exist(self):
        with self.assertRaises(NotFoundError):
            self.make_client(preferred_barber_id=9999)

    def test_preferred_barber_stored(self):
        client = self.make_client(preferred_barber_id=self.diego["id"])
        self.assertEqual(client["preferred_barber_id"], self.diego["id"])

    def test_client_age(self):
        self.assertEqual(self.svc.client_age(self.client), 33)

    def test_no_show_flag_threshold(self):
        self.assertFalse(self.svc.client_flagged_no_show(self.client))
        flagged = dict(self.client, no_show_count=3)
        self.assertTrue(self.svc.client_flagged_no_show(flagged))


class TestPatchTests(BarberTestCase):
    def test_missing_patch_test(self):
        status = self.svc.patch_test_status(self.client["id"], "ppd-dye")
        self.assertEqual(status["status"], "missing")
        self.assertFalse(status["valid"])

    def test_passed_patch_test_valid(self):
        self.svc.add_patch_test(self.client["id"], "PPD-Dye",
                                result="pass")
        status = self.svc.patch_test_status(self.client["id"], "ppd-dye")
        self.assertTrue(status["valid"])

    def test_failed_patch_test_invalid(self):
        self.svc.add_patch_test(self.client["id"], "ppd-dye",
                                result="fail")
        self.assertEqual(
            self.svc.patch_test_status(self.client["id"],
                                       "ppd-dye")["status"], "failed")

    def test_expired_patch_test_invalid(self):
        self.svc.add_patch_test(self.client["id"], "ppd-dye",
                                tested_on="2025-01-01", result="pass")
        self.assertEqual(
            self.svc.patch_test_status(self.client["id"],
                                       "ppd-dye")["status"], "expired")

    def test_latest_patch_test_wins(self):
        self.svc.add_patch_test(self.client["id"], "ppd-dye",
                                tested_on="2026-01-01", result="fail")
        self.svc.add_patch_test(self.client["id"], "ppd-dye",
                                tested_on="2026-02-01", result="pass")
        self.assertTrue(
            self.svc.patch_test_status(self.client["id"],
                                       "ppd-dye")["valid"])

    def test_patch_test_bad_result(self):
        with self.assertRaises(ValidationError):
            self.svc.add_patch_test(self.client["id"], "ppd-dye",
                                    result="maybe")

    def test_patch_test_future_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_patch_test(self.client["id"], "ppd-dye",
                                    tested_on="2027-01-01", result="pass")


class TestBarbers(BarberTestCase):
    def test_add_barber_specialties_normalized(self):
        barber = self.svc.add_barber("New", specialties="Fades, beard",
                                     license_expires_on="2027-01-01")
        self.assertEqual(barber["specialties"], "beard,fades")

    def test_unknown_specialty_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_barber("New", specialties="juggling")

    def test_commission_range(self):
        with self.assertRaises(ValidationError):
            self.svc.add_barber("New", commission_bps=10001)

    def test_negative_hourly_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_barber("New", hourly_base_cents=-1)

    def test_update_barber_license(self):
        updated = self.svc.update_barber(
            self.marcus["id"], license_expires_on="2028-01-01")
        self.assertEqual(updated["license_expires_on"], "2028-01-01")

    def test_time_off_recorded(self):
        off = self.svc.add_time_off(self.marcus["id"], "2026-02-10",
                                    "2026-02-12", "vacation")
        self.assertEqual(off["reason"], "vacation")
        days = self.svc.barber_days_off(self.marcus["id"])
        self.assertEqual(len(days), 3)

    def test_time_off_inverted_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_time_off(self.marcus["id"], "2026-02-12",
                                  "2026-02-10")

    def test_time_off_clashing_appointment(self):
        self.book(starts="2026-02-10T10:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.add_time_off(self.marcus["id"], "2026-02-10",
                                  "2026-02-10")


class TestChairsSanitation(BarberTestCase):
    def test_chair_types(self):
        with self.assertRaises(ValidationError):
            self.svc.add_chair("Bad", "throne")

    def test_duplicate_chair_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_chair("Chair 1", "standard")

    def test_sanitation_fresh(self):
        state = self.svc.chair_sanitation(self.chair["id"])
        self.assertTrue(state["fresh"])
        self.assertEqual(state["age_hours"], 0.0)

    def test_sanitation_overdue_after_24h(self):
        later = NOW + timedelta(hours=25)
        state = self.svc.chair_sanitation(self.chair["id"], later)
        self.assertTrue(state["overdue"])

    def test_sanitation_never_logged(self):
        chair = self.svc.add_chair("New Chair", "standard")
        state = self.svc.chair_sanitation(chair["id"])
        self.assertFalse(state["fresh"])
        self.assertEqual(state["last_at"], "")

    def test_sanitation_future_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_sanitation(
                self.chair["id"],
                performed_at=(NOW + timedelta(days=1)).isoformat())

    def test_sanitation_bad_method(self):
        with self.assertRaises(ValidationError):
            self.svc.log_sanitation(self.chair["id"], method="magic")

    def test_out_of_service_flag(self):
        updated = self.svc.update_chair(self.chair["id"],
                                        out_of_service=True)
        self.assertEqual(updated["out_of_service"], 1)

    def test_list_chairs_includes_sanitation(self):
        chairs = self.svc.list_chairs()
        self.assertIn("sanitation", chairs[0])


class TestServicesCatalog(BarberTestCase):
    def test_color_category_forces_chemical(self):
        service = self.svc.add_service("Tint", "color",
                                       duration_minutes=60,
                                       price_cents=5000)
        self.assertEqual(service["chemical"], 1)
        self.assertEqual(service["chemical_type"], "chemical")

    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X", "massage")

    def test_duration_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X", "cut", duration_minutes=2)

    def test_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X", "cut", price_cents=-5)

    def test_duplicate_service_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Skin Fade", "cut")

    def test_deposit_long_service(self):
        long_service = self.svc.add_service(
            "Full Restyle", "package", duration_minutes=120,
            price_cents=10000)
        self.assertEqual(self.svc.deposit_due_cents(long_service), 3000)

    def test_deposit_short_service_none(self):
        self.assertEqual(self.svc.deposit_due_cents(self.fade), 0)

    def test_deposit_chemical(self):
        self.assertEqual(self.svc.deposit_due_cents(self.color), 2700)

    def test_deposit_explicit_percent(self):
        service = self.svc.add_service("Premium", "cut",
                                       duration_minutes=30,
                                       price_cents=10000,
                                       deposit_percent=50)
        self.assertEqual(self.svc.deposit_due_cents(service), 5000)

    def test_deposit_flagged_client_full(self):
        flagged = dict(self.client, no_show_count=5)
        self.assertEqual(
            self.svc.deposit_due_cents(self.fade, flagged), 3500)

    def test_update_service_price(self):
        updated = self.svc.update_service(self.fade["id"],
                                          price_cents=3800)
        self.assertEqual(updated["price_cents"], 3800)
