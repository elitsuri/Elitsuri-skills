import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from timedesk.domain import (
    VAT_RATE,
    billable_seconds,
    entry_amount,
    evaluate_alerts,
    format_duration,
    format_hours,
    format_money,
    hours_decimal,
    month_bounds,
    parse_clock,
    parse_date,
    parse_datetime,
    parse_rate,
    quantize_cents,
    validate_description,
    validate_email,
    validate_month,
    validate_name,
    validate_rounding_minutes,
    week_start_sunday,
)
from timedesk.errors import ValidationError

UTC = timezone.utc


class MoneyMathTests(unittest.TestCase):
    def test_vat_rate_is_18_percent(self):
        self.assertEqual(VAT_RATE, Decimal("0.18"))

    def test_quantize_half_up(self):
        self.assertEqual(quantize_cents(Decimal("1.005")), Decimal("1.01"))
        self.assertEqual(quantize_cents(Decimal("1.004")), Decimal("1.00"))
        self.assertEqual(quantize_cents(Decimal("2.675")), Decimal("2.68"))

    def test_entry_amount_exact_hour(self):
        self.assertEqual(entry_amount(3600, Decimal("280")), Decimal("280.00"))

    def test_entry_amount_half_hour(self):
        self.assertEqual(entry_amount(1800, Decimal("280")), Decimal("140.00"))

    def test_entry_amount_uses_exact_seconds_not_display_hours(self):
        # 40 min at 320/h = 213.333... -> 213.33 (display hours 0.67 would
        # wrongly give 214.40).
        self.assertEqual(entry_amount(2400, Decimal("320")), Decimal("213.33"))

    def test_entry_amount_one_second(self):
        self.assertEqual(entry_amount(1, Decimal("360")), Decimal("0.10"))

    def test_entry_amount_non_billable_is_zero(self):
        self.assertEqual(
            entry_amount(3600, Decimal("280"), billable=False), Decimal("0.00")
        )

    def test_entry_amount_zero_seconds(self):
        self.assertEqual(entry_amount(0, Decimal("280")), Decimal("0.00"))

    def test_entry_amount_half_cent_rounds_up(self):
        # 90 seconds at 100/h = 2.50 exactly; 45s at 100 = 1.25;
        # 9 seconds at 200/h = 0.50; 1s at 18/h = 0.005 -> 0.01
        self.assertEqual(entry_amount(1, Decimal("18")), Decimal("0.01"))

    def test_parse_rate_int_and_text(self):
        self.assertEqual(parse_rate("280"), Decimal("280.00"))
        self.assertEqual(parse_rate(280), Decimal("280.00"))
        self.assertEqual(parse_rate("249.90"), Decimal("249.90"))

    def test_parse_rate_quantizes_to_cents(self):
        self.assertEqual(parse_rate("100.005"), Decimal("100.01"))

    def test_parse_rate_rejects_zero_and_negative(self):
        for bad in ("0", "-5", "0.001"):
            with self.assertRaises(ValidationError):
                parse_rate(bad)

    def test_parse_rate_rejects_float(self):
        with self.assertRaises(ValidationError):
            parse_rate(249.9)

    def test_parse_rate_rejects_garbage_and_huge(self):
        for bad in ("abc", "", None, "100001", "NaN", "Infinity"):
            with self.assertRaises(ValidationError):
                parse_rate(bad)

    def test_format_money(self):
        self.assertEqual(format_money(Decimal("1234.5")), "₪1,234.50")
        self.assertEqual(format_money(Decimal("0")), "₪0.00")


class DurationTests(unittest.TestCase):
    def test_billable_seconds_no_rounding(self):
        self.assertEqual(billable_seconds(1234, 0), 1234)

    def test_billable_seconds_rounds_up_to_increment(self):
        self.assertEqual(billable_seconds(61, 6), 360)
        self.assertEqual(billable_seconds(360, 6), 360)
        self.assertEqual(billable_seconds(361, 6), 720)
        self.assertEqual(billable_seconds(47 * 60, 15), 3600)

    def test_billable_seconds_zero_stays_zero(self):
        self.assertEqual(billable_seconds(0, 15), 0)

    def test_billable_seconds_rejects_negative(self):
        with self.assertRaises(ValidationError):
            billable_seconds(-1, 0)

    def test_billable_seconds_rejects_bad_increment(self):
        with self.assertRaises(ValidationError):
            billable_seconds(60, 7)

    def test_hours_decimal(self):
        self.assertEqual(hours_decimal(3600), Decimal("1.00"))
        self.assertEqual(hours_decimal(5400), Decimal("1.50"))
        self.assertEqual(hours_decimal(2400), Decimal("0.67"))
        self.assertEqual(hours_decimal(0), Decimal("0.00"))

    def test_format_hours(self):
        self.assertEqual(format_hours(5760), "1.60")

    def test_format_duration(self):
        self.assertEqual(format_duration(0), "0:00:00")
        self.assertEqual(format_duration(3661), "1:01:01")
        self.assertEqual(format_duration(90061), "25:01:01")
        self.assertEqual(format_duration(-61), "-0:01:01")

    def test_validate_rounding_minutes(self):
        for ok in (0, 1, 5, 6, 10, 15, 30, "6"):
            self.assertIn(validate_rounding_minutes(ok), (0, 1, 5, 6, 10, 15, 30))
        for bad in (2, 7, 60, -5, "x", None):
            with self.assertRaises(ValidationError):
                validate_rounding_minutes(bad)


