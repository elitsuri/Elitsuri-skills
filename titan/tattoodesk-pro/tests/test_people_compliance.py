"""Clients, artists, stations, services, consent, patch tests, compliance."""
import unittest

from helpers import CERT, TattooTestCase
from tattoodesk.errors import ConflictError, NotFoundError, ValidationError


class ClientTests(TattooTestCase):
    def test_add_client_defaults(self):
        c = self.svc.add_client("New Person")
        self.assertEqual(c["active"], 1); self.assertEqual(c["medical_flags"], "")
    def test_name_required(self):
        with self.assertRaises(ValidationError): self.svc.add_client("  ")
    def test_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("X", email="not-an-email")
    def test_future_dob_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("X", date_of_birth="2030-01-01")
    def test_bad_medical_flag_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("X", medical_flags="bogus-flag")
    def test_medical_flags_stored(self):
        c = self.make_client(medical_flags="keloid,diabetes")
        self.assertEqual(c["medical_flags"], "keloid,diabetes")
    def test_consent_expiry_computed(self):
        c = self.make_client(consent_signed_on="2026-01-15")
        self.assertEqual(c["consent_expires_on"], "2027-01-15")
    def test_future_consent_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_client(consent_signed_on="2027-01-01")
    def test_age_calculation(self):
        self.assertEqual(self.svc.client_age(self.client), 29)
    def test_age_unknown_without_dob(self):
        c = self.svc.add_client("No Dob")
        self.assertIsNone(self.svc.client_age(c))
    def test_consent_valid(self): self.assertTrue(self.svc.consent_valid(self.client))
    def test_consent_missing_invalid(self):
        c = self.make_client(consent_signed_on="")
        self.assertFalse(self.svc.consent_valid(c))
    def test_consent_expired_invalid(self):
        c = self.make_client(consent_signed_on="2024-01-01")
        self.assertFalse(self.svc.consent_valid(c))
    def test_sign_consent_renews(self):
        c = self.make_client(consent_signed_on="2024-01-01")
        renewed = self.svc.sign_consent(c["id"])
        self.assertTrue(self.svc.consent_valid(renewed))
    def test_sign_consent_unknown_client(self):
        with self.assertRaises(NotFoundError): self.svc.sign_consent(9999)
    def test_update_client_email(self):
        updated = self.svc.update_client(self.client["id"], email="new@example.com")
        self.assertEqual(updated["email"], "new@example.com")
    def test_update_client_unknown_field(self):
        # date_of_birth became updatable (review M7); created_at is not.
        with self.assertRaises(ValidationError):
            self.svc.update_client(self.client["id"], created_at="2000-01-01")
    def test_deactivate_client(self):
        updated = self.svc.update_client(self.client["id"], active=False)
        self.assertEqual(updated["active"], 0)


