import unittest

from helpers import (advance_to_ready, advance_to_repair, make_job,
                     make_service, seed_bike, seed_catalog,
                     seed_customer, seed_parts, seed_staff)
from bikedesk.errors import BikeDeskError


class MoneyBase(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        self.staff = seed_staff(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])


class PaymentTests(MoneyBase):
    def test_payment_capped_at_balance(self):
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 8501)

    def test_payment_exact_balance(self):
        self.s.record_payment("job", self.job["id"], 8500)
        self.assertEqual(
            self.s.get_job(self.job["id"])["balance_cents"], 0)

    def test_zero_and_negative_payment_rejected(self):
        for amount in (0, -100):
            with self.assertRaises(BikeDeskError):
                self.s.record_payment("job", self.job["id"], amount)

    def test_float_payment_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 10.0)

    def test_payment_idempotent(self):
        first = self.s.record_payment("job", self.job["id"], 1000,
                                      idempotency_key="p1")
        second = self.s.record_payment("job", self.job["id"], 1000,
                                       idempotency_key="p1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            self.s.get_job(self.job["id"])["net_paid_cents"], 1000)

    def test_payment_key_reuse_different_amount_conflicts(self):
        self.s.record_payment("job", self.job["id"], 1000,
                              idempotency_key="p1")
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 2000,
                                  idempotency_key="p1")

    def test_refund_capped_at_net_paid(self):
        self.s.record_payment("job", self.job["id"], 1000)
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 1001)

    def test_refund_bucket_gift_money_not_cash(self):
        card = self.s.issue_gift_card(5000)
        self.s.record_payment("job", self.job["id"], 5000,
                              method="gift_card",
                              gift_card_id=card["id"])
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 100, method="cash")
        refund = self.s.refund("job", self.job["id"], 100,
                               method="gift_card",
                               gift_card_id=card["id"])
        self.assertEqual(refund["kind"], "refund")
        self.assertEqual(self.s.get_gift_card(card["id"])
                         ["balance_cents"], 100)

    def test_deposit_refund_rule_after_gate(self):
        advance_to_repair(self.s, self.job["id"])
        job = self.s.get_job(self.job["id"])
        self.assertEqual(job["net_paid_cents"],
                         job["deposit_due_cents"])
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 1)

    def test_deposit_refund_rule_on_hold_from_repair(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.hold_job(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 1)

    def test_refund_above_deposit_allowed(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.record_payment("job", self.job["id"], 1000)
        self.s.refund("job", self.job["id"], 1000)
        job = self.s.get_job(self.job["id"])
        self.assertEqual(job["net_paid_cents"],
                         job["deposit_due_cents"])

    def test_account_payment_within_credit_limit(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        self.assertEqual(self.s.account_balance(self.customer["id"]),
                         8500)

    def test_account_payment_over_credit_limit_rejected(self):
        self.s.update_customer(self.customer["id"],
                               credit_limit_cents=1000)
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 1001,
                                  method="account")

    def test_account_currency_mismatch_rejected(self):
        eur_customer = seed_customer(
            self.s, name="Euro", phone="555-7777",
            email="euro@example.com", currency="EUR")
        bike = seed_bike(self.s, eur_customer["id"], serial="EUR1")
        job = make_job(self.s, eur_customer["id"], bike["id"])
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", job["id"], 100,
                                  method="account")

    def test_settle_account(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        self.s.settle_account(self.customer["id"], 8500)
        self.assertEqual(self.s.account_balance(self.customer["id"]),
                         0)

    def test_settle_over_balance_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.settle_account(self.customer["id"], 1)

    def test_credit_limit_cannot_drop_below_balance(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        with self.assertRaises(BikeDeskError):
            self.s.update_customer(self.customer["id"],
                                   credit_limit_cents=100)

    def test_commission_snapshot_on_payment(self):
        senior = self.staff[0]
        payment = self.s.record_payment("job", self.job["id"], 1000,
                                        staff_id=senior["id"])
        self.assertEqual(payment["commission_bps"], 500)
        self.s.update_staff(senior["id"], commission_bps=900)
        stored = self.s.list_payments(target_type="job",
                                      target_id=self.job["id"])[0]
        self.assertEqual(stored["commission_bps"], 500)


class GiftCardTests(MoneyBase):
    def test_issue_sequence_and_ledger(self):
        card = self.s.issue_gift_card(10000)
        self.assertEqual(card["code"], "GC-000001")
        self.assertEqual(card["balance_cents"], 10000)
        ledger = self.s.gift_ledger(card["id"])
        self.assertEqual([(e["kind"], e["delta_cents"]) for e in
                          ledger], [("issue", 10000)])

    def test_issue_idempotent(self):
        first = self.s.issue_gift_card(10000, idempotency_key="g1")
        second = self.s.issue_gift_card(10000, idempotency_key="g1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.s.list_gift_cards()), 1)

    def test_custom_code_duplicate_variant_rejected(self):
        self.s.issue_gift_card(1000, code="GC-7")
        with self.assertRaises(BikeDeskError):
            self.s.issue_gift_card(1000, code="gc 007")

    def test_redeem_decrements(self):
        card = self.s.issue_gift_card(10000)
        self.s.record_payment("job", self.job["id"], 3000,
                              method="gift_card",
                              gift_card_id=card["id"])
        self.assertEqual(self.s.get_gift_card(card["id"])
                         ["balance_cents"], 7000)

    def test_redeem_over_balance_rejected(self):
        card = self.s.issue_gift_card(1000)
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 1001,
                                  method="gift_card",
                                  gift_card_id=card["id"])

    def test_redeem_currency_mismatch_rejected(self):
        card = self.s.issue_gift_card(10000, currency="EUR")
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 100,
                                  method="gift_card",
                                  gift_card_id=card["id"])

    def test_expired_card_cannot_redeem(self):
        card = self.s.issue_gift_card(10000)
        self.s.clock.advance_days(400)
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 100,
                                  method="gift_card",
                                  gift_card_id=card["id"])

    def test_expire_due_cards(self):
        card = self.s.issue_gift_card(10000)
        self.s.clock.advance_days(366)
        result = self.s.expire_gift_cards()
        self.assertEqual(result["expired_card_ids"], [card["id"]])
        expired = self.s.get_gift_card(card["id"])
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["balance_cents"], 0)

    def test_future_as_of_cannot_expire_cards(self):
        self.s.issue_gift_card(10000)
        with self.assertRaises(BikeDeskError):
            self.s.expire_gift_cards(as_of="2027-06-01")

    def test_cancel_pays_out_and_retires_code(self):
        card = self.s.issue_gift_card(10000, code="MYCARD1")
        result = self.s.cancel_gift_card(card["id"])
        self.assertEqual(result["payout_cents"], 10000)
        self.assertEqual(result["balance_cents"], 0)
        with self.assertRaises(BikeDeskError):
            self.s.issue_gift_card(1000, code="mycard1")

    def test_refund_to_cancelled_card_rejected(self):
        card = self.s.issue_gift_card(10000)
        self.s.record_payment("job", self.job["id"], 5000,
                              method="gift_card",
                              gift_card_id=card["id"])
        self.s.cancel_gift_card(card["id"])
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 100,
                          method="gift_card", gift_card_id=card["id"])


