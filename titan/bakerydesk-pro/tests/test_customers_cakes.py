"""Customers, wholesale tiers, cake orders, deposit gate, fees."""

import unittest
from datetime import timedelta

from helpers import (
    confirmed_cake_order,
    future,
    make_cake_order,
    make_customer,
    make_product,
    make_service,
    unique_phone,
)

from bakerydesk.errors import ConflictError, ValidationError


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_retail_default_no_discount(self):
        customer = make_customer(self.service)
        self.assertEqual(customer["discount_percent"], 0)
        self.assertEqual(customer["kind"], "retail")

    def test_wholesale_tier_discounts(self):
        for tier, percent in (("standard", 10), ("silver", 15),
                              ("gold", 20), ("platinum", 25)):
            customer = make_customer(
                self.service, name=f"Cafe {tier}", kind="wholesale",
                tier=tier)
            self.assertEqual(customer["discount_percent"], percent)

    def test_wholesale_explicit_discount_overrides_tier(self):
        customer = make_customer(self.service, kind="wholesale",
                                 tier="gold", discount_percent=12)
        self.assertEqual(customer["discount_percent"], 12)

    def test_retail_with_tier_rejected(self):
        with self.assertRaises(ValidationError):
            make_customer(self.service, kind="retail", tier="gold")

    def test_unknown_tier_rejected(self):
        with self.assertRaises(ValidationError):
            make_customer(self.service, kind="wholesale", tier="diamond")

    def test_duplicate_phone_conflict(self):
        phone = unique_phone()
        make_customer(self.service, phone=phone)
        with self.assertRaises(ConflictError):
            make_customer(self.service, name="Other", phone=phone)

    def test_duplicate_phone_formatting(self):
        make_customer(self.service, phone="050-1234567")
        with self.assertRaises(ConflictError):
            make_customer(self.service, name="Other", phone="0501234567")

    def test_duplicate_email_conflict(self):
        make_customer(self.service, email="a@example.com")
        with self.assertRaises(ConflictError):
            make_customer(self.service, name="Other",
                          email="A@example.com")

    def test_invalid_email(self):
        with self.assertRaises(ValidationError):
            make_customer(self.service, email="not-an-email")

    def test_invalid_phone(self):
        with self.assertRaises(ValidationError):
            make_customer(self.service, phone="call me")

    def test_discount_cap(self):
        with self.assertRaises(ValidationError):
            make_customer(self.service, discount_percent=95)

    def test_update_tier_updates_discount(self):
        customer = make_customer(self.service, kind="wholesale",
                                 tier="standard")
        updated = self.service.update_customer(customer["id"], tier="gold")
        self.assertEqual(updated["discount_percent"], 20)

    def test_list_filter_kind(self):
        make_customer(self.service, name="Retail One")
        make_customer(self.service, name="Cafe", kind="wholesale")
        rows = self.service.list_customers(kind="wholesale")
        self.assertEqual([r["name"] for r in rows], ["Cafe"])


class CakeOrderTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_create_order_totals(self):
        order = make_cake_order(self.service, price=11800)
        self.assertEqual(order["gross_cents"], 11800)
        self.assertEqual(order["net_cents"], 10000)
        self.assertEqual(order["vat_cents"], 1800)
        self.assertEqual(order["status"], "inquiry")

    def test_default_deposit_half(self):
        order = make_cake_order(self.service, price=20000)
        self.assertEqual(order["deposit_required_cents"], 10000)
        self.assertFalse(order["deposit_met"])

    def test_customer_discount_applied(self):
        customer = make_customer(self.service, kind="wholesale",
                                 tier="gold")
        order = make_cake_order(self.service, customer=customer,
                                price=10000)
        self.assertEqual(order["discount_percent"], 20)
        self.assertEqual(order["gross_cents"], 8000)

    def test_product_price_default(self):
        product = make_product(self.service, price=22000, category="cake")
        customer = make_customer(self.service)
        order = self.service.create_cake_order(
            customer["id"], future(5), product_id=product["id"],
            flavor="chocolate", inscription="Happy birthday")
        self.assertEqual(order["unit_price_cents"], 22000)
        self.assertEqual(order["title"], product["name"])

    def test_no_product_no_price_rejected(self):
        customer = make_customer(self.service)
        with self.assertRaises(ValidationError):
            self.service.create_cake_order(customer["id"], future(5))

    def test_delivery_needs_address(self):
        with self.assertRaises(ValidationError):
            make_cake_order(self.service, fulfillment="delivery")

    def test_delivery_with_address(self):
        order = make_cake_order(
            self.service, fulfillment="delivery",
            delivery_address="1 Demo Street", extras_cents=3000)
        self.assertEqual(order["fulfillment"], "delivery")
        self.assertEqual(order["gross_cents"], 23000)

    def test_invalid_size(self):
        with self.assertRaises(ValidationError):
            make_cake_order(self.service, size="huge")

    def test_extras_added_after_discount(self):
        order = make_cake_order(self.service, price=10000,
                                discount_percent=10, extras_cents=500)
        self.assertEqual(order["gross_cents"], 9500)


class CakeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_confirm_without_deposit_blocked(self):
        order = make_cake_order(self.service)
        with self.assertRaises(ConflictError):
            self.service.transition_cake_order(order["id"], "confirmed")

    def test_confirm_with_deposit_in_call(self):
        order = make_cake_order(self.service)
        confirmed = self.service.transition_cake_order(
            order["id"], "confirmed",
            deposit_cents=order["deposit_required_cents"])
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertTrue(confirmed["deposit_met"])
        self.assertEqual(confirmed["balance_cents"], 10000)

    def test_confirm_after_partial_payments(self):
        order = make_cake_order(self.service)
        self.service.record_cake_payment(order["id"], 4000, kind="deposit")
        with self.assertRaises(ConflictError):
            self.service.transition_cake_order(order["id"], "confirmed")
        self.service.record_cake_payment(order["id"], 6000, kind="deposit")
        confirmed = self.service.transition_cake_order(
            order["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_zero_deposit_percent_confirms_free(self):
        order = make_cake_order(self.service, deposit_percent=0)
        confirmed = self.service.transition_cake_order(
            order["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_full_lifecycle(self):
        order = confirmed_cake_order(self.service)
        for status in ("in_production", "ready", "delivered"):
            order = self.service.transition_cake_order(order["id"], status)
            self.assertEqual(order["status"], status)

    def test_skip_stage_conflict(self):
        order = confirmed_cake_order(self.service)
        with self.assertRaises(ConflictError):
            self.service.transition_cake_order(order["id"], "delivered")

    def test_delivered_is_terminal(self):
        order = confirmed_cake_order(self.service)
        for status in ("in_production", "ready", "delivered"):
            order = self.service.transition_cake_order(order["id"], status)
        with self.assertRaises(ConflictError):
            self.service.transition_cake_order(order["id"], "ready")

    def test_pay_balance_in_full(self):
        order = confirmed_cake_order(self.service)
        result = self.service.record_cake_payment(
            order["id"], order["balance_cents"])
        self.assertEqual(result["order"]["balance_cents"], 0)

    def test_overpay_conflict(self):
        order = make_cake_order(self.service)
        with self.assertRaises(ConflictError):
            self.service.record_cake_payment(order["id"], 20001)

    def test_refund_within_paid(self):
        order = confirmed_cake_order(self.service)
        result = self.service.record_cake_payment(
            order["id"], 3000, kind="refund")
        self.assertEqual(result["order"]["paid_cents"], 7000)

    def test_refund_beyond_paid_conflict(self):
        order = confirmed_cake_order(self.service)
        with self.assertRaises(ConflictError):
            self.service.record_cake_payment(
                order["id"], 10001, kind="refund")


class CakeCancellationTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_cancel_early_free(self):
        order = confirmed_cake_order(self.service, days=10)
        cancelled = self.service.cancel_cake_order(order["id"])
        self.assertEqual(cancelled["cancellation_fee_percent"], 0)
        self.assertEqual(cancelled["cancellation_fee_cents"], 0)
        self.assertEqual(cancelled["refundable_cents"], 10000)

    def test_cancel_three_days_quarter(self):
        order = confirmed_cake_order(self.service, days=10)
        pickup = future(10, hour=10)
        cancelled = self.service.cancel_cake_order(
            order["id"], on_date=pickup - timedelta(days=4))
        self.assertEqual(cancelled["cancellation_fee_percent"], 25)
        self.assertEqual(cancelled["cancellation_fee_cents"], 5000)
        self.assertEqual(cancelled["refundable_cents"], 5000)

    def test_cancel_one_day_half(self):
        order = confirmed_cake_order(self.service, days=10)
        pickup = future(10, hour=10)
        cancelled = self.service.cancel_cake_order(
            order["id"], on_date=pickup - timedelta(days=1))
        self.assertEqual(cancelled["cancellation_fee_percent"], 50)
        self.assertEqual(cancelled["balance_cents"], 0)

    def test_cancel_same_day_full_fee(self):
        order = confirmed_cake_order(self.service, days=10)
        pickup = future(10, hour=10)
        cancelled = self.service.cancel_cake_order(
            order["id"], on_date=pickup)
        self.assertEqual(cancelled["cancellation_fee_percent"], 100)
        self.assertEqual(cancelled["balance_cents"], 10000)

    def test_cancel_inquiry(self):
        order = make_cake_order(self.service, days=10)
        cancelled = self.service.cancel_cake_order(order["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_cancel_delivered_conflict(self):
        order = confirmed_cake_order(self.service)
        for status in ("in_production", "ready", "delivered"):
            order = self.service.transition_cake_order(order["id"], status)
        with self.assertRaises(ConflictError):
            self.service.cancel_cake_order(order["id"])

    def test_pay_cancellation_fee_balance(self):
        order = confirmed_cake_order(self.service, days=10)
        pickup = future(10, hour=10)
        self.service.cancel_cake_order(order["id"], on_date=pickup)
        result = self.service.record_cake_payment(
            order["id"], 10000, kind="cancellation_fee")
        self.assertEqual(result["order"]["balance_cents"], 0)

    def test_refund_after_free_cancellation(self):
        order = confirmed_cake_order(self.service, days=10)
        self.service.cancel_cake_order(order["id"])
        result = self.service.record_cake_payment(
            order["id"], 10000, kind="refund")
        self.assertEqual(result["order"]["paid_cents"], 0)
        self.assertEqual(result["order"]["balance_cents"], 0)


if __name__ == "__main__":
    unittest.main()
