"""Domain math, settings, clients, measurements, tailors, prices."""
import unittest

from helpers import (ConflictError, NotFoundError, TailorTestCase,
                     ValidationError)
from tailordesk import domain as d


class MoneyTests(unittest.TestCase):
    def test_parse_plain(self):
        self.assertEqual(d.parse_money("45.00"), 4500)

    def test_parse_whole(self):
        self.assertEqual(d.parse_money("45"), 4500)

    def test_parse_one_decimal(self):
        self.assertEqual(d.parse_money("45.5"), 4550)

    def test_parse_thousands(self):
        self.assertEqual(d.parse_money("1,234.56"), 123456)

    def test_parse_european_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("12,34")

    def test_parse_bad_grouping_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("1,23,456")

    def test_parse_negative(self):
        self.assertEqual(d.parse_money("-5.25"), -525)

    def test_parse_plus(self):
        self.assertEqual(d.parse_money("+5"), 500)

    def test_parse_dot_five(self):
        self.assertEqual(d.parse_money(".5"), 50)

    def test_parse_trailing_dot(self):
        self.assertEqual(d.parse_money("5."), 500)

    def test_parse_int_passthrough(self):
        self.assertEqual(d.parse_money(1234), 1234)

    def test_parse_bool_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money(True)

    def test_parse_empty_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("")

    def test_parse_text_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("abc")

    def test_parse_three_decimals_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("1.234")

    def test_parse_jpy_whole(self):
        self.assertEqual(d.parse_money("5000", currency="JPY"), 5000)

    def test_parse_jpy_fraction_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("5000.5", currency="JPY")

    def test_parse_huge_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("99999999999999.99")

    def test_format_decimal(self):
        self.assertEqual(d.format_decimal(123456), "1234.56")

    def test_format_decimal_negative(self):
        self.assertEqual(d.format_decimal(-525), "-5.25")

    def test_format_money(self):
        self.assertEqual(d.format_money(123456, "USD"),
                         "USD 1,234.56")

    def test_format_money_jpy(self):
        self.assertEqual(d.format_money(5000, "JPY"), "JPY 5,000")

    def test_percent_half_up(self):
        self.assertEqual(d.percent_of(1001, 50), 501)

    def test_percent_exact(self):
        self.assertEqual(d.percent_of(10000, 25), 2500)

    def test_bps_of(self):
        self.assertEqual(d.bps_of(10000, 3000), 3000)

    def test_vat_split_zero(self):
        self.assertEqual(d.vat_split(10000, 0), (10000, 0))

    def test_vat_split_20(self):
        net, vat = d.vat_split(12000, 2000)
        self.assertEqual((net, vat), (10000, 2000))

    def test_add_vat(self):
        self.assertEqual(d.add_vat(10000, 2000), (12000, 2000))

    def test_div_round_half_up(self):
        self.assertEqual(d.div_round_half_up(5, 2), 3)
        self.assertEqual(d.div_round_half_up(-5, 2), -3)


class QuantityTests(unittest.TestCase):
    def test_parse_metres(self):
        self.assertEqual(d.parse_quantity("1.5"), 1500)

    def test_parse_whole(self):
        self.assertEqual(d.parse_quantity("2"), 2000)

    def test_parse_milli(self):
        self.assertEqual(d.parse_quantity("0.250"), 250)

    def test_parse_int_milli(self):
        self.assertEqual(d.parse_quantity(1500), 1500)

    def test_parse_too_precise_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_quantity("1.2345")

    def test_format_quantity(self):
        self.assertEqual(d.format_quantity(1500), "1.5")
        self.assertEqual(d.format_quantity(2000), "2")
        self.assertEqual(d.format_quantity(250), "0.25")


