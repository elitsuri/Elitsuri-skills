"""Clients, therapists, rooms, services, add-ons, plans, products."""
import unittest
from datetime import datetime

from helpers import ALL_DAYS, SpaTestCase
from spadesk.errors import ConflictError, NotFoundError, ValidationError


class ClientTests(SpaTestCase):
    def test_add_and_get(self):
        c = self.client("Dana Levi", health_flags=["asthma"],
                        allergies=["lavender"], pregnant=True)
        got = self.svc.get_client(c["id"])
        self.assertEqual(got["name"], "Dana Levi")
        self.assertEqual(got["health_flags"], ["asthma"])
        self.assertTrue(got["pregnant"])
    def test_name_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("  ")
    def test_bad_email(self):
        with self.assertRaises(ValidationError):
            self.client(email="nope")
    def test_bad_status(self):
        with self.assertRaises(ValidationError):
            self.client(status="vip")
    def test_bad_health_flag(self):
        with self.assertRaises(ValidationError):
            self.client(health_flags=["cooties"])
    def test_consent_expiry_without_signed(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("X", consent_expires_on="2028-01-01")
    def test_consent_expiry_before_signed(self):
        with self.assertRaises(ValidationError):
            self.client(consent_signed_on="2026-06-01",
                        consent_expires_on="2026-01-01")
    def test_get_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_client(9999)
    def test_list_filter_status(self):
        self.client(status="paused")
        self.client()
        self.assertEqual(len(self.svc.list_clients(status="paused")), 1)
        self.assertEqual(len(self.svc.list_clients(status="active")), 1)
    def test_update_status_and_pregnancy(self):
        c = self.client()
        updated = self.svc.update_client(c["id"], status="paused",
                                         pregnant=True)
        self.assertEqual(updated["status"], "paused")
        self.assertTrue(updated["pregnant"])
    def test_update_unknown_field(self):
        c = self.client()
        with self.assertRaises(ValidationError):
            self.svc.update_client(c["id"], nickname="D")
    def test_update_no_fields(self):
        c = self.client()
        with self.assertRaises(ValidationError):
            self.svc.update_client(c["id"])
    def test_update_validates_merged_consent(self):
        c = self.client()
        with self.assertRaises(ValidationError):
            self.svc.update_client(c["id"],
                                   consent_expires_on="2020-01-01")
    def test_emergency_contact_stored(self):
        c = self.client(emergency_name="Tom", emergency_phone="050-1")
        self.assertEqual(c["emergency_name"], "Tom")


class TherapistTests(SpaTestCase):
    def test_add_with_specialties_and_certs(self):
        t = self.svc.get_therapist(self.noa["id"])
        self.assertIn("prenatal", t["specialties"])
        self.assertEqual(len(t["certifications"]), 1)
    def test_bad_specialty(self):
        with self.assertRaises(ValidationError):
            self.svc.add_therapist("X", ["juggling"])
    def test_bad_status(self):
        with self.assertRaises(ValidationError):
            self.svc.add_therapist("X", status="retired")
    def test_negative_fee(self):
        with self.assertRaises(ValidationError):
            self.svc.add_therapist("X", per_treatment_fee_cents=-1)
    def test_share_over_100_percent(self):
        with self.assertRaises(ValidationError):
            self.svc.add_therapist("X", revenue_share_bps=10001)
    def test_bad_availability(self):
        with self.assertRaises(ValidationError):
            self.svc.add_therapist(
                "X", availability={"monday": [["12:00", "09:00"]]})
    def test_update_availability_and_status(self):
        updated = self.svc.update_therapist(
            self.maya["id"], status="on_leave",
            availability={"monday": [["09:00", "12:00"]]})
        self.assertEqual(updated["status"], "on_leave")
        self.assertEqual(updated["availability"],
                         {"monday": [["09:00", "12:00"]]})
    def test_update_specialties_replaces(self):
        updated = self.svc.update_therapist(self.maya["id"],
                                            specialties=["shiatsu"])
        self.assertEqual(updated["specialties"], ["shiatsu"])
    def test_certification_expiry_before_issue(self):
        with self.assertRaises(ValidationError):
            self.svc.add_certification(self.maya["id"], "Cert",
                                       issued_on="2026-01-01",
                                       expires_on="2025-01-01")
    def test_certification_missing_therapist(self):
        with self.assertRaises(NotFoundError):
            self.svc.add_certification(9999, "Cert")
    def test_list_filter(self):
        self.svc.update_therapist(self.maya["id"], status="left")
        names = [t["name"] for t in
                 self.svc.list_therapists(status="active")]
        self.assertNotIn("Maya Levi", names)


class RoomServiceAddonTests(SpaTestCase):
    def test_room_types(self):
        types = {r["room_type"] for r in self.svc.list_rooms()}
        self.assertEqual(types, {"massage", "facial", "wet", "hammam",
                                 "sauna", "couples"})
    def test_bad_room_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_room("Pool", "pool")
    def test_couples_room_capacity(self):
        with self.assertRaises(ValidationError):
            self.svc.add_room("Tiny Couples", "couples", capacity=1)
    def test_duplicate_room_name(self):
        with self.assertRaises(ConflictError):
            self.svc.add_room("Lotus Room", "massage")
    def test_room_capacity_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_room("X", "massage", capacity=0)
    def test_room_deactivate(self):
        room = self.svc.set_room_active(self.massage_room["id"], False)
        self.assertFalse(room["active"])
        self.assertNotIn(room["id"], [r["id"] for r in
                                      self.svc.list_rooms(
                                          active_only=True)])
    def test_service_defaults(self):
        s = self.svc.add_service("Reflexology 45", 45, 22000)
        self.assertEqual(s["credit_cost"], 1)
        self.assertEqual(s["room_type"], "")
    def test_service_duration_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Blink", 2, 100)
        with self.assertRaises(ValidationError):
            self.svc.add_service("Marathon", 24 * 60, 100)
    def test_service_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Free?", 60, -1)
    def test_service_bad_specialty(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X", 60, 100,
                                 required_specialty="juggling")
    def test_service_bad_room_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("X", 60, 100, room_type="pool")
    def test_couples_service_forces_couples_room(self):
        s = self.svc.add_service("Couples 90", 90, 70000,
                                 is_couples=True)
        self.assertEqual(s["room_type"], "couples")
    def test_couples_service_wrong_room_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Couples X", 60, 100, is_couples=True,
                                 room_type="massage")
    def test_prenatal_heat_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Hot Prenatal", 60, 100,
                                 is_prenatal=True, is_heat=True)
    def test_prenatal_deep_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Deep Prenatal", 60, 100,
                                 is_prenatal=True, is_deep_pressure=True)
    def test_duplicate_service_name(self):
        with self.assertRaises(ConflictError):
            self.svc.add_service("Swedish Massage 60", 60, 100)
    def test_service_deactivate(self):
        s = self.svc.set_service_active(self.swedish["id"], False)
        self.assertFalse(s["active"])
    def test_addon_allergens(self):
        a = self.svc.add_addon("Lavender Oil", 4000,
                               allergen_tags=["Lavender"])
        self.assertEqual(a["allergen_tags"], ["lavender"])
    def test_addon_duplicate(self):
        self.svc.add_addon("Tea", 1000)
        with self.assertRaises(ConflictError):
            self.svc.add_addon("Tea", 1000)
    def test_addon_negative_duration(self):
        with self.assertRaises(ValidationError):
            self.svc.add_addon("X", 100, duration_minutes=-5)


