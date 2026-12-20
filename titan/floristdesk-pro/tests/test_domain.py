import unittest
from datetime import date, datetime

from helpers import make_service  # noqa: F401  (sets sys.path)
from floristdesk import domain as d
from floristdesk.errors import ValidationError


class VatTests(unittest.TestCase):
    def test_vat_split_known(self):
        self.assertEqual(d.vat_split(11800), (10000, 1800, 11800))

    def test_vat_split_zero(self):
        self.assertEqual(d.vat_split(0), (0, 0, 0))

    def test_vat_split_one_cent(self):
        net, vat, gross = d.vat_split(1)
        self.assertEqual(net + vat, gross)

    def test_vat_split_half_up(self):
        # 59 / 1.18 = 50 exactly
        self.assertEqual(d.vat_split(59), (50, 9, 59))

    def test_vat_add_known(self):
        self.assertEqual(d.vat_add(10000), (10000, 1800, 11800))

    def test_vat_add_half_up(self):
        # 25 * 0.18 = 4.5 -> 5
        self.assertEqual(d.vat_add(25), (25, 5, 30))

    def test_vat_roundtrip_invariant(self):
        for gross in range(0, 5000, 37):
            net, vat, total = d.vat_split(gross)
            self.assertEqual(net + vat, total)
            self.assertEqual(total, gross)

    def test_vat_negative_rejected(self):
        with self.assertRaises(ValidationError):
            d.vat_split(-1)

    def test_vat_float_rejected(self):
        with self.assertRaises(ValidationError):
            d.vat_add(10.5)

    def test_vat_bool_rejected(self):
        with self.assertRaises(ValidationError):
            d.vat_split(True)


class MoneyTests(unittest.TestCase):
    def test_percent_of_half_up(self):
        self.assertEqual(d.percent_of(101, 50), 51)

    def test_percent_of_zero(self):
        self.assertEqual(d.percent_of(10000, 0), 0)

    def test_percent_of_full(self):
        self.assertEqual(d.percent_of(12345, 100), 12345)

    def test_percent_over_100_rejected(self):
        with self.assertRaises(ValidationError):
            d.percent_of(100, 101)

    def test_discount_gross(self):
        self.assertEqual(d.discount_gross(10000, 20), 8000)

    def test_discount_half_up(self):
        self.assertEqual(d.discount_gross(101, 50), 51)

    def test_line_gross(self):
        self.assertEqual(d.line_gross_cents(3, 1000, 10), 2700)

    def test_line_qty_zero_rejected(self):
        with self.assertRaises(ValidationError):
            d.line_gross_cents(0, 1000)

    def test_totals_from_lines(self):
        totals = d.totals_from_lines([(2, 11800, 0)], extras_cents=1180,
                                     deposit_percent=50)
        self.assertEqual(totals["subtotal_cents"], 23600)
        self.assertEqual(totals["gross_cents"], 24780)
        self.assertEqual(totals["net_cents"] + totals["vat_cents"], 24780)
        self.assertEqual(totals["deposit_required_cents"], 12390)

    def test_totals_discount(self):
        totals = d.totals_from_lines([(1, 10000, 25)])
        self.assertEqual(totals["discount_cents"], 2500)
        self.assertEqual(totals["gross_cents"], 7500)

    def test_arrangement_cost(self):
        self.assertEqual(
            d.arrangement_cost_cents([(12, 350), (5, 600)], [(1, 1200)]),
            4200 + 3000 + 1200)

    def test_margin_percent(self):
        # price 11800 gross -> net 10000; cost 6000 -> margin 40%
        self.assertEqual(d.margin_percent_x100(6000, 11800), 4000)

    def test_margin_negative(self):
        self.assertLess(d.margin_percent_x100(12000, 11800), 0)

    def test_margin_zero_price(self):
        self.assertEqual(d.margin_percent_x100(100, 0), 0)

    def test_markup_percent(self):
        self.assertEqual(d.markup_percent_x100(5000, 11800), 10000)

    def test_suggested_price_hits_margin(self):
        price = d.suggested_gross_price_cents(6000, 40)
        self.assertGreaterEqual(d.margin_percent_x100(6000, price), 4000)

    def test_suggested_price_zero_cost(self):
        self.assertEqual(d.suggested_gross_price_cents(0, 40), 0)

    def test_suggested_price_bad_margin(self):
        with self.assertRaises(ValidationError):
            d.suggested_gross_price_cents(100, 100)


class CancellationTests(unittest.TestCase):
    def test_72h_free(self):
        self.assertEqual(d.cancellation_fee(10000, 72), (0, 0))

    def test_100h_free(self):
        self.assertEqual(d.cancellation_fee_percent(100), 0)

    def test_48h_quarter(self):
        self.assertEqual(d.cancellation_fee(10000, 48), (25, 2500))

    def test_71h_quarter(self):
        self.assertEqual(d.cancellation_fee_percent(71), 25)

    def test_24h_half(self):
        self.assertEqual(d.cancellation_fee(10000, 24), (50, 5000))

    def test_47h_half(self):
        self.assertEqual(d.cancellation_fee_percent(47), 50)

    def test_23h_full(self):
        self.assertEqual(d.cancellation_fee(10000, 23), (100, 10000))

    def test_zero_hours_full(self):
        self.assertEqual(d.cancellation_fee_percent(0), 100)

    def test_negative_hours_full(self):
        self.assertEqual(d.cancellation_fee_percent(-5), 100)

    def test_fee_rounds_half_up(self):
        self.assertEqual(d.cancellation_fee(101, 48), (25, 25))


