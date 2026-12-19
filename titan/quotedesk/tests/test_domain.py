import unittest
from datetime import date, timedelta
from decimal import Decimal

from quotedesk.domain import (
    LineItem, check_transition, compute_totals, days_waiting,
    default_valid_until, format_ils, format_qty, is_expired, parse_date,
    parse_decimal, parse_money, parse_percent, parse_quantity, q2,
    quote_number, reminder_due, validate_dealer_number, validate_email,
    validate_phone,
)
from quotedesk.errors import StateError, ValidationError

D = Decimal


def items(*specs):
    return [LineItem.build(d, q, p) for d, q, p in specs]


class MoneyParsingTests(unittest.TestCase):
    def test_parse_money_plain(self):
        self.assertEqual(parse_money("100"), D("100.00"))

    def test_parse_money_agorot_round_half_up(self):
        self.assertEqual(parse_money("10.005"), D("10.01"))

    def test_parse_money_rounds_down_below_half(self):
        self.assertEqual(parse_money("10.004"), D("10.00"))

    def test_parse_money_comma_and_shekel(self):
        self.assertEqual(parse_money("1,234.50 ₪"), D("1234.50"))

    def test_parse_money_negative_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money("-1")

    def test_parse_money_float_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money(1.5)

    def test_parse_money_bool_rejected(self):
        with self.assertRaises(ValidationError):
            parse_decimal(True, "x")

    def test_parse_money_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money("abc")

    def test_parse_money_empty_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money("  ")

    def test_parse_money_nan_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money("NaN")

    def test_parse_money_infinity_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money("Infinity")

    def test_parse_money_huge_rejected(self):
        with self.assertRaises(ValidationError):
            parse_money("999999999999")

    def test_parse_money_int_accepted(self):
        self.assertEqual(parse_money(7), D("7.00"))

    def test_parse_money_decimal_accepted(self):
        self.assertEqual(parse_money(D("3.3")), D("3.30"))

    def test_quantity_fractional(self):
        self.assertEqual(parse_quantity("2.5"), D("2.5"))

    def test_quantity_zero_rejected(self):
        with self.assertRaises(ValidationError):
            parse_quantity("0")

    def test_quantity_negative_rejected(self):
        with self.assertRaises(ValidationError):
            parse_quantity("-2")

    def test_quantity_too_precise_rejected(self):
        with self.assertRaises(ValidationError):
            parse_quantity("1.0001")

    def test_percent_bounds(self):
        self.assertEqual(parse_percent("100", "x"), D("100"))
        with self.assertRaises(ValidationError):
            parse_percent("100.01", "x")
        with self.assertRaises(ValidationError):
            parse_percent("-1", "x")

    def test_format_ils(self):
        self.assertEqual(format_ils(D("1234.5")), "1,234.50 ₪")

    def test_format_ils_zero(self):
        self.assertEqual(format_ils(D("0")), "0.00 ₪")

    def test_format_ils_negative(self):
        self.assertEqual(format_ils(D("-5")), "-5.00 ₪")

    def test_format_qty_trims_zeros(self):
        self.assertEqual(format_qty(D("2.500")), "2.5")
        self.assertEqual(format_qty(D("3")), "3")

    def test_q2_half_up_not_bankers(self):
        self.assertEqual(q2(D("2.345")), D("2.35"))
        self.assertEqual(q2(D("2.335")), D("2.34"))