class ValidationTests(unittest.TestCase):
    def test_validate_name_trims_and_collapses(self):
        self.assertEqual(validate_name("  Northwind   Studio "), "Northwind Studio")

    def test_validate_name_rejects_empty_and_long(self):
        for bad in ("", "   ", None, 42, "x" * 121):
            with self.assertRaises(ValidationError):
                validate_name(bad)

    def test_validate_name_allows_hebrew(self):
        self.assertEqual(validate_name("סטודיו צפון"), "סטודיו צפון")

    def test_validate_email(self):
        self.assertEqual(validate_email("a@b.co"), "a@b.co")
        self.assertIsNone(validate_email(""))
        self.assertIsNone(validate_email(None))
        for bad in ("nope", "a@b", "a b@c.co", "@c.co"):
            with self.assertRaises(ValidationError):
                validate_email(bad)

    def test_validate_description(self):
        self.assertEqual(validate_description(None), "")
        self.assertEqual(validate_description("  work  "), "work")
        with self.assertRaises(ValidationError):
            validate_description("x" * 501)

    def test_validate_month(self):
        self.assertEqual(validate_month("2026-12"), "2026-12")
        for bad in ("2026-13", "2026-00", "26-12", "2026/12", "", None):
            with self.assertRaises(ValidationError):
                validate_month(bad)

    def test_month_bounds(self):
        self.assertEqual(month_bounds("2026-12"),
                         (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(month_bounds("2024-02"),
                         (date(2024, 2, 1), date(2024, 2, 29)))
        self.assertEqual(month_bounds("2026-02"),
                         (date(2026, 2, 1), date(2026, 2, 28)))

    def test_parse_date(self):
        self.assertEqual(parse_date("2026-12-19"), date(2026, 12, 19))
        with self.assertRaises(ValidationError):
            parse_date("19/12/2026")

    def test_parse_clock(self):
        self.assertEqual(parse_clock("09:30").hour, 9)
        for bad in ("24:00", "9:60", "nine", "09"):
            with self.assertRaises(ValidationError):
                parse_clock(bad)

    def test_parse_datetime_naive_gets_timezone(self):
        parsed = parse_datetime("2026-12-19T09:00")
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(parsed.hour, 9)

    def test_parse_datetime_z_suffix(self):
        parsed = parse_datetime("2026-12-19T09:00:00Z")
        self.assertEqual(parsed.utcoffset().total_seconds(), 0)

    def test_parse_datetime_rejects_garbage(self):
        with self.assertRaises(ValidationError):
            parse_datetime("tomorrow-ish")

    def test_week_start_sunday(self):
        # 2026-12-19 is a Saturday; its week started Sunday 2026-12-13.
        self.assertEqual(week_start_sunday(date(2026, 12, 19)), date(2026, 12, 13))
        self.assertEqual(week_start_sunday(date(2026, 12, 13)), date(2026, 12, 13))
        self.assertEqual(week_start_sunday(date(2026, 12, 14)), date(2026, 12, 13))


def _alerts(now, started=None, started_today=False, entries=0, **kw):
    return evaluate_alerts(
        now=now, running_started_at=started,
        timer_started_today=started_today, entries_today=entries, **kw,
    )


class AlertTests(unittest.TestCase):
    # 2026-12-20 is a Sunday (a default workday); 2026-12-19 Saturday.
    def test_long_timer_alert_over_threshold(self):
        now = datetime(2026, 12, 20, 14, 0, tzinfo=UTC)
        started = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
        codes = [a.code for a in _alerts(now, started)]
        self.assertEqual(codes, ["LONG_TIMER"])

    def test_long_timer_exactly_at_threshold_no_alert(self):
        now = datetime(2026, 12, 20, 13, 0, tzinfo=UTC)
        started = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
        self.assertEqual(_alerts(now, started), [])

    def test_long_timer_custom_threshold(self):
        now = datetime(2026, 12, 20, 10, 30, tzinfo=UTC)
        started = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
        alerts = _alerts(now, started, long_timer_hours=Decimal("1"))
        self.assertEqual([a.code for a in alerts], ["LONG_TIMER"])
        self.assertEqual(alerts[0].elapsed_seconds, 5400)

    def test_running_overnight_alert(self):
        now = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
        started = datetime(2026, 12, 19, 23, 0, tzinfo=UTC)
        codes = [a.code for a in _alerts(now, started)]
        self.assertIn("RUNNING_OVERNIGHT", codes)

    def test_no_timer_today_after_alert_time_on_workday(self):
        now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)  # Sunday 10:00
        codes = [a.code for a in _alerts(now)]
        self.assertEqual(codes, ["NO_TIMER_TODAY"])

    def test_no_timer_today_before_alert_time(self):
        now = datetime(2026, 12, 20, 9, 59, tzinfo=UTC)
        self.assertEqual(_alerts(now), [])

    def test_no_timer_today_not_on_weekend(self):
        now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)  # Saturday
        self.assertEqual(_alerts(now), [])

    def test_no_timer_today_suppressed_by_entry(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        self.assertEqual(_alerts(now, entries=1), [])

    def test_no_timer_today_suppressed_by_timer_started(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        self.assertEqual(_alerts(now, started_today=True), [])

    def test_no_timer_alert_while_timer_running(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        started = datetime(2026, 12, 20, 11, 0, tzinfo=UTC)
        self.assertEqual(_alerts(now, started), [])

    def test_custom_workdays_and_alert_time(self):
        now = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)  # Saturday
        alerts = _alerts(now, workdays=(5,), workday_alert_time="08:30")
        self.assertEqual([a.code for a in alerts], ["NO_TIMER_TODAY"])

    def test_alert_messages_bilingual(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        alert = _alerts(now)[0]
        self.assertTrue(alert.message_en)
        self.assertTrue(any("\u0590" <= c <= "\u05ff" for c in alert.message_he))


if __name__ == "__main__":
    unittest.main()
