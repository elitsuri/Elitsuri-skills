"""Domain rules, clients, technicians, stations, services."""
import unittest
from datetime import date, datetime

from helpers import ALL_DAYS, CERT, NailTestCase
from naildesk.domain import (age_on, availability_minutes, bps_of,
                             format_money, overlaps, percent_of,
                             validate_availability, validate_days_off,
                             vat_on, within_availability)
from naildesk.errors import ConflictError, NotFoundError, ValidationError


class DomainMathTests(unittest.TestCase):
    def test_percent_of_rounds_half_up(self):
        self.assertEqual(percent_of(4500, 20), 900)
        self.assertEqual(percent_of(105, 50), 53)

    def test_percent_of_zero(self):
        self.assertEqual(percent_of(0, 50), 0)
        self.assertEqual(percent_of(1000, 0), 0)

    def test_percent_of_rejects_out_of_range(self):
        with self.assertRaises(ValidationError):
            percent_of(1000, 101)

    def test_bps_of(self):
        self.assertEqual(bps_of(10000, 2000), 2000)
        self.assertEqual(bps_of(333, 1800), 60)

    def test_vat_on(self):
        self.assertEqual(vat_on(10000, 1800), 1800)
        self.assertEqual(vat_on(10000, 0), 0)

    def test_age_on_birthday_counts(self):
        self.assertEqual(age_on(date(2010, 2, 3), date(2026, 2, 3)), 16)
        self.assertEqual(age_on(date(2010, 2, 3), date(2026, 2, 2)), 15)

    def test_overlaps_half_open(self):
        a = datetime(2026, 2, 3, 10, 0)
        b = datetime(2026, 2, 3, 11, 0)
        c = datetime(2026, 2, 3, 12, 0)
        self.assertFalse(overlaps(a, b, b, c))
        self.assertTrue(overlaps(a, c, b, c))

    def test_format_money(self):
        self.assertEqual(format_money(12345), "USD 123.45")
        self.assertEqual(format_money(-50), "-USD 0.50")
        self.assertEqual(format_money(0, "EUR"), "EUR 0.00")

    def test_availability_validation(self):
        cleaned = validate_availability({"monday": [["09:00", "12:00"]]})
        self.assertEqual(cleaned, {"monday": [["09:00", "12:00"]]})

    def test_availability_rejects_overlap(self):
        with self.assertRaises(ValidationError):
            validate_availability(
                {"monday": [["09:00", "12:00"], ["11:00", "13:00"]]})

    def test_availability_rejects_bad_day(self):
        with self.assertRaises(ValidationError):
            validate_availability({"funday": [["09:00", "12:00"]]})

    def test_availability_rejects_reversed_window(self):
        with self.assertRaises(ValidationError):
            validate_availability({"monday": [["12:00", "09:00"]]})

    def test_within_availability_empty_is_unrestricted(self):
        self.assertTrue(within_availability(
            {}, datetime(2026, 2, 3, 3, 0), datetime(2026, 2, 3, 4, 0)))

    def test_within_availability_window(self):
        avail = {"tuesday": [["08:00", "21:00"]]}
        self.assertTrue(within_availability(
            avail, datetime(2026, 2, 3, 10, 0),
            datetime(2026, 2, 3, 11, 0)))
        self.assertFalse(within_availability(
            avail, datetime(2026, 2, 3, 20, 30),
            datetime(2026, 2, 3, 21, 30)))

    def test_availability_minutes(self):
        self.assertEqual(availability_minutes(ALL_DAYS, date(2026, 2, 3)),
                         13 * 60)

    def test_validate_days_off_dedupes_and_sorts(self):
        self.assertEqual(
            validate_days_off("2026-03-02,2026-03-01,2026-03-02"),
            "2026-03-01,2026-03-02")

    def test_validate_days_off_rejects_bad_date(self):
        with self.assertRaises(ValidationError):
            validate_days_off("next friday")


