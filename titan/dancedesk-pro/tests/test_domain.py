import unittest
from datetime import datetime

from helpers import DanceTestCase  # noqa: F401  (sets sys.path)
from dancedesk.domain import (
    age_on, cancellation_outcome, floor_is_safe_for, format_cents,
    normalize_styles, overlaps, parse_date, parse_datetime, parse_time,
    payroll_cents, percent_x100, per_class_value_cents,
    round_half_up_div, validate_setting)
from dancedesk.errors import ValidationError


class MoneyTests(unittest.TestCase):
    def test_format_zero(self):
        self.assertEqual(format_cents(0), "0.00")

    def test_format_cents_only(self):
        self.assertEqual(format_cents(5), "0.05")

    def test_format_thousands(self):
        self.assertEqual(format_cents(123456), "1,234.56")

    def test_format_negative(self):
        self.assertEqual(format_cents(-250), "-2.50")

    def test_format_currency(self):
        self.assertEqual(format_cents(1000, "USD"), "10.00 USD")

    def test_format_rejects_float(self):
        with self.assertRaises(ValidationError):
            format_cents(10.5)

    def test_format_rejects_bool(self):
        with self.assertRaises(ValidationError):
            format_cents(True)

    def test_round_half_up_exact_half(self):
        self.assertEqual(round_half_up_div(5, 2), 3)

    def test_round_half_up_below_half(self):
        self.assertEqual(round_half_up_div(7, 3), 2)

    def test_round_half_up_negative(self):
        self.assertEqual(round_half_up_div(-5, 2), -3)

    def test_round_half_up_zero_denominator(self):
        with self.assertRaises(ValidationError):
            round_half_up_div(1, 0)

    def test_payroll_full_hour(self):
        self.assertEqual(payroll_cents(60, 12000), 12000)

    def test_payroll_half_hour(self):
        self.assertEqual(payroll_cents(30, 12000), 6000)

    def test_payroll_rounds_half_up(self):
        # 25 min at 100.01/hr = 4167.083.. -> 4167;  1 min at 90c/hr=1.5->2
        self.assertEqual(payroll_cents(1, 90), 2)

    def test_payroll_zero_minutes(self):
        self.assertEqual(payroll_cents(0, 12000), 0)

    def test_payroll_rejects_negative(self):
        with self.assertRaises(ValidationError):
            payroll_cents(-5, 12000)

    def test_per_class_value(self):
        self.assertEqual(per_class_value_cents(32000, 10), 3200)

    def test_per_class_value_rounding(self):
        self.assertEqual(per_class_value_cents(10000, 3), 3333)

    def test_percent_x100(self):
        self.assertEqual(percent_x100(1, 4), 2500)

    def test_percent_x100_zero_whole(self):
        self.assertEqual(percent_x100(5, 0), 0)


class DateTests(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(parse_date("2026-02-03").isoformat(),
                         "2026-02-03")

    def test_parse_date_invalid(self):
        with self.assertRaises(ValidationError):
            parse_date("03/02/2026")

    def test_parse_date_impossible(self):
        with self.assertRaises(ValidationError):
            parse_date("2026-02-30")

    def test_parse_datetime_minutes(self):
        self.assertEqual(parse_datetime("2026-02-03T17:30"),
                         datetime(2026, 2, 3, 17, 30))

    def test_parse_datetime_space_separator(self):
        self.assertEqual(parse_datetime("2026-02-03 17:30").hour, 17)

    def test_parse_datetime_invalid(self):
        with self.assertRaises(ValidationError):
            parse_datetime("tomorrow")

    def test_parse_time(self):
        self.assertEqual(parse_time("07:05").hour, 7)

    def test_parse_time_rejects_24h_overflow(self):
        with self.assertRaises(ValidationError):
            parse_time("24:00")

    def test_parse_time_rejects_single_digit(self):
        with self.assertRaises(ValidationError):
            parse_time("7:00")

    def test_age_on_birthday(self):
        self.assertEqual(age_on("2010-05-01", "2026-05-01"), 16)

    def test_age_day_before_birthday(self):
        self.assertEqual(age_on("2010-05-01", "2026-04-30"), 15)

    def test_age_before_birth_rejected(self):
        with self.assertRaises(ValidationError):
            age_on("2010-05-01", "2009-01-01")


class RuleTests(unittest.TestCase):
    def test_overlap_inside(self):
        self.assertTrue(overlaps(0, 10, 5, 15))

    def test_overlap_touching_endpoints_ok(self):
        self.assertFalse(overlaps(0, 10, 10, 20))

    def test_overlap_disjoint(self):
        self.assertFalse(overlaps(0, 10, 20, 30))

    def test_overlap_contained(self):
        self.assertTrue(overlaps(0, 30, 10, 20))

    def test_cancel_timely_boundary_inclusive(self):
        self.assertEqual(
            cancellation_outcome("2026-02-01T17:00",
                                 "2026-02-02T17:00", 24), "timely")

    def test_cancel_late_one_minute_past(self):
        self.assertEqual(
            cancellation_outcome("2026-02-01T17:01",
                                 "2026-02-02T17:00", 24), "late")

    def test_cancel_twelve_hour_default_window(self):
        self.assertEqual(
            cancellation_outcome("2026-02-02T05:00",
                                 "2026-02-02T17:00", 12), "timely")

    def test_floor_ballet_on_wood_unsafe(self):
        self.assertFalse(floor_is_safe_for("ballet", False, "wood"))

    def test_floor_ballet_on_sprung_safe(self):
        self.assertTrue(floor_is_safe_for("ballet", False, "sprung"))

    def test_floor_pointe_flag_on_concrete_unsafe(self):
        self.assertFalse(
            floor_is_safe_for("contemporary", True, "concrete"))

    def test_floor_hip_hop_on_wood_safe(self):
        self.assertTrue(floor_is_safe_for("hip_hop", False, "wood"))

    def test_normalize_styles_string(self):
        self.assertEqual(normalize_styles("Jazz, ballet"),
                         ("ballet", "jazz"))

    def test_normalize_styles_dedupes(self):
        self.assertEqual(normalize_styles(["tap", "tap"]), ("tap",))

    def test_normalize_styles_rejects_unknown(self):
        with self.assertRaises(ValidationError):
            normalize_styles(["underwater_basket_weaving"])

    def test_validate_setting_time(self):
        self.assertEqual(validate_setting("open_time", "08:00"),
                         ("open_time", "08:00"))

    def test_validate_setting_bad_time(self):
        with self.assertRaises(ValidationError):
            validate_setting("open_time", "8am")

    def test_validate_setting_unknown_key(self):
        with self.assertRaises(ValidationError):
            validate_setting("theme", "dark")

    def test_validate_setting_bool_normalized(self):
        self.assertEqual(validate_setting("waiver_required", "yes"),
                         ("waiver_required", "1"))

    def test_validate_setting_negative_fee_rejected(self):
        with self.assertRaises(ValidationError):
            validate_setting("late_cancel_fee_cents", "-5")


if __name__ == "__main__":
    unittest.main()
