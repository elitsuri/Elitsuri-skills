import unittest
from datetime import date, timezone

from helpers import make_service
from photodesk import domain as d
from photodesk.errors import ValidationError


class MoneyTests(unittest.TestCase):
    def test_parse_plain(self):
        self.assertEqual(d.parse_money("1250.00"), 125000)

    def test_parse_integer_string(self):
        self.assertEqual(d.parse_money("42"), 4200)

    def test_parse_one_decimal(self):
        self.assertEqual(d.parse_money("42.5"), 4250)

    def test_parse_leading_dot(self):
        self.assertEqual(d.parse_money(".5"), 50)

    def test_parse_trailing_dot(self):
        self.assertEqual(d.parse_money("5."), 500)

    def test_parse_thousands_grouped(self):
        self.assertEqual(d.parse_money("1,234.56"), 123456)

    def test_parse_bad_grouping_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("12,34")

    def test_parse_negative(self):
        self.assertEqual(d.parse_money("-3.25"), -325)

    def test_parse_int_is_cents(self):
        self.assertEqual(d.parse_money(1234), 1234)

    def test_parse_bool_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money(True)

    def test_parse_empty_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("")

    def test_parse_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("abc")

    def test_parse_too_large(self):
        with self.assertRaises(ValidationError):
            d.parse_money("99999999999999.99")

    def test_parse_jpy_whole(self):
        self.assertEqual(d.parse_money("5000", currency="JPY"), 5000)

    def test_parse_jpy_fraction_rejected(self):
        with self.assertRaises(ValidationError):
            d.parse_money("5000.50", currency="JPY")

    def test_format_decimal(self):
        self.assertEqual(d.format_decimal(123456), "1234.56")

    def test_format_decimal_negative(self):
        self.assertEqual(d.format_decimal(-50), "-0.50")

    def test_format_decimal_jpy(self):
        self.assertEqual(d.format_decimal(5000, "JPY"), "5000")

    def test_format_money(self):
        self.assertEqual(d.format_money(123456, "USD"), "USD 1,234.56")

    def test_percent_of_half_up(self):
        self.assertEqual(d.percent_of(333, 50), 167)

    def test_percent_of_zero(self):
        self.assertEqual(d.percent_of(10000, 0), 0)

    def test_bps_of(self):
        self.assertEqual(d.bps_of(100000, 250), 2500)

    def test_vat_split_zero(self):
        self.assertEqual(d.vat_split(12000, 0), (12000, 0))

    def test_vat_split_twenty_percent(self):
        self.assertEqual(d.vat_split(12000, 2000), (10000, 2000))

    def test_vat_split_rounding(self):
        net, vat = d.vat_split(100, 2000)
        self.assertEqual(net + vat, 100)

    def test_add_vat(self):
        self.assertEqual(d.add_vat(10000, 2000), (12000, 2000))

    def test_div_round_half_up(self):
        self.assertEqual(d.div_round_half_up(5, 2), 3)

    def test_div_round_half_up_negative(self):
        self.assertEqual(d.div_round_half_up(-5, 2), -3)

    def test_travel_fee(self):
        self.assertEqual(d.travel_fee_cents(55, 80, 15), 3200)

    def test_travel_fee_within_free(self):
        self.assertEqual(d.travel_fee_cents(10, 80, 15), 0)

    def test_travel_fee_negative_km_rejected(self):
        with self.assertRaises(ValidationError):
            d.travel_fee_cents(-1, 80, 15)


