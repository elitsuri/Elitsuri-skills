import unittest

from helpers import (advance_to_ready, advance_to_studio, make_job,
                     make_service, pay_in_full, seed_catalog,
                     seed_piece, seed_customer, seed_staff)
from jeweldesk.errors import ConflictError, ValidationError


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=200000)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])

    def test_deposit_then_balance(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        deposit = self.svc.collect_deposit(self.job["id"])
        self.assertEqual(deposit["amount_cents"], 42500)
        self.assertEqual(deposit["kind"], "deposit")
        detail = pay_in_full(self.svc, self.job["id"])
        self.assertEqual(detail["balance_cents"], 0)
        self.assertEqual(detail["paid_cents"], 85000)

    def test_overpayment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(85001, job_id=self.job["id"])

    def test_zero_and_negative_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(0, job_id=self.job["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_payment(-100, job_id=self.job["id"])

    def test_float_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(10.5, job_id=self.job["id"])

    def test_payment_idempotent(self):
        first = self.svc.add_payment(
            10000, job_id=self.job["id"], idempotency_key="pay-1")
        second = self.svc.add_payment(
            10000, job_id=self.job["id"], idempotency_key="pay-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["paid_cents"], 10000)

    def test_payment_key_reuse_conflicts(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             idempotency_key="pay-2")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(20000, job_id=self.job["id"],
                                 idempotency_key="pay-2")

    def test_bad_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(100, job_id=self.job["id"],
                                 method="barter")

    def test_account_payment_charges_credit(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 10000)

    def test_account_payment_over_limit_blocked(self):
        self.svc.update_customer(self.customer["id"],
                                 credit_limit_cents=5000)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(10000, job_id=self.job["id"],
                                 method="account")

    def test_settle_account(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        payment = self.svc.settle_account(self.customer["id"], 4000)
        self.assertEqual(payment["kind"], "account_settlement")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 6000)

    def test_settle_over_balance_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.settle_account(self.customer["id"], 1)

    def test_settle_idempotent(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        self.svc.settle_account(self.customer["id"], 10000,
                                idempotency_key="settle-1")
        self.svc.settle_account(self.customer["id"], 10000,
                                idempotency_key="settle-1")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 0)

    def test_credit_limit_below_balance_blocked(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        with self.assertRaises(ConflictError):
            self.svc.update_customer(self.customer["id"],
                                     credit_limit_cents=5000)

    def test_deposit_already_collected(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.collect_deposit(self.job["id"])

    def test_payment_on_cancelled_job_blocked(self):
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=self.job["id"])


class RefundTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=200000)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])

    def test_full_refund(self):
        payment = self.svc.add_payment(10000, job_id=self.job["id"])
        refund = self.svc.refund_payment(payment["id"])
        self.assertEqual(refund["amount_cents"], 10000)
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["paid_cents"], 0)

    def test_partial_refunds_capped(self):
        payment = self.svc.add_payment(10000, job_id=self.job["id"])
        self.svc.refund_payment(payment["id"], 6000)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"], 5000)
        self.svc.refund_payment(payment["id"], 4000)
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["paid_cents"], 0)

    def test_account_refund_restores_credit(self):
        payment = self.svc.add_payment(10000, job_id=self.job["id"],
                                       method="account")
        self.svc.refund_payment(payment["id"], 10000)
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 0)

    def test_account_refund_after_settlement_blocked(self):
        payment = self.svc.add_payment(10000, job_id=self.job["id"],
                                       method="account")
        self.svc.settle_account(self.customer["id"], 10000)
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(payment["id"], 10000)

    def test_gift_card_refund_returns_to_card(self):
        card = self.svc.issue_gift_card(20000)
        payment = self.svc.add_payment(
            10000, job_id=self.job["id"], method="gift_card",
            gift_card_id=card["id"])
        self.assertEqual(
            self.svc.get_gift_card(card["id"])["balance_cents"],
            10000)
        self.svc.refund_payment(payment["id"], 10000)
        self.assertEqual(
            self.svc.get_gift_card(card["id"])["balance_cents"],
            20000)


class GiftCardTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])

    def test_issue_and_redeem(self):
        card = self.svc.issue_gift_card(10000)
        self.assertEqual(card["code"], "GC-000001")
        self.svc.add_payment(4000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"])
        updated = self.svc.get_gift_card(card["id"])
        self.assertEqual(updated["balance_cents"], 6000)
        self.assertEqual(updated["status"], "active")

    def test_redeem_to_zero_marks_redeemed(self):
        card = self.svc.issue_gift_card(4000)
        self.svc.add_payment(4000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"])
        self.assertEqual(
            self.svc.get_gift_card(card["id"])["status"], "redeemed")

    def test_insufficient_balance_rejected(self):
        card = self.svc.issue_gift_card(1000)
        with self.assertRaises(ValidationError):
            self.svc.add_payment(2000, job_id=self.job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])

    def test_currency_mismatch_rejected(self):
        card = self.svc.issue_gift_card(10000, currency="EUR")
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, job_id=self.job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])

    def test_issue_idempotent(self):
        first = self.svc.issue_gift_card(10000,
                                         idempotency_key="gc-1")
        second = self.svc.issue_gift_card(10000,
                                          idempotency_key="gc-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.svc.list_gift_cards()), 1)

    def test_custom_code_and_duplicate(self):
        self.svc.issue_gift_card(10000, code="HERITAGE-50")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(5000, code="HERITAGE-50")

    def test_ledger_exactly_once(self):
        card = self.svc.issue_gift_card(10000)
        self.svc.add_payment(3000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"],
                             idempotency_key="redeem-1")
        self.svc.add_payment(3000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"],
                             idempotency_key="redeem-1")
        ledger = self.svc.gift_card_ledger(card["id"])
        self.assertEqual([e["kind"] for e in ledger],
                         ["issue", "redeem"])
        self.assertEqual(ledger[-1]["balance_after_cents"], 7000)

    def test_adjust_requires_reason(self):
        card = self.svc.issue_gift_card(10000)
        with self.assertRaises(ValidationError):
            self.svc.adjust_gift_card(card["id"], 500, "")
        updated = self.svc.adjust_gift_card(card["id"], 500,
                                            "goodwill")
        self.assertEqual(updated["balance_cents"], 10500)

    def test_adjust_below_zero_rejected(self):
        card = self.svc.issue_gift_card(10000)
        with self.assertRaises(ValidationError):
            self.svc.adjust_gift_card(card["id"], -20000, "clawback")

    def test_cancel_pays_out_balance(self):
        card = self.svc.issue_gift_card(10000)
        cancelled = self.svc.cancel_gift_card(card["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["balance_cents"], 0)
        payouts = self.svc.list_payouts()
        self.assertEqual(payouts[0]["amount_cents"], 10000)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=self.job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])

    def test_cancelled_code_never_reused(self):
        card = self.svc.issue_gift_card(10000, code="GC-CUSTOM")
        self.svc.cancel_gift_card(card["id"])
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(5000, code="GC-CUSTOM")

    def test_expire_gift_cards(self):
        card = self.svc.issue_gift_card(10000,
                                        expires_on="2026-03-10")
        self.svc.clock.advance_days(9)
        result = self.svc.expire_gift_cards(as_of="2026-03-11")
        self.assertEqual(result["count"], 1)
        expired = self.svc.get_gift_card(card["id"])
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["balance_cents"], 0)

    def test_expired_card_cannot_redeem(self):
        card = self.svc.issue_gift_card(10000,
                                        expires_on="2026-03-10")
        self.svc.clock.advance_days(20)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=self.job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])

    def test_expiry_in_past_rejected_at_issue(self):
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card(10000, expires_on="2026-03-01")


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])

    def test_issue_invoice_vat_split(self):
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["gross_cents"], 85000)
        # 20% VAT inclusive: net 70833, vat 14167.
        self.assertEqual(invoice["net_cents"], 70833)
        self.assertEqual(invoice["vat_cents"], 14167)
        self.assertEqual(invoice["net_cents"]
                         + invoice["vat_cents"], 85000)

    def test_invoice_lines_sum_to_gross(self):
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(
            sum(l["line_total_cents"] for l in invoice["lines"]),
            85000)

    def test_second_live_invoice_blocked(self):
        self.svc.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.issue_invoice(job_id=self.job["id"])

    def test_void_then_reissue_new_number(self):
        first = self.svc.issue_invoice(job_id=self.job["id"])
        self.svc.void_invoice(first["id"], "wrong amount")
        second = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(second["number"], "INV-000002")

    def test_void_twice_blocked(self):
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.svc.void_invoice(invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(invoice["id"])

    def test_supplementary_invoice(self):
        parent = self.svc.issue_invoice(job_id=self.job["id"])
        supp = self.svc.supplementary_invoice(parent["id"], 5000,
                                              "Extra bushing work")
        self.assertEqual(supp["kind"], "supplementary")
        self.assertEqual(supp["gross_cents"], 5000)
        self.assertEqual(supp["number"], "INV-000002")

    def test_credit_invoice_capped_at_gross(self):
        parent = self.svc.issue_invoice(job_id=self.job["id"])
        credit = self.svc.credit_invoice(parent["id"], 10000)
        self.assertEqual(credit["gross_cents"], -10000)
        with self.assertRaises(ValidationError):
            self.svc.credit_invoice(parent["id"], 80000)

    def test_void_parent_with_children_blocked(self):
        parent = self.svc.issue_invoice(job_id=self.job["id"])
        self.svc.supplementary_invoice(parent["id"], 5000)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(parent["id"])

    def test_invoice_paid_status_syncs(self):
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["status"], "open")
        pay_in_full(self.svc, self.job["id"])
        self.assertEqual(
            self.svc.invoice_detail(invoice["id"])["status"], "paid")

    def test_lines_blocked_after_invoice(self):
        self.svc.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_job_line(self.job["id"],
                                  {"service_code": "ENGRAVE",
                                   "quantity": 1})

    def test_invoice_needs_exactly_one_target(self):
        with self.assertRaises(ValidationError):
            self.svc.issue_invoice()
        with self.assertRaises(ValidationError):
            self.svc.issue_invoice(job_id=self.job["id"],
                                   retail_sale_id=1)

    def test_zero_vat_setting(self):
        self.svc.update_settings(vat_bps=0)
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["net_cents"], 85000)
        self.assertEqual(invoice["vat_cents"], 0)

    def test_get_by_number(self):
        self.svc.issue_invoice(job_id=self.job["id"])
        found = self.svc.get_invoice_by_number("INV-000001")
        self.assertEqual(found["job_id"], self.job["id"])


if __name__ == "__main__":
    unittest.main()
