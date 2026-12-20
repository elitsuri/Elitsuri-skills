import unittest
from datetime import date

from optidesk.domain import (
    add_months,
    format_pd,
    format_power,
    order_totals,
    overlaps,
    parse_pd,
    parse_power,
    spherical_equivalent_q,
    validate_eye,
    validate_working_hours,
    vat_add,
    vat_split,
    within_working_hours,
)
from optidesk.errors import ValidationError


class VatMathTests(unittest.TestCase):
    def test_split_exact_known_values(self):
        self.assertEqual(vat_split(11800), (10000, 1800))
        self.assertEqual(vat_split(0), (0, 0))
        self.assertEqual(vat_split(100), (85, 15))

    def test_split_parts_always_sum_to_gross(self):
        for gross in range(0, 5000, 37):
            net, vat = vat_split(gross)
            self.assertEqual(net + vat, gross)

    def test_split_negative_is_symmetric(self):
        net, vat = vat_split(-11800)
        self.assertEqual((net, vat), (-10000, -1800))

    def test_split_rejects_non_int(self):
        for bad in (10.5, "100", True, None):
            with self.assertRaises(ValidationError):
                vat_split(bad)

    def test_add_exact_known_values(self):
        self.assertEqual(vat_add(10000), (11800, 1800))
        self.assertEqual(vat_add(0), (0, 0))
        self.assertEqual(vat_add(100), (118, 18))

    def test_add_rounds_half_up(self):
        # 25 * 0.18 = 4.5 -> 5
        self.assertEqual(vat_add(25), (30, 5))

    def test_add_parts_sum(self):
        for net in range(0, 5000, 41):
            gross, vat = vat_add(net)
            self.assertEqual(net + vat, gross)

    def test_add_negative_symmetric(self):
        self.assertEqual(vat_add(-10000), (-11800, -1800))

    def test_split_of_add_round_trips_for_round_numbers(self):
        gross, _vat = vat_add(100000)
        self.assertEqual(vat_split(gross), (100000, 18000))

    def test_order_totals_inclusive(self):
        gross, net, vat = order_totals(11800, 0, True)
        self.assertEqual((gross, net, vat), (11800, 10000, 1800))

    def test_order_totals_exclusive(self):
        gross, net, vat = order_totals(10000, 0, False)
        self.assertEqual((gross, net, vat), (11800, 10000, 1800))

    def test_order_totals_discount_first(self):
        gross, net, vat = order_totals(20000, 2000, False)
        self.assertEqual((gross, net, vat), (21240, 18000, 3240))

    def test_order_totals_discount_cannot_exceed_total(self):
        with self.assertRaises(ValidationError):
            order_totals(1000, 1001, True)

    def test_order_totals_full_discount_is_zero(self):
        self.assertEqual(order_totals(5000, 5000, True), (0, 0, 0))


