import unittest
from datetime import timedelta

from helpers import make_service, seed_customer, seed_equipment
from skidesk import ConflictError, NotFoundError, ValidationError
from skidesk.domain import (format_money, late_fee_cents, overlaps,
                            parse_datetime, percent_of, plan_units)


class DomainMathTests(unittest.TestCase):
    def test_percent_of_rounds_half_up(self):
        self.assertEqual(percent_of(1000, 1000), 100)
        self.assertEqual(percent_of(1050, 1000), 105)
        self.assertEqual(percent_of(1055, 1000), 106)  # 105.5 -> 106
        self.assertEqual(percent_of(0, 5000), 0)
        self.assertEqual(percent_of(-1055, 1000), -106)

    def test_format_money(self):
        self.assertEqual(format_money(0), "$0.00")
        self.assertEqual(format_money(123456), "$1,234.56")
        self.assertEqual(format_money(-50), "-$0.50")
        self.assertEqual(format_money(99, "EUR "), "EUR 0.99")

    def test_plan_units(self):
        start = parse_datetime("2026-12-20T09:00", "s")
        cases = [("half_day", 1, 1), ("half_day", 12, 1),
                 ("half_day", 13, 2), ("day", 24, 1), ("day", 25, 2),
                 ("weekend", 48, 1), ("weekend", 49, 2),
                 ("week", 168, 1), ("week", 169, 2), ("day", 1, 1)]
        for plan, hours, expected in cases:
            self.assertEqual(
                plan_units(plan, start, start + timedelta(hours=hours)),
                expected, (plan, hours))

    def test_plan_units_rejects_bad_range(self):
        start = parse_datetime("2026-12-20T09:00", "s")
        with self.assertRaises(ValidationError):
            plan_units("day", start, start)
        with self.assertRaises(ValidationError):
            plan_units("month", start, start + timedelta(days=1))

    def test_overlaps_half_open(self):
        t = lambda h: parse_datetime(f"2026-12-20T{h:02d}:00", "t")
        self.assertTrue(overlaps(t(9), t(12), t(11), t(13)))
        self.assertFalse(overlaps(t(9), t(12), t(12), t(13)))
        self.assertFalse(overlaps(t(12), t(13), t(9), t(12)))
        self.assertTrue(overlaps(t(9), t(17), t(10), t(11)))

    def test_late_fee(self):
        end = parse_datetime("2026-12-20T17:00", "e")
        self.assertEqual(late_fee_cents(end, end, 500, 0), 0)
        self.assertEqual(
            late_fee_cents(end, end + timedelta(minutes=1), 500, 0),
            500)
        self.assertEqual(
            late_fee_cents(end, end + timedelta(hours=3), 500, 0),
            1500)
        self.assertEqual(
            late_fee_cents(end, end + timedelta(hours=100), 500, 2000),
            2000)

    def test_parse_datetime_variants(self):
        self.assertEqual(
            parse_datetime("2026-12-20T09:00:00Z", "x").hour, 9)
        with self.assertRaises(ValidationError):
            parse_datetime("not a date", "x")
        with self.assertRaises(ValidationError):
            parse_datetime(123, "x")


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_and_get(self):
        c = seed_customer(self.s)
        self.assertEqual(c["name"], "Maya Chen")
        self.assertEqual(c["waiver_signed"], 1)
        self.assertEqual(c["waiver_signed_on"], "2026-12-20")
        self.assertEqual(self.s.get_customer(c["id"])["id"], c["id"])

    def test_validation_errors(self):
        bad = [
            lambda: self.s.add_customer(""),
            lambda: self.s.add_customer("X", email="nope"),
            lambda: self.s.add_customer("X", height_cm=-1),
            lambda: self.s.add_customer("X", height_cm=301),
            lambda: self.s.add_customer("X", weight_kg=1.5),
            lambda: self.s.add_customer("X", ability_level="pro"),
            lambda: self.s.add_customer("X", waiver_signed=True,
                                        waiver_signed_on="2999-01-01"),
            lambda: self.s.add_customer(
                "X", waiver_signed=False,
                waiver_signed_on="2026-01-01"),
            lambda: self.s.add_customer("X", height_cm=True),
        ]
        for fn in bad:
            with self.assertRaises(ValidationError):
                fn()

    def test_not_found(self):
        with self.assertRaises(NotFoundError):
            self.s.get_customer(999)

    def test_update_customer(self):
        c = seed_customer(self.s)
        updated = self.s.update_customer(c["id"], phone="555-9999",
                                         ability_level="advanced")
        self.assertEqual(updated["phone"], "555-9999")
        with self.assertRaises(ValidationError):
            self.s.update_customer(c["id"], waiver_signed=True)
        with self.assertRaises(ValidationError):
            self.s.update_customer(c["id"])

    def test_sign_waiver_once(self):
        c = seed_customer(self.s, waiver=False)
        signed = self.s.sign_waiver(c["id"])
        self.assertEqual(signed["waiver_signed"], 1)
        with self.assertRaises(ConflictError):
            self.s.sign_waiver(c["id"])

    def test_search_and_active_filter(self):
        seed_customer(self.s, "Ada Lovelace")
        b = seed_customer(self.s, "Bob Martin")
        self.s.update_customer(b["id"], active=False)
        self.assertEqual(len(self.s.list_customers(search="Ada")), 1)
        self.assertEqual(len(self.s.list_customers(active_only=True)),
                         1)


class StaffTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_staff_validation(self):
        with self.assertRaises(ValidationError):
            self.s.add_staff("X", role="boss")
        with self.assertRaises(ValidationError):
            self.s.add_staff("X", hourly_rate_cents=-1)
        member = self.s.add_staff("Sam", hourly_rate_cents=3000)
        self.assertEqual(member["role"], "technician")
        self.s.set_staff_active(member["id"], False)
        self.assertEqual(self.s.list_staff(active_only=True), [])


class EquipmentTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_and_find(self):
        e = seed_equipment(self.s)
        self.assertEqual(e["asset_code"], "SKI-001")
        self.assertEqual(self.s.find_equipment("ski-001")["id"],
                         e["id"])
        with self.assertRaises(NotFoundError):
            self.s.find_equipment("NOPE-1")

    def test_duplicate_code_conflicts(self):
        seed_equipment(self.s)
        with self.assertRaises(ConflictError):
            seed_equipment(self.s)

    def test_validation(self):
        bad = [
            lambda: self.s.add_equipment("X 1", "skis"),
            lambda: self.s.add_equipment("X-1", "sled"),
            lambda: self.s.add_equipment("X-1", "skis",
                                         condition="shiny"),
            lambda: self.s.add_equipment("X-1", "skis",
                                         status="rented"),
            lambda: self.s.add_equipment("X-1", "skis",
                                         rate_day_cents=-5),
            lambda: self.s.add_equipment("X-1", "skis",
                                         rate_day_cents=10.5),
            lambda: self.s.add_equipment("X-1", "skis",
                                         din_min_x10=50),
            lambda: self.s.add_equipment("X-1", "skis", din_min_x10=90,
                                         din_max_x10=50),
            lambda: self.s.add_equipment("X-1", "skis", length_cm=-1),
        ]
        for fn in bad:
            with self.assertRaises((ValidationError, ConflictError)):
                fn()

    def test_status_transitions(self):
        e = seed_equipment(self.s)
        self.assertEqual(
            self.s.set_equipment_status(e["id"],
                                        "maintenance")["status"],
            "maintenance")
        self.assertEqual(
            self.s.set_equipment_status(e["id"], "available")
            ["rentals_since_service"], 0)
        with self.assertRaises(ValidationError):
            self.s.set_equipment_status(e["id"], "rented")

    def test_update_rates(self):
        e = seed_equipment(self.s)
        updated = self.s.update_equipment_rates(e["id"],
                                                rate_day_cents=5000)
        self.assertEqual(updated["rate_day_cents"], 5000)
        with self.assertRaises(ValidationError):
            self.s.update_equipment_rates(e["id"], brand="X")
        with self.assertRaises(ValidationError):
            self.s.update_equipment_rates(e["id"],
                                          rate_day_cents=-1)

    def test_list_filters(self):
        seed_equipment(self.s, "SKI-001", "skis")
        seed_equipment(self.s, "BOT-001", "boots", size_label="27.5")
        self.assertEqual(
            len(self.s.list_equipment(equip_type="boots")), 1)
        self.assertEqual(
            len(self.s.list_equipment(size_label="27.5")), 1)
        with self.assertRaises(ValidationError):
            self.s.list_equipment(equip_type="sled")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_defaults_and_update(self):
        settings = self.s.settings()
        self.assertEqual(settings["tax_bps"], "0")
        self.s.set_setting("tax_bps", 1000)
        self.assertEqual(self.s.settings()["tax_bps"], "1000")
        self.s.set_setting("shop_name", "Powder House")
        self.assertEqual(self.s.settings()["shop_name"],
                         "Powder House")

    def test_setting_validation(self):
        for key, value in [("tax_bps", -1), ("tax_bps", 10001),
                           ("nope", 1), ("shop_open_hour", 19),
                           ("shop_close_hour", 7),
                           ("deposit_required", 2)]:
            with self.assertRaises(ValidationError):
                self.s.set_setting(key, value)


if __name__ == "__main__":
    unittest.main()
