"""Pure domain rules: money, tax, dates, levels, settings."""
import unittest
from datetime import datetime

from helpers import YogaTestCase  # noqa: F401  (sets sys.path)
from yogadesk import domain as d
from yogadesk.errors import ValidationError


class MoneyTests(unittest.TestCase):
    def test_format_cents(self):
        self.assertEqual(d.format_cents(0), "0.00")
        self.assertEqual(d.format_cents(5), "0.05")
        self.assertEqual(d.format_cents(123456), "1,234.56")
        self.assertEqual(d.format_cents(-250), "-2.50")
        self.assertEqual(d.format_cents(1000, "ILS"), "10.00 ILS")

    def test_format_cents_rejects_float_and_bool(self):
        for bad in (1.5, True, "100", None):
            with self.assertRaises(ValidationError):
                d.format_cents(bad)

    def test_round_half_up(self):
        self.assertEqual(d.round_half_up_div(5, 2), 3)
        self.assertEqual(d.round_half_up_div(3, 2), 2)
        self.assertEqual(d.round_half_up_div(1, 3), 0)
        self.assertEqual(d.round_half_up_div(-5, 2), -3)
        with self.assertRaises(ValidationError):
            d.round_half_up_div(1, 0)

    def test_tax_exact(self):
        self.assertEqual(d.tax_cents(10000, 1700), 1700)
        self.assertEqual(d.tax_cents(9999, 1700), 1700)  # 1699.83 -> 1700
        self.assertEqual(d.tax_cents(1, 5000), 1)        # 0.5 rounds up
        self.assertEqual(d.tax_cents(1, 4999), 0)
        self.assertEqual(d.tax_cents(0, 1700), 0)
        self.assertEqual(d.tax_cents(10000, 0), 0)

    def test_tax_bounds(self):
        with self.assertRaises(ValidationError):
            d.tax_cents(100, 10001)
        with self.assertRaises(ValidationError):
            d.tax_cents(-1, 1700)
        with self.assertRaises(ValidationError):
            d.tax_cents(100.0, 1700)

    def test_percent_of_cents(self):
        self.assertEqual(d.percent_of_cents(45000, 1000), 4500)
        self.assertEqual(d.percent_of_cents(333, 3333), 111)
        with self.assertRaises(ValidationError):
            d.percent_of_cents(100, 10001)

    def test_per_credit_value(self):
        self.assertEqual(d.per_credit_value_cents(45000, 10), 4500)
        self.assertEqual(d.per_credit_value_cents(100, 3), 33)
        self.assertEqual(d.per_credit_value_cents(101, 2), 51)

    def test_percent_x100(self):
        self.assertEqual(d.percent_x100(1, 4), 2500)
        self.assertEqual(d.percent_x100(1, 0), 0)
        self.assertEqual(d.percent_x100(0, 5), 0)


