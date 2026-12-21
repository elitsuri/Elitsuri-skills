import unittest

from helpers import (advance_to, make_job, make_service, pay_in_full,
                     seed_catalog, seed_customer, seed_inventory)
from watchdesk import ConflictError, ValidationError


class DepositPaymentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
        self.job = make_job(self.svc, self.customer["id"])
    def test_collect_deposit(self):
        payment = self.svc.collect_deposit(self.job["id"])
        self.assertEqual(payment["kind"], "deposit")
        self.assertEqual(payment["amount_cents"], 14000)
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["deposit_outstanding_cents"], 0)
        self.assertEqual(detail["balance_cents"], 14000)
    def test_deposit_not_recollected(self):
        self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=self.job["id"],
                                 kind="deposit")
    def test_partial_deposit_then_rest(self):
        self.svc.collect_deposit(self.job["id"], 5000)
        self.svc.collect_deposit(self.job["id"], 9000)
        self.assertEqual(
            self.svc.job_detail(self.job["id"])
            ["deposit_outstanding_cents"], 0)
    def test_deposit_overpay_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.collect_deposit(self.job["id"], 14001)
    def test_deposit_retry_idempotent(self):
        first = self.svc.collect_deposit(
            self.job["id"], idempotency_key="dep-1")
        retry = self.svc.collect_deposit(
            self.job["id"], idempotency_key="dep-1")
        self.assertEqual(first["id"], retry["id"])
        self.assertEqual(
            len(self.svc.list_payments(job_id=self.job["id"])), 1)
    def test_payment_capped_at_balance(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(28001, job_id=self.job["id"])
    def test_payment_exact_balance(self):
        pay_in_full(self.svc, self.job["id"])
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["balance_cents"],
            0)
    def test_payment_idempotency(self):
        first = self.svc.add_payment(
            1000, job_id=self.job["id"], idempotency_key="p-1")
        retry = self.svc.add_payment(
            1000, job_id=self.job["id"], idempotency_key="p-1")
        self.assertEqual(first["id"], retry["id"])
    def test_idempotency_key_reuse_different_amount(self):
        self.svc.add_payment(1000, job_id=self.job["id"],
                             idempotency_key="p-1")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(2000, job_id=self.job["id"],
                                 idempotency_key="p-1")
    def test_payment_before_intake_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, job_id=self.job["id"],
                                 paid_on="2026-03-01")
    def test_future_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, job_id=self.job["id"],
                                 paid_on="2026-03-03")
    def test_payment_on_cancelled_rejected(self):
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1000, job_id=self.job["id"])
    def test_bad_method(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, job_id=self.job["id"],
                                 method="barter")
    def test_account_payment_within_credit(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 10000)
    def test_account_payment_over_credit(self):
        poor = self.svc.add_customer("Poor", phone="555-4444",
                                     credit_limit_cents=5000)
        job = make_job(self.svc, poor["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(10000, job_id=job["id"],
                                 method="account")
    def test_settle_account(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        self.svc.settle_account(self.customer["id"], 4000)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 6000)
        self.svc.settle_account(self.customer["id"])
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 0)
    def test_settle_over_balance_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.settle_account(self.customer["id"], 100)
    def test_settle_by_gift_card_rejected(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        with self.assertRaises(ValidationError):
            self.svc.settle_account(self.customer["id"], 100,
                                    method="gift_card")


class RefundTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
        self.job = make_job(self.svc, self.customer["id"])
    def test_refund_cash(self):
        pay_in_full(self.svc, self.job["id"], method="cash")
        refund = self.svc.add_refund(self.job["id"], 5000,
                                     method="cash")
        self.assertEqual(refund["amount_cents"], 5000)
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["balance_cents"],
            5000)
    def test_refund_wrong_route_rejected(self):
        pay_in_full(self.svc, self.job["id"], method="card")
        with self.assertRaises(ValidationError):
            self.svc.add_refund(self.job["id"], 5000,
                                method="cash")
    def test_refund_over_paid_rejected(self):
        self.svc.add_payment(1000, job_id=self.job["id"],
                             method="cash")
        with self.assertRaises(ValidationError):
            self.svc.add_refund(self.job["id"], 1001,
                                method="cash")
    def test_refund_idempotent(self):
        pay_in_full(self.svc, self.job["id"])
        first = self.svc.add_refund(
            self.job["id"], 1000, idempotency_key="r-1")
        retry = self.svc.add_refund(
            self.job["id"], 1000, idempotency_key="r-1")
        self.assertEqual(first["id"], retry["id"])
    def test_gift_refund_back_to_card(self):
        card = self.svc.issue_gift_card(30000)
        self.svc.add_payment(20000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])
            ["balance_cents"], 10000)
        self.svc.add_refund(self.job["id"], 5000,
                            method="gift_card")
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])
            ["balance_cents"], 15000)
    def test_gift_refund_not_other_customers_card(self):
        other = self.svc.add_customer("Other", phone="555-8888")
        card = self.svc.issue_gift_card(
            30000, customer_id=self.customer["id"])
        self.svc.add_payment(20000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        other_card = self.svc.issue_gift_card(
            1000, customer_id=other["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_refund(
                self.job["id"], 1000, method="gift_card",
                gift_card_code=other_card["code"])
    def test_account_refund_reduces_balance(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        self.svc.add_refund(self.job["id"], 4000, method="account")
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 6000)
    def test_settled_account_refunds_by_tender(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        self.svc.settle_account(self.customer["id"], 10000,
                                method="card")
        with self.assertRaises(ValidationError):
            self.svc.add_refund(self.job["id"], 1000,
                                method="account")
        refund = self.svc.add_refund(self.job["id"], 1000,
                                     method="card")
        self.assertEqual(refund["method"], "card")


class GiftCardTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
    def test_issue_auto_code(self):
        card = self.svc.issue_gift_card(10000)
        self.assertEqual(card["code"], "GC-000001")
        self.assertEqual(card["balance_cents"], 10000)
        self.assertEqual(card["status"], "active")
    def test_issue_custom_code(self):
        card = self.svc.issue_gift_card(10000, code="HOLIDAY-1")
        self.assertEqual(card["code"], "HOLIDAY-1")
    def test_duplicate_code(self):
        self.svc.issue_gift_card(10000, code="HOLIDAY-1")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(5000, code="HOLIDAY-1")
    def test_issue_records_payment(self):
        self.svc.issue_gift_card(10000, method="card")
        payments = self.svc.list_payments(kind="gift_card_sale")
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["amount_cents"], 10000)
    def test_issue_idempotent(self):
        first = self.svc.issue_gift_card(
            10000, idempotency_key="g-1")
        retry = self.svc.issue_gift_card(
            10000, idempotency_key="g-1")
        self.assertEqual(first["id"], retry["id"])
    def test_redeem_on_job(self):
        card = self.svc.issue_gift_card(10000)
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        self.svc.add_payment(2500, job_id=job["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])
            ["balance_cents"], 7500)
    def test_redeem_over_balance(self):
        card = self.svc.issue_gift_card(1000)
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(2500, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_code=card["code"])
    def test_exhausted_status(self):
        card = self.svc.issue_gift_card(2500)
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        self.svc.add_payment(2500, job_id=job["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        self.assertEqual(
            self.svc.get_gift_card(card["id"])["status"],
            "exhausted")
    def test_ledger_sums_to_balance(self):
        card = self.svc.issue_gift_card(10000)
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        self.svc.add_payment(2500, job_id=job["id"],
                             method="gift_card",
                             gift_card_code=card["code"])
        ledger = self.svc.gift_card_ledger(code=card["code"])
        self.assertEqual(
            sum(e["delta_cents"] for e in ledger), 7500)
        self.assertEqual(ledger[-1]["balance_after"], 7500)
    def test_adjust_card(self):
        card = self.svc.issue_gift_card(10000)
        self.svc.adjust_gift_card(card["id"], -1500,
                                  notes="goodwill correction")
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])
            ["balance_cents"], 8500)
    def test_adjust_below_zero_rejected(self):
        card = self.svc.issue_gift_card(1000)
        with self.assertRaises(ConflictError):
            self.svc.adjust_gift_card(card["id"], -2000)
    def test_cancel_with_payout(self):
        card = self.svc.issue_gift_card(10000)
        cancelled = self.svc.cancel_gift_card(
            card["id"], refund_unused=True)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["balance_cents"], 0)
        payouts = self.svc.list_payouts(kind="gift_card_refund")
        self.assertEqual(payouts[0]["amount_cents"], 10000)
    def test_cancel_with_balance_needs_refund_flag(self):
        card = self.svc.issue_gift_card(10000)
        with self.assertRaises(ConflictError):
            self.svc.cancel_gift_card(card["id"])
    def test_expire_cards(self):
        card = self.svc.issue_gift_card(
            10000, expires_on="2026-03-10")
        self.svc.clock.advance_days(20)
        expired = self.svc.expire_gift_cards()
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0]["status"], "expired")
        # Balance stays as liability and can be paid out.
        self.assertEqual(expired[0]["balance_cents"], 10000)
        self.svc.cancel_gift_card(card["id"], refund_unused=True)
    def test_expired_cannot_redeem(self):
        card = self.svc.issue_gift_card(
            10000, expires_on="2026-03-10")
        self.svc.clock.advance_days(20)
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_code=card["code"])
    def test_expire_into_future_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.expire_gift_cards(as_of="2027-01-01")
    def test_currency_mismatch_rejected(self):
        card = self.svc.issue_gift_card(10000, currency="EUR")
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        with self.assertRaises(ValidationError):
            self.svc.add_payment(100, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_code=card["code"])


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])
    def test_invoice_job(self):
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["total_cents"], 28000)
        self.assertEqual(invoice["kind"], "standard")
        self.assertEqual(
            sum(l["line_total_cents"] for l in invoice["lines"]),
            28000)
    def test_double_invoice_rejected(self):
        self.svc.create_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(job_id=self.job["id"])
    def test_void_then_reinvoice_new_number(self):
        first = self.svc.create_invoice(job_id=self.job["id"])
        self.svc.void_invoice(first["id"])
        second = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(second["number"], "INV-000002")
    def test_vat_split_on_invoice(self):
        self.svc.update_settings(vat_bps="1800")
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["net_cents"]
                         + invoice["vat_cents"], 28000)
        self.assertEqual(invoice["vat_bps"], 1800)
    def test_supplementary_after_storage_fee(self):
        advance_to(self.svc, self.job["id"], "ready")
        self.svc.create_invoice(job_id=self.job["id"])
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage_fees()
        supplementary = self.svc.create_invoice(
            job_id=self.job["id"])
        self.assertEqual(supplementary["kind"], "supplementary")
        self.assertEqual(supplementary["total_cents"], 1000)
    def test_invoice_pay_and_void_states(self):
        invoice = self.svc.create_invoice(job_id=self.job["id"])
        paid = self.svc.pay_invoice(invoice["id"])
        self.assertEqual(paid["status"], "paid")
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(invoice["id"])
    def test_invoice_needs_exactly_one_target(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(job_id=self.job["id"],
                                    retail_sale_id=1)
    def test_retail_invoice_net_of_returns(self):
        _b, _c, straps = seed_inventory(self.svc)
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 2}])
        self.svc.return_retail_items(
            sale["id"], [{"sku": "STRAP-20", "quantity": 1}])
        invoice = self.svc.create_invoice(
            retail_sale_id=sale["id"])
        self.assertEqual(invoice["total_cents"], 4500)
        self.assertEqual(invoice["kind"], "retail")


class RetailTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
        self.batteries, self.crystals, self.straps = \
            seed_inventory(self.svc)
    def test_sell_strap(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 2}],
            customer_id=self.customer["id"])
        self.assertEqual(sale["total_cents"], 9000)
        self.assertEqual(
            self.svc.get_inventory_item(self.straps["id"])
            ["quantity"], 18)
    def test_sell_discount(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}],
            discount_bps=1000)
        self.assertEqual(sale["discount_cents"], 450)
        self.assertEqual(sale["total_cents"], 4050)
    def test_sell_discount_over_cap(self):
        with self.assertRaises(ValidationError):
            self.svc.create_retail_sale(
                [{"sku": "STRAP-20"}], discount_bps=5000)
    def test_sell_no_retail_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_retail_sale([{"sku": "BAT-377"}])
    def test_sell_over_stock_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"sku": "STRAP-20", "quantity": 21}])
    def test_return_exact_discounted_share(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 3}],
            discount_bps=1000)
        self.assertEqual(sale["total_cents"], 12150)
        first = self.svc.return_retail_items(
            sale["id"], [{"sku": "STRAP-20", "quantity": 1}])
        self.assertEqual(first["refund_cents"], 4050)
        rest = self.svc.return_retail_items(
            sale["id"], [{"sku": "STRAP-20", "quantity": 2}])
        self.assertEqual(rest["refund_cents"], 8100)
        self.assertEqual(rest["status"], "returned")
        self.assertEqual(
            self.svc.get_inventory_item(self.straps["id"])
            ["quantity"], 20)
    def test_return_odd_cents_true_up(self):
        # 3 x 4500 at 7% off: total 12555, per-unit share 4185.
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 3}],
            discount_bps=700)
        total_refunded = 0
        for _ in range(3):
            result = self.svc.return_retail_items(
                sale["id"], [{"sku": "STRAP-20", "quantity": 1}])
            total_refunded += result["refund_cents"]
        self.assertEqual(total_refunded, sale["total_cents"])
    def test_return_more_than_sold(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}])
        with self.assertRaises(ValidationError):
            self.svc.return_retail_items(
                sale["id"], [{"sku": "STRAP-20", "quantity": 2}])
    def test_return_wrong_method_rejected(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20"}], method="card")
        with self.assertRaises(ValidationError):
            self.svc.return_retail_items(
                sale["id"], [{"sku": "STRAP-20"}], method="cash")
    def test_return_no_restock(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}])
        self.svc.return_retail_items(
            sale["id"], [{"sku": "STRAP-20"}], restock=False)
        self.assertEqual(
            self.svc.get_inventory_item(self.straps["id"])
            ["quantity"], 19)
    def test_sell_on_account(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "STRAP-20"}],
            customer_id=self.customer["id"], method="account")
        self.assertEqual(sale["total_cents"], 4500)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 4500)
        self.svc.return_retail_items(
            sale["id"], [{"sku": "STRAP-20"}])
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 0)
    def test_sell_by_gift_card(self):
        card = self.svc.issue_gift_card(10000)
        self.svc.create_retail_sale(
            [{"sku": "STRAP-20"}], method="gift_card",
            gift_card_code=card["code"])
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])
            ["balance_cents"], 5500)
    def test_invoiced_sale_return_blocked(self):
        sale = self.svc.create_retail_sale([{"sku": "STRAP-20"}])
        self.svc.create_invoice(retail_sale_id=sale["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_retail_items(
                sale["id"], [{"sku": "STRAP-20"}])


if __name__ == "__main__":
    unittest.main()