class EligibilityTests(TattooTestCase):
    def test_minor_blocked_by_default(self):
        minor = self.make_client(date_of_birth="2010-06-01")  # 15
        with self.assertRaises(ValidationError): self.book(client=minor)
    def test_exactly_18_allowed(self):
        adult = self.make_client(date_of_birth="2008-02-03")
        appt = self.book(client=adult, starts="2026-02-03 10:00")
        self.assertEqual(appt["status"], "scheduled")
    def test_day_before_18_blocked(self):
        almost = self.make_client(date_of_birth="2008-02-04")
        with self.assertRaises(ValidationError):
            self.book(client=almost, starts="2026-02-03 10:00")
    def test_minor_with_guardian_policy_on(self):
        self.svc.set_setting("allow_minor_with_guardian", "1")
        minor = self.make_client(date_of_birth="2009-06-01",
                                 guardian_name="Pat Parent",
                                 guardian_consent=True)
        appt = self.book(client=minor)
        self.assertEqual(appt["status"], "scheduled")
    def test_minor_guardian_policy_on_but_no_consent(self):
        self.svc.set_setting("allow_minor_with_guardian", "1")
        minor = self.make_client(date_of_birth="2009-06-01",
                                 guardian_name="Pat Parent")
        with self.assertRaises(ValidationError): self.book(client=minor)
    def test_minor_guardian_consent_but_policy_off(self):
        minor = self.make_client(date_of_birth="2009-06-01",
                                 guardian_name="Pat Parent",
                                 guardian_consent=True)
        with self.assertRaises(ValidationError): self.book(client=minor)
    def test_minor_can_have_consultation(self):
        minor = self.make_client(date_of_birth="2012-06-01", id_verified=False,
                                 consent_signed_on="")
        appt = self.book(client=minor, service=self.consult, station=None)
        self.assertEqual(appt["status"], "scheduled")
    def test_no_dob_blocked_for_tattoo(self):
        c = self.make_client(date_of_birth="")
        with self.assertRaises(ValidationError): self.book(client=c)
    def test_unverified_id_blocked(self):
        c = self.make_client(id_verified=False)
        with self.assertRaises(ValidationError): self.book(client=c)
    def test_no_consent_blocked(self):
        c = self.make_client(consent_signed_on="")
        with self.assertRaises(ValidationError): self.book(client=c)
    def test_expired_consent_blocked(self):
        c = self.make_client(consent_signed_on="2024-06-01")
        with self.assertRaises(ValidationError): self.book(client=c)
    def test_blocking_flag_pregnancy(self):
        c = self.make_client(medical_flags="pregnancy")
        with self.assertRaises(ValidationError): self.book(client=c)
    def test_blocking_flag_isotretinoin(self):
        c = self.make_client(medical_flags="isotretinoin")
        with self.assertRaises(ValidationError): self.book(client=c)
    def test_non_blocking_flag_allowed(self):
        c = self.make_client(medical_flags="keloid,diabetes")
        self.assertEqual(self.book(client=c)["status"], "scheduled")
    def test_blocking_flag_consultation_allowed(self):
        c = self.make_client(medical_flags="pregnancy")
        appt = self.book(client=c, service=self.consult, station=None)
        self.assertEqual(appt["status"], "scheduled")
    def test_inactive_client_blocked(self):
        self.svc.update_client(self.client["id"], active=False)
        with self.assertRaises(ValidationError): self.book()


class PatchTestTests(TattooTestCase):
    def test_missing_status(self):
        self.assertEqual(self.svc.patch_test_status(self.client["id"], "red ink"),
                         "missing")
    def test_pending_status(self):
        self.svc.add_patch_test(self.client["id"], "red ink")
        self.assertEqual(self.svc.patch_test_status(self.client["id"], "red ink"),
                         "pending")
    def test_negative_status(self):
        self.svc.add_patch_test(self.client["id"], "red ink", result="negative")
        self.assertEqual(self.svc.patch_test_status(self.client["id"], "red ink"),
                         "negative")
    def test_positive_status(self):
        self.svc.add_patch_test(self.client["id"], "red ink", result="positive")
        self.assertEqual(self.svc.patch_test_status(self.client["id"], "red ink"),
                         "positive")
    def test_expired_status(self):
        self.svc.add_patch_test(self.client["id"], "red ink", result="negative",
                                tested_on="2024-01-01", valid_days=30)
        self.assertEqual(self.svc.patch_test_status(self.client["id"], "red ink"),
                         "expired")
    def test_latest_result_wins(self):
        self.svc.add_patch_test(self.client["id"], "red ink", result="positive",
                                tested_on="2025-01-01")
        self.svc.add_patch_test(self.client["id"], "red ink", result="negative",
                                tested_on="2026-01-01")
        self.assertEqual(self.svc.patch_test_status(self.client["id"], "red ink"),
                         "negative")
    def test_bad_result_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_patch_test(self.client["id"], "x", result="maybe")
    def test_future_patch_test_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_patch_test(self.client["id"], "x", tested_on="2027-01-01")


