"""Regression tests for fixer round 2 residuals.

R1 negative supplementary_cents after a manual credit must
restore; R2 impossible QC passes must not; R3 retail returns
whose original tender is dead/settled reroute instead of
stranding; plus shift/expense shop-currency and retired
identifier clash minors.
"""
import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import FrameTestCase
from framedesk.cli import main
from framedesk.errors import FrameDeskError
from framedesk.io_csv import backup, restore
from framedesk.services import FrameService


class Round2Case(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def round_trip(self, service=None):
        data = json.loads(json.dumps(
            backup(service or self.service)))
        other = FrameService(":memory:", clock=self.clock)
        try:
            restore(other, copy.deepcopy(data))
        except Exception:
            other.close()
            raise
        return other

    def assert_restore_fails(self, data):
        other = FrameService(":memory:", clock=self.clock)
        try:
            with self.assertRaises(FrameDeskError):
                restore(other, copy.deepcopy(data))
        finally:
            other.close()

    def print_item(self, price=10000, quantity=3):
        return self.service.add_inventory_item(
            "PRINT-1", "Print", "print", "piece", "per_piece",
            quantity=quantity, retail_price_cents=price)


class NegativeSupplementaryTests(Round2Case):
    def test_credit_after_deposit_invoice_restores(self):
        s = self.service
        job = self.job(items=self.items)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        invoice = s.issue_invoice(job_id=job["id"])
        s.credit_invoice(invoice["id"], 9323)
        self.assertEqual(
            s.get_job(job["id"])["supplementary_cents"], -9323)
        other = self.round_trip()
        try:
            self.assertEqual(
                other.get_job(job["id"])["supplementary_cents"],
                -9323)
            self.assertEqual(
                other.job_detail(job["id"])["balance_cents"], 0)
        finally:
            other.close()

    def test_post_delivery_refund_void_credit_restores(self):
        s = self.service
        job = self.ready_job(items=self.items)
        invoice = s.issue_invoice(job_id=job["id"])
        supplementary = s.supplementary_invoice(invoice["id"],
                                                2000)
        s.add_payment(2000, job_id=job["id"])
        s.deliver_job(job["id"])
        payment = [p for p in s.list_payments(job_id=job["id"])
                   if p["amount_cents"] >= 5000][0]
        s.refund_payment(payment["id"], 5000)
        s.void_invoice(supplementary["id"])
        s.credit_invoice(invoice["id"], 1000)
        self.assertEqual(
            s.get_job(job["id"])["supplementary_cents"], -1000)
        other = self.round_trip()
        try:
            self.assertEqual(
                other.job_detail(job["id"])["total_cents"],
                s.job_detail(job["id"])["total_cents"])
        finally:
            other.close()

    def test_retail_credit_up_to_supplementary_restores(self):
        # A retail sale is paid in full at the till (account
        # included), so the credit floor caps a credit at the
        # supplementary amount: sale supplementary can reach
        # zero but never go negative.
        s = self.service
        item = self.print_item()
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}],
            method="account", customer_id=self.customer()["id"])
        invoice = s.issue_invoice(retail_sale_id=sale["id"])
        s.supplementary_invoice(invoice["id"], 2000)
        s.credit_invoice(invoice["id"], 2000)
        self.assertEqual(
            s.retail_sale_detail(sale["id"])
            ["supplementary_cents"], 0)
        self.assertFails(s.credit_invoice, invoice["id"], 1)
        other = self.round_trip()
        other.close()

    def test_tampered_negative_supplementary_rejected(self):
        s = self.service
        job = self.job(items=self.items)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        invoice = s.issue_invoice(job_id=job["id"])
        s.credit_invoice(invoice["id"], 9323)
        data = json.loads(json.dumps(backup(s)))
        # Keep the job total reconciled so only the invoice
        # delta cross-check can catch this.
        data["tables"]["jobs"][0]["supplementary_cents"] = -9000
        data["tables"]["jobs"][0]["total_cents"] += 323
        self.assert_restore_fails(data)