class DomainValidationTests(unittest.TestCase):
    def test_tag_valid(self):
        self.assertEqual(d.validate_tag("TD-1001"), "TD-1001")

    def test_tag_space_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_tag("TD 1001")

    def test_tag_leading_dash_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_tag("-TD1")

    def test_currency_valid(self):
        self.assertEqual(d.validate_currency("eur"), "EUR")

    def test_currency_unknown_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_currency("XXX")

    def test_timezone_valid(self):
        self.assertEqual(d.validate_timezone("Europe/London"),
                         "Europe/London")

    def test_timezone_bad_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_timezone("Mars/Olympus")

    def test_timezone_empty_ok(self):
        self.assertEqual(d.validate_timezone(""), "")

    def test_storage_fee_grace(self):
        self.assertEqual(
            d.storage_fee_cents("2026-01-01", "2026-01-15", 14, 100),
            0)

    def test_storage_fee_accrues(self):
        self.assertEqual(
            d.storage_fee_cents("2026-01-01", "2026-01-21", 14, 100),
            600)

    def test_measurements_ok(self):
        cleaned = d.validate_measurements({"waist_mm": 800})
        self.assertEqual(cleaned["waist_mm"], 800)
        self.assertEqual(cleaned["chest_mm"], 0)

    def test_measurements_empty_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_measurements({})

    def test_measurements_implausible_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_measurements({"neck_mm": 4000})

    def test_measurements_unknown_field(self):
        with self.assertRaises(ValidationError):
            d.validate_measurements({"shoe_mm": 270})