class ValidationTests(unittest.TestCase):
    def test_require_text(self):
        self.assertEqual(d.require_text("  hi ", "x"), "hi")
        for bad in ("", "   ", None, 5, "x" * 501):
            with self.assertRaises(ValidationError):
                d.require_text(bad, "x")

    def test_require_int_rejects_bool_float_huge(self):
        for bad in (True, 1.0, "3", 10 ** 16):
            with self.assertRaises(ValidationError):
                d.require_int(bad, "x")
        self.assertEqual(d.require_int(-3, "x"), -3)

    def test_choice_normalizes(self):
        self.assertEqual(
            d.require_choice("All-Levels", d.LEVELS, "level"),
            "all_levels")
        self.assertEqual(
            d.require_choice("pilates reformer", d.SPECIALTIES, "s"),
            "pilates_reformer")
        with self.assertRaises(ValidationError):
            d.require_choice("ballet", d.SPECIALTIES, "s")

    def test_email(self):
        self.assertEqual(d.validate_email("A@Example.COM"),
                         "a@example.com")
        self.assertEqual(d.validate_email(""), "")
        for bad in ("nope", "a@b", "a b@c.com", "@x.com"):
            with self.assertRaises(ValidationError):
                d.validate_email(bad)

    def test_phone(self):
        self.assertEqual(d.validate_phone("+972-50-1234567"),
                         "+972-50-1234567")
        for bad in ("123", "call-me", "050-ABC"):
            with self.assertRaises(ValidationError):
                d.validate_phone(bad)

    def test_parse_date(self):
        self.assertEqual(d.parse_date("2026-02-28").isoformat(),
                         "2026-02-28")
        for bad in ("2026-02-30", "28/02/2026", "2026-2-8", ""):
            with self.assertRaises(ValidationError):
                d.parse_date(bad)

    def test_parse_datetime(self):
        self.assertEqual(d.parse_datetime("2026-02-02T18:00"),
                         datetime(2026, 2, 2, 18, 0))
        self.assertEqual(d.parse_datetime("2026-02-02 18:00:30"),
                         datetime(2026, 2, 2, 18, 0, 30))
        for bad in ("2026-02-02", "2026-02-02T25:00",
                    "2026-02-02T18:00+02:00"):
            with self.assertRaises(ValidationError):
                d.parse_datetime(bad)

    def test_parse_time(self):
        self.assertEqual(d.format_time(d.parse_time("07:05")), "07:05")
        for bad in ("7:05", "24:00", "12:60"):
            with self.assertRaises(ValidationError):
                d.parse_time(bad)

    def test_age_on(self):
        self.assertEqual(d.age_on("2000-02-03", "2026-02-02"), 25)
        self.assertEqual(d.age_on("2000-02-02", "2026-02-02"), 26)

    def test_overlaps_half_open(self):
        a = (datetime(2026, 2, 2, 10), datetime(2026, 2, 2, 11))
        b = (datetime(2026, 2, 2, 11), datetime(2026, 2, 2, 12))
        c = (datetime(2026, 2, 2, 10, 30), datetime(2026, 2, 2, 11, 30))
        self.assertFalse(d.overlaps(*a, *b))
        self.assertTrue(d.overlaps(*a, *c))

    def test_cancellation_outcome(self):
        starts = datetime(2026, 2, 3, 18, 0)
        self.assertEqual(d.cancellation_outcome(
            starts, datetime(2026, 2, 3, 10, 0), 8), "free")
        self.assertEqual(d.cancellation_outcome(
            starts, datetime(2026, 2, 3, 10, 1), 8), "late")
        self.assertEqual(d.cancellation_outcome(
            starts, datetime(2026, 2, 3, 17, 59), 0), "free")

    def test_level_allows(self):
        self.assertTrue(d.level_allows("beginner", "all_levels"))
        self.assertTrue(d.level_allows("beginner", "beginner"))
        self.assertFalse(d.level_allows("beginner", "advanced"))
        self.assertTrue(d.level_allows("advanced", "intermediate"))
        self.assertTrue(d.level_allows("all_levels", "advanced"))
        self.assertFalse(d.level_allows("intermediate", "advanced"))


class SettingTests(unittest.TestCase):
    def test_valid_settings(self):
        self.assertEqual(d.validate_setting("tax_rate_bps", "1700"),
                         "1700")
        self.assertEqual(d.validate_setting("waiver_required", "yes"),
                         "1")
        self.assertEqual(d.validate_setting("waiver_required", False),
                         "0")
        self.assertEqual(d.validate_setting("open_time", "06:30"),
                         "06:30")

    def test_invalid_settings(self):
        for key, value in (("nope", "1"), ("tax_rate_bps", "10001"),
                           ("free_cancel_hours", "-1"),
                           ("booking_window_days", "0"),
                           ("open_time", "25:00"),
                           ("waiver_required", "maybe"),
                           ("late_cancel_fee_cents", "abc")):
            with self.assertRaises(ValidationError, msg=key):
                d.validate_setting(key, value)


if __name__ == "__main__":
    unittest.main()
