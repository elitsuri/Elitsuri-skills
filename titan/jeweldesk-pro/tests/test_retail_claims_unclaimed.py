import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_piece,
                     seed_customer, seed_inventory)
from jeweldesk.errors import ConflictError, ValidationError


class RetailTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=500000)
        (self.spring, self.bushings, self.glass,
         self.hands) = seed_inventory(self.svc)
        self.sale_piece = self.svc.add_piece(
            piece_type="necklace", brand="Vienna regulator",
            hallmark_year=1895, declared_value_cents=620000,
            status="for_sale")

    def test_sell_parts(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 2}],
            customer_id=self.customer["id"])
        self.assertEqual(sale["total_cents"], 6400)
        self.assertEqual(
            self.svc.get_inventory_item(self.spring["id"])
            ["quantity"], 22)

    def test_sell_restored_piece(self):
        sale = self.svc.create_retail_sale(
            [{"piece_id": self.sale_piece["id"]}])
        self.assertEqual(sale["total_cents"], 620000)
        self.assertEqual(
            self.svc.get_piece(self.sale_piece["id"])["status"],
            "sold")

    def test_sell_piece_not_for_sale_blocked(self):
        piece = seed_piece(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale([{"piece_id": piece["id"]}])

    def test_same_piece_twice_in_sale_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_retail_sale(
                [{"piece_id": self.sale_piece["id"]},
                 {"piece_id": self.sale_piece["id"]}])

    def test_insufficient_stock_rolls_back(self):
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"sku": "AU-SOLDER", "quantity": 99}])
        self.assertEqual(self.svc.list_retail_sales(), [])
        self.assertEqual(
            self.svc.get_inventory_item(self.glass["id"])
            ["quantity"], 3)

    def test_discounted_return_refund_share(self):
        # 2 x 3200 = 6400, 10% discount -> 5760; returning 1 of 2
        # refunds exactly half the discounted total: 2880.
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 2}], discount_bps=1000)
        self.assertEqual(sale["total_cents"], 5760)
        line_id = sale["lines"][0]["id"]
        result = self.svc.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        self.assertEqual(result["refund_cents"], 2880)
        self.assertEqual(result["status"], "partially_returned")
        self.assertEqual(
            self.svc.get_inventory_item(self.spring["id"])
            ["quantity"], 23)

    def test_full_return_refunds_exact_total(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1},
             {"sku": "CLASP-LOB", "quantity": 1}],
            discount_cents=1000)
        returns = [{"line_id": l["id"], "quantity": l["quantity"]}
                   for l in sale["lines"]]
        result = self.svc.return_retail_items(sale["id"], returns)
        self.assertEqual(result["refund_cents"], sale["total_cents"])
        self.assertEqual(result["status"], "returned")

    def test_return_piece_restocks_for_sale(self):
        sale = self.svc.create_retail_sale(
            [{"piece_id": self.sale_piece["id"]}])
        line_id = sale["lines"][0]["id"]
        self.svc.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        self.assertEqual(
            self.svc.get_piece(self.sale_piece["id"])["status"],
            "for_sale")

    def test_return_too_many_rejected(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}])
        with self.assertRaises(ValidationError):
            self.svc.return_retail_items(
                sale["id"],
                [{"line_id": sale["lines"][0]["id"],
                  "quantity": 2}])

    def test_sale_idempotent(self):
        first = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            idempotency_key="sale-1")
        second = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            idempotency_key="sale-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            self.svc.get_inventory_item(self.spring["id"])
            ["quantity"], 23)

    def test_sale_on_account(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            customer_id=self.customer["id"], method="account")
        self.assertEqual(sale["total_cents"], 3200)
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 3200)

    def test_sale_on_account_needs_customer(self):
        with self.assertRaises(ValidationError):
            self.svc.create_retail_sale(
                [{"sku": "AU18-WIRE", "quantity": 1}], method="account")

    def test_sale_with_gift_card(self):
        card = self.svc.issue_gift_card(10000)
        self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}], method="gift_card",
            gift_card_id=card["id"])
        self.assertEqual(
            self.svc.get_gift_card(card["id"])["balance_cents"],
            6800)

    def test_invoice_for_sale(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            customer_id=self.customer["id"])
        invoice = self.svc.issue_invoice(retail_sale_id=sale["id"])
        self.assertEqual(invoice["gross_cents"], 3200)


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"],
                                declared_value_cents=200000)
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])

    def test_claim_cap_is_min_of_declared_and_multiplier(self):
        # Job total 85000 x10 = 850000; declared 200000 wins.
        claim = self.svc.add_claim(self.job["id"], 150000)
        self.assertEqual(claim["cap_cents"], 200000)
        self.assertEqual(claim["frozen_declared_cents"], 200000)

    def test_frozen_declared_survives_piece_edit(self):
        claim = self.svc.add_claim(self.job["id"], 150000)
        self.svc.update_piece(self.piece["id"],
                              declared_value_cents=100)
        stored = self.svc.get_claim(claim["id"])
        self.assertEqual(stored["frozen_declared_cents"], 200000)
        self.assertEqual(stored["cap_cents"], 200000)

    def test_aggregate_cap_enforced(self):
        first = self.svc.add_claim(self.job["id"], 150000)
        second = self.svc.add_claim(self.job["id"], 100000,
                                    kind="finish_damage")
        self.svc.approve_claim(first["id"], 150000)
        with self.assertRaises(ValidationError):
            self.svc.approve_claim(second["id"], 100000)
        approved = self.svc.approve_claim(second["id"], 50000)
        self.assertEqual(approved["approved_cents"], 50000)

    def test_approve_over_claimed_rejected(self):
        claim = self.svc.add_claim(self.job["id"], 10000)
        with self.assertRaises(ValidationError):
            self.svc.approve_claim(claim["id"], 20000)

    def test_claim_lifecycle_and_payment(self):
        claim = self.svc.add_claim(self.job["id"], 50000)
        self.svc.investigate_claim(claim["id"])
        self.svc.approve_claim(claim["id"], 40000)
        partial = self.svc.pay_claim(claim["id"], 15000)
        self.assertEqual(partial["status"], "approved")
        self.assertEqual(partial["paid_cents"], 15000)
        paid = self.svc.pay_claim(claim["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["paid_cents"], 40000)
        payouts = self.svc.list_payouts()
        self.assertEqual(sum(p["amount_cents"] for p in payouts),
                         40000)

    def test_pay_unapproved_blocked(self):
        claim = self.svc.add_claim(self.job["id"], 50000)
        with self.assertRaises(ConflictError):
            self.svc.pay_claim(claim["id"])

    def test_reject_claim_terminal(self):
        claim = self.svc.add_claim(self.job["id"], 50000)
        self.svc.reject_claim(claim["id"])
        with self.assertRaises(ConflictError):
            self.svc.approve_claim(claim["id"])

    def test_bad_claim_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_claim(self.job["id"], 1000,
                               kind="hurt_feelings")


class UnclaimedTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        advance_to_ready(self.svc, self.job["id"])
        pay_in_full(self.svc, self.job["id"])

    def test_free_storage_no_fee(self):
        self.svc.clock.advance_days(10)
        detail = self.svc.accrue_storage(self.job["id"])
        self.assertEqual(detail["storage_fee_cents"], 0)
        self.assertEqual(detail["status"], "ready")

    def test_storage_fee_accrues_after_free_period(self):
        # Free 30 days, then 250/day. At day 40: 10 days x 250.
        self.svc.clock.advance_days(40)
        detail = self.svc.accrue_storage(self.job["id"])
        self.assertEqual(detail["status"], "unclaimed")
        self.assertEqual(detail["storage_fee_cents"], 2500)
        self.assertEqual(detail["balance_cents"], 2500)

    def test_accrual_is_idempotent_per_day(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage(self.job["id"])
        detail = self.svc.accrue_storage(self.job["id"])
        self.assertEqual(detail["storage_fee_cents"], 2500)
        self.svc.clock.advance_days(2)
        detail = self.svc.accrue_storage(self.job["id"])
        self.assertEqual(detail["storage_fee_cents"], 3000)

    def test_mark_unclaimed_before_free_period_blocked(self):
        with self.assertRaises(ConflictError):
            self.svc.mark_unclaimed(self.job["id"])

    def test_unclaimed_listing(self):
        self.svc.clock.advance_days(45)
        rows = self.svc.unclaimed_jobs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_waiting"], 45)

    def test_warnings_recorded(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage(self.job["id"])
        self.svc.record_warning(self.job["id"], channel="letter")
        self.assertEqual(len(self.svc.list_warnings(self.job["id"])),
                         1)

    def test_disposal_needs_warnings_and_time(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.dispose_job(self.job["id"])
        for _ in range(3):
            self.svc.record_warning(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.dispose_job(self.job["id"])  # too early
        self.svc.clock.advance_days(200)
        detail = self.svc.dispose_job(
            self.job["id"], write_off_balance=True,
            write_off_reason="storage fees uncollectable")
        self.assertEqual(detail["status"], "disposed")
        self.assertEqual(
            self.svc.get_piece(self.piece["id"])["status"],
            "disposed")

    def test_collect_unclaimed_after_paying_storage(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.collect_job(self.job["id"])
        self.svc.add_payment(2500, job_id=self.job["id"])
        detail = self.svc.collect_job(self.job["id"])
        self.assertEqual(detail["status"], "collected")


if __name__ == "__main__":
    unittest.main()