class ClientTests(NailTestCase):
    def test_add_client_defaults(self):
        client = self.make_client("Pat")
        self.assertEqual(client["active"], 1)
        self.assertTrue(client["consent_expires_on"])

    def test_consent_expiry_computed(self):
        client = self.make_client(consent_signed_on="2026-01-15")
        self.assertEqual(client["consent_expires_on"], "2027-01-15")

    def test_client_requires_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("  ")

    def test_client_bad_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("Pat", email="not-an-email")

    def test_client_future_dob_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_client(date_of_birth="2027-01-01")

    def test_client_unknown_allergy_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_client(allergies="peanuts")

    def test_client_unknown_medical_flag_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_client(medical_flags="tired")

    def test_client_preferred_shape_validated(self):
        with self.assertRaises(ValidationError):
            self.make_client(preferred_shape="triangle")
        client = self.make_client(preferred_shape="coffin",
                                  preferred_colors="nudes")
        self.assertEqual(client["preferred_shape"], "coffin")

    def test_client_preferred_technician_must_exist(self):
        with self.assertRaises(NotFoundError):
            self.make_client(preferred_technician_id=9999)
        client = self.make_client(preferred_technician_id=self.mia["id"])
        self.assertEqual(client["preferred_technician_id"], self.mia["id"])

    def test_update_client(self):
        updated = self.svc.update_client(self.client["id"],
                                         phone="555-0100",
                                         allergies="hema")
        self.assertEqual(updated["phone"], "555-0100")
        self.assertEqual(updated["allergies"], "hema")

    def test_update_client_rejects_unknown_field(self):
        with self.assertRaises(ValidationError):
            self.svc.update_client(self.client["id"], salary=5)

    def test_update_missing_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.update_client(9999, phone="x")

    def test_sign_consent_renews(self):
        client = self.make_client(consent_signed_on="")
        self.assertFalse(self.svc.consent_valid(client))
        renewed = self.svc.sign_consent(client["id"], "2026-02-02")
        self.assertEqual(renewed["consent_expires_on"], "2027-02-02")
        self.assertTrue(self.svc.consent_valid(renewed))

    def test_sign_consent_future_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sign_consent(self.client["id"], "2026-03-01")

    def test_consent_valid_through_expiry_date(self):
        client = self.make_client(consent_signed_on="2025-02-03")
        self.assertTrue(self.svc.consent_valid(client, date(2026, 2, 3)))
        self.assertFalse(self.svc.consent_valid(client, date(2026, 2, 4)))

    def test_client_age(self):
        self.assertEqual(self.svc.client_age(self.client), 29)
        no_dob = self.make_client(date_of_birth="")
        self.assertIsNone(self.svc.client_age(no_dob))

    def test_inactive_client_blocked(self):
        self.svc.update_client(self.client["id"], active=False)
        client = self.svc.store.get("clients", self.client["id"])
        with self.assertRaises(ValidationError):
            self.svc.check_client_eligible(client, self.gel)