class PlanProductSettingsTests(SpaTestCase):
    def test_plan_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_package_plan("Zero", 0, 100)
        with self.assertRaises(ValidationError):
            self.svc.add_package_plan("Neg", 5, -100)
    def test_plan_duplicate(self):
        with self.assertRaises(ConflictError):
            self.svc.add_package_plan("5-Treatment Pack", 5, 100)
    def test_plan_deactivate(self):
        plan = self.svc.set_package_plan_active(self.pack5["id"], False)
        self.assertFalse(plan["active"])
    def test_product_low_stock_flag(self):
        p = self.svc.add_product("SKU-1", "Oil", 1000, stock=2,
                                 low_stock_threshold=5)
        self.assertTrue(p["low_stock"])
    def test_product_duplicate_sku(self):
        self.svc.add_product("SKU-1", "Oil", 1000)
        with self.assertRaises(ConflictError):
            self.svc.add_product("SKU-1", "Other", 1000)
    def test_adjust_stock_up_and_down(self):
        p = self.svc.add_product("SKU-1", "Oil", 1000, stock=5)
        self.assertEqual(
            self.svc.adjust_stock(p["id"], 3)["stock"], 8)
        self.assertEqual(
            self.svc.adjust_stock(p["id"], -8)["stock"], 0)
    def test_adjust_stock_below_zero(self):
        p = self.svc.add_product("SKU-1", "Oil", 1000, stock=1)
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(p["id"], -2)
    def test_adjust_stock_zero_delta(self):
        p = self.svc.add_product("SKU-1", "Oil", 1000, stock=1)
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(p["id"], 0)
    def test_update_product(self):
        p = self.svc.add_product("SKU-1", "Oil", 1000, stock=1)
        updated = self.svc.update_product(p["id"], price_cents=1200,
                                          active=False)
        self.assertEqual(updated["price_cents"], 1200)
        self.assertFalse(updated["active"])
    def test_settings_defaults(self):
        settings = self.svc.get_settings()
        self.assertEqual(settings["free_cancel_hours"], "24")
        self.assertEqual(settings["tax_rate_bps"], "0")
    def test_settings_update(self):
        self.svc.set_settings({"tax_rate_bps": 1700,
                               "spa_name": "Lotus"})
        settings = self.svc.get_settings()
        self.assertEqual(settings["tax_rate_bps"], "1700")
        self.assertEqual(settings["spa_name"], "Lotus")
    def test_settings_unknown_key(self):
        with self.assertRaises(ValidationError):
            self.svc.set_settings({"wifi_password": "x"})
    def test_settings_out_of_range(self):
        with self.assertRaises(ValidationError):
            self.svc.set_settings({"tax_rate_bps": 20000})
        with self.assertRaises(ValidationError):
            self.svc.set_settings({"free_cancel_hours": -1})
    def test_settings_string_number_accepted(self):
        self.svc.set_settings({"tax_rate_bps": "800"})
        self.assertEqual(self.svc.get_settings()["tax_rate_bps"], "800")
    def test_integrity_check(self):
        result = self.svc.store.integrity_check()
        self.assertTrue(result["ok"])
        self.assertEqual(result["schema_version"], 2)


if __name__ == "__main__":
    unittest.main()
