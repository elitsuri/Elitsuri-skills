import threading
import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from keydesk import ConflictError, ValidationError


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])  # 1800 total

    def test_payment_capped_at_balance(self):
        with self.assertRaises(ConflictError):
            self.s.add_payment(1801, job_id=self.job["id"])
        self.s.add_payment(1800, job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.s.add_payment(1, job_id=self.job["id"])

    def test_partial_payments(self):
        self.s.add_payment(500, job_id=self.job["id"])
        detail = self.s.job_detail(self.job["id"])
        self.assertEqual(detail["paid_cents"], 500)
        self.assertEqual(detail["balance_cents"], 1300)

    def test_deposit_parts_never_recollected(self):
        self.s.collect_deposit(self.job["id"], 400)
        detail = self.s.job_detail(self.job["id"])
        self.assertEqual(detail["deposit_remaining_cents"], 500)
        with self.assertRaises(ConflictError):
            self.s.collect_deposit(self.job["id"], 501)
        self.s.collect_deposit(self.job["id"])  # remaining 500
        with self.assertRaises(ConflictError):
            self.s.collect_deposit(self.job["id"])

    def test_idempotency_same_operation(self):
        p1 = self.s.add_payment(500, job_id=self.job["id"],
                                idempotency_key="click-1")
        p2 = self.s.add_payment(500, job_id=self.job["id"],
                                idempotency_key="click-1")
        self.assertEqual(p1["id"], p2["id"])
        self.assertEqual(
            self.s.job_detail(self.job["id"])["paid_cents"], 500)

    def test_idempotency_scoped_to_full_operation(self):
        self.s.add_payment(500, job_id=self.job["id"],
                           idempotency_key="click-1")
        with self.assertRaises(ConflictError):
            self.s.add_payment(600, job_id=self.job["id"],
                               idempotency_key="click-1")
        other = make_job(self.s, self.c["id"])
        with self.assertRaises(ConflictError):
            self.s.add_payment(500, job_id=other["id"],
                               idempotency_key="click-1")
        with self.assertRaises(ConflictError):
            self.s.collect_deposit(self.job["id"], 500,
                                   idempotency_key="click-1")

    def test_concurrent_payments_never_overcollect(self):
        errors = []

        def pay():
            try:
                self.s.add_payment(900, job_id=self.job["id"])
            except ConflictError as exc:
                errors.append(str(exc))

        threads = [threading.Thread(target=pay) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        detail = self.s.job_detail(self.job["id"])
        self.assertEqual(detail["paid_cents"], 1800)
        self.assertEqual(len(errors), 4)

    def test_account_payment_credit_limit(self):
        with self.assertRaises(ConflictError):
            self.s.add_payment(100, job_id=self.job["id"],
                               method="account")  # no credit
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=1000)
        job = make_job(self.s, c["id"])
        self.s.add_payment(1000, job_id=job["id"], method="account")
        self.assertEqual(
            self.s.get_customer(c["id"])["account_balance_cents"],
            1000)
        with self.assertRaises(ConflictError):
            self.s.add_payment(1, job_id=job["id"], method="account")

    def test_account_settle(self):
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=5000)
        job = make_job(self.s, c["id"])
        self.s.add_payment(1800, job_id=job["id"], method="account")
        with self.assertRaises(ConflictError):
            self.s.settle_account(c["id"], 1801)
        self.s.settle_account(c["id"], 800, method="card")
        self.assertEqual(
            self.s.get_customer(c["id"])["account_balance_cents"],
            1000)

    def test_payment_on_cancelled_job_blocked(self):
        self.s.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.s.add_payment(100, job_id=self.job["id"])


class RefundTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])

    def test_refund_by_original_route(self):
        payment = self.s.add_payment(1000, job_id=self.job["id"],
                                     method="card")
        refund = self.s.refund_payment(payment["id"], 400)
        self.assertEqual(refund["method"], "card")
        detail = self.s.job_detail(self.job["id"])
        self.assertEqual(detail["paid_cents"], 600)

    def test_refund_capped(self):
        payment = self.s.add_payment(500, job_id=self.job["id"])
        self.s.refund_payment(payment["id"], 500)
        with self.assertRaises(ConflictError):
            self.s.refund_payment(payment["id"], 1)

    def test_gift_card_refund_returns_to_card_not_cash(self):
        card = self.s.issue_gift_card(5000)
        payment = self.s.add_payment(
            1800, job_id=self.job["id"], method="gift_card",
            gift_card_id=card["id"])
        self.assertEqual(
            self.s.get_gift_card(card["id"])["balance_cents"], 3200)
        refund = self.s.refund_payment(payment["id"])
        self.assertEqual(refund["method"], "gift_card")
        self.assertEqual(
            self.s.get_gift_card(card["id"])["balance_cents"], 5000)

    def test_account_refund_reverses_balance(self):
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=5000)
        job = make_job(self.s, c["id"])
        payment = self.s.add_payment(1800, job_id=job["id"],
                                     method="account")
        self.s.refund_payment(payment["id"], 1800)
        self.assertEqual(
            self.s.get_customer(c["id"])["account_balance_cents"], 0)


class GiftCardTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)

    def test_issue_auto_code_and_ledger(self):
        card = self.s.issue_gift_card(5000)
        self.assertEqual(card["code"], "GC-000001")
        ledger = self.s.gift_card_ledger(card["id"])
        self.assertEqual(sum(e["delta_cents"] for e in ledger), 5000)

    def test_custom_code_and_duplicate(self):
        self.s.issue_gift_card(1000, code="XMAS-25")
        with self.assertRaises(ConflictError):
            self.s.issue_gift_card(1000, code="XMAS-25")

    def test_redeem_to_zero_then_refund_reactivates(self):
        card = self.s.issue_gift_card(1800)
        job = make_job(self.s, self.c["id"])
        payment = self.s.add_payment(
            1800, job_id=job["id"], method="gift_card",
            gift_card_id=card["id"])
        self.assertEqual(self.s.get_gift_card(card["id"])["status"],
                         "redeemed")
        self.s.refund_payment(payment["id"], 500)
        card = self.s.get_gift_card(card["id"])
        self.assertEqual(card["status"], "active")
        self.assertEqual(card["balance_cents"], 500)

    def test_currency_mismatch_never_converted(self):
        card = self.s.issue_gift_card(5000, currency="EUR")
        job = make_job(self.s, self.c["id"])  # USD
        with self.assertRaises(ConflictError):
            self.s.add_payment(100, job_id=job["id"],
                               method="gift_card",
                               gift_card_id=card["id"])

    def test_insufficient_balance(self):
        card = self.s.issue_gift_card(100)
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ConflictError):
            self.s.add_payment(200, job_id=job["id"],
                               method="gift_card",
                               gift_card_id=card["id"])

    def test_cancel_pays_out_and_retires_code(self):
        card = self.s.issue_gift_card(3000, code="GIFT-1")
        job = make_job(self.s, self.c["id"])
        self.s.add_payment(1000, job_id=job["id"],
                           method="gift_card", gift_card_id=card["id"])
        cancelled = self.s.cancel_gift_card(card["id"])
        self.assertEqual(cancelled["balance_cents"], 0)
        payouts = self.s.list_payouts()
        self.assertEqual(payouts[-1]["amount_cents"], 2000)
        with self.assertRaises(ConflictError):
            self.s.issue_gift_card(1000, code="GIFT-1")
        ledger = self.s.gift_card_ledger(card["id"])
        self.assertEqual(sum(e["delta_cents"] for e in ledger), 0)

    def test_expire_due_cards(self):
        card = self.s.issue_gift_card(2500)
        self.s.clock.advance_days(366)
        result = self.s.expire_gift_cards()
        self.assertEqual(result["count"], 1)
        card = self.s.get_gift_card(card["id"])
        self.assertEqual(card["status"], "expired")
        self.assertEqual(card["balance_cents"], 0)
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ConflictError):
            self.s.add_payment(100, job_id=job["id"],
                               method="gift_card",
                               gift_card_id=card["id"])

    def test_issue_idempotent(self):
        c1 = self.s.issue_gift_card(5000, idempotency_key="sale-1")
        c2 = self.s.issue_gift_card(5000, idempotency_key="sale-1")
        self.assertEqual(c1["id"], c2["id"])
        self.assertEqual(len(self.s.list_gift_cards()), 1)


class RetailTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.kw1, self.restricted, self.padlock, self.lube = \
            seed_inventory(self.s)
        self.c = seed_customer(self.s)

    def test_sale_decrements_stock_and_takes_payment(self):
        sale = self.s.create_retail_sale(
            [{"item_id": self.padlock["id"], "quantity": 2}],
            payments=[{"amount_cents": 3800, "method": "card"}])
        self.assertEqual(sale["total_cents"], 3800)
        self.assertEqual(sale["balance_cents"], 0)
        self.assertEqual(self.s.get_inventory_item(
            self.padlock["id"])["quantity"], 8)

    def test_restricted_blank_never_retail(self):
        with self.assertRaises(ConflictError):
            self.s.create_retail_sale(
                [{"item_id": self.restricted["id"], "quantity": 1}])

    def test_oversell_blocked(self):
        with self.assertRaises(ConflictError):
            self.s.create_retail_sale(
                [{"item_id": self.padlock["id"], "quantity": 99}])

    def test_discount_over_large_rejected(self):
        with self.assertRaises(ValidationError):
            self.s.create_retail_sale(
                [{"item_id": self.padlock["id"], "quantity": 1}],
                discount_bps=6000)

    def test_return_refunds_discounted_share_and_restocks(self):
        sale = self.s.create_retail_sale(
            [{"item_id": self.padlock["id"], "quantity": 2}],
            discount_bps=1000,  # 10% off: paid 3420
            payments=[{"amount_cents": 3420, "method": "cash"}])
        line_id = sale["lines"][0]["id"]
        returned = self.s.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        self.assertEqual(returned["refund_cents"], 1710)
        self.assertEqual(returned["status"], "partially_returned")
        self.assertEqual(self.s.get_inventory_item(
            self.padlock["id"])["quantity"], 9)
        returned = self.s.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        self.assertEqual(returned["status"], "returned")
        self.assertEqual(returned["refund_cents"], 1710)

    def test_return_more_than_sold_blocked(self):
        sale = self.s.create_retail_sale(
            [{"item_id": self.padlock["id"], "quantity": 1}],
            payments=[{"amount_cents": 1900, "method": "cash"}])
        with self.assertRaises(ConflictError):
            self.s.return_retail_items(
                sale["id"],
                [{"line_id": sale["lines"][0]["id"], "quantity": 2}])

    def test_gift_card_tender_and_return_to_card(self):
        card = self.s.issue_gift_card(5000)
        sale = self.s.create_retail_sale(
            [{"item_id": self.padlock["id"], "quantity": 1}],
            payments=[{"amount_cents": 1900, "method": "gift_card",
                       "gift_card_id": card["id"]}])
        self.s.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        self.assertEqual(
            self.s.get_gift_card(card["id"])["balance_cents"], 5000)


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])  # 1800

    def test_sequential_vat_invoice(self):
        invoice = self.s.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["gross_cents"], 1800)
        self.assertEqual(invoice["net_cents"] + invoice["vat_cents"],
                         1800)
        self.assertEqual(invoice["vat_bps"], 2000)
        self.assertEqual(
            sum(l["line_total_cents"] for l in invoice["lines"]),
            1800)

    def test_second_standard_invoice_blocked(self):
        self.s.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.s.issue_invoice(job_id=self.job["id"])

    def test_void_retires_number_never_reused(self):
        invoice = self.s.issue_invoice(job_id=self.job["id"])
        self.s.void_invoice(invoice["id"], reason="Wrong customer")
        replacement = self.s.issue_invoice(job_id=self.job["id"])
        self.assertEqual(replacement["number"], "INV-000002")

    def test_paid_invoice_cannot_void_credit_instead(self):
        pay_in_full(self.s, self.job["id"])
        invoice = self.s.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["status"], "paid")
        with self.assertRaises(ConflictError):
            self.s.void_invoice(invoice["id"])
        credit = self.s.supplementary_invoice(
            invoice["id"], 300, "Goodwill credit", kind="credit")
        self.assertEqual(credit["gross_cents"], -300)
        self.assertEqual(credit["number"], "INV-000002")

    def test_supplementary_invoice(self):
        invoice = self.s.issue_invoice(job_id=self.job["id"])
        extra = self.s.supplementary_invoice(
            invoice["id"], 450, "Storage fee")
        self.assertEqual(extra["kind"], "supplementary")
        self.assertEqual(extra["parent_invoice_id"], invoice["id"])
        self.assertEqual(extra["gross_cents"], 450)

    def test_invoice_status_syncs_with_payment(self):
        invoice = self.s.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["status"], "open")
        pay_in_full(self.s, self.job["id"])
        self.assertEqual(
            self.s.invoice_detail(invoice["id"])["status"], "paid")

    def test_invoice_needs_exactly_one_target(self):
        with self.assertRaises(ValidationError):
            self.s.issue_invoice()
        with self.assertRaises(ValidationError):
            self.s.issue_invoice(job_id=self.job["id"],
                                 retail_sale_id=1)


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])  # total 1800

    def test_cap_is_max_of_multiplier_and_declared(self):
        claim = self.s.add_claim(self.job["id"], 50000,
                                 kind="lock_damage")
        self.assertEqual(claim["cap_cents"], 18000)  # 10 x 1800
        job2 = self.s.create_job(
            self.c["id"], "safe",
            [{"service_code": "SAFE-OPEN"}],
            safe_opening_method="manipulation",
            declared_value_cents=500000)
        claim2 = self.s.add_claim(job2["id"], 100000)
        self.assertEqual(claim2["cap_cents"], 500000)

    def test_aggregate_cap_cannot_be_split(self):
        c1 = self.s.add_claim(self.job["id"], 15000)
        c2 = self.s.add_claim(self.job["id"], 15000)
        self.s.set_claim_status(c1["id"], "approved")
        with self.assertRaises(ConflictError):
            self.s.set_claim_status(c2["id"], "approved")
        # Approving within the remaining cap works.
        self.s.set_claim_status(c2["id"], "approved",
                                approved_cents=3000)

    def test_workflow_and_partial_payments(self):
        claim = self.s.add_claim(self.job["id"], 10000)
        with self.assertRaises(ConflictError):
            self.s.pay_claim(claim["id"])
        self.s.set_claim_status(claim["id"], "investigating")
        self.s.set_claim_status(claim["id"], "approved",
                                approved_cents=8000)
        paid = self.s.pay_claim(claim["id"], 3000)
        self.assertEqual(paid["status"], "approved")
        with self.assertRaises(ConflictError):
            self.s.pay_claim(claim["id"], 5001)
        paid = self.s.pay_claim(claim["id"])
        self.assertEqual(paid["status"], "paid")
        payouts = [p for p in self.s.list_payouts()
                   if p["kind"] == "claim"]
        self.assertEqual(sum(p["amount_cents"] for p in payouts),
                         8000)

    def test_rejected_claim_terminal(self):
        claim = self.s.add_claim(self.job["id"], 1000)
        self.s.set_claim_status(claim["id"], "rejected")
        with self.assertRaises(ConflictError):
            self.s.set_claim_status(claim["id"], "approved")


class ExpenseTests(unittest.TestCase):
    def test_expense_lifecycle(self):
        s = make_service()
        expense = s.add_expense("blanks", "KW1 blanks x500", 22500)
        self.assertEqual(expense["spent_on"], "2026-03-02")
        self.assertEqual(len(s.list_expenses(category="blanks")), 1)
        s.delete_expense(expense["id"])
        self.assertEqual(len(s.list_expenses()), 0)
        with self.assertRaises(ValidationError):
            s.add_expense("yachts", "Nope", 100)


if __name__ == "__main__":
    unittest.main()
