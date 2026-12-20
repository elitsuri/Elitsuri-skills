"""Domain math: VAT, money, milli quantities, food cost, fees."""

import unittest
from datetime import date, datetime

from helpers import make_service  # noqa: F401  (sets sys.path)

from bakerydesk.domain import (
    aging_bucket,
    batch_cost_cents,
    cancellation_fee,
    cancellation_fee_percent,
    discount_gross,
    food_cost_percent_x100,
    format_milli,
    labor_cost_cents,
    line_gross_cents,
    margin_cents,
    order_totals,
    overlaps,
    parse_date,
    parse_datetime,
    parse_milli,
    percent_of,
    round_half_up_div,
    scaled_requirement_milli,
    suggested_gross_price_cents,
    unit_cost_cents,
    vat_add,
    vat_split,
    waste_percent_x100,
)
from bakerydesk.errors import ValidationError


class VatTests(unittest.TestCase):
    def test_vat_split_exact_118(self):
        self.assertEqual(vat_split(11800), (10000, 1800, 11800))

    def test_vat_split_rounding(self):
        net, vat, gross = vat_split(100)
        self.assertEqual((net, vat, gross), (85, 15, 100))

    def test_vat_split_zero(self):
        self.assertEqual(vat_split(0), (0, 0, 0))

    def test_vat_add_exact(self):
        self.assertEqual(vat_add(10000), (10000, 1800, 11800))

    def test_vat_add_rounds_half_up(self):
        # 25 * 18 / 100 = 4.5 -> 5
        self.assertEqual(vat_add(25), (25, 5, 30))

    def test_net_plus_vat_always_gross(self):
        for gross in range(0, 5000, 37):
            net, vat, total = vat_split(gross)
            self.assertEqual(net + vat, total)
            self.assertEqual(total, gross)

    def test_vat_rejects_negative(self):
        with self.assertRaises(ValidationError):
            vat_split(-1)

    def test_vat_rejects_float(self):
        with self.assertRaises(ValidationError):
            vat_add(10.5)

    def test_vat_rejects_bool(self):
        with self.assertRaises(ValidationError):
            vat_split(True)


class MoneyTests(unittest.TestCase):
    def test_percent_of(self):
        self.assertEqual(percent_of(10000, 30), 3000)

    def test_percent_of_rounds_half_up(self):
        self.assertEqual(percent_of(105, 50), 53)

    def test_percent_of_zero(self):
        self.assertEqual(percent_of(9999, 0), 0)

    def test_percent_of_full(self):
        self.assertEqual(percent_of(9999, 100), 9999)

    def test_percent_of_rejects_over_100(self):
        with self.assertRaises(ValidationError):
            percent_of(100, 101)

    def test_discount_gross(self):
        self.assertEqual(discount_gross(10000, 20), 8000)

    def test_discount_gross_rounding(self):
        self.assertEqual(discount_gross(999, 10), 899)

    def test_discount_gross_zero_percent(self):
        self.assertEqual(discount_gross(1234, 0), 1234)

    def test_line_gross(self):
        self.assertEqual(line_gross_cents(3, 1400), 4200)

    def test_line_gross_with_discount(self):
        self.assertEqual(line_gross_cents(10, 2000, 15), 17000)

    def test_line_gross_rejects_zero_qty(self):
        with self.assertRaises(ValidationError):
            line_gross_cents(0, 100)

    def test_round_half_up_negative(self):
        self.assertEqual(round_half_up_div(-5, 2), -3)


class OrderTotalsTests(unittest.TestCase):
    def test_basic_totals(self):
        totals = order_totals(qty=1, unit_price_cents=11800)
        self.assertEqual(totals["gross_cents"], 11800)
        self.assertEqual(totals["net_cents"], 10000)
        self.assertEqual(totals["vat_cents"], 1800)

    def test_deposit_default_half(self):
        totals = order_totals(qty=1, unit_price_cents=20000)
        self.assertEqual(totals["deposit_required_cents"], 10000)

    def test_discount_before_extras(self):
        totals = order_totals(qty=2, unit_price_cents=10000,
                              discount_percent=10, extras_cents=500)
        self.assertEqual(totals["subtotal_cents"], 20000)
        self.assertEqual(totals["discount_cents"], 2000)
        self.assertEqual(totals["gross_cents"], 18500)

    def test_net_plus_vat_equals_gross(self):
        totals = order_totals(qty=3, unit_price_cents=7777,
                              discount_percent=7, extras_cents=333)
        self.assertEqual(totals["net_cents"] + totals["vat_cents"],
                         totals["gross_cents"])

    def test_deposit_percent_custom(self):
        totals = order_totals(qty=1, unit_price_cents=10000,
                              deposit_percent=30)
        self.assertEqual(totals["deposit_required_cents"], 3000)


class MilliTests(unittest.TestCase):
    def test_parse_int(self):
        self.assertEqual(parse_milli(5), 5000)

    def test_parse_decimal_string(self):
        self.assertEqual(parse_milli("0.35"), 350)

    def test_parse_float(self):
        self.assertEqual(parse_milli(2.4), 2400)

    def test_parse_rejects_four_decimals(self):
        with self.assertRaises(ValidationError):
            parse_milli("0.0001")

    def test_parse_rejects_negative(self):
        with self.assertRaises(ValidationError):
            parse_milli(-1)

    def test_parse_rejects_text(self):
        with self.assertRaises(ValidationError):
            parse_milli("lots")

    def test_parse_rejects_bool(self):
        with self.assertRaises(ValidationError):
            parse_milli(True)

    def test_format_whole(self):
        self.assertEqual(format_milli(5000), "5")

    def test_format_fraction(self):
        self.assertEqual(format_milli(350), "0.35")

    def test_format_negative(self):
        self.assertEqual(format_milli(-1500), "-1.5")

    def test_format_zero(self):
        self.assertEqual(format_milli(0), "0")


