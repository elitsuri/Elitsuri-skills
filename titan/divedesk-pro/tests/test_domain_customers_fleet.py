"""Domain math, customers, staff, fleet and settings."""
import unittest
from datetime import datetime, timedelta, timezone

from helpers import make_service, seed_customer, seed_equipment
from divedesk.domain import (
    cert_at_least, depth_limit_m, format_money, late_fee_cents,
    max_operating_depth_m, overlaps, percent_of, plan_units,
    validate_gas_mix,
)
from divedesk.errors import ConflictError, NotFoundError, \
    ValidationError


class DomainMathTests(unittest.TestCase):
    def test_plan_units_half_day(self):
        start = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
        self.assertEqual(plan_units(
            "half_day", start, start + timedelta(hours=12)), 1)
        self.assertEqual(plan_units(
            "half_day", start, start + timedelta(hours=13)), 2)

    def test_plan_units_day_weekend_week(self):
        start = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
        self.assertEqual(plan_units(
            "day", start, start + timedelta(hours=25)), 2)
        self.assertEqual(plan_units(
            "weekend", start, start + timedelta(hours=48)), 1)
        self.assertEqual(plan_units(
            "week", start, start + timedelta(days=7)), 1)
        self.assertEqual(plan_units(
            "week", start, start + timedelta(days=8)), 2)

    def test_plan_units_rejects_bad_range(self):
        start = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
        with self.assertRaises(ValidationError):
            plan_units("day", start, start)
        with self.assertRaises(ValidationError):
            plan_units("month", start, start + timedelta(days=1))

    def test_percent_of_half_up(self):
        self.assertEqual(percent_of(10000, 1000), 1000)
        self.assertEqual(percent_of(333, 1000), 33)
        self.assertEqual(percent_of(335, 1000), 34)
        self.assertEqual(percent_of(0, 5000), 0)

    def test_format_money(self):
        self.assertEqual(format_money(123456), "$1,234.56")
        self.assertEqual(format_money(-50), "-$0.50")
        self.assertEqual(format_money(0, "€"), "€0.00")

    def test_format_money_rejects_float(self):
        with self.assertRaises(ValidationError):
            format_money(10.5)

    def test_late_fee_ceil_and_cap(self):
        end = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
        self.assertEqual(late_fee_cents(
            end, end + timedelta(minutes=30), 500, 0), 500)
        self.assertEqual(late_fee_cents(
            end, end + timedelta(hours=100), 500, 2000), 2000)
        self.assertEqual(late_fee_cents(end, end, 500, 0), 0)

    def test_overlaps_half_open(self):
        base = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
        self.assertTrue(overlaps(base, base + timedelta(hours=2),
                                 base + timedelta(hours=1),
                                 base + timedelta(hours=3)))
        self.assertFalse(overlaps(base, base + timedelta(hours=2),
                                  base + timedelta(hours=2),
                                  base + timedelta(hours=3)))

    def test_depth_limits(self):
        self.assertEqual(depth_limit_m("none"), 0)
        self.assertEqual(depth_limit_m("discover"), 12)
        self.assertEqual(depth_limit_m("open_water"), 18)
        self.assertEqual(depth_limit_m("advanced_open_water"), 30)
        self.assertEqual(depth_limit_m("rescue"), 40)
        self.assertEqual(depth_limit_m("divemaster"), 40)
        self.assertEqual(depth_limit_m("instructor"), 40)

    def test_cert_at_least(self):
        self.assertTrue(cert_at_least("rescue", "open_water"))
        self.assertTrue(cert_at_least("open_water", "open_water"))
        self.assertFalse(cert_at_least("discover", "open_water"))

    def test_mod_calculation(self):
        self.assertEqual(max_operating_depth_m(320), 33)   # EAN32
        self.assertEqual(max_operating_depth_m(360), 28)   # EAN36
        self.assertEqual(max_operating_depth_m(400), 25)   # EAN40
        self.assertEqual(max_operating_depth_m(209), 56)   # air

    def test_gas_mix_air_defaults(self):
        self.assertEqual(validate_gas_mix("air", None, None, None),
                         (209, 0, 209))

    def test_gas_mix_nitrox_ok(self):
        self.assertEqual(
            validate_gas_mix("nitrox", 320, None, 318), (320, 0, 318))

    def test_gas_mix_nitrox_too_rich(self):
        with self.assertRaises(ValidationError):
            validate_gas_mix("nitrox", 450, None, 450)

    def test_gas_mix_nitrox_needs_analysis(self):
        with self.assertRaises(ValidationError):
            validate_gas_mix("nitrox", 320, None, None)

    def test_gas_mix_analysis_tolerance(self):
        with self.assertRaises(ValidationError):
            validate_gas_mix("nitrox", 320, None, 300)

    def test_gas_mix_trimix_ok(self):
        self.assertEqual(
            validate_gas_mix("trimix", 180, 450, 179),
            (180, 450, 179))

    def test_gas_mix_trimix_needs_helium(self):
        with self.assertRaises(ValidationError):
            validate_gas_mix("trimix", 180, 0, 180)

    def test_gas_mix_air_no_helium(self):
        with self.assertRaises(ValidationError):
            validate_gas_mix("air", 209, 100, 209)


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_customer_defaults(self):
        customer = self.svc.add_customer("Ada Novak")
        self.assertEqual(customer["cert_level"], "none")
        self.assertEqual(customer["depth_limit_m"], 0)
        self.assertFalse(customer["waiver_signed"])

    def test_add_customer_full(self):
        customer = seed_customer(self.svc)
        self.assertEqual(customer["depth_limit_m"], 30)
        self.assertTrue(customer["nitrox_certified"])
        self.assertEqual(customer["waiver_signed_on"], "2026-12-20")

    def test_customer_name_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("  ")

    def test_customer_bad_cert_level(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", cert_level="master")

    def test_customer_bad_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", email="not-an-email")

    def test_customer_future_dob_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", date_of_birth="2030-01-01")

    def test_customer_future_medical_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", medical_form_on="2030-01-01")

    def test_customer_negative_dives_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", logged_dives=-1)

    def test_customer_float_dives_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", logged_dives=1.5)

    def test_customer_bool_dives_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Ada", logged_dives=True)

    def test_waiver_date_without_signature_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer(
                "Ada", waiver_signed=False,
                waiver_signed_on="2026-01-01")

    def test_sign_waiver(self):
        customer = self.svc.add_customer("Ada")
        signed = self.svc.sign_waiver(customer["id"])
        self.assertTrue(signed["waiver_signed"])
        self.assertEqual(signed["waiver_signed_on"], "2026-12-20")

    def test_sign_waiver_future_rejected(self):
        customer = self.svc.add_customer("Ada")
        with self.assertRaises(ValidationError):
            self.svc.sign_waiver(customer["id"],
                                 signed_on="2030-01-01")

    def test_record_medical(self):
        customer = self.svc.add_customer("Ada")
        updated = self.svc.record_medical(customer["id"])
        self.assertEqual(updated["medical_form_on"], "2026-12-20")

    def test_update_customer(self):
        customer = seed_customer(self.svc)
        updated = self.svc.update_customer(
            customer["id"], cert_level="rescue", logged_dives=80)
        self.assertEqual(updated["depth_limit_m"], 40)
        self.assertEqual(updated["logged_dives"], 80)

    def test_update_customer_unknown_field(self):
        customer = seed_customer(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_customer(customer["id"],
                                     waiver_signed=False)

    def test_get_missing_customer(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_customer(999)

    def test_list_customers_search(self):
        seed_customer(self.svc)
        seed_customer(self.svc, name="Bob Martin",
                      email="bob@example.com")
        self.assertEqual(len(self.svc.list_customers()), 2)
        self.assertEqual(
            len(self.svc.list_customers(search="Bob")), 1)


class StaffTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_technician(self):
        staff = self.svc.add_staff("Sam", role="technician")
        self.assertEqual(staff["role"], "technician")

    def test_instructor_needs_certification(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("Sam", role="instructor",
                               cert_level="open_water")

    def test_divemaster_needs_certification(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("Sam", role="divemaster",
                               cert_level="rescue")

    def test_instructor_with_cert(self):
        staff = self.svc.add_staff("Nora", role="instructor",
                                   cert_level="instructor")
        self.assertTrue(staff["active"])

    def test_staff_bad_role(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("Sam", role="owner")

    def test_staff_negative_rate(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("Sam", hourly_rate_cents=-1)

    def test_set_staff_active(self):
        staff = self.svc.add_staff("Sam")
        self.assertFalse(
            self.svc.set_staff_active(staff["id"], False)["active"])
        self.assertEqual(
            len(self.svc.list_staff(active_only=True)), 0)


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_equipment(self):
        equip = seed_equipment(self.svc)
        self.assertEqual(equip["status"], "available")
        self.assertEqual(equip["rental_count"], 0)

    def test_asset_code_normalized(self):
        equip = seed_equipment(self.svc, code="bcd-009")
        self.assertEqual(equip["asset_code"], "BCD-009")
        self.assertEqual(
            self.svc.find_equipment("bcd-009")["id"], equip["id"])

    def test_duplicate_asset_code(self):
        seed_equipment(self.svc)
        with self.assertRaises(ConflictError):
            seed_equipment(self.svc)

    def test_duplicate_serial(self):
        seed_equipment(self.svc, serial_number="SN1")
        with self.assertRaises(ConflictError):
            seed_equipment(self.svc, code="BCD-002",
                           serial_number="SN1")

    def test_empty_serials_do_not_collide(self):
        seed_equipment(self.svc)
        seed_equipment(self.svc, code="BCD-002")
        self.assertEqual(len(self.svc.list_equipment()), 2)

    def test_bad_equipment_type(self):
        with self.assertRaises(ValidationError):
            seed_equipment(self.svc, equip_type="scooter")

    def test_vip_dates_only_on_tanks(self):
        with self.assertRaises(ValidationError):
            seed_equipment(self.svc, vip_expires_on="2027-01-01")

    def test_new_equipment_cannot_be_rented_status(self):
        with self.assertRaises(ValidationError):
            seed_equipment(self.svc, status="rented")

    def test_negative_rate_rejected(self):
        with self.assertRaises(ValidationError):
            seed_equipment(self.svc, rate_day_cents=-5)

    def test_float_money_rejected(self):
        with self.assertRaises(ValidationError):
            seed_equipment(self.svc, rate_day_cents=25.0)

    def test_list_equipment_filters(self):
        seed_equipment(self.svc)
        seed_equipment(self.svc, code="TNK-001", equip_type="tank",
                       size_label="12L")
        self.assertEqual(len(self.svc.list_equipment(
            equip_type="tank")), 1)
        self.assertEqual(len(self.svc.list_equipment(
            size_label="M")), 1)

    def test_set_status_maintenance(self):
        equip = seed_equipment(self.svc)
        updated = self.svc.set_equipment_status(equip["id"],
                                                "maintenance")
        self.assertEqual(updated["status"], "maintenance")

    def test_set_status_rented_rejected(self):
        equip = seed_equipment(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.set_equipment_status(equip["id"], "rented")

    def test_update_equipment_rates(self):
        equip = seed_equipment(self.svc)
        updated = self.svc.update_equipment(
            equip["id"], rate_day_cents=9999)
        self.assertEqual(updated["rate_day_cents"], 9999)

    def test_update_equipment_tag_is_permanent(self):
        equip = seed_equipment(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_equipment(equip["id"],
                                      asset_code="BCD-999")
        with self.assertRaises(ValidationError):
            self.svc.update_equipment(equip["id"],
                                      serial_number="NEW")

    def test_find_missing_equipment(self):
        with self.assertRaises(NotFoundError):
            self.svc.find_equipment("BCD-404")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_defaults(self):
        settings = self.svc.settings()
        self.assertEqual(settings["deposit_required"], "1")
        self.assertEqual(settings["fill_price_nitrox_cents"], "1400")

    def test_set_int_setting(self):
        self.svc.set_setting("tax_bps", 1800)
        self.assertEqual(self.svc.settings()["tax_bps"], "1800")

    def test_set_int_setting_from_string(self):
        self.svc.set_setting("tax_bps", "900")
        self.assertEqual(self.svc.settings()["tax_bps"], "900")

    def test_setting_out_of_range(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("tax_bps", 20000)

    def test_unknown_setting(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("owner_name", "x")

    def test_currency_symbol_validation(self):
        self.svc.set_setting("currency_symbol", "€")
        with self.assertRaises(ValidationError):
            self.svc.set_setting("currency_symbol", "<script>")

    def test_shop_name_no_newlines(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("shop_name", "Shop\nForged")


class CatalogProductTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_seed_catalog_idempotent(self):
        first = self.svc.seed_service_catalog()
        second = self.svc.seed_service_catalog()
        self.assertEqual(first["created"], 8)
        self.assertEqual(second["created"], 0)
        codes = [s["code"] for s in self.svc.list_services()]
        self.assertIn("REG-ANNUAL", codes)
        self.assertIn("TANK-HYDRO", codes)

    def test_add_service_duplicate_code(self):
        self.svc.add_service("X-1", "Check", 1000)
        with self.assertRaises(ConflictError):
            self.svc.add_service("X-1", "Check again", 1000)

    def test_add_product_and_stock(self):
        product = self.svc.add_product(
            "ORING", "O-ring", stock=10, price_cents=500)
        self.assertEqual(product["stock"], 10)
        adjusted = self.svc.adjust_stock(product["id"], -3,
                                         reason="used")
        self.assertEqual(adjusted["stock"], 7)

    def test_stock_cannot_go_negative(self):
        product = self.svc.add_product("ORING", "O-ring", stock=2)
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(product["id"], -3)

    def test_stock_zero_delta_rejected(self):
        product = self.svc.add_product("ORING", "O-ring", stock=2)
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(product["id"], 0)

    def test_duplicate_sku(self):
        self.svc.add_product("ORING", "O-ring")
        with self.assertRaises(ConflictError):
            self.svc.add_product("oring", "Other")

    def test_low_stock_filter(self):
        self.svc.add_product("A-1", "A", stock=1, reorder_point=5)
        self.svc.add_product("B-1", "B", stock=50, reorder_point=5)
        low = self.svc.list_products(low_stock_only=True)
        self.assertEqual([p["sku"] for p in low], ["A-1"])


if __name__ == "__main__":
    unittest.main()