class DateTests(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(d.parse_date("2027-01-15"), date(2027, 1, 15))

    def test_parse_date_object(self):
        self.assertEqual(d.parse_date(date(2027, 1, 15)), date(2027, 1, 15))

    def test_parse_date_bad(self):
        with self.assertRaises(ValidationError):
            d.parse_date("15/01/2027")

    def test_parse_datetime_space(self):
        self.assertEqual(d.parse_datetime("2027-01-15 10:30"),
                         datetime(2027, 1, 15, 10, 30))

    def test_parse_datetime_date_only(self):
        self.assertEqual(d.parse_datetime("2027-01-15"),
                         datetime(2027, 1, 15))

    def test_parse_datetime_z_converts(self):
        result = d.parse_datetime("2027-01-15T10:00:00Z")
        self.assertIsNone(result.tzinfo)

    def test_parse_datetime_bad(self):
        with self.assertRaises(ValidationError):
            d.parse_datetime("tomorrow")

    def test_parse_time_of_day(self):
        self.assertEqual(d.parse_time_of_day("09:30"), "09:30")

    def test_parse_time_of_day_bad(self):
        with self.assertRaises(ValidationError):
            d.parse_time_of_day("25:00")

    def test_add_months_clamp(self):
        self.assertEqual(d.add_months(date(2027, 1, 31), 1),
                         date(2027, 2, 28))

    def test_add_months_year(self):
        self.assertEqual(d.add_months(date(2027, 12, 15), 1),
                         date(2028, 1, 15))

    def test_next_weekly(self):
        self.assertEqual(
            d.next_subscription_date(date(2027, 1, 1), "weekly"),
            date(2027, 1, 8))

    def test_next_biweekly(self):
        self.assertEqual(
            d.next_subscription_date(date(2027, 1, 1), "biweekly"),
            date(2027, 1, 15))

    def test_next_monthly(self):
        self.assertEqual(
            d.next_subscription_date(date(2027, 1, 31), "monthly"),
            date(2027, 2, 28))

    def test_next_bad_frequency(self):
        with self.assertRaises(ValidationError):
            d.next_subscription_date(date(2027, 1, 1), "daily")

    def test_expiry_date(self):
        self.assertEqual(d.expiry_date(date(2027, 1, 1), 7),
                         date(2027, 1, 8))

    def test_whole_hours_between(self):
        self.assertEqual(d.whole_hours_between(
            datetime(2027, 1, 1, 10, 0), datetime(2027, 1, 2, 11, 30)), 25)

    def test_whole_hours_negative(self):
        self.assertLess(d.whole_hours_between(
            datetime(2027, 1, 2), datetime(2027, 1, 1)), 0)

    def test_overlaps_true(self):
        self.assertTrue(d.overlaps("a", "c", "b", "d"))

    def test_overlaps_back_to_back(self):
        self.assertFalse(d.overlaps(
            datetime(2027, 1, 1, 9), datetime(2027, 1, 1, 12),
            datetime(2027, 1, 1, 12), datetime(2027, 1, 1, 15)))


class ValidationTests(unittest.TestCase):
    def test_validate_name_strips(self):
        self.assertEqual(d.validate_name("  Rose "), "Rose")

    def test_validate_name_empty(self):
        with self.assertRaises(ValidationError):
            d.validate_name("   ")

    def test_validate_phone_ok(self):
        self.assertEqual(d.validate_phone("050-1234567"), "050-1234567")

    def test_validate_phone_bad(self):
        with self.assertRaises(ValidationError):
            d.validate_phone("call me")

    def test_validate_email_ok(self):
        self.assertEqual(d.validate_email("a@example.com"), "a@example.com")

    def test_validate_email_bad(self):
        with self.assertRaises(ValidationError):
            d.validate_email("a@b")

    def test_validate_choice_bad(self):
        with self.assertRaises(ValidationError):
            d.validate_choice("x", "kind", ("a", "b"))

    def test_validate_int_bool(self):
        with self.assertRaises(ValidationError):
            d.validate_int(True, "qty")

    def test_control_chars_rejected(self):
        with self.assertRaises(ValidationError):
            d.validate_text("bad\x01text", "notes")

    def test_labor_cost(self):
        self.assertEqual(d.labor_cost_cents(
            datetime(2027, 1, 1, 9), datetime(2027, 1, 1, 17), 5000),
            40000)

    def test_labor_cost_bad_range(self):
        with self.assertRaises(ValidationError):
            d.labor_cost_cents(datetime(2027, 1, 1, 9),
                               datetime(2027, 1, 1, 9), 5000)

    def test_aging_buckets(self):
        self.assertEqual(d.aging_bucket(0), "current")
        self.assertEqual(d.aging_bucket(30), "1_30")
        self.assertEqual(d.aging_bucket(31), "31_60")
        self.assertEqual(d.aging_bucket(90), "61_90")
        self.assertEqual(d.aging_bucket(91), "over_90")

    def test_waste_percent(self):
        self.assertEqual(d.waste_percent_x100(10, 200), 500)

    def test_waste_percent_zero_received(self):
        self.assertEqual(d.waste_percent_x100(10, 0), 0)


if __name__ == "__main__":
    unittest.main()
