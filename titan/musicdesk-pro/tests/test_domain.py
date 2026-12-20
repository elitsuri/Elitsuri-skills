"""Pure domain rules: money, dates, policy, validation."""
import unittest
from datetime import date, datetime

from helpers import make_service

from musicdesk.domain import (age_years, cancellation_outcome,
                              format_cents, minutes_between,
                              normalize_instruments, overlaps,
                              parse_date, parse_datetime, parse_time,
                              payroll_cents, percent_x100,
                              per_lesson_value_cents, rental_late_days,
                              round_half_up_div, validate_email,
                              weekday_index, within_working_hours,
                              working_minutes_per_day)
from musicdesk.errors import ValidationError


class MoneyTests(unittest.TestCase):
    def test_format_cents_basic(self):
        self.assertEqual(format_cents(0), "0.00")
        self.assertEqual(format_cents(5), "0.05")
        self.assertEqual(format_cents(123456), "1,234.56")

    def test_format_cents_negative(self):
        self.assertEqual(format_cents(-250), "-2.50")

    def test_format_cents_currency(self):
        self.assertEqual(format_cents(1000, "ILS"), "10.00 ILS")

    def test_format_cents_rejects_float(self):
        with self.assertRaises(ValidationError):
            format_cents(10.5)

    def test_format_cents_rejects_bool(self):
        with self.assertRaises(ValidationError):
            format_cents(True)

    def test_round_half_up(self):
        self.assertEqual(round_half_up_div(5, 2), 3)
        self.assertEqual(round_half_up_div(3, 2), 2)
        self.assertEqual(round_half_up_div(1, 3), 0)
        self.assertEqual(round_half_up_div(-5, 2), -3)

    def test_round_half_up_bad_denominator(self):
        with self.assertRaises(ValidationError):
            round_half_up_div(1, 0)

    def test_payroll_full_hour(self):
        self.assertEqual(payroll_cents(60, 12000), 12000)

    def test_payroll_45_minutes(self):
        self.assertEqual(payroll_cents(45, 12000), 9000)

    def test_payroll_rounds_half_up(self):
        # 25 min at 100.01/h = 4167.083.. -> 4167; 30 min at 3333 = 1666.5 -> 1667
        self.assertEqual(payroll_cents(30, 3333), 1667)

    def test_payroll_rejects_negative(self):
        with self.assertRaises(ValidationError):
            payroll_cents(-1, 100)
        with self.assertRaises(ValidationError):
            payroll_cents(30, -100)

    def test_per_lesson_value(self):
        self.assertEqual(per_lesson_value_cents(150000, 10), 15000)
        self.assertEqual(per_lesson_value_cents(100000, 3), 33333)

    def test_percent_x100(self):
        self.assertEqual(percent_x100(1, 4), 2500)
        self.assertEqual(percent_x100(0, 0), 0)
        self.assertEqual(percent_x100(5, 0), 0)


class DateTests(unittest.TestCase):
    def test_parse_date_iso(self):
        self.assertEqual(parse_date("2026-12-20"), date(2026, 12, 20))

    def test_parse_date_rejects_garbage(self):
        with self.assertRaises(ValidationError):
            parse_date("20/12/2026")

    def test_parse_datetime_space_separator(self):
        self.assertEqual(parse_datetime("2026-12-20 16:30"),
                         datetime(2026, 12, 20, 16, 30))

    def test_parse_datetime_rejects_date_only_garbage(self):
        with self.assertRaises(ValidationError):
            parse_datetime("tomorrow")

    def test_parse_time(self):
        self.assertEqual(parse_time("09:15").hour, 9)

    def test_parse_time_rejects_bad(self):
        with self.assertRaises(ValidationError):
            parse_time("25:00")

    def test_minutes_between(self):
        self.assertEqual(minutes_between("2026-01-01T10:00",
                                         "2026-01-01T10:45"), 45)

    def test_overlaps_true(self):
        self.assertTrue(overlaps("2026-01-01T10:00", "2026-01-01T11:00",
                                 "2026-01-01T10:30", "2026-01-01T11:30"))

    def test_overlaps_back_to_back_false(self):
        self.assertFalse(overlaps("2026-01-01T10:00", "2026-01-01T11:00",
                                  "2026-01-01T11:00", "2026-01-01T12:00"))

    def test_overlaps_contained(self):
        self.assertTrue(overlaps("2026-01-01T10:00", "2026-01-01T12:00",
                                 "2026-01-01T10:30", "2026-01-01T11:00"))

    def test_weekday_index_names(self):
        self.assertEqual(weekday_index("monday"), 0)
        self.assertEqual(weekday_index("Sunday"), 6)
        self.assertEqual(weekday_index(3), 3)

    def test_weekday_index_rejects(self):
        with self.assertRaises(ValidationError):
            weekday_index(7)
        with self.assertRaises(ValidationError):
            weekday_index("funday")

    def test_rental_late_days(self):
        self.assertEqual(rental_late_days("2026-01-10", "2026-01-13"), 3)
        self.assertEqual(rental_late_days("2026-01-10", "2026-01-09"), 0)

    def test_age_years(self):
        self.assertEqual(age_years("2016-06-15", "2026-06-14"), 9)
        self.assertEqual(age_years("2016-06-15", "2026-06-15"), 10)

    def test_age_future_birthdate(self):
        with self.assertRaises(ValidationError):
            age_years("2030-01-01", "2026-01-01")


