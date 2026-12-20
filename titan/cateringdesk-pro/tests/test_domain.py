import unittest
from datetime import datetime

from cateringdesk.domain import (
    billable_guests, cancellation_fee, cancellation_fee_percent,
    format_milli, labor_cost_cents, normalize_phone, overlaps,
    parse_datetime, parse_milli, percent_of, quote_totals,
    round_half_up_div, validate_email, validate_phone, vat_add, vat_split,
)
from cateringdesk.errors import ValidationError


class VatMathTests(unittest.TestCase):
    def test_vat_add_exact(self):
        self.assertEqual(vat_add(10000), (10000, 1800, 11800))

    def test_vat_add_rounds_half_up(self):
        # 25 * 0.18 = 4.5 -> 5
        self.assertEqual(vat_add(25), (25, 5, 30))

    def test_vat_add_zero(self):
        self.assertEqual(vat_add(0), (0, 0, 0))

    def test_vat_split_exact(self):
        self.assertEqual(vat_split(11800), (10000, 1800, 11800))

    def test_vat_split_always_sums(self):
        for gross in range(0, 5000):
            net, vat, total = vat_split(gross)
            self.assertEqual(net + vat, total)
            self.assertEqual(total, gross)

    def test_vat_add_always_sums(self):
        for net in range(0, 5000):
            n, vat, gross = vat_add(net)
            self.assertEqual(n + vat, gross)

    def test_vat_rejects_negative(self):
        with self.assertRaises(ValidationError):
            vat_add(-1)
        with self.assertRaises(ValidationError):
            vat_split(-100)

    def test_vat_rejects_float(self):
        with self.assertRaises(ValidationError):
            vat_add(10.5)

    def test_percent_of_rounds_half_up(self):
        self.assertEqual(percent_of(101, 50), 51)  # 50.5 -> 51
        self.assertEqual(percent_of(100, 30), 30)

    def test_round_half_up_div_negative(self):
        self.assertEqual(round_half_up_div(-5, 2), -3)


class QuoteTotalsTests(unittest.TestCase):
    def test_basic_totals(self):
        totals = quote_totals(per_guest_cents=10000, billable_guests=10)
        self.assertEqual(totals["food_cents"], 100000)
        self.assertEqual(totals["net_cents"], 100000)
        self.assertEqual(totals["vat_cents"], 18000)
        self.assertEqual(totals["gross_cents"], 118000)
        self.assertEqual(totals["deposit_required_cents"], 35400)

    def test_extras_and_discount_before_vat(self):
        totals = quote_totals(per_guest_cents=10000, billable_guests=10,
                              extras_cents=20000, discount_cents=20000)
        self.assertEqual(totals["net_cents"], 100000)
        self.assertEqual(totals["gross_cents"], 118000)

    def test_discount_cannot_exceed_subtotal(self):
        with self.assertRaises(ValidationError):
            quote_totals(per_guest_cents=100, billable_guests=1,
                         discount_cents=101)

    def test_discount_equal_subtotal_zero_gross(self):
        totals = quote_totals(per_guest_cents=100, billable_guests=1,
                              discount_cents=100)
        self.assertEqual(totals["gross_cents"], 0)
        self.assertEqual(totals["deposit_required_cents"], 0)

    def test_zero_deposit_percent(self):
        totals = quote_totals(per_guest_cents=10000, billable_guests=2,
                              deposit_percent=0)
        self.assertEqual(totals["deposit_required_cents"], 0)

    def test_full_deposit_percent(self):
        totals = quote_totals(per_guest_cents=10000, billable_guests=2,
                              deposit_percent=100)
        self.assertEqual(totals["deposit_required_cents"],
                         totals["gross_cents"])

    def test_invalid_deposit_percent(self):
        with self.assertRaises(ValidationError):
            quote_totals(per_guest_cents=100, billable_guests=1,
                         deposit_percent=101)

    def test_zero_guests_rejected(self):
        with self.assertRaises(ValidationError):
            quote_totals(per_guest_cents=100, billable_guests=0)