class QcCoherenceTests(Round2Case):
    def qc_job(self, diagonal=1, **kwargs):
        s = self.service
        job = self.job(items=self.items)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        s.advance_job(job["id"], "cutting")
        s.cut_materials(job["id"])
        s.advance_job(job["id"], "assembly")
        s.advance_job(job["id"], "quality_check")
        s.log_qc(job["id"], diagonal, **kwargs)
        return job

    def tampered(self, field, value):
        self.qc_job()
        data = json.loads(json.dumps(backup(self.service)))
        data["tables"]["qc_logs"][-1][field] = value
        return data

    def test_impossible_pass_rejected(self):
        for field, value in (("corners_ok", 0),
                             ("glass_clean", 0),
                             ("mat_aligned", 0),
                             ("backing_sealed", 0),
                             ("hardware_fitted", 0),
                             ("diagonal_diff_mm", 500),
                             ("diagonal_diff_mm", 101),
                             ("diagonal_diff_mm", 501),
                             ("passed", 2),
                             ("corners_ok", 2)):
            with self.subTest(field=field, value=value):
                self.setUp()
                self.assert_restore_fails(
                    self.tampered(field, value))

    def test_impossible_fail_rejected(self):
        self.qc_job(diagonal=0)
        data = json.loads(json.dumps(backup(self.service)))
        data["tables"]["qc_logs"][-1]["passed"] = 0
        self.assert_restore_fails(data)

    def test_tolerance_change_after_log_still_restores(self):
        s = self.service
        s.update_settings(qc_max_diagonal_diff_mm=50)
        self.qc_job(diagonal=40)
        s.update_settings(qc_max_diagonal_diff_mm=3)
        other = self.round_trip()
        other.close()

    def test_failed_log_restores_after_tolerance_raised(self):
        s = self.service
        self.qc_job(diagonal=9)
        s.update_settings(qc_max_diagonal_diff_mm=100)
        other = self.round_trip()
        other.close()