class ValidationTests(unittest.TestCase):
    def test_require_text_strips(self):
        self.assertEqual(d.require_text("  Ava  ", "name"), "Ava")

    def test_require_text_empty(self):
        with self.assertRaises(ValidationError):
            d.require_text("   ", "name")

    def test_require_text_too_long(self):
        with self.assertRaises(ValidationError):
            d.require_text("x" * 501, "name")

    def test_optional_text_none(self):
        self.assertEqual(d.optional_text(None, "notes"), "")

    def test_require_int_bool_rejected(self):
        with self.assertRaises(ValidationError):
            d.require_int(True, "n")

    def test_require_int_range(self):
        with self.assertRaises(ValidationError):
            d.require_int(5, "n", 10, 20)

    def test_require_money_negative(self):
        with self.assertRaises(ValidationError):
            d.require_money(-1, "price")

    def test_require_bool_int(self):
        self.assertEqual(d.require_bool(1, "flag"), 1)

    def test_require_bool_bad(self):
        with self.assertRaises(ValidationError):
            d.require_bool("yes", "flag")

    def test_require_choice(self):
        with self.assertRaises(ValidationError):
            d.require_choice("nope", "status", d.BOOKING_STATUSES)

    def test_email_valid(self):
        self.assertEqual(d.optional_email("a@b.co"), "a@b.co")

    def test_email_invalid(self):
        with self.assertRaises(ValidationError):
            d.optional_email("not-an-email")

    def test_phone_too_short(self):
        with self.assertRaises(ValidationError):
            d.optional_phone("123")

    def test_parse_date(self):
        self.assertEqual(d.parse_date("2027-01-04"), date(2027, 1, 4))

    def test_parse_date_bad(self):
        with self.assertRaises(ValidationError):
            d.parse_date("04/01/2027")

    def test_parse_date_optional_empty(self):
        self.assertIsNone(d.parse_date("", required=False))

    def test_date_str(self):
        self.assertEqual(d.date_str(date(2027, 1, 4)), "2027-01-04")

    def test_parse_timestamp_z(self):
        parsed = d.parse_timestamp("2027-01-04T10:00:00Z")
        self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_parse_timestamp_naive_uses_tz(self):
        parsed = d.parse_timestamp("2027-01-04T10:00:00")
        self.assertEqual(parsed.hour, 10)

    def test_parse_time_of_day(self):
        self.assertEqual(d.parse_time_of_day("09:30"), 570)

    def test_parse_time_of_day_bad(self):
        with self.assertRaises(ValidationError):
            d.parse_time_of_day("25:00")

    def test_format_time_of_day(self):
        self.assertEqual(d.format_time_of_day(570), "09:30")

    def test_validate_currency_lowercase(self):
        self.assertEqual(d.validate_currency("eur"), "EUR")

    def test_validate_currency_unknown(self):
        with self.assertRaises(ValidationError):
            d.validate_currency("XXX")

    def test_validate_timezone(self):
        self.assertEqual(d.validate_timezone("Europe/London"),
                         "Europe/London")

    def test_validate_timezone_bad(self):
        with self.assertRaises(ValidationError):
            d.validate_timezone("Mars/Olympus")

    def test_validate_timezone_empty(self):
        self.assertEqual(d.validate_timezone(""), "")

    def test_work_days_sorted_deduped(self):
        self.assertEqual(d.validate_work_days("4,0,0,2"), "0,2,4")

    def test_work_days_list(self):
        self.assertEqual(d.validate_work_days([1, 3]), "1,3")

    def test_work_days_out_of_range(self):
        with self.assertRaises(ValidationError):
            d.validate_work_days("0,7")

    def test_work_days_garbage(self):
        with self.assertRaises(ValidationError):
            d.validate_work_days("mon,tue")


class PolicyTests(unittest.TestCase):
    def test_forfeit_14_plus_days_free(self):
        self.assertEqual(d.forfeit_percent(14), 0)

    def test_forfeit_7_to_13(self):
        self.assertEqual(d.forfeit_percent(10), 25)

    def test_forfeit_3_to_6(self):
        self.assertEqual(d.forfeit_percent(5), 50)

    def test_forfeit_2_days(self):
        self.assertEqual(d.forfeit_percent(2), 75)

    def test_forfeit_under_2_days(self):
        self.assertEqual(d.forfeit_percent(1), 100)

    def test_forfeit_same_day(self):
        self.assertEqual(d.forfeit_percent(0), 100)

    def test_stage_due_culling(self):
        self.assertEqual(
            d.stage_due_date("2027-01-04", 20, "culling"),
            date(2027, 1, 9))

    def test_stage_due_delivered(self):
        self.assertEqual(
            d.stage_due_date("2027-01-04", 14, "delivered"),
            date(2027, 1, 18))

    def test_stage_due_unknown_stage_full(self):
        self.assertEqual(
            d.stage_due_date("2027-01-04", 10, "whatever"),
            date(2027, 1, 14))

    def test_settings_valid(self):
        cleaned = d.validate_settings({"currency": "eur",
                                       "vat_bps": "2000"})
        self.assertEqual(cleaned, {"currency": "EUR", "vat_bps": "2000"})

    def test_settings_unknown_key(self):
        with self.assertRaises(ValidationError):
            d.validate_settings({"nope": "1"})

    def test_settings_int_out_of_range(self):
        with self.assertRaises(ValidationError):
            d.validate_settings({"deposit_percent": "101"})

    def test_settings_int_garbage(self):
        with self.assertRaises(ValidationError):
            d.validate_settings({"vat_bps": "abc"})


class SettingsServiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_defaults(self):
        settings = self.svc.settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["deposit_percent"], "30")

    def test_update_settings(self):
        self.svc.update_settings(business_name="Northlight",
                                 currency="EUR")
        self.assertEqual(self.svc.settings()["business_name"],
                         "Northlight")

    def test_internal_setting_blocked(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(demo_seeded="1")

    def test_today_uses_studio_timezone(self):
        self.svc.update_settings(timezone="Pacific/Auckland")
        # 2026-12-21 12:00 UTC is already 2026-12-22 in Auckland.
        self.assertEqual(self.svc.today().isoformat(), "2026-12-22")

    def test_today_utc(self):
        self.assertEqual(self.svc.today().isoformat(), "2026-12-21")


if __name__ == "__main__":
    unittest.main()