class SafetyGateTests(NailTestCase):
    def test_hema_allergy_blocks_gel(self):
        client = self.make_client(allergies="hema")
        with self.assertRaises(ValidationError):
            self.book(client=client)

    def test_acrylate_allergy_blocks_acrylic_and_fill(self):
        client = self.make_client(allergies="acrylate")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.acrylic)
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.fill)

    def test_acetone_allergy_blocks_removal(self):
        client = self.make_client(allergies="acetone")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.removal)

    def test_allergy_does_not_block_plain_manicure(self):
        client = self.make_client(allergies="hema,acrylate")
        appt = self.book(client=client, service=self.manicure)
        self.assertEqual(appt["status"], "scheduled")

    def test_fungal_infection_refused(self):
        client = self.make_client(medical_flags="fungal-infection")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.pedicure)
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.manicure)

    def test_open_wounds_refused(self):
        client = self.make_client(medical_flags="open-wounds")
        with self.assertRaises(ValidationError):
            self.book(client=client)

    def test_refusal_flags_allow_consultation(self):
        client = self.make_client(medical_flags="fungal-infection",
                                  consent_signed_on="")
        appt = self.book(client=client, service=self.consult)
        self.assertEqual(appt["status"], "scheduled")

    def test_diabetes_pedicure_needs_clearance(self):
        client = self.make_client(medical_flags="diabetes")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.pedicure)

    def test_diabetes_pedicure_with_clearance_ok(self):
        client = self.make_client(medical_flags="diabetes",
                                  medical_clearance=True)
        appt = self.book(client=client, service=self.pedicure)
        self.assertEqual(appt["status"], "scheduled")

    def test_neuropathy_pedicure_needs_clearance(self):
        client = self.make_client(medical_flags="neuropathy")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.pedicure)

    def test_diabetes_manicure_not_gated(self):
        client = self.make_client(medical_flags="diabetes")
        appt = self.book(client=client, service=self.manicure)
        self.assertEqual(appt["status"], "scheduled")

    def test_minor_acrylic_needs_guardian_consent(self):
        minor = self.make_client(date_of_birth="2012-06-01")  # 13
        with self.assertRaises(ValidationError):
            self.book(client=minor, service=self.acrylic)

    def test_minor_acrylic_with_guardian_consent_ok(self):
        minor = self.make_client(date_of_birth="2012-06-01",
                                 guardian_name="Parent",
                                 guardian_consent=True)
        appt = self.book(client=minor, service=self.acrylic)
        self.assertEqual(appt["status"], "scheduled")

    def test_minor_gel_needs_guardian_consent(self):
        minor = self.make_client(date_of_birth="2011-06-01")  # 14
        with self.assertRaises(ValidationError):
            self.book(client=minor, service=self.gel)

    def test_under_chemical_floor_blocked_even_with_guardian(self):
        child = self.make_client(date_of_birth="2016-06-01",  # 9
                                 guardian_name="Parent",
                                 guardian_consent=True)
        with self.assertRaises(ValidationError):
            self.book(client=child, service=self.gel)

    def test_minor_plain_manicure_ok(self):
        minor = self.make_client(date_of_birth="2012-06-01")
        appt = self.book(client=minor, service=self.manicure)
        self.assertEqual(appt["status"], "scheduled")

    def test_sixteen_year_old_acrylic_ok_without_guardian(self):
        teen = self.make_client(date_of_birth="2010-02-03")  # turns 16
        appt = self.book(client=teen, service=self.acrylic,
                         starts="2026-02-03 10:00")
        self.assertEqual(appt["status"], "scheduled")

    def test_chemical_service_requires_dob(self):
        client = self.make_client(date_of_birth="")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.gel)

    def test_expired_consent_blocks(self):
        client = self.make_client(consent_signed_on="2024-01-01")
        with self.assertRaises(ValidationError):
            self.book(client=client)

    def test_missing_consent_blocks(self):
        client = self.make_client(consent_signed_on="")
        with self.assertRaises(ValidationError):
            self.book(client=client, service=self.manicure)