class ArtistTests(TattooTestCase):
    def test_add_artist(self):
        a = self.svc.add_artist("New Artist", specialties="tribal", **CERT)
        self.assertEqual(a["specialties"], "tribal")
    def test_bad_role_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_artist("X", role="manager")
    def test_bad_specialty_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_artist("X", specialties="scribble")
    def test_bad_piercing_type_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_artist("X", role="piercer", piercing_types="elbow")
    def test_commission_range(self):
        with self.assertRaises(ValidationError):
            self.svc.add_artist("X", commission_bps=10001)
    def test_cert_status_valid(self):
        status = self.svc.artist_certification_status(self.maya)
        self.assertEqual(status, {"license": "valid", "bloodborne": "valid",
                                  "first_aid": "valid"})
    def test_cert_status_missing(self):
        a = self.svc.add_artist("No Certs")
        self.assertEqual(self.svc.artist_certification_status(a)["license"],
                         "missing")
    def test_cert_status_expired(self):
        a = self.svc.add_artist("Old Certs", license_expires_on="2025-01-01",
                                bloodborne_expires_on="2027-01-01")
        self.assertEqual(self.svc.artist_certification_status(a)["license"],
                         "expired")
    def test_expired_license_blocks_booking(self):
        a = self.svc.add_artist("Expired", specialties="traditional",
                                license_expires_on="2025-01-01",
                                bloodborne_expires_on="2027-01-01")
        with self.assertRaises(ValidationError): self.book(artist=a)
    def test_missing_bloodborne_blocks_booking(self):
        a = self.svc.add_artist("No BB", specialties="traditional",
                                license_expires_on="2027-01-01")
        with self.assertRaises(ValidationError): self.book(artist=a)
    def test_expired_first_aid_does_not_block(self):
        a = self.svc.add_artist("FA Old", specialties="traditional",
                                license_expires_on="2027-01-01",
                                bloodborne_expires_on="2027-01-01",
                                first_aid_expires_on="2025-01-01")
        self.assertEqual(self.book(artist=a)["status"], "scheduled")
    def test_piercer_cannot_tattoo(self):
        with self.assertRaises(ValidationError): self.book(artist=self.nora)
    def test_artist_cannot_pierce(self):
        with self.assertRaises(ValidationError):
            self.book(artist=self.leo, service=self.piercing)
    def test_style_mismatch_blocked(self):
        svc = self.svc.add_service("Realism Piece", "tattoo_flat",
                                   price_cents=20000, style="realism")
        with self.assertRaises(ValidationError): self.book(service=svc)
    def test_style_match_allowed(self):
        svc = self.svc.add_service("Realism Piece 2", "tattoo_flat",
                                   price_cents=20000, style="realism")
        appt = self.book(artist=self.leo, service=svc)
        self.assertEqual(appt["status"], "scheduled")
    def test_piercing_type_mismatch_blocked(self):
        svc = self.svc.add_service("Navel Piercing", "piercing",
                                   piercing_type="navel", price_cents=6000)
        with self.assertRaises(ValidationError):
            self.book(artist=self.maya, service=svc)
    def test_availability_outside_blocked(self):
        a = self.svc.add_artist("Mornings", specialties="traditional",
                                availability={"tuesday": [["08:00", "12:00"]]},
                                **CERT)
        with self.assertRaises(ValidationError):
            self.book(artist=a, starts="2026-02-03 14:00")
    def test_availability_inside_allowed(self):
        a = self.svc.add_artist("Mornings 2", specialties="traditional",
                                availability={"tuesday": [["08:00", "12:00"]]},
                                **CERT)
        self.assertEqual(self.book(artist=a, starts="2026-02-03 10:00")["status"],
                         "scheduled")


