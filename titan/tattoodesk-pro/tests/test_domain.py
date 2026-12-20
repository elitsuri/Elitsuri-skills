"""Pure domain rules: age, money, dates, availability, validation."""
import unittest
from datetime import date, datetime

from helpers import TattooTestCase
from tattoodesk.domain import (
    age_on, bps_of, format_money, hourly_charge, overlaps, parse_date,
    parse_datetime, percent_of, validate_availability, validate_csv_choices,
    vat_on, within_availability)
from tattoodesk.errors import ValidationError


class AgeTests(unittest.TestCase):
    def test_birthday_counts(self):
        self.assertEqual(age_on(date(2008, 2, 2), date(2026, 2, 2)), 18)
    def test_day_before_birthday(self):
        self.assertEqual(age_on(date(2008, 2, 3), date(2026, 2, 2)), 17)
    def test_day_after_birthday(self):
        self.assertEqual(age_on(date(2008, 2, 1), date(2026, 2, 2)), 18)
    def test_leap_day_birthday(self):
        self.assertEqual(age_on(date(2000, 2, 29), date(2026, 2, 28)), 25)
    def test_newborn(self):
        self.assertEqual(age_on(date(2026, 2, 2), date(2026, 2, 2)), 0)
    def test_centenarian(self):
        self.assertEqual(age_on(date(1920, 1, 1), date(2026, 2, 2)), 106)


class MoneyTests(unittest.TestCase):
    def test_percent_exact(self): self.assertEqual(percent_of(10000, 30), 3000)
    def test_percent_rounds_half_up(self): self.assertEqual(percent_of(105, 50), 53)
    def test_percent_rounds_down_below_half(self): self.assertEqual(percent_of(104, 50), 52)
    def test_percent_zero(self): self.assertEqual(percent_of(10000, 0), 0)
    def test_percent_full(self): self.assertEqual(percent_of(9999, 100), 9999)
    def test_percent_rejects_over_100(self):
        with self.assertRaises(ValidationError): percent_of(100, 101)
    def test_percent_rejects_negative_cents(self):
        with self.assertRaises(ValidationError): percent_of(-1, 50)
    def test_bps_half(self): self.assertEqual(bps_of(10000, 5000), 5000)
    def test_bps_vat_17(self): self.assertEqual(vat_on(10000, 1700), 1700)
    def test_bps_rounding(self): self.assertEqual(bps_of(333, 3333), 111)
    def test_bps_rejects_over(self):
        with self.assertRaises(ValidationError): bps_of(100, 10001)
    def test_hourly_two_hours(self): self.assertEqual(hourly_charge(12000, 120), 24000)
    def test_hourly_half_hour(self): self.assertEqual(hourly_charge(12000, 30), 6000)
    def test_hourly_min_charge_wins(self): self.assertEqual(hourly_charge(12000, 15, 8000), 8000)
    def test_hourly_above_min(self): self.assertEqual(hourly_charge(12000, 90, 8000), 18000)
    def test_hourly_odd_minutes(self): self.assertEqual(hourly_charge(10000, 10), 1667)
    def test_hourly_rejects_zero_minutes(self):
        with self.assertRaises(ValidationError): hourly_charge(100, 0)
    def test_format_money(self): self.assertEqual(format_money(12345), "USD 123.45")
    def test_format_money_cents(self): self.assertEqual(format_money(5), "USD 0.05")
    def test_format_money_negative(self): self.assertEqual(format_money(-250), "-USD 2.50")
    def test_format_money_currency(self): self.assertEqual(format_money(100, "EUR"), "EUR 1.00")


class DateParseTests(unittest.TestCase):
    def test_parse_date(self): self.assertEqual(parse_date("2026-02-02"), date(2026, 2, 2))
    def test_parse_date_empty(self): self.assertIsNone(parse_date(""))
    def test_parse_date_required(self):
        with self.assertRaises(ValidationError): parse_date("", required=True)
    def test_parse_date_bad(self):
        with self.assertRaises(ValidationError): parse_date("02/02/2026")
    def test_parse_date_impossible(self):
        with self.assertRaises(ValidationError): parse_date("2026-02-30")
    def test_parse_datetime(self):
        self.assertEqual(parse_datetime("2026-02-02 10:30"), datetime(2026, 2, 2, 10, 30))
    def test_parse_datetime_t_separator(self):
        self.assertEqual(parse_datetime("2026-02-02T10:30"), datetime(2026, 2, 2, 10, 30))
    def test_parse_datetime_bad(self):
        with self.assertRaises(ValidationError): parse_datetime("tomorrow")


