"""Deposits, payments, refunds, gift cards, invoices, retail."""
import unittest

from shoedesk.errors import ConflictError, ValidationError

from helpers import advance_to, make_job, make_service, \
    pay_in_full, seed_catalog, seed_customer, seed_inventory


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])

    def test_deposit_collection(self):
        payment = self.svc.collect_deposit(self.job["id"])
        self.assertEqual(payment["amount_cents"], 4000)
        self.assertEqual(payment["kind"], "deposit")
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["deposit_outstanding_cents"], 0)
        self.assertEqual(detail["balance_cents"], 4000)

    def test_deposit_not_recollected(self):
        self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1, job_id=self.job["id"],
                                 kind="deposit")

    def test_partial_deposit_then_rest(self):
        self.svc.collect_deposit(self.job["id"], 1500)
        self.svc.collect_deposit(self.job["id"], 2500)
        self.assertEqual(self.svc.job_detail(self.job["id"])
                         ["deposit_outstanding_cents"], 0)

    def test_overpayment_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_payment(8001, job_id=self.job["id"])

    def test_payment_idempotency(self):
        first = self.svc.add_payment(
            1000, job_id=self.job["id"], idempotency_key="k-1")
        replay = self.svc.add_payment(
            1000, job_id=self.job["id"], idempotency_key="k-1")
        self.assertEqual(first["id"], replay["id"])
        self.assertEqual(self.svc.job_detail(self.job["id"])
                         ["paid_cents"], 1000)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(2000, job_id=self.job["id"],
                                 idempotency_key="k-1")

    def test_payment_on_cancelled_job_rejected(self):
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=self.job["id"])

    def test_future_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(100, job_id=self.job["id"],
                                 paid_on="2026-03-03")

    def test_refund_caps_by_method(self):
        self.svc.add_payment(4000, job_id=self.job["id"],
                             method="card")
        self.svc.add_payment(4000, job_id=self.job["id"],
                             method="cash")
        with self.assertRaises(ConflictError):
            self.svc.add_refund(self.job["id"], 4001, method="card")
        refund = self.svc.add_refund(self.job["id"], 1500,
                                     method="card")
        self.assertEqual(refund["amount_cents"], 1500)
        self.assertEqual(self.svc.job_detail(self.job["id"])
                         ["balance_cents"], 1500)
        with self.assertRaises(ConflictError):
            self.svc.add_refund(self.job["id"], 2501, method="card")

    def test_refund_without_payment_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_refund(self.job["id"], 100)

    def test_account_settlement(self):
        customer = self.svc.add_customer(
            "Credit", phone="555-0303", credit_limit_cents=10000)
        job = make_job(self.svc, customer["id"])
        advance_to(self.svc, job["id"], "ready")
        self.svc.pickup_job(job["id"], allow_account=True)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(8001, customer_id=customer["id"],
                                 kind="account_settlement")
        self.svc.add_payment(3000, customer_id=customer["id"],
                             kind="account_settlement",
                             method="card")
        self.assertEqual(self.svc.get_customer(customer["id"])
                         ["account_balance_cents"], 5000)

    def test_account_charge_refunds_back_to_account_only(self):
        customer = self.svc.add_customer(
            "Credit", phone="555-0303", credit_limit_cents=10000)
        job = make_job(self.svc, customer["id"])
        advance_to(self.svc, job["id"], "ready")
        self.svc.pickup_job(job["id"], allow_account=True)
        with self.assertRaises(ConflictError):
            self.svc.add_refund(job["id"], 100, method="cash")
        self.svc.add_refund(job["id"], 100, method="account")
        self.assertEqual(self.svc.get_customer(customer["id"])
                         ["account_balance_cents"], 7900)


class GiftCardTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)

    def test_issue_and_redeem_on_job(self):
        card = self.svc.issue_gift_card(
            5000, customer_id=self.customer["id"], method="card")
        self.assertEqual(card["code"], "GC-000001")
        self.assertEqual(card["balance_cents"], 5000)
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(5000, job_id=job["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        self.assertEqual(self.svc.gift_card_balance(card["code"])
                         ["balance_cents"], 0)
        self.assertEqual(self.svc.get_gift_card(card["id"])
                         ["status"], "exhausted")
        ledger = self.svc.gift_card_ledger(code=card["code"])
        self.assertEqual([e["kind"] for e in ledger],
                         ["redeem", "issue"])

    def test_redeem_over_balance_rejected(self):
        card = self.svc.issue_gift_card(1000)
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1001, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_code=card["code"])

    def test_gift_card_cannot_buy_gift_card(self):
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card(1000, method="gift_card")
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card(1000, method="account")

    def test_duplicate_code_rejected(self):
        self.svc.issue_gift_card(1000, code="VIP-1")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(1000, code="vip-1")

    def test_refund_to_store_credit(self):
        job = make_job(self.svc, self.customer["id"])
        card = self.svc.issue_gift_card(8000)
        pay_in_full(self.svc, job["id"], method="cash")
        # Cash payments refund as cash, not store credit, unless
        # the money arrived by gift card.
        with self.assertRaises(ConflictError):
            self.svc.add_refund(job["id"], 100, method="gift_card")
        job2 = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(3000, job_id=job2["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        refund = self.svc.add_refund(job2["id"], 3000,
                                     method="gift_card")
        self.assertEqual(refund["gift_card"]["balance_cents"], 3000)
        self.assertNotEqual(refund["gift_card"]["code"],
                            card["code"])

    def test_cancel_with_refund_payout(self):
        card = self.svc.issue_gift_card(
            2500, customer_id=self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_gift_card(card["id"])
        cancelled = self.svc.cancel_gift_card(
            card["id"], refund_unused=True)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["balance_cents"], 0)
        payouts = self.svc.list_payouts(kind="gift_card_refund")
        self.assertEqual(payouts[0]["amount_cents"], 2500)

    def test_expiry(self):
        card = self.svc.issue_gift_card(1000, expires_on="2026-03-10")
        self.svc.clock.advance_days(9)
        result = self.svc.expire_gift_cards()
        self.assertEqual(result["expired"], [card["code"]])
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_code=card["code"])

    def test_currency_mismatch_rejected(self):
        card = self.svc.issue_gift_card(5000, currency="EUR")
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_code=card["code"])


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])

    def test_invoice_numbering_and_lines(self):
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["total_cents"], 8000)
        self.assertEqual(sum(l["line_total_cents"]
                             for l in invoice["lines"]), 8000)

    def test_no_double_invoicing(self):
        self.svc.create_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(job_id=self.job["id"])

    def test_supplementary_invoice_for_storage_fees(self):
        advance_to(self.svc, self.job["id"], "ready")
        pay_in_full(self.svc, self.job["id"])
        self.svc.create_invoice(job_id=self.job["id"])
        self.svc.clock.advance_days(20)
        self.svc.accrue_storage_fees()
        extra = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(extra["kind"], "supplementary")
        self.assertEqual(extra["number"], "INV-000002")
        self.assertEqual(extra["total_cents"], 600)

    def test_void_retires_number(self):
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        self.svc.void_invoice(invoice["id"])
        reissued = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(reissued["number"], "INV-000002")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "open")

    def test_vat_split_on_invoice(self):
        self.svc.update_settings(vat_bps="1800")
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair",
             "lines": [{"description": "Work", "unit_cents": 11800,
                        "category": "other"}]}])
        invoice = self.svc.create_invoice(job_id=job["id"])
        self.assertEqual(invoice["subtotal_cents"], 10000)
        self.assertEqual(invoice["vat_cents"], 1800)
        self.assertEqual(invoice["total_cents"], 11800)

    def test_mark_paid_requires_settled_job(self):
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "paid")
        pay_in_full(self.svc, self.job["id"])
        paid = self.svc.set_invoice_status(invoice["id"], "paid")
        self.assertEqual(paid["status"], "paid")

    def test_invoice_cancelled_job_rejected(self):
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(job_id=self.job["id"])

    def test_invoice_needs_exactly_one_target(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(job_id=self.job["id"],
                                    retail_sale_id=1)


class RetailTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.soles, self.polish, self.laces = seed_inventory(
            self.svc)

    def test_sale_decrements_stock_and_records_payment(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 2},
             {"sku": "LACE-BRN", "quantity": 1}],
            customer_id=self.customer["id"], method="card")
        self.assertEqual(sale["subtotal_cents"], 1900 + 700)
        self.assertEqual(sale["total_cents"], 2600)
        self.assertEqual(self.svc.get_item(self.polish["id"])
                         ["quantity"], 18)
        payments = self.svc.list_payments(kind="retail")
        self.assertEqual(payments[0]["amount_cents"], 2600)

    def test_sale_discount_capped(self):
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"sku": "POLISH-BLK", "quantity": 1}],
                discount_cents=951)

    def test_sale_over_stock_rejected_atomically(self):
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"sku": "POLISH-BLK", "quantity": 1},
                 {"sku": "LACE-BRN", "quantity": 99}])
        self.assertEqual(self.svc.get_item(self.polish["id"])
                         ["quantity"], 20)
        self.assertEqual(self.svc.list_retail_sales(), [])

    def test_sale_with_gift_card(self):
        card = self.svc.issue_gift_card(2000)
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 1}],
            method="gift_card", gift_card_code=card["code"])
        self.assertEqual(sale["total_cents"], 950)
        self.assertEqual(self.svc.gift_card_balance(card["code"])
                         ["balance_cents"], 1050)

    def test_return_restocks_and_refunds_discounted_share(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 2}],
            discount_cents=900, method="card")
        # Paid 1000 for 1900 of goods; returning one refunds 500.
        result = self.svc.return_retail_items(
            sale["id"], [{"sku": "POLISH-BLK", "quantity": 1}],
            method="card")
        self.assertEqual(result["refund_cents"], 500)
        self.assertEqual(result["status"], "partially_returned")
        self.assertEqual(self.svc.get_item(self.polish["id"])
                         ["quantity"], 19)

    def test_return_more_than_sold_rejected(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 1}])
        with self.assertRaises(ConflictError):
            self.svc.return_retail_items(
                sale["id"], [{"sku": "POLISH-BLK", "quantity": 2}])

    def test_return_refund_route_enforced(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 1}], method="card")
        with self.assertRaises(ConflictError):
            self.svc.return_retail_items(
                sale["id"], [{"sku": "POLISH-BLK", "quantity": 1}],
                method="cash")
        result = self.svc.return_retail_items(
            sale["id"], [{"sku": "POLISH-BLK", "quantity": 1}],
            method="gift_card")
        self.assertEqual(result["gift_card"]["balance_cents"], 950)

    def test_full_return_status(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "LACE-BRN", "quantity": 2}])
        result = self.svc.return_retail_items(
            sale["id"], [{"sku": "LACE-BRN", "quantity": 2}])
        self.assertEqual(result["status"], "returned")
        with self.assertRaises(ConflictError):
            self.svc.return_retail_items(
                sale["id"], [{"sku": "LACE-BRN", "quantity": 1}])

    def test_retail_invoice(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 1}])
        invoice = self.svc.create_invoice(retail_sale_id=sale["id"])
        self.assertEqual(invoice["kind"], "retail")
        self.assertEqual(invoice["total_cents"], 950)
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(retail_sale_id=sale["id"])


if __name__ == "__main__":
    unittest.main()