class PolicyTests(unittest.TestCase):
    def test_teacher_cancel_grants_makeup(self):
        outcome = cancellation_outcome(
            "2026-01-10T16:00", "2026-01-10T15:00", "teacher", 24)
        self.assertTrue(outcome["grants_makeup"])
        self.assertFalse(outcome["charges_fee"])
        self.assertFalse(outcome["consumes_credit"])

    def test_school_cancel_grants_makeup(self):
        outcome = cancellation_outcome(
            "2026-01-10T16:00", "2026-01-10T15:59", "school", 24)
        self.assertTrue(outcome["grants_makeup"])

    def test_timely_student_cancel(self):
        outcome = cancellation_outcome(
            "2026-01-10T16:00", "2026-01-09T16:00", "student", 24)
        self.assertTrue(outcome["timely"])
        self.assertTrue(outcome["grants_makeup"])

    def test_late_student_cancel(self):
        outcome = cancellation_outcome(
            "2026-01-10T16:00", "2026-01-09T16:01", "student", 24)
        self.assertFalse(outcome["timely"])
        self.assertTrue(outcome["consumes_credit"])
        self.assertTrue(outcome["charges_fee"])
        self.assertFalse(outcome["grants_makeup"])

    def test_cancel_bad_actor(self):
        with self.assertRaises(ValidationError):
            cancellation_outcome("2026-01-10T16:00", "2026-01-09T16:00",
                                 "parent", 24)

    def test_within_working_hours(self):
        self.assertTrue(within_working_hours(
            "2026-01-10T08:00", "2026-01-10T21:00", "08:00", "21:00"))
        self.assertFalse(within_working_hours(
            "2026-01-10T07:59", "2026-01-10T09:00", "08:00", "21:00"))
        self.assertFalse(within_working_hours(
            "2026-01-10T20:00", "2026-01-11T09:00", "08:00", "21:00"))

    def test_working_minutes(self):
        self.assertEqual(working_minutes_per_day("08:00", "21:00"), 780)
        with self.assertRaises(ValidationError):
            working_minutes_per_day("21:00", "08:00")

    def test_normalize_instruments(self):
        self.assertEqual(normalize_instruments("Piano, theory ,piano"),
                         ["piano", "theory"])
        self.assertEqual(normalize_instruments(["Guitar", " bass "]),
                         ["guitar", "bass"])
        self.assertEqual(normalize_instruments(None), [])

    def test_validate_email(self):
        self.assertEqual(validate_email("a@b.co"), "a@b.co")
        self.assertEqual(validate_email(""), "")
        with self.assertRaises(ValidationError):
            validate_email("not-an-email")


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_defaults(self):
        settings = self.svc.get_settings()
        self.assertEqual(settings["free_cancel_hours"], "24")
        self.assertEqual(settings["open_time"], "08:00")

    def test_set_and_get(self):
        self.svc.set_setting("school_name", "Harmony Studio")
        self.assertEqual(self.svc.get_settings()["school_name"],
                         "Harmony Studio")

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("wifi_password", "x")

    def test_negative_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("free_cancel_hours", "-1")

    def test_non_integer_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("makeup_expiry_days", "soon")

    def test_close_before_open_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_setting("close_time", "07:00")

    def test_boolean_setting_normalized(self):
        self.svc.set_setting("late_cancel_consumes_credit", "no")
        self.assertEqual(
            self.svc.get_settings()["late_cancel_consumes_credit"], "0")
        with self.assertRaises(ValidationError):
            self.svc.set_setting("late_cancel_consumes_credit", "maybe")


if __name__ == "__main__":
    unittest.main()