class StationServiceTests(TattooTestCase):
    def test_duplicate_station_name(self):
        with self.assertRaises(ConflictError): self.svc.add_station("Station 1")
    def test_bad_station_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_station("X", "sauna")
    def test_duplicate_service_name(self):
        with self.assertRaises(ConflictError):
            self.svc.add_service("Flash Tattoo", "tattoo_flat")
    def test_bad_service_kind(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X", "massage")
    def test_piercing_needs_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Mystery Piercing", "piercing")
    def test_jewelry_must_be_jewelry(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Bad Jewelry", "piercing",
                                 piercing_type="helix",
                                 jewelry_product_id=self.balm["id"])
    def test_duration_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Too Short", "tattoo_flat", duration_minutes=2)
    def test_deposit_percent_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Bad Deposit", "tattoo_flat", deposit_percent=150)
    def test_hourly_price(self):
        self.assertEqual(self.svc.service_price_cents(self.hourly, self.maya),
                         24000)
    def test_hourly_min_charge(self):
        self.assertEqual(
            self.svc.service_price_cents(self.hourly, self.maya, minutes=15),
            8000)
    def test_flat_price(self):
        self.assertEqual(self.svc.service_price_cents(self.flash), 10000)
    def test_piercing_price_includes_jewelry(self):
        self.assertEqual(self.svc.service_price_cents(self.piercing), 9500)
    def test_default_deposit_30_percent(self):
        self.assertEqual(self.svc.deposit_due_cents(self.flash), 3000)
    def test_no_deposit_service(self):
        self.assertEqual(self.svc.deposit_due_cents(self.consult), 0)
    def test_custom_deposit_percent(self):
        svc = self.svc.add_service("Half Upfront", "tattoo_flat",
                                   price_cents=10000, deposit_percent=50)
        self.assertEqual(self.svc.deposit_due_cents(svc), 5000)


class SterilizationTests(TattooTestCase):
    def test_fresh_station_ok(self):
        self.assertTrue(self.svc.station_compliance(self.station)["ok"])
    def test_no_logs_blocked(self):
        station = self.svc.add_station("New Station", "tattoo")
        status = self.svc.station_compliance(station)
        self.assertFalse(status["ok"])
    def test_no_logs_blocks_booking(self):
        station = self.svc.add_station("New Station 2", "tattoo")
        with self.assertRaises(ValidationError): self.book(station=station)
    def test_failed_spore_blocks(self):
        self.svc.log_sterilization(self.station["id"], method="spore_test",
                                   result="fail", performed_on="2026-02-02")
        self.assertFalse(self.svc.station_compliance(self.station)["ok"])
    def test_overdue_spore_blocks(self):
        station = self.svc.add_station("Old Station", "tattoo")
        self.svc.log_sterilization(station["id"], method="spore_test",
                                   performed_on="2026-01-01")
        self.svc.log_sterilization(station["id"], method="autoclave",
                                   performed_on="2026-02-02")
        status = self.svc.station_compliance(station)
        self.assertFalse(status["ok"]); self.assertIn("overdue", status["reason"])
    def test_spore_due_date_computed(self):
        log = self.svc.log_sterilization(self.station["id"], method="spore_test",
                                         performed_on="2026-02-02")
        self.assertEqual(log["next_due_on"], "2026-02-09")
    def test_autoclave_due_date_computed(self):
        log = self.svc.log_sterilization(self.station["id"], method="autoclave",
                                         performed_on="2026-02-02")
        self.assertEqual(log["next_due_on"], "2026-03-04")
    def test_future_log_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_sterilization(self.station["id"],
                                       performed_on="2027-01-01")
    def test_bad_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_sterilization(self.station["id"], method="bleach")
    def test_consult_station_needs_no_sterilization(self):
        self.assertTrue(self.svc.station_compliance(self.consult_room)["ok"])
    def test_wrong_station_type_blocked(self):
        with self.assertRaises(ValidationError):
            self.book(service=self.piercing, station=self.station,
                      artist=self.nora)
    def test_tattoo_in_piercing_room_blocked(self):
        with self.assertRaises(ValidationError):
            self.book(station=self.pierce_room)


if __name__ == "__main__":
    unittest.main()