class PowerTests(unittest.TestCase):
    def test_parse_power_strings(self):
        self.assertEqual(parse_power("-2.50", "sph", -120, 120), -10)
        self.assertEqual(parse_power("+1.25", "sph", -120, 120), 5)
        self.assertEqual(parse_power("0", "sph", -120, 120), 0)

    def test_parse_power_numbers(self):
        self.assertEqual(parse_power(-2.25, "sph", -120, 120), -9)
        self.assertEqual(parse_power(3, "sph", -120, 120), 12)

    def test_parse_power_rejects_off_step(self):
        for bad in ("-2.30", "-2.1", 0.1, "-0.13"):
            with self.assertRaises(ValidationError):
                parse_power(bad, "sph", -120, 120)

    def test_parse_power_rejects_out_of_range(self):
        with self.assertRaises(ValidationError):
            parse_power("-30.25", "sph", -120, 120)
        with self.assertRaises(ValidationError):
            parse_power("30.25", "sph", -120, 120)

    def test_parse_power_bounds_inclusive(self):
        self.assertEqual(parse_power("-30.00", "sph", -120, 120), -120)
        self.assertEqual(parse_power("30.00", "sph", -120, 120), 120)

    def test_parse_power_rejects_garbage(self):
        for bad in ("abc", "", None, True, float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                parse_power(bad, "sph", -120, 120)

    def test_format_power(self):
        self.assertEqual(format_power(-10), "-2.50")
        self.assertEqual(format_power(5), "+1.25")
        self.assertEqual(format_power(0), "0.00")
        self.assertEqual(format_power(None), "-")

    def test_spherical_equivalent(self):
        # -2.50 sph, -1.00 cyl -> SE -3.00 = -24 eighths
        self.assertEqual(spherical_equivalent_q(-10, -4), -24)


class EyeValidationTests(unittest.TestCase):
    def test_plain_eye(self):
        eye = validate_eye("-2.50", 0, None, None, "r")
        self.assertEqual(eye, {"sph_q": -10, "cyl_q": 0, "axis": None,
                               "add_q": 0})

    def test_axis_required_with_cyl(self):
        with self.assertRaises(ValidationError):
            validate_eye("-2.50", "-0.75", None, None, "r")

    def test_axis_forbidden_without_cyl(self):
        with self.assertRaises(ValidationError):
            validate_eye("-2.50", 0, 180, None, "r")

    def test_axis_bounds(self):
        self.assertEqual(
            validate_eye("0", "-1.00", 0, None, "r")["axis"], 0)
        self.assertEqual(
            validate_eye("0", "-1.00", 180, None, "r")["axis"], 180)
        for bad in (-1, 181, 90.5, "90"):
            with self.assertRaises(ValidationError):
                validate_eye("0", "-1.00", bad, None, "r")

    def test_cyl_range(self):
        validate_eye("0", "-12.00", 90, None, "r")
        with self.assertRaises(ValidationError):
            validate_eye("0", "-12.25", 90, None, "r")

    def test_add_must_be_non_negative(self):
        with self.assertRaises(ValidationError):
            validate_eye("0", 0, None, "-0.25", "r")

    def test_add_max(self):
        validate_eye("0", 0, None, "+5.00", "r")
        with self.assertRaises(ValidationError):
            validate_eye("0", 0, None, "+5.25", "r")

    def test_add_off_step_rejected(self):
        with self.assertRaises(ValidationError):
            validate_eye("0", 0, None, "+1.10", "r")


class PdTests(unittest.TestCase):
    def test_parse_pd(self):
        self.assertEqual(parse_pd("63.5"), 635)
        self.assertEqual(parse_pd(64), 640)
        self.assertEqual(parse_pd("40.0"), 400)
        self.assertEqual(parse_pd("80.0"), 800)

    def test_pd_rejects_off_step(self):
        with self.assertRaises(ValidationError):
            parse_pd("63.3")

    def test_pd_rejects_out_of_range(self):
        for bad in ("39.5", "80.5", "0"):
            with self.assertRaises(ValidationError):
                parse_pd(bad)

    def test_format_pd(self):
        self.assertEqual(format_pd(635), "63.5")
        self.assertEqual(format_pd(None), "-")


class DateAndHoursTests(unittest.TestCase):
    def test_add_months_clamps_day(self):
        self.assertEqual(add_months(date(2026, 1, 31), 1),
                         date(2026, 2, 28))
        self.assertEqual(add_months(date(2026, 12, 20), 24),
                         date(2028, 12, 20))

    def test_add_months_zero(self):
        self.assertEqual(add_months(date(2026, 5, 5), 0),
                         date(2026, 5, 5))

    def test_working_hours_default(self):
        hours = validate_working_hours(None)
        self.assertNotIn("5", hours)  # Saturday closed

    def test_working_hours_rejects_bad(self):
        for bad in ({"7": "09:00-19:00"}, {"0": "19:00-09:00"},
                    {"0": "9-19"}, "not json", [1]):
            with self.assertRaises(ValidationError):
                validate_working_hours(bad)

    def test_within_working_hours(self):
        from datetime import datetime
        hours = validate_working_hours(None)
        monday = datetime(2027, 1, 4, 10, 0)  # Monday
        self.assertTrue(within_working_hours(
            hours, monday, datetime(2027, 1, 4, 10, 30)))
        self.assertFalse(within_working_hours(
            hours, datetime(2027, 1, 4, 18, 45),
            datetime(2027, 1, 4, 19, 15)))
        saturday = datetime(2027, 1, 9, 10, 0)
        self.assertFalse(within_working_hours(
            hours, saturday, datetime(2027, 1, 9, 10, 30)))

    def test_overlaps_touching_is_fine(self):
        self.assertFalse(overlaps("2027-01-04 10:00", "2027-01-04 10:30",
                                  "2027-01-04 10:30", "2027-01-04 11:00"))
        self.assertTrue(overlaps("2027-01-04 10:00", "2027-01-04 10:30",
                                 "2027-01-04 10:15", "2027-01-04 11:00"))


if __name__ == "__main__":
    unittest.main()
