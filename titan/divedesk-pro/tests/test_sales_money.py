"""Retail POS, payments/refunds, gift cards, invoices, deposits."""
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from divedesk.errors import ConflictError, ValidationError


class SaleTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.products = seed_products(self.svc)

    def test_create_sale_decrements_stock(self):
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 2},
             {"sku": "DEFOG-30", "quantity": 1}],
            customer_id=self.customer["id"])
        self.assertEqual(sale["subtotal_cents"], 2 * 8999 + 999)
        self.assertEqual(sale["total_cents"], 18997)
        self.assertEqual(self.svc.find_product("MASK-CLR")["stock"],
                         10)

    def test_sale_insufficient_stock(self):
        with self.assertRaises(ConflictError):
            self.svc.create_sale([{"sku": "MASK-CLR",
                                   "quantity": 99}])

    def test_sale_aggregates_duplicate_skus_for_stock(self):
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"sku": "MASK-CLR", "quantity": 8},
                 {"sku": "MASK-CLR", "quantity": 8}])

    def test_sale_discount_and_tax(self):
        self.svc.set_setting("tax_bps", 1000)
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 1}],
            discount_cents=999, discount_reason="club")
        self.assertEqual(sale["tax_cents"], 800)
        self.assertEqual(sale["total_cents"], 8999 - 999 + 800)

    def test_return_restocks_and_reduces_owed(self):
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 2}])
        result = self.svc.return_sale_items(
            sale["id"], [{"sku": "MASK-CLR", "quantity": 1}])
        self.assertEqual(result["status"], "partially_returned")
        self.assertEqual(result["returned_value_cents"], 8999)
        self.assertEqual(result["balance_cents"], 8999)
        self.assertEqual(result["refund_cents"], 0)
        self.assertEqual(self.svc.find_product("MASK-CLR")["stock"],
                         11)

    def test_return_refunds_excess_to_original_tender(self):
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 2}])
        self.svc.record_payment("sale", sale["id"], 10000,
                                method="cash")
        self.svc.record_payment("sale", sale["id"], 7998,
                                method="card")
        result = self.svc.return_sale_items(
            sale["id"], [{"sku": "MASK-CLR", "quantity": 1}])
        # Owed drops to 8999; excess 8999 refunded: cash first
        # (10000 held) -- tender order is by first payment.
        self.assertEqual(result["refund_cents"], 8999)
        self.assertEqual(result["paid_cents"], 8999)
        self.assertEqual(result["balance_cents"], 0)
        payments = self.svc.list_payments("sale", sale["id"])
        refunds = [p for p in payments if p["amount_cents"] < 0]
        self.assertEqual(sum(-p["amount_cents"] for p in refunds),
                         8999)
        for refund in refunds:
            held = sum(p["amount_cents"] for p in payments
                       if p["method"] == refund["method"])
            self.assertGreaterEqual(held, 0)

    def test_return_proportional_with_discount_and_tax(self):
        self.svc.set_setting("tax_bps", 1000)
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 2}],
            discount_bps=1000, discount_reason="club")
        # subtotal 17998, discount 1800, tax 1620, total 17818.
        self.assertEqual(sale["total_cents"], 17818)
        self.svc.record_payment("sale", sale["id"], 17818,
                                method="card")
        result = self.svc.return_sale_items(
            sale["id"], [{"sku": "MASK-CLR", "quantity": 1}])
        self.assertEqual(result["returned_value_cents"], 8909)
        self.assertEqual(result["refund_cents"], 8909)
        self.assertEqual(result["balance_cents"], 0)

    def test_full_return_exact(self):
        sale = self.svc.create_sale(
            [{"sku": "DEFOG-30", "quantity": 3}],
            discount_cents=100, discount_reason="club")
        self.svc.record_payment("sale", sale["id"],
                                sale["total_cents"], method="cash")
        result = self.svc.return_sale_items(
            sale["id"], [{"sku": "DEFOG-30", "quantity": 3}])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["refund_cents"],
                         sale["total_cents"])
        self.assertEqual(result["balance_cents"], 0)

    def test_return_more_than_sold_rejected(self):
        sale = self.svc.create_sale([{"sku": "DEFOG-30",
                                      "quantity": 1}])
        with self.assertRaises(ConflictError):
            self.svc.return_sale_items(
                sale["id"], [{"sku": "DEFOG-30", "quantity": 2}])

    def test_return_product_not_in_sale(self):
        sale = self.svc.create_sale([{"sku": "DEFOG-30",
                                      "quantity": 1}])
        with self.assertRaises(ValidationError):
            self.svc.return_sale_items(
                sale["id"], [{"sku": "MASK-CLR", "quantity": 1}])

    def test_gift_card_sale_return_goes_back_to_card(self):
        card = self.svc.issue_gift_card(20000)
        sale = self.svc.create_sale([{"sku": "MASK-CLR",
                                      "quantity": 1}])
        self.svc.redeem_gift_card(card["code"], "sale", sale["id"],
                                  8999)
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            11001)
        self.svc.return_sale_items(
            sale["id"], [{"sku": "MASK-CLR", "quantity": 1}])
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            20000)

    def test_expired_gift_share_falls_to_cash(self):
        card = self.svc.issue_gift_card(20000,
                                        expires_on="2026-12-21")
        sale = self.svc.create_sale([{"sku": "MASK-CLR",
                                      "quantity": 1}])
        self.svc.redeem_gift_card(card["code"], "sale", sale["id"],
                                  8999)
        self.svc.clock.advance(days=5)
        result = self.svc.return_sale_items(
            sale["id"], [{"sku": "MASK-CLR", "quantity": 1}])
        self.assertEqual(result["refund_cents"], 8999)
        refunds = [p for p in self.svc.list_payments("sale",
                                                     sale["id"])
                   if p["amount_cents"] < 0]
        self.assertEqual(refunds[0]["method"], "cash")
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            11001)


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)

    def test_partial_payments(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 1000)
        self.svc.record_payment("rental", rental["id"], 1500,
                                method="card")
        self.assertEqual(
            self.svc.get_rental(rental["id"])["balance_cents"], 0)

    def test_overpayment_rejected(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment("rental", rental["id"], 2501)

    def test_payment_zero_and_float_rejected(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_payment("rental", rental["id"], 0)
        with self.assertRaises(ValidationError):
            self.svc.record_payment("rental", rental["id"], 10.5)
        with self.assertRaises(ValidationError):
            self.svc.record_payment("rental", rental["id"], True)

    def test_payment_gift_method_redirected(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_payment("rental", rental["id"], 100,
                                    method="gift_card")

    def test_payment_on_cancelled_rejected(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.cancel_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment("rental", rental["id"], 100)

    def test_deposit_capped_at_required(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment("rental", rental["id"], 20001,
                                    kind="deposit", method="card")

    def test_deposit_only_for_rentals(self):
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        with self.assertRaises(ValidationError):
            self.svc.record_payment("sale", sale["id"], 100,
                                    kind="deposit")

    def test_refund_tender_exact(self):
        sale = self.svc.create_sale([{"sku": "MASK-CLR"}])
        self.svc.record_payment("sale", sale["id"], 8999,
                                method="card")
        with self.assertRaises(ConflictError):
            self.svc.refund_payment("sale", sale["id"], 100,
                                    method="cash")
        self.svc.refund_payment("sale", sale["id"], 100,
                                method="card")
        self.assertEqual(
            self.svc.get_sale(sale["id"])["paid_cents"], 8899)

    def test_refund_capped_at_held(self):
        sale = self.svc.create_sale([{"sku": "MASK-CLR"}])
        self.svc.record_payment("sale", sale["id"], 5000,
                                method="cash")
        with self.assertRaises(ConflictError):
            self.svc.refund_payment("sale", sale["id"], 5001,
                                    method="cash")

    def test_deposit_refund_before_checkout(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 20000,
                                kind="deposit", method="card")
        self.svc.refund_payment("rental", rental["id"], 20000,
                                kind="deposit", method="card")
        self.assertEqual(
            self.svc.get_rental(
                rental["id"])["deposit_collected_cents"], 0)

    def test_deposit_refund_mid_rental_blocked(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.refund_payment("rental", rental["id"], 100,
                                    kind="deposit", method="card")


class DepositReleaseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)

    def test_release_full_deposit_when_paid(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 2500,
                                method="card")
        self.svc.return_rental(rental["id"])
        result = self.svc.release_deposit(rental["id"])
        self.assertEqual(result["deposit_released_cents"], 20000)
        self.assertEqual(result["deposit_applied_cents"], 0)
        self.assertEqual(result["deposit_collected_cents"], 0)

    def test_release_deducts_unpaid_balance(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.return_rental(rental["id"])
        result = self.svc.release_deposit(rental["id"])
        self.assertEqual(result["deposit_applied_cents"], 2500)
        self.assertEqual(result["deposit_released_cents"], 17500)
        self.assertEqual(result["balance_cents"], 0)

    def test_release_before_return_blocked(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.release_deposit(rental["id"])

    def test_release_twice_blocked(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.return_rental(rental["id"])
        self.svc.release_deposit(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.release_deposit(rental["id"])

    def test_release_by_original_tender(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 12000,
                                kind="deposit", method="cash")
        self.svc.record_payment("rental", rental["id"], 8000,
                                kind="deposit", method="card")
        self.svc.checkout_rental(rental["id"])
        self.svc.record_payment("rental", rental["id"], 2500,
                                method="card")
        self.svc.return_rental(rental["id"])
        self.svc.release_deposit(rental["id"])
        refunds = {}
        for payment in self.svc.list_payments("rental", rental["id"]):
            if payment["kind"] == "deposit" \
                    and payment["amount_cents"] < 0:
                refunds[payment["method"]] = \
                    refunds.get(payment["method"], 0) \
                    - payment["amount_cents"]
        self.assertEqual(refunds, {"cash": 12000, "card": 8000})

    def test_gift_deposit_released_back_to_card(self):
        card = self.svc.issue_gift_card(50000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.redeem_gift_card(card["code"], "rental",
                                  rental["id"], 20000,
                                  kind="deposit")
        self.svc.checkout_rental(rental["id"])
        self.svc.record_payment("rental", rental["id"], 2500)
        self.svc.return_rental(rental["id"])
        self.svc.release_deposit(rental["id"])
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            50000)


class GiftCardTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)

    def test_issue_auto_code_and_expiry(self):
        card = self.svc.issue_gift_card(10000)
        self.assertEqual(card["code"], "GIFT-000001")
        self.assertEqual(card["balance_cents"], 10000)
        self.assertEqual(card["expires_on"], "2027-12-20")

    def test_issue_custom_code_duplicate(self):
        self.svc.issue_gift_card(10000, code="VIP-1")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(10000, code="VIP-1")

    def test_redeem_partial(self):
        card = self.svc.issue_gift_card(10000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.redeem_gift_card(card["code"], "rental",
                                  rental["id"], 1000)
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            9000)
        self.assertEqual(
            self.svc.get_rental(rental["id"])["paid_cents"], 1000)

    def test_redeem_capped_by_card_balance(self):
        card = self.svc.issue_gift_card(500)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card(card["code"], "rental",
                                      rental["id"], 501)

    def test_redeem_capped_by_record_balance(self):
        card = self.svc.issue_gift_card(50000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card(card["code"], "rental",
                                      rental["id"], 2501)

    def test_redeem_cancelled_record_blocked(self):
        card = self.svc.issue_gift_card(50000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.cancel_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card(card["code"], "rental",
                                      rental["id"], 100)

    def test_expired_card_cannot_redeem(self):
        card = self.svc.issue_gift_card(10000,
                                        expires_on="2026-12-21")
        self.svc.clock.advance(days=3)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card(card["code"], "rental",
                                      rental["id"], 100)

    def test_void_card(self):
        card = self.svc.issue_gift_card(10000)
        voided = self.svc.void_gift_card(card["code"], "lost card")
        self.assertTrue(voided["voided"])
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card(card["code"], "rental",
                                      rental["id"], 100)

    def test_refund_to_gift_card(self):
        card = self.svc.issue_gift_card(10000)
        sale = self.svc.create_sale([{"sku": "MASK-CLR"}])
        self.svc.redeem_gift_card(card["code"], "sale", sale["id"],
                                  8999)
        self.svc.refund_to_gift_card(card["code"], "sale",
                                     sale["id"], 1000)
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            2001)
        with self.assertRaises(ConflictError):
            self.svc.refund_to_gift_card(card["code"], "sale",
                                         sale["id"], 99999)

    def test_gift_ledger_traceable(self):
        card = self.svc.issue_gift_card(10000)
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        self.svc.redeem_gift_card(card["code"], "sale", sale["id"],
                                  999)
        ledger = self.svc.get_gift_card(card["code"])["ledger"]
        self.assertEqual([e["reason"] for e in ledger],
                         ["issue", "redeem"])
        self.assertEqual(ledger[-1]["balance_after"], 9001)


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)
        self.instructor, self.guide, self.tech = seed_staff(self.svc)

    def test_invoice_rental_sequential(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        invoice = self.svc.create_invoice("rental", rental["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["total_cents"], 2500)
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        second = self.svc.create_invoice("sale", sale["id"])
        self.assertEqual(second["number"], "INV-000002")

    def test_invoice_void_number_never_reused(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        first = self.svc.create_invoice("rental", rental["id"])
        self.svc.void_invoice(first["id"], "wrong customer")
        second = self.svc.create_invoice("rental", rental["id"])
        self.assertEqual(second["number"], "INV-000002")

    def test_second_live_invoice_blocked(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.create_invoice("rental", rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice("rental", rental["id"])

    def test_invoice_cancelled_record_blocked(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.cancel_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice("rental", rental["id"])

    def test_live_invoice_blocks_cancellation(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        invoice = self.svc.create_invoice("rental", rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_rental(rental["id"])
        self.svc.void_invoice(invoice["id"], "cancel instead")
        self.assertEqual(
            self.svc.cancel_rental(rental["id"])["status"],
            "cancelled")

    def test_invoice_snapshot_frozen(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        invoice = self.svc.create_invoice("rental", rental["id"])
        self.svc.clock.advance(days=3)
        self.svc.return_rental(rental["id"])  # late fee accrues
        frozen = self.svc.get_invoice(invoice["id"])
        self.assertEqual(frozen["total_cents"], 2500)
        self.assertNotIn("Late fee",
                         [line["description"] for line in
                          frozen["snapshot"]["lines"]])

    def test_invoice_text_lines_sum_to_total(self):
        self.svc.set_setting("tax_bps", 1800)
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 1}],
            customer_id=self.customer["id"],
            discount_cents=999, discount_reason="club")
        invoice = self.svc.create_invoice("sale", sale["id"])
        text = self.svc.invoice_text(invoice["id"])
        self.assertIn("INV-000001", text)
        self.assertIn("Maya Chen", text)
        self.assertIn("VAT (18.00%)", text)
        line_sum = sum(line["amount_cents"] for line in
                       invoice["snapshot"]["lines"])
        self.assertEqual(
            line_sum - invoice["discount_cents"]
            + invoice["tax_cents"], invoice["total_cents"])

    def test_invoice_for_each_ref_type(self):
        self.svc.seed_service_catalog()
        job = self.svc.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Reg set", services=["REG-ANNUAL"])
        self.assertEqual(
            self.svc.create_invoice("job", job["id"])["total_cents"],
            12000)
        fill = self.svc.create_fill(self.fleet["tank"]["id"],
                                    customer_id=self.customer["id"])
        self.assertEqual(
            self.svc.create_invoice("fill", fill["id"])
            ["total_cents"], 800)
        course = self.svc.create_course(
            "OW-1", "open_water", self.instructor["id"],
            price_cents=45000, starts_on="2027-01-10")
        student = seed_customer(self.svc, name="Ada",
                                email="ada@example.com",
                                cert_level="none")
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.assertEqual(
            self.svc.create_invoice("enrollment", enrollment["id"])
            ["total_cents"], 45000)
        trip = self.svc.create_trip(
            "Reef", self.guide["id"], "2026-12-21T08:00:00+00:00",
            "2026-12-21T12:00:00+00:00", price_per_seat_cents=8500)
        booking = self.svc.book_trip(trip["id"],
                                     self.customer["id"])
        self.assertEqual(
            self.svc.create_invoice("trip_booking", booking["id"])
            ["total_cents"], 8500)

    def test_invoice_fully_returned_sale_blocked(self):
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        self.svc.return_sale_items(sale["id"],
                                   [{"sku": "DEFOG-30"}])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice("sale", sale["id"])

    def test_failed_invoice_leaves_no_gap(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.cancel_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice("rental", rental["id"])
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        invoice = self.svc.create_invoice("sale", sale["id"])
        self.assertEqual(invoice["number"], "INV-000001")


if __name__ == "__main__":
    unittest.main()