class TechnicianTests(NailTestCase):
    def test_add_technician_defaults(self):
        tech = self.svc.add_technician("New Tech", skills="gel", **CERT)
        self.assertEqual(tech["active"], 1)

    def test_unknown_skill_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_technician("X", skills="massage")

    def test_commission_bps_range(self):
        with self.assertRaises(ValidationError):
            self.svc.add_technician("X", commission_bps=10001)

    def test_skill_mismatch_blocks_booking(self):
        # Lena has no acrylic skill.
        with self.assertRaises(ValidationError):
            self.book(technician=self.lena, service=self.acrylic)

    def test_expired_license_blocks_booking(self):
        tech = self.svc.add_technician(
            "Expired", skills="gel", availability=ALL_DAYS,
            license_expires_on="2026-01-01",
            hygiene_cert_expires_on="2027-06-01")
        with self.assertRaises(ValidationError):
            self.book(technician=tech)

    def test_expired_hygiene_blocks_booking(self):
        tech = self.svc.add_technician(
            "Expired", skills="gel", availability=ALL_DAYS,
            license_expires_on="2027-06-01",
            hygiene_cert_expires_on="2026-01-01")
        with self.assertRaises(ValidationError):
            self.book(technician=tech)

    def test_cert_valid_through_expiry_date(self):
        tech = self.svc.add_technician(
            "Edge", skills="gel", availability=ALL_DAYS,
            license_expires_on="2026-02-03",
            hygiene_cert_expires_on="2026-02-03")
        appt = self.book(technician=tech, starts="2026-02-03 10:00")
        self.assertEqual(appt["status"], "scheduled")

    def test_day_off_blocks_booking(self):
        tech = self.svc.add_technician(
            "Off", skills="gel", availability=ALL_DAYS,
            days_off="2026-02-03", **CERT)
        with self.assertRaises(ValidationError):
            self.book(technician=tech)

    def test_outside_working_hours_blocks(self):
        with self.assertRaises(ValidationError):
            self.book(starts="2026-02-03 20:30")  # gel ends 21:40

    def test_update_technician(self):
        updated = self.svc.update_technician(self.mia["id"],
                                             commission_bps=2500)
        self.assertEqual(updated["commission_bps"], 2500)

    def test_certification_status(self):
        status = self.svc.technician_certification_status(self.mia)
        self.assertTrue(status["valid"])


class StationTests(NailTestCase):
    def test_duplicate_station_name_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.add_station("Table 1", "manicure-table")

    def test_bad_station_type_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_station("X", "sauna")

    def test_wrong_station_type_blocks(self):
        with self.assertRaises(ValidationError):
            self.book(service=self.pedicure, station=self.table)

    def test_missing_station_blocks(self):
        with self.assertRaises(ValidationError):
            self.svc.book_appointment(
                self.client["id"], self.mia["id"], self.gel["id"],
                "2026-02-03 10:00")

    def test_sterilization_overdue_blocks_booking(self):
        station = self.svc.add_station("Table 9", "manicure-table")
        with self.assertRaises(ValidationError):
            self.book(station=station)

    def test_failed_autoclave_blocks(self):
        self.svc.log_sterilization(self.table["id"], result="fail",
                                   performed_on="2026-02-02")
        with self.assertRaises(ValidationError):
            self.book()

    def test_chemical_log_does_not_satisfy_sterilization(self):
        station = self.svc.add_station("Table 8", "manicure-table")
        self.svc.log_sterilization(station["id"], method="chemical",
                                   performed_on="2026-02-02")
        with self.assertRaises(ValidationError):
            self.book(station=station)

    def test_future_sterilization_log_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_sterilization(self.table["id"],
                                       performed_on="2026-02-03")

    def test_lamp_hours_exhausted_blocks_gel(self):
        self.svc.update_station(self.table["id"], lamp_bulb_hours=1000,
                                lamp_bulb_max_hours=1000)
        with self.assertRaises(ValidationError):
            self.book(service=self.gel)

    def test_lamp_exhausted_allows_plain_manicure(self):
        self.svc.update_station(self.table["id"], lamp_bulb_hours=1000,
                                lamp_bulb_max_hours=1000)
        appt = self.book(service=self.manicure)
        self.assertEqual(appt["status"], "scheduled")

    def test_lamp_bulb_maintenance_resets_hours(self):
        self.svc.update_station(self.table["id"], lamp_bulb_hours=1000)
        self.svc.log_maintenance(self.table["id"], kind="lamp-bulb")
        station = self.svc.store.get("stations", self.table["id"])
        self.assertEqual(station["lamp_bulb_hours"], 0)
        appt = self.book(service=self.gel)
        self.assertEqual(appt["status"], "scheduled")

    def test_record_lamp_hours(self):
        updated = self.svc.record_lamp_hours(self.table["id"], 25)
        self.assertEqual(updated["lamp_bulb_hours"], 25)

    def test_maintenance_overdue_blocks(self):
        self.svc.update_station(self.table["id"],
                                maintenance_due_on="2026-02-01")
        with self.assertRaises(ValidationError):
            self.book(service=self.manicure)

    def test_filter_overdue_blocks(self):
        self.svc.update_station(self.table["id"],
                                filter_due_on="2026-02-01")
        with self.assertRaises(ValidationError):
            self.book(service=self.manicure)

    def test_filter_maintenance_sets_next_due(self):
        self.svc.log_maintenance(self.table["id"],
                                 kind="ventilation-filter")
        station = self.svc.store.get("stations", self.table["id"])
        self.assertEqual(station["filter_due_on"], "2026-05-03")

    def test_station_compliance_report(self):
        status = self.svc.station_compliance(self.table)
        self.assertTrue(status["usable"])
        self.assertTrue(status["sterilization_ok"])

    def test_maintenance_clears_overdue(self):
        self.svc.update_station(self.table["id"],
                                maintenance_due_on="2026-02-01")
        self.svc.log_maintenance(self.table["id"], kind="general",
                                 next_due_on="2026-08-01")
        appt = self.book(service=self.manicure)
        self.assertEqual(appt["status"], "scheduled")