class RetailRerouteTests(Round2Case):
    def gift_sale(self, card, item=None):
        item = item or self.print_item()
        return self.service.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}],
            method="gift_card", gift_card_id=card["id"])

    def return_sale(self, sale, **kwargs):
        return self.service.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}],
            **kwargs)

    def test_expired_gift_card_refunds_cash_by_default(self):
        s = self.service
        card = s.issue_gift_card(10000, expires_on="2026-01-06")
        sale = self.gift_sale(card)
        s.issue_invoice(retail_sale_id=sale["id"])
        self.clock.advance(days=2)
        s.expire_gift_cards()
        result = self.return_sale(sale)
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["refund_routes"], [{
            "method": "cash", "amount_cents": 10000,
            "gift_card_id": 0}])
        refund = s.store.all("refunds")[0]
        self.assertEqual(
            refund["reason"],
            "retail return; original gift card "
            "expired/cancelled, refunded by cash")
        other = self.round_trip()
        other.close()

    def test_cancelled_gift_card_explicit_tender(self):
        s = self.service
        card = s.issue_gift_card(20000)
        sale = self.gift_sale(card)
        s.cancel_gift_card(card["id"])
        result = self.return_sale(sale, refund_method="card")
        self.assertEqual(result["refund_routes"][0]["method"],
                         "card")
        other = self.round_trip()
        other.close()

    def test_dead_gift_card_onto_explicit_live_card(self):
        s = self.service
        card = s.issue_gift_card(20000)
        sale = self.gift_sale(card)
        s.cancel_gift_card(card["id"])
        live = s.issue_gift_card(5000)
        result = self.return_sale(sale, gift_card_id=live["id"])
        self.assertEqual(result["refund_routes"], [{
            "method": "gift_card", "amount_cents": 10000,
            "gift_card_id": live["id"]}])
        self.assertEqual(s.get_gift_card(live["id"])
                         ["balance_cents"], 15000)
        other = self.round_trip()
        other.close()

    def test_explicit_dead_or_foreign_card_fails_atomically(self):
        s = self.service
        item = self.print_item()
        card = s.issue_gift_card(20000)
        sale = self.gift_sale(card, item)
        s.cancel_gift_card(card["id"])
        foreign = s.issue_gift_card(5000, currency="EUR")
        for bad_id in (card["id"], foreign["id"]):
            with self.subTest(card_id=bad_id):
                self.assertFails(self.return_sale, sale,
                                 gift_card_id=bad_id)
                detail = s.retail_sale_detail(sale["id"])
                self.assertEqual(detail["status"], "completed")
                self.assertEqual(
                    detail["lines"][0]["returned_quantity"], 0)
                self.assertEqual(
                    s.get_inventory_item(item["id"])["quantity"],
                    2)
                self.assertEqual(s.store.all("refunds"), [])

    def test_settled_account_refunds_settlement_tender(self):
        s = self.service
        customer = self.customer()
        item = self.print_item()
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}],
            method="account", customer_id=customer["id"])
        s.settle_account(customer["id"], 10000,
                         method="bank_transfer")
        result = self.return_sale(sale)
        self.assertEqual(result["refund_routes"], [{
            "method": "bank_transfer", "amount_cents": 10000,
            "gift_card_id": 0}])
        self.assertEqual(s.get_customer(customer["id"])
                         ["account_balance_cents"], 0)
        other = self.round_trip()
        other.close()

    def test_partly_settled_account_split_legs(self):
        s = self.service
        customer = self.customer()
        item = self.print_item()
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}],
            method="account", customer_id=customer["id"])
        s.settle_account(customer["id"], 4000, method="card")
        result = self.return_sale(sale)
        self.assertEqual(result["refund_routes"], [
            {"method": "account", "amount_cents": 6000,
             "gift_card_id": 0},
            {"method": "card", "amount_cents": 4000,
             "gift_card_id": 0}])
        self.assertEqual(s.get_customer(customer["id"])
                         ["account_balance_cents"], 0)
        other = self.round_trip()
        other.close()

    def test_explicit_method_beats_settlement_tender(self):
        s = self.service
        customer = self.customer()
        item = self.print_item()
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}],
            method="account", customer_id=customer["id"])
        s.settle_account(customer["id"], 10000, method="card")
        result = self.return_sale(sale, refund_method="cash")
        self.assertEqual(result["refund_routes"][0]["method"],
                         "cash")
        other = self.round_trip()
        other.close()

    def test_reroute_tampering_rejected(self):
        s = self.service
        card = s.issue_gift_card(20000)
        sale = self.gift_sale(card)
        s.cancel_gift_card(card["id"])
        self.return_sale(sale)
        data = json.loads(json.dumps(backup(s)))
        # Method changed without the recorded reason following.
        data["tables"]["refunds"][0]["method"] = "card"
        self.assert_restore_fails(data)

    def test_fake_reroute_off_live_card_rejected(self):
        s = self.service
        card = s.issue_gift_card(20000)
        sale = self.gift_sale(card)
        self.return_sale(sale)
        data = json.loads(json.dumps(backup(s)))
        refund = data["tables"]["refunds"][0]
        refund["method"] = "cash"
        refund["reason"] = (
            "retail return; original gift card "
            "expired/cancelled, refunded by cash")
        # The card is live and its ledger still shows the
        # refund credit, so this cannot be a real reroute.
        self.assert_restore_fails(data)

    def test_account_leg_tampering_rejected(self):
        s = self.service
        customer = self.customer()
        item = self.print_item()
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}],
            method="account", customer_id=customer["id"])
        s.settle_account(customer["id"], 4000, method="card")
        self.return_sale(sale)
        data = json.loads(json.dumps(backup(s)))
        for refund in data["tables"]["refunds"]:
            if refund["method"] == "card":
                refund["method"] = "cash"
        self.assert_restore_fails(data)

    def test_bad_refund_method_and_card_on_cash_sale(self):
        s = self.service
        item = self.print_item()
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}])
        self.assertFails(self.return_sale, sale,
                         refund_method="gift_card")
        card = s.issue_gift_card(5000)
        self.assertFails(self.return_sale, sale,
                         gift_card_id=card["id"])