class TotalsTests(unittest.TestCase):
    def test_simple_vat_18(self):
        t = compute_totals(items(("job", 1, "1000")))
        self.assertEqual((t.subtotal, t.net, t.vat_amount, t.total),
                         (D("1000.00"), D("1000.00"), D("180.00"),
                          D("1180.00")))

    def test_multiple_lines(self):
        t = compute_totals(items(("a", 2, "100"), ("b", 3, "50")))
        self.assertEqual(t.subtotal, D("350.00"))
        self.assertEqual(t.total, D("413.00"))

    def test_fractional_quantity_line_rounding(self):
        t = compute_totals(items(("cable", "3.5", "90")))
        self.assertEqual(t.subtotal, D("315.00"))

    def test_line_total_rounds_half_up(self):
        item = LineItem.build("x", "1", "10.005")
        # unit price itself is quantized first: 10.01
        self.assertEqual(item.line_total, D("10.01"))

    def test_percent_discount_before_vat(self):
        t = compute_totals(items(("job", 1, "1000")), discount_percent=10)
        self.assertEqual(t.discount_amount, D("100.00"))
        self.assertEqual(t.net, D("900.00"))
        self.assertEqual(t.vat_amount, D("162.00"))
        self.assertEqual(t.total, D("1062.00"))

    def test_fixed_discount(self):
        t = compute_totals(items(("job", 1, "1000")), discount_amount="250")
        self.assertEqual(t.net, D("750.00"))
        self.assertEqual(t.total, D("885.00"))

    def test_both_discounts_rejected(self):
        with self.assertRaises(ValidationError):
            compute_totals(items(("job", 1, "100")),
                           discount_percent=5, discount_amount="5")

    def test_discount_over_subtotal_rejected(self):
        with self.assertRaises(ValidationError):
            compute_totals(items(("job", 1, "100")), discount_amount="101")

    def test_full_discount_zero_total(self):
        t = compute_totals(items(("job", 1, "100")), discount_percent=100)
        self.assertEqual(t.total, D("0.00"))
        self.assertEqual(t.vat_amount, D("0.00"))

    def test_vat_rounding_agorot(self):
        t = compute_totals(items(("job", 1, "99.99")))
        self.assertEqual(t.vat_amount, D("18.00"))  # 17.9982 -> 18.00
        self.assertEqual(t.total, D("117.99"))

    def test_zero_vat_rate(self):
        t = compute_totals(items(("job", 1, "100")), vat_rate=0)
        self.assertEqual(t.vat_amount, D("0.00"))
        self.assertEqual(t.total, D("100.00"))

    def test_custom_vat_rate(self):
        t = compute_totals(items(("job", 1, "100")), vat_rate="17")
        self.assertEqual(t.total, D("117.00"))

    def test_vat_included_split(self):
        t = compute_totals(items(("job", 1, "1180")), vat_included=True)
        self.assertEqual(t.net, D("1000.00"))
        self.assertEqual(t.vat_amount, D("180.00"))
        self.assertEqual(t.total, D("1180.00"))

    def test_vat_included_rounding_sums_to_total(self):
        t = compute_totals(items(("job", 1, "100")), vat_included=True)
        self.assertEqual(t.net + t.vat_amount, t.total)
        self.assertEqual(t.net, D("84.75"))

    def test_vat_included_with_discount(self):
        t = compute_totals(items(("job", 1, "1180")), vat_included=True,
                           discount_percent=10)
        self.assertEqual(t.total, D("1062.00"))
        self.assertEqual(t.net, D("900.00"))

    def test_vat_included_zero_rate(self):
        t = compute_totals(items(("job", 1, "100")), vat_included=True,
                           vat_rate=0)
        self.assertEqual((t.net, t.vat_amount), (D("100.00"), D("0.00")))

    def test_empty_items_rejected(self):
        with self.assertRaises(ValidationError):
            compute_totals([])

    def test_free_item_allowed(self):
        t = compute_totals(items(("gift", 1, "0"), ("job", 1, "100")))
        self.assertEqual(t.subtotal, D("100.00"))

    def test_exact_decimal_no_float_drift(self):
        t = compute_totals(items(*[("x", 1, "0.10")] * 10))
        self.assertEqual(t.subtotal, D("1.00"))