class BillableGuestsTests(unittest.TestCase):
    def test_expected_above_guaranteed(self):
        self.assertEqual(billable_guests(expected=100, guaranteed=80), 100)

    def test_guaranteed_floor_before_event(self):
        self.assertEqual(billable_guests(expected=80, guaranteed=80), 80)

    def test_final_below_guaranteed_bills_guaranteed(self):
        self.assertEqual(
            billable_guests(expected=100, guaranteed=80, final=60), 80)

    def test_final_above_guaranteed_bills_final(self):
        self.assertEqual(
            billable_guests(expected=100, guaranteed=80, final=130), 130)

    def test_final_zero_still_bills_guaranteed(self):
        self.assertEqual(
            billable_guests(expected=100, guaranteed=80, final=0), 80)

    def test_no_guarantee_bills_expected(self):
        self.assertEqual(billable_guests(expected=50, guaranteed=0), 50)


class CancellationTests(unittest.TestCase):
    def test_tier_over_30_days_free(self):
        self.assertEqual(cancellation_fee_percent(31), 0)
        self.assertEqual(cancellation_fee_percent(365), 0)

    def test_tier_15_to_30(self):
        self.assertEqual(cancellation_fee_percent(30), 10)
        self.assertEqual(cancellation_fee_percent(15), 10)

    def test_tier_7_to_14(self):
        self.assertEqual(cancellation_fee_percent(14), 25)
        self.assertEqual(cancellation_fee_percent(7), 25)

    def test_tier_3_to_6(self):
        self.assertEqual(cancellation_fee_percent(6), 50)
        self.assertEqual(cancellation_fee_percent(3), 50)

    def test_tier_under_3(self):
        self.assertEqual(cancellation_fee_percent(2), 75)
        self.assertEqual(cancellation_fee_percent(0), 75)
        self.assertEqual(cancellation_fee_percent(-5), 75)

    def test_fee_amount(self):
        percent, fee = cancellation_fee(118000, 10)
        self.assertEqual((percent, fee), (25, 29500))


class QuantityTests(unittest.TestCase):
    def test_parse_milli_decimal(self):
        self.assertEqual(parse_milli("0.25"), 250)
        self.assertEqual(parse_milli(0.12), 120)
        self.assertEqual(parse_milli(2), 2000)
        self.assertEqual(parse_milli("1.5"), 1500)

    def test_parse_milli_rejects_four_decimals(self):
        with self.assertRaises(ValidationError):
            parse_milli("0.0001")

    def test_parse_milli_rejects_negative_and_text(self):
        with self.assertRaises(ValidationError):
            parse_milli(-1)
        with self.assertRaises(ValidationError):
            parse_milli("lots")

    def test_format_milli(self):
        self.assertEqual(format_milli(250), "0.25")
        self.assertEqual(format_milli(2000), "2")
        self.assertEqual(format_milli(19800), "19.8")
        self.assertEqual(format_milli(0), "0")


class MiscDomainTests(unittest.TestCase):
    def test_overlaps_half_open(self):
        self.assertTrue(overlaps(1, 3, 2, 4))
        self.assertFalse(overlaps(1, 2, 2, 3))  # back to back
        self.assertFalse(overlaps(3, 4, 1, 3))

    def test_labor_cost(self):
        start = datetime(2027, 1, 1, 10, 0)
        end = datetime(2027, 1, 1, 14, 30)
        self.assertEqual(labor_cost_cents(start, end, 6000), 27000)

    def test_labor_cost_rounds(self):
        start = datetime(2027, 1, 1, 10, 0)
        end = datetime(2027, 1, 1, 10, 10)
        self.assertEqual(labor_cost_cents(start, end, 5000), 833)

    def test_labor_cost_rejects_empty_shift(self):
        moment = datetime(2027, 1, 1, 10, 0)
        with self.assertRaises(ValidationError):
            labor_cost_cents(moment, moment, 5000)

    def test_phone_validation_and_normalization(self):
        self.assertEqual(validate_phone("050-1234567"), "050-1234567")
        self.assertEqual(normalize_phone("050-123 4567"), "0501234567")
        with self.assertRaises(ValidationError):
            validate_phone("call me")

    def test_email_validation(self):
        self.assertEqual(validate_email("a@b.co"), "a@b.co")
        with self.assertRaises(ValidationError):
            validate_email("not-an-email")

    def test_parse_datetime_forms(self):
        self.assertEqual(parse_datetime("2027-01-01 18:30"),
                         datetime(2027, 1, 1, 18, 30))
        with self.assertRaises(ValidationError):
            parse_datetime("next friday-ish")


if __name__ == "__main__":
    unittest.main()