class SettingsTests(TailorTestCase):
    def test_defaults(self):
        settings = self.svc.settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["deposit_percent"], "50")

    def test_update_currency(self):
        self.svc.update_settings(currency="EUR")
        self.assertEqual(self.svc.settings()["currency"], "EUR")

    def test_update_bad_currency(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(currency="XXX")

    def test_update_unknown_setting(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(nope="1")

    def test_update_out_of_range(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(deposit_percent="150")

    def test_update_internal_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(demo_seeded="1")

    def test_update_timezone(self):
        self.svc.update_settings(timezone="Europe/London")
        self.assertEqual(self.svc.settings()["timezone"],
                         "Europe/London")


class ClientTests(TailorTestCase):
    def test_add_client(self):
        client = self.make_client(name="Ada Lovelace")
        self.assertEqual(client["name"], "Ada Lovelace")
        self.assertEqual(client["active"], 1)

    def test_add_client_requires_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("")

    def test_add_client_bad_email(self):
        with self.assertRaises(ValidationError):
            self.make_client(email="not-an-email")

    def test_add_client_bad_source(self):
        with self.assertRaises(ValidationError):
            self.make_client(source="carrier-pigeon")

    def test_add_client_short_phone(self):
        with self.assertRaises(ValidationError):
            self.make_client(phone="12")

    def test_update_client(self):
        updated = self.svc.update_client(self.client["id"],
                                         name="New Name")
        self.assertEqual(updated["name"], "New Name")

    def test_update_client_unknown_field(self):
        with self.assertRaises(ValidationError):
            self.svc.update_client(self.client["id"], nickname="x")

    def test_get_missing_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_client(9999)

    def test_deactivate_hides_from_list(self):
        self.svc.deactivate_client(self.client["id"])
        self.assertEqual(self.svc.list_clients(), [])
        self.assertEqual(
            len(self.svc.list_clients(include_inactive=True)), 1)

    def test_delete_unused_client(self):
        client = self.make_client()
        self.svc.delete_client(client["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_client(client["id"])

    def test_delete_client_with_garment_blocked(self):
        self.make_garment()
        with self.assertRaises(ConflictError):
            self.svc.delete_client(self.client["id"])

    def test_search_clients(self):
        self.make_client(name="Zebra Person")
        rows = self.svc.list_clients(search="zebra")
        self.assertEqual(len(rows), 1)

    def test_client_balance_empty(self):
        balance = self.svc.client_balance(self.client["id"])
        self.assertEqual(balance["balance_cents"], 0)
        self.assertEqual(balance["jobs"], 0)


class MeasurementTests(TailorTestCase):
    def test_add_profile_version1(self):
        profile = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=800, chest_mm=1000)
        self.assertEqual(profile["version"], 1)

    def test_versions_increment(self):
        self.svc.add_measurement_profile(self.client["id"],
                                         waist_mm=800)
        second = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=780)
        self.assertEqual(second["version"], 2)
        rows = self.svc.list_measurement_profiles(self.client["id"])
        self.assertEqual([r["waist_mm"] for r in rows], [800, 780])

    def test_latest_profile(self):
        self.svc.add_measurement_profile(self.client["id"],
                                         waist_mm=800)
        self.svc.add_measurement_profile(self.client["id"],
                                         waist_mm=780)
        latest = self.svc.latest_measurement_profile(
            self.client["id"])
        self.assertEqual(latest["waist_mm"], 780)

    def test_latest_none(self):
        self.assertIsNone(
            self.svc.latest_measurement_profile(self.client["id"]))

    def test_profile_requires_measurement(self):
        with self.assertRaises(ValidationError):
            self.svc.add_measurement_profile(self.client["id"])

    def test_profile_implausible(self):
        with self.assertRaises(ValidationError):
            self.svc.add_measurement_profile(self.client["id"],
                                             waist_mm=100)

    def test_delete_unreferenced_profile(self):
        profile = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=800)
        self.svc.delete_measurement_profile(profile["id"])
        self.assertEqual(
            self.svc.list_measurement_profiles(self.client["id"]),
            [])

    def test_delete_referenced_profile_blocked(self):
        profile = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=800)
        self.make_job(measurement_profile_id=profile["id"])
        with self.assertRaises(ConflictError):
            self.svc.delete_measurement_profile(profile["id"])


class TailorTests(TailorTestCase):
    def test_add_tailor(self):
        tailor = self.svc.add_tailor("Jonas", role="cutter")
        self.assertEqual(tailor["role"], "cutter")

    def test_add_tailor_bad_role(self):
        with self.assertRaises(ValidationError):
            self.svc.add_tailor("X", role="manager")

    def test_piece_rate_range(self):
        with self.assertRaises(ValidationError):
            self.svc.add_tailor("X", piece_rate_bps=20000)

    def test_update_tailor(self):
        updated = self.svc.update_tailor(self.tailor["id"],
                                         hourly_rate_cents=5000)
        self.assertEqual(updated["hourly_rate_cents"], 5000)

    def test_deactivate_tailor(self):
        self.svc.deactivate_tailor(self.tailor["id"])
        self.assertEqual(self.svc.list_tailors(), [])

    def test_delete_unused_tailor(self):
        tailor = self.svc.add_tailor("Temp")
        self.svc.delete_tailor(tailor["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_tailor(tailor["id"])


class PriceListTests(TailorTestCase):
    def test_add_price_item(self):
        item = self.svc.add_price_item("ZIP", "Zipper",
                                       base_cents=2200)
        self.assertEqual(item["base_cents"], 2200)

    def test_duplicate_code_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_price_item("HEM-TROUSER", "Again")

    def test_find_by_code(self):
        found = self.svc.find_price_item("HEM-TROUSER")
        self.assertEqual(found["id"], self.price["id"])

    def test_find_missing_code(self):
        with self.assertRaises(NotFoundError):
            self.svc.find_price_item("NOPE")

    def test_update_price(self):
        updated = self.svc.update_price_item(self.price["id"],
                                             base_cents=2000)
        self.assertEqual(updated["base_cents"], 2000)

    def test_deactivate_price(self):
        self.svc.deactivate_price_item(self.price["id"])
        self.assertEqual(self.svc.list_price_items(), [])

    def test_delete_used_price_blocked(self):
        self.make_job()
        with self.assertRaises(ConflictError):
            self.svc.delete_price_item(self.price["id"])

    def test_list_by_alteration(self):
        self.svc.add_price_item("ZIP", "Zipper",
                                alteration_type="zipper")
        rows = self.svc.list_price_items(alteration_type="zipper")
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