class MinorValidatorTests(Round2Case):
    def test_shift_expense_currency_must_be_shop(self):
        s = self.service
        member = self.staff()
        s.add_shift(member["id"], "2026-01-05T08:00:00",
                    "2026-01-05T09:00:00")
        s.add_expense("rent", "Studio", 1000)
        for table in ("shifts", "expenses"):
            data = json.loads(json.dumps(backup(s)))
            data["tables"][table][0]["currency"] = "EUR"
            with self.subTest(table=table):
                self.assert_restore_fails(data)

    def test_foreign_expense_rejected_at_creation(self):
        self.assertFails(self.service.add_expense, "rent",
                         "Studio", 1000, currency="EUR")
        expense = self.service.add_expense(
            "rent", "Studio", 1000, currency="USD")
        self.assertEqual(expense["currency"], "USD")

    def test_retired_clash_with_live_invoice_rejected(self):
        s = self.service
        job = self.job(items=self.items)
        invoice = s.issue_invoice(job_id=job["id"])
        data = json.loads(json.dumps(backup(s)))
        data["tables"]["retired_identifiers"].append({
            "id": 999, "kind": "invoice",
            "value": invoice["number"].lower()})
        self.assert_restore_fails(data)

    def test_retired_clash_with_live_gift_code_rejected(self):
        s = self.service
        card = s.issue_gift_card(5000, code="PROMO1")
        data = json.loads(json.dumps(backup(s)))
        data["tables"]["retired_identifiers"].append({
            "id": 999, "kind": "gift_card", "value": "promo1"})
        self.assert_restore_fails(data)
        self.assertEqual(card["code"], "PROMO1")

    def test_restore_over_itself_then_backup_restores(self):
        """Restore must not manufacture a retired/live clash
        that makes its own next backup unrestorable."""
        s = self.service
        job = self.job(items=self.items)
        s.issue_invoice(job_id=job["id"])
        s.issue_gift_card(5000)
        data = json.loads(json.dumps(backup(s)))
        restore(s, copy.deepcopy(data))
        other = self.round_trip()
        try:
            self.assertEqual(len(other.list_invoices()), 1)
        finally:
            other.close()

    def test_void_and_cancelled_retired_values_restore(self):
        s = self.service
        job = self.job(items=self.items)
        invoice = s.issue_invoice(job_id=job["id"])
        s.void_invoice(invoice["id"])
        card = s.issue_gift_card(5000)
        s.cancel_gift_card(card["id"])
        other = self.round_trip()
        other.close()


class CliRerouteTests(unittest.TestCase):
    def test_retail_return_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")

            def run(*args):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), \
                        redirect_stderr(err):
                    code = main(["--db", db, *args])
                self.assertEqual(code, 0, err.getvalue())
                return json.loads(out.getvalue())

            customer = run("customer-add", "Ada",
                           "--phone", "555-0101",
                           "--credit-limit-cents", "500000")
            item = run("inventory-add", "PRINT-1", "Print",
                       "--category", "print", "--quantity", "3",
                       "--retail-price-cents", "10000")
            sale = run(
                "retail-create",
                json.dumps([{"item_id": item["id"],
                             "quantity": 1}]),
                "--customer-id", str(customer["id"]),
                "--method", "account")
            run("customer-settle", str(customer["id"]), "10000",
                "--method", "card")
            result = run(
                "retail-return", str(sale["id"]),
                json.dumps([{"line_id": sale["lines"][0]["id"],
                             "quantity": 1}]),
                "--refund-method", "cash")
            self.assertEqual(result["refund_routes"], [{
                "method": "cash", "amount_cents": 10000,
                "gift_card_id": 0}])


if __name__ == "__main__":
    unittest.main()