class InvoiceTests(MoneyBase):
    def test_invoice_sequence_and_vat_split(self):
        self.s.update_settings(vat_bps=2000)
        invoice = self.s.issue_invoice("job", self.job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["gross_cents"], 8500)
        self.assertEqual(invoice["net_cents"], 7083)
        self.assertEqual(invoice["vat_cents"], 1417)

    def test_invoice_cannot_exceed_total(self):
        with self.assertRaises(BikeDeskError):
            self.s.issue_invoice("job", self.job["id"],
                                 amount_cents=8501)

    def test_supplementary_invoice_after_growth(self):
        advance_to_repair(self.s, self.job["id"])
        first = self.s.issue_invoice("job", self.job["id"])
        self.assertEqual(first["gross_cents"], 8500)
        self.s.consume_parts(self.job["id"],
                             [{"sku": "CHAIN-11S", "quantity": 1}])
        second = self.s.issue_invoice("job", self.job["id"])
        self.assertEqual(second["number"], "INV-000002")
        self.assertEqual(second["gross_cents"], 3499)
        self.assertEqual(second["parent_invoice_id"], first["id"])

    def test_nothing_left_to_invoice(self):
        self.s.issue_invoice("job", self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.issue_invoice("job", self.job["id"])

    def test_credit_note_sequence(self):
        self.s.issue_invoice("job", self.job["id"])
        credit = self.s.credit_note("job", self.job["id"], 1000)
        self.assertEqual(credit["number"], "CRN-000001")
        self.assertEqual(credit["kind"], "credit")

    def test_credit_cannot_exceed_invoiced(self):
        self.s.issue_invoice("job", self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.credit_note("job", self.job["id"], 8501)

    def test_credit_cannot_go_below_paid(self):
        self.s.record_payment("job", self.job["id"], 8500)
        self.s.issue_invoice("job", self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.credit_note("job", self.job["id"], 1)
        self.s.refund("job", self.job["id"], 1000)
        self.s.credit_note("job", self.job["id"], 1000)

    def test_void_invoice_number_never_reused(self):
        first = self.s.issue_invoice("job", self.job["id"])
        self.s.void_invoice(first["id"])
        second = self.s.issue_invoice("job", self.job["id"])
        self.assertEqual(second["number"], "INV-000002")

    def test_void_blocked_below_paid(self):
        self.s.record_payment("job", self.job["id"], 1000)
        invoice = self.s.issue_invoice("job", self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.void_invoice(invoice["id"])

    def test_invoice_cancelled_job_rejected(self):
        self.s.cancel_job(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.issue_invoice("job", self.job["id"])


if __name__ == "__main__":
    unittest.main()
