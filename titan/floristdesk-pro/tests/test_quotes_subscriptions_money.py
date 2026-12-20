import unittest
from datetime import date, timedelta

from helpers import (future, make_arrangement, make_corporate,
                     make_customer, make_order, make_service, make_zone)
from floristdesk.errors import ConflictError, ValidationError

TODAY = date.today()


class QuoteTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s)
        self.arrangement = make_arrangement(self.s, price=50000)

    def make_quote(self, **kwargs):
        kwargs.setdefault("event_at", future(30))
        return self.s.create_quote(
            self.customer["id"],
            [{"arrangement_id": self.arrangement["id"], "qty": 4}],
            **kwargs)

    def accept(self, quote):
        # Draft quotes no longer convert directly (review fix).
        self.s.transition_quote(quote["id"], "sent")
        return self.s.transition_quote(quote["id"], "accepted")

    def test_quote_totals_and_deposit(self):
        quote = self.make_quote()
        self.assertEqual(quote["gross_cents"], 200000)
        self.assertEqual(quote["deposit_required_cents"], 60000)
        self.assertEqual(quote["net_cents"] + quote["vat_cents"], 200000)

    def test_guaranteed_minimum_met(self):
        quote = self.make_quote(guaranteed_minimum_cents=150000)
        self.assertTrue(quote["meets_guaranteed_minimum"])
        self.assertEqual(quote["shortfall_cents"], 0)

    def test_guaranteed_minimum_shortfall(self):
        quote = self.make_quote(guaranteed_minimum_cents=250000)
        self.assertFalse(quote["meets_guaranteed_minimum"])
        self.assertEqual(quote["shortfall_cents"], 50000)

    def test_convert_below_minimum_blocked(self):
        quote = self.accept(self.make_quote(
            guaranteed_minimum_cents=250000))
        with self.assertRaises(ConflictError):
            self.s.convert_quote_to_order(
                quote["id"], fulfillment="pickup")

    def test_convert_creates_order(self):
        quote = self.accept(self.make_quote(title="Wedding"))
        order = self.s.convert_quote_to_order(quote["id"],
                                              fulfillment="pickup")
        self.assertEqual(order["kind"], "wedding")
        self.assertEqual(order["gross_cents"], 200000)
        self.assertEqual(order["quote_id"], quote["id"])
        self.assertEqual(self.s.get_quote(quote["id"])["status"],
                         "converted")

    def test_convert_carries_deposit(self):
        quote = self.accept(self.make_quote())
        self.s.record_payment("quote", quote["id"], 60000, kind="deposit")
        order = self.s.convert_quote_to_order(quote["id"],
                                              fulfillment="pickup")
        self.assertEqual(order["paid_cents"], 60000)
        confirmed = self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_convert_twice_blocked(self):
        quote = self.accept(self.make_quote())
        self.s.convert_quote_to_order(quote["id"], fulfillment="pickup")
        with self.assertRaises(ConflictError):
            self.s.convert_quote_to_order(quote["id"], fulfillment="pickup")

    def test_quote_lifecycle(self):
        quote = self.make_quote()
        self.assertEqual(
            self.s.transition_quote(quote["id"], "sent")["status"], "sent")
        self.assertEqual(
            self.s.transition_quote(quote["id"], "accepted")["status"],
            "accepted")

    def test_quote_illegal_transition(self):
        quote = self.make_quote()
        self.s.transition_quote(quote["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.s.transition_quote(quote["id"], "sent")

    def test_quote_custom_lines(self):
        quote = self.accept(self.s.create_quote(self.customer["id"], [{
            "description": "Chuppah flowers", "qty": 1,
            "unit_price_cents": 300000}], event_at=future(60)))
        order = self.s.convert_quote_to_order(quote["id"],
                                              fulfillment="pickup")
        self.assertEqual(order["lines"][0]["description"],
                         "Chuppah flowers")


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s)
        self.arrangement = make_arrangement(self.s, price=15000)
        self.zone = make_zone(self.s)

    def make_sub(self, **kwargs):
        kwargs.setdefault("fulfillment", "pickup")
        kwargs.setdefault("start_on", TODAY)
        return self.s.add_subscription(self.customer["id"],
                                       self.arrangement["id"], **kwargs)

    def test_weekly_generation(self):
        sub = self.make_sub(frequency="weekly")
        result = self.s.generate_subscription_orders(
            until=TODAY + timedelta(days=20))
        self.assertEqual(result["created"], 3)
        orders = self.s.list_orders(status="confirmed")
        self.assertEqual(len(orders), 3)
        self.assertEqual(self.s.get_subscription(sub["id"])["next_due_on"],
                         (TODAY + timedelta(days=21)).isoformat())

    def test_generation_idempotent(self):
        self.make_sub(frequency="weekly")
        self.s.generate_subscription_orders(until=TODAY + timedelta(days=20))
        again = self.s.generate_subscription_orders(
            until=TODAY + timedelta(days=20))
        self.assertEqual(again["created"], 0)

    def test_biweekly_generation(self):
        self.make_sub(frequency="biweekly")
        result = self.s.generate_subscription_orders(
            until=TODAY + timedelta(days=30))
        self.assertEqual(result["created"], 3)

    def test_monthly_generation(self):
        self.make_sub(frequency="monthly",
                      start_on=date(TODAY.year, 1, 31))
        result = self.s.generate_subscription_orders(
            until=date(TODAY.year, 3, 31))
        self.assertEqual(result["created"], 3)

    def test_end_date_respected(self):
        self.make_sub(frequency="weekly",
                      end_on=TODAY + timedelta(days=10))
        result = self.s.generate_subscription_orders(
            until=TODAY + timedelta(days=60))
        self.assertEqual(result["created"], 2)

    def test_paused_not_generated(self):
        sub = self.make_sub()
        self.s.set_subscription_status(sub["id"], "paused")
        result = self.s.generate_subscription_orders(until=TODAY)
        self.assertEqual(result["created"], 0)

    def test_due_list(self):
        self.make_sub()
        self.assertEqual(len(self.s.due_subscriptions(on=TODAY)), 1)

    def test_delivery_subscription_requires_zone(self):
        with self.assertRaises(ValidationError):
            self.make_sub(fulfillment="delivery",
                          recipient_address="1 Main St")

    def test_generated_order_has_fee_and_recipient(self):
        self.make_sub(fulfillment="delivery",
                      delivery_zone_id=self.zone["id"],
                      recipient_name="Lobby",
                      recipient_address="1 Main St")
        result = self.s.generate_subscription_orders(until=TODAY)
        order = self.s.get_order(result["created_order_ids"][0])
        self.assertEqual(order["kind"], "subscription")
        self.assertGreater(order["delivery_fee_cents"], 0)
        self.assertEqual(order["recipient_name"], "Lobby")

    def test_cancelled_cannot_revive(self):
        sub = self.make_sub()
        self.s.set_subscription_status(sub["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.s.set_subscription_status(sub["id"], "active")


class SaleTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_sale_consumes_stock_and_vat(self):
        arrangement = make_arrangement(self.s, price=11800, stems=10,
                                       stock=100)
        sale = self.s.create_sale(
            [{"arrangement_id": arrangement["id"], "qty": 2}],
            payment_cents=23600)
        self.assertEqual(sale["gross_cents"], 23600)
        self.assertEqual(sale["net_cents"], 20000)
        self.assertEqual(sale["balance_cents"], 0)
        self.assertEqual(
            self.s.stock_stems(arrangement["variety_id"]), 80)

    def test_sale_without_consume(self):
        arrangement = make_arrangement(self.s, stems=10, stock=100)
        self.s.create_sale([{"arrangement_id": arrangement["id"],
                             "qty": 1}], consume_stock=False)
        self.assertEqual(
            self.s.stock_stems(arrangement["variety_id"]), 100)

    def test_sale_insufficient_stock_atomic(self):
        arrangement = make_arrangement(self.s, stems=60, stock=100)
        with self.assertRaises(ConflictError):
            self.s.create_sale([{"arrangement_id": arrangement["id"],
                                 "qty": 2}])
        self.assertEqual(self.s.list_sales(), [])
        self.assertEqual(
            self.s.stock_stems(arrangement["variety_id"]), 100)

    def test_sale_custom_line(self):
        sale = self.s.create_sale([{
            "description": "Single rose", "qty": 3,
            "unit_price_cents": 1500}])
        self.assertEqual(sale["gross_cents"], 4500)

    def test_void_sale(self):
        sale = self.s.create_sale([{
            "description": "Rose", "qty": 1, "unit_price_cents": 1000}])
        voided = self.s.void_sale(sale["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.s.void_sale(sale["id"])


class InvoiceCreditTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_invoice_vat_and_due_date(self):
        corp = make_corporate(self.s, payment_terms_days=30)
        invoice = self.s.create_invoice(corp["id"], [{
            "description": "Lobby flowers", "qty": 1,
            "unit_price_cents": 11800}], issued_on=TODAY)
        self.assertEqual(invoice["net_cents"], 10000)
        self.assertEqual(invoice["due_on"],
                         (TODAY + timedelta(days=30)).isoformat())
        self.assertEqual(invoice["status"], "open")

    def test_invoice_from_order_includes_fee(self):
        corp = make_corporate(self.s)
        zone = make_zone(self.s, fee=3500)
        order = make_order(self.s, customer=corp,
                           arrangement=make_arrangement(self.s, price=10000),
                           fulfillment="delivery",
                           delivery_zone_id=zone["id"],
                           recipient_address="1 Main St")
        self.s.transition_order(order["id"], "confirmed")
        invoice = self.s.create_invoice(corp["id"], order_id=order["id"])
        self.assertEqual(invoice["gross_cents"], order["gross_cents"])
        descriptions = [l["description"] for l in invoice["lines"]]
        self.assertIn("Delivery fee", descriptions)

    def test_invoice_order_twice_blocked(self):
        corp = make_corporate(self.s)
        order = make_order(self.s, customer=corp)
        self.s.transition_order(order["id"], "confirmed")
        self.s.create_invoice(corp["id"], order_id=order["id"])
        with self.assertRaises(ConflictError):
            self.s.create_invoice(corp["id"], order_id=order["id"])

    def test_invoice_draft_order_blocked(self):
        corp = make_corporate(self.s)
        order = make_order(self.s, customer=corp)
        with self.assertRaises(ConflictError):
            self.s.create_invoice(corp["id"], order_id=order["id"])

    def test_credit_limit_enforced(self):
        corp = make_corporate(self.s, credit=10000)
        with self.assertRaises(ConflictError):
            self.s.create_invoice(corp["id"], [{
                "description": "Big", "qty": 1,
                "unit_price_cents": 10001}])

    def test_credit_limit_counts_outstanding(self):
        corp = make_corporate(self.s, credit=15000)
        self.s.create_invoice(corp["id"], [{
            "description": "A", "qty": 1, "unit_price_cents": 10000}])
        with self.assertRaises(ConflictError):
            self.s.create_invoice(corp["id"], [{
                "description": "B", "qty": 1, "unit_price_cents": 6000}])

    def test_cash_only_corporate_blocked(self):
        corp = make_customer(self.s, kind="corporate", credit_limit_cents=0)
        with self.assertRaises(ConflictError):
            self.s.create_invoice(corp["id"], [{
                "description": "A", "qty": 1, "unit_price_cents": 100}])

    def test_payment_marks_invoice_paid(self):
        corp = make_corporate(self.s)
        invoice = self.s.create_invoice(corp["id"], [{
            "description": "A", "qty": 1, "unit_price_cents": 10000}])
        self.s.record_payment("invoice", invoice["id"], 4000)
        self.assertEqual(self.s.get_invoice(invoice["id"])["status"],
                         "open")
        self.s.record_payment("invoice", invoice["id"], 6000)
        paid = self.s.get_invoice(invoice["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["balance_cents"], 0)

    def test_refund_reopens_invoice(self):
        corp = make_corporate(self.s)
        invoice = self.s.create_invoice(corp["id"], [{
            "description": "A", "qty": 1, "unit_price_cents": 10000}])
        self.s.record_payment("invoice", invoice["id"], 10000)
        self.s.record_payment("invoice", invoice["id"], 1000, kind="refund")
        self.assertEqual(self.s.get_invoice(invoice["id"])["status"],
                         "open")

    def test_void_invoice_with_payments_blocked(self):
        corp = make_corporate(self.s)
        invoice = self.s.create_invoice(corp["id"], [{
            "description": "A", "qty": 1, "unit_price_cents": 10000}])
        self.s.record_payment("invoice", invoice["id"], 100)
        with self.assertRaises(ConflictError):
            self.s.void_invoice(invoice["id"])

    def test_arrears_aging(self):
        corp = make_corporate(self.s)
        self.s.create_invoice(corp["id"], [{
            "description": "Old", "qty": 1, "unit_price_cents": 10000}],
            issued_on=TODAY - timedelta(days=100),
            due_on=TODAY - timedelta(days=70))
        rows = self.s.arrears(on=TODAY)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["bucket"], "61_90")
        self.assertEqual(rows[0]["days_overdue"], 70)

    def test_outstanding_counts_invoice_once(self):
        corp = make_corporate(self.s)
        order = make_order(self.s, customer=corp,
                           arrangement=make_arrangement(self.s, price=10000))
        self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]),
                         10000)
        self.s.create_invoice(corp["id"], order_id=order["id"])
        self.assertEqual(self.s.customer_outstanding_cents(corp["id"]),
                         10000)


if __name__ == "__main__":
    unittest.main()