class StatusAndReminderTests(unittest.TestCase):
    def test_draft_to_sent(self):
        check_transition("draft", "sent")

    def test_sent_to_approved(self):
        check_transition("sent", "approved")

    def test_sent_to_rejected(self):
        check_transition("sent", "rejected")

    def test_sent_back_to_draft(self):
        check_transition("sent", "draft")

    def test_rejected_reopen(self):
        check_transition("rejected", "draft")

    def test_draft_to_approved_forbidden(self):
        with self.assertRaises(StateError):
            check_transition("draft", "approved")

    def test_approved_terminal(self):
        for target in ("draft", "sent", "rejected"):
            with self.assertRaises(StateError):
                check_transition("approved", target)

    def test_same_status_rejected(self):
        with self.assertRaises(StateError):
            check_transition("sent", "sent")

    def test_unknown_status_rejected(self):
        with self.assertRaises(ValidationError):
            check_transition("sent", "paid")

    def test_reminder_due_after_n_days(self):
        today = date(2026, 12, 19)
        self.assertTrue(reminder_due("sent", today - timedelta(days=7),
                                     today, 7, today))

    def test_reminder_not_due_before_n_days(self):
        today = date(2026, 12, 19)
        self.assertFalse(reminder_due("sent", today - timedelta(days=6),
                                      today, 7, today))

    def test_reminder_only_for_sent(self):
        today = date(2026, 12, 19)
        for status in ("draft", "approved", "rejected"):
            self.assertFalse(reminder_due(
                status, today - timedelta(days=30), today, 7, today))

    def test_reminder_falls_back_to_issue_date(self):
        today = date(2026, 12, 19)
        self.assertTrue(reminder_due("sent", None,
                                     today - timedelta(days=10), 7, today))

    def test_reminder_negative_days_rejected(self):
        with self.assertRaises(ValidationError):
            reminder_due("sent", date.today(), date.today(), -1, date.today())

    def test_days_waiting(self):
        today = date(2026, 12, 19)
        self.assertEqual(days_waiting(today - timedelta(days=5), today,
                                      today), 5)

    def test_expired_sent(self):
        today = date(2026, 12, 19)
        self.assertTrue(is_expired(today - timedelta(days=1), "sent", today))

    def test_not_expired_on_valid_until_day(self):
        today = date(2026, 12, 19)
        self.assertFalse(is_expired(today, "sent", today))

    def test_approved_never_expired(self):
        today = date(2026, 12, 19)
        self.assertFalse(is_expired(today - timedelta(days=9), "approved",
                                    today))

    def test_default_valid_until(self):
        self.assertEqual(default_valid_until(date(2026, 1, 1), 30),
                         date(2026, 1, 31))

    def test_validity_bounds(self):
        with self.assertRaises(ValidationError):
            default_valid_until(date(2026, 1, 1), -1)


class NumberingAndValidationTests(unittest.TestCase):
    def test_quote_number_format(self):
        self.assertEqual(quote_number("QD", 2026, 1), "QD-2026-0001")

    def test_quote_number_large_seq(self):
        self.assertEqual(quote_number("QD", 2026, 12345), "QD-2026-12345")

    def test_quote_number_bad_prefix(self):
        with self.assertRaises(ValidationError):
            quote_number("Q D!", 2026, 1)

    def test_dealer_number_ok(self):
        self.assertEqual(validate_dealer_number("512345678"), "512345678")

    def test_dealer_number_dashes_stripped(self):
        self.assertEqual(validate_dealer_number("51-2345678"), "512345678")

    def test_dealer_number_letters_rejected(self):
        with self.assertRaises(ValidationError):
            validate_dealer_number("abc123")

    def test_phone_ok(self):
        self.assertEqual(validate_phone("050-1234567"), "050-1234567")

    def test_phone_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            validate_phone("call me")

    def test_email_ok_and_bad(self):
        self.assertEqual(validate_email("a@b.co.il"), "a@b.co.il")
        with self.assertRaises(ValidationError):
            validate_email("a@b")

    def test_parse_date_iso(self):
        self.assertEqual(parse_date("2026-12-19"), date(2026, 12, 19))

    def test_parse_date_bad(self):
        with self.assertRaises(ValidationError):
            parse_date("19/12/2026")

    def test_line_item_requires_description(self):
        with self.assertRaises(ValidationError):
            LineItem.build("  ", 1, "10")


if __name__ == "__main__":
    unittest.main()