class ServiceCatalogTests(NailTestCase):
    def test_defaults_from_kind(self):
        self.assertEqual(self.gel["required_skill"], "gel")
        self.assertEqual(self.gel["station_type"], "manicure-table")
        self.assertIn("hema", self.gel["chemicals"])
        self.assertEqual(self.pedicure["station_type"], "pedicure-chair")

    def test_fill_cycle_default(self):
        fill = self.svc.add_service("Fill 3wk", "fill-in",
                                    duration_minutes=60, price_cents=5000)
        self.assertEqual(fill["fill_cycle_weeks"], 2)

    def test_duplicate_service_name_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.add_service("Gel Polish", "gel-polish")

    def test_bad_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Massage", "massage")

    def test_duration_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Tiny", "manicure", duration_minutes=2)

    def test_deposit_due_default_percent(self):
        self.assertEqual(self.svc.deposit_due_cents(self.gel), 900)

    def test_deposit_due_service_override(self):
        service = self.svc.add_service(
            "Premium Set", "acrylic-full-set", duration_minutes=120,
            price_cents=10000, deposit_percent=50)
        self.assertEqual(self.svc.deposit_due_cents(service), 5000)

    def test_deposit_not_required(self):
        self.assertEqual(self.svc.deposit_due_cents(self.consult), 0)

    def test_update_service_price(self):
        updated = self.svc.update_service(self.gel["id"], price_cents=5000)
        self.assertEqual(updated["price_cents"], 5000)

    def test_inactive_service_cannot_book(self):
        self.svc.update_service(self.gel["id"], active=False)
        with self.assertRaises(ValidationError):
            self.book()


class SettingsTests(NailTestCase):
    def test_default_settings(self):
        settings = self.svc.get_settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["minor_enhancement_age"], "16")

    def test_set_setting_int(self):
        self.svc.set_setting("vat_bps", "1800")
        self.assertEqual(self.svc.setting_int("vat_bps"), 1800)

    def test_set_setting_out_of_range(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("vat_bps", "10001")

    def test_set_unknown_setting(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("nope", "1")

    def test_set_text_setting(self):
        self.svc.set_setting("business_name", "Glow Nails")
        self.assertEqual(self.svc.get_settings()["business_name"],
                         "Glow Nails")


if __name__ == "__main__":
    unittest.main()