class FoodCostTests(unittest.TestCase):
    def test_batch_cost(self):
        # 2 kg at 500c + 0.5 kg at 1000c = 1000 + 500
        self.assertEqual(batch_cost_cents([(2000, 500), (500, 1000)]), 1500)

    def test_batch_cost_rounds_once(self):
        # 3 lines of 0.001 kg at 400c = 0.4c each; exact sum 1.2 -> 1
        self.assertEqual(batch_cost_cents([(1, 400)] * 3), 1)

    def test_batch_cost_empty(self):
        self.assertEqual(batch_cost_cents([]), 0)

    def test_unit_cost(self):
        self.assertEqual(unit_cost_cents(1500, 10), 150)

    def test_unit_cost_rounds_half_up(self):
        self.assertEqual(unit_cost_cents(155, 10), 16)

    def test_food_cost_percent(self):
        # unit cost 300, gross 1180 -> net 1000 -> 30.00%
        self.assertEqual(food_cost_percent_x100(300, 1180), 3000)

    def test_food_cost_zero_price(self):
        self.assertEqual(food_cost_percent_x100(300, 0), 0)

    def test_margin(self):
        self.assertEqual(margin_cents(300, 1180), 700)

    def test_margin_negative(self):
        self.assertEqual(margin_cents(1200, 1180), -200)

    def test_suggested_price_hits_target(self):
        price = suggested_gross_price_cents(300, 30)
        self.assertLessEqual(food_cost_percent_x100(300, price), 3000)

    def test_suggested_price_zero_cost(self):
        self.assertEqual(suggested_gross_price_cents(0, 30), 0)

    def test_suggested_price_rejects_zero_target(self):
        with self.assertRaises(ValidationError):
            suggested_gross_price_cents(300, 0)

    def test_scaled_requirement(self):
        self.assertEqual(scaled_requirement_milli(350, 4), 1400)

    def test_waste_percent(self):
        self.assertEqual(waste_percent_x100(5, 100), 500)

    def test_waste_percent_no_production(self):
        self.assertEqual(waste_percent_x100(5, 0), 0)


class CancellationTests(unittest.TestCase):
    def test_free_a_week_ahead(self):
        self.assertEqual(cancellation_fee_percent(7), 0)
        self.assertEqual(cancellation_fee_percent(30), 0)

    def test_quarter_three_days(self):
        self.assertEqual(cancellation_fee_percent(3), 25)
        self.assertEqual(cancellation_fee_percent(6), 25)

    def test_half_one_day(self):
        self.assertEqual(cancellation_fee_percent(1), 50)
        self.assertEqual(cancellation_fee_percent(2), 50)

    def test_full_same_day(self):
        self.assertEqual(cancellation_fee_percent(0), 100)

    def test_full_after_pickup(self):
        self.assertEqual(cancellation_fee_percent(-2), 100)

    def test_fee_amount(self):
        self.assertEqual(cancellation_fee(20000, 3), (25, 5000))


class TimeTests(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(parse_date("2027-01-15"), date(2027, 1, 15))

    def test_parse_date_invalid(self):
        with self.assertRaises(ValidationError):
            parse_date("15/01/2027")

    def test_parse_datetime_space(self):
        self.assertEqual(parse_datetime("2027-01-15 08:30"),
                         datetime(2027, 1, 15, 8, 30))

    def test_parse_datetime_date_only(self):
        self.assertEqual(parse_datetime("2027-01-15"),
                         datetime(2027, 1, 15, 0, 0))

    def test_parse_datetime_invalid(self):
        with self.assertRaises(ValidationError):
            parse_datetime("tomorrow morning")

    def test_overlaps_true(self):
        self.assertTrue(overlaps("a", "c", "b", "d"))

    def test_overlaps_back_to_back_false(self):
        self.assertFalse(overlaps("a", "b", "b", "c"))

    def test_labor_cost(self):
        start = datetime(2027, 1, 1, 4, 0)
        end = datetime(2027, 1, 1, 12, 0)
        self.assertEqual(labor_cost_cents(start, end, 6000), 48000)

    def test_labor_cost_half_hour(self):
        start = datetime(2027, 1, 1, 4, 0)
        end = datetime(2027, 1, 1, 4, 30)
        self.assertEqual(labor_cost_cents(start, end, 6000), 3000)

    def test_labor_cost_rejects_empty(self):
        moment = datetime(2027, 1, 1, 4, 0)
        with self.assertRaises(ValidationError):
            labor_cost_cents(moment, moment, 6000)


class AgingTests(unittest.TestCase):
    def test_current(self):
        self.assertEqual(aging_bucket(0), "current")
        self.assertEqual(aging_bucket(-5), "current")

    def test_buckets(self):
        self.assertEqual(aging_bucket(30), "1_30")
        self.assertEqual(aging_bucket(31), "31_60")
        self.assertEqual(aging_bucket(61), "61_90")
        self.assertEqual(aging_bucket(91), "over_90")


if __name__ == "__main__":
    unittest.main()