class OverlapTests(unittest.TestCase):
    def setUp(self):
        self.a = (datetime(2026, 2, 2, 10), datetime(2026, 2, 2, 11))
    def test_identical_overlaps(self): self.assertTrue(overlaps(*self.a, *self.a))
    def test_back_to_back_no_overlap(self):
        self.assertFalse(overlaps(*self.a, datetime(2026,2,2,11), datetime(2026,2,2,12)))
    def test_before_no_overlap(self):
        self.assertFalse(overlaps(*self.a, datetime(2026,2,2,9), datetime(2026,2,2,10)))
    def test_partial_overlap(self):
        self.assertTrue(overlaps(*self.a, datetime(2026,2,2,10,30), datetime(2026,2,2,12)))
    def test_contained_overlap(self):
        self.assertTrue(overlaps(*self.a, datetime(2026,2,2,10,15), datetime(2026,2,2,10,45)))


class AvailabilityTests(unittest.TestCase):
    def test_empty_means_unrestricted(self):
        self.assertTrue(within_availability({}, datetime(2026,2,2,3), datetime(2026,2,2,4)))
    def test_inside_window(self):
        av = {"monday": [["08:00", "21:00"]]}
        self.assertTrue(within_availability(av, datetime(2026,2,2,10), datetime(2026,2,2,11)))
    def test_outside_window(self):
        av = {"monday": [["08:00", "12:00"]]}
        self.assertFalse(within_availability(av, datetime(2026,2,2,13), datetime(2026,2,2,14)))
    def test_wrong_day(self):
        av = {"tuesday": [["08:00", "21:00"]]}
        self.assertFalse(within_availability(av, datetime(2026,2,2,10), datetime(2026,2,2,11)))
    def test_validate_ok(self):
        self.assertEqual(validate_availability({"monday": [["09:00","17:00"]]}),
                         {"monday": [["09:00","17:00"]]})
    def test_validate_bad_day(self):
        with self.assertRaises(ValidationError): validate_availability({"funday": []})
    def test_validate_bad_time(self):
        with self.assertRaises(ValidationError): validate_availability({"monday": [["9am","5pm"]]})
    def test_validate_reversed(self):
        with self.assertRaises(ValidationError): validate_availability({"monday": [["17:00","09:00"]]})
    def test_validate_overlapping_windows(self):
        with self.assertRaises(ValidationError):
            validate_availability({"monday": [["09:00","13:00"],["12:00","17:00"]]})
    def test_validate_not_dict(self):
        with self.assertRaises(ValidationError): validate_availability("monday")


class CsvChoiceTests(unittest.TestCase):
    def test_list_input(self):
        self.assertEqual(validate_csv_choices(["keloid","diabetes"],
                         ("keloid","diabetes"), "f"), "keloid,diabetes")
    def test_string_input_dedupes(self):
        self.assertEqual(validate_csv_choices("keloid, keloid", ("keloid",), "f"), "keloid")
    def test_empty(self): self.assertEqual(validate_csv_choices("", ("a",), "f"), "")
    def test_none(self): self.assertEqual(validate_csv_choices(None, ("a",), "f"), "")
    def test_unknown_rejected(self):
        with self.assertRaises(ValidationError):
            validate_csv_choices("bogus", ("keloid",), "f")


class SettingsTests(TattooTestCase):
    def test_defaults_present(self):
        s = self.svc.get_settings()
        self.assertEqual(s["min_age"], "18")
        self.assertEqual(s["default_deposit_percent"], "30")
    def test_set_business_name(self):
        self.svc.set_setting("business_name", "New Studio")
        self.assertEqual(self.svc.get_settings()["business_name"], "New Studio")
    def test_set_vat(self):
        self.svc.set_setting("vat_bps", "1700")
        self.assertEqual(self.svc.setting_int("vat_bps"), 1700)
    def test_vat_out_of_range(self):
        with self.assertRaises(ValidationError): self.svc.set_setting("vat_bps", "10001")
    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError): self.svc.set_setting("bogus", "1")
    def test_non_integer_rejected(self):
        with self.assertRaises(ValidationError): self.svc.set_setting("min_age", "abc")
    def test_min_age_range(self):
        with self.assertRaises(ValidationError): self.svc.set_setting("min_age", "200")
    def test_deposit_percent_range(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("default_deposit_percent", "101")
    def test_empty_business_name_rejected(self):
        with self.assertRaises(ValidationError): self.svc.set_setting("business_name", "  ")


if __name__ == "__main__":
    unittest.main()
