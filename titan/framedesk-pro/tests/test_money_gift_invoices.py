"""Payments, refunds, gift cards, invoices, retail, claims."""
from helpers import FrameTestCase


class PaymentTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_deposit_default_half(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        payment = self.service.collect_deposit(job["id"])
        self.assertEqual(payment["amount_cents"], 9323)
        self.assertEqual(payment["kind"], "deposit")

    def test_deposit_twice_rejected(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.assertFails(self.service.collect_deposit, job["id"])

    def test_payment_capped_at_balance(self):
        job = self.job(items=self.items)
        self.assertFails(self.service.add_payment, 999999,
                         job_id=job["id"])

    def test_payment_idempotent(self):
        job = self.job(items=self.items)
        first = self.service.add_payment(
            1000, job_id=job["id"], idempotency_key="pay-1")
        second = self.service.add_payment(
            1000, job_id=job["id"], idempotency_key="pay-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            self.service.job_detail(job["id"])["paid_cents"], 1000)

    def test_refund_partial(self):
        job = self.job(items=self.items)
        payment = self.service.add_payment(5000, job_id=job["id"])
        refund = self.service.refund_payment(
            payment["id"], amount_cents=2000)
        self.assertEqual(refund["amount_cents"], 2000)
        self.assertEqual(
            self.service.job_detail(job["id"])["paid_cents"], 3000)

    def test_refund_over_amount_rejected(self):
        job = self.job(items=self.items)
        payment = self.service.add_payment(5000, job_id=job["id"])
        self.assertFails(self.service.refund_payment,
                         payment["id"], amount_cents=5001)

    def test_account_payment_within_limit(self):
        job = self.job(items=self.items)
        self.service.add_payment(5000, job_id=job["id"],
                                 method="account")
        customer = self.service.get_customer(job["customer_id"])
        self.assertEqual(customer["account_balance_cents"], 5000)

    def test_account_payment_over_limit_rejected(self):
        customer = self.customer(credit_limit_cents=1000)
        art = self.artwork(customer["id"])
        job = self.job(customer, art, items=self.items)
        self.assertFails(self.service.add_payment, 5000,
                         job_id=job["id"], method="account")

    def test_settle_account(self):
        job = self.job(items=self.items)
        self.service.add_payment(5000, job_id=job["id"],
                                 method="account")
        self.service.settle_account(job["customer_id"], 5000)
        customer = self.service.get_customer(job["customer_id"])
        self.assertEqual(customer["account_balance_cents"], 0)

    def test_pay_cancelled_job_rejected(self):
        job = self.job(items=self.items)
        self.service.cancel_job(job["id"])
        self.assertFails(self.service.add_payment, 100,
                         job_id=job["id"])


class GiftCardTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_issue_sequential_code(self):
        card = self.service.issue_gift_card(10000)
        self.assertEqual(card["code"], "GC-000001")
        self.assertEqual(card["balance_cents"], 10000)

    def test_issue_idempotent(self):
        first = self.service.issue_gift_card(
            10000, idempotency_key="gc-1")
        second = self.service.issue_gift_card(
            10000, idempotency_key="gc-1")
        self.assertEqual(first["id"], second["id"])

    def test_redeem_on_job(self):
        card = self.service.issue_gift_card(10000)
        job = self.job(items=self.items)
        self.service.add_payment(4000, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])
        self.assertEqual(
            self.service.get_gift_card(card["id"])[
                "balance_cents"], 6000)

    def test_redeem_over_balance_rejected(self):
        card = self.service.issue_gift_card(1000)
        job = self.job(items=self.items)
        self.assertFails(self.service.add_payment, 4000,
                         job_id=job["id"], method="gift_card",
                         gift_card_id=card["id"])

    def test_currency_mismatch_rejected(self):
        card = self.service.issue_gift_card(10000, currency="EUR")
        job = self.job(items=self.items)
        self.assertFails(self.service.add_payment, 4000,
                         job_id=job["id"], method="gift_card",
                         gift_card_id=card["id"])

    def test_refund_returns_to_card(self):
        card = self.service.issue_gift_card(10000)
        job = self.job(items=self.items)
        payment = self.service.add_payment(
            4000, job_id=job["id"], method="gift_card",
            gift_card_id=card["id"])
        self.service.refund_payment(payment["id"])
        self.assertEqual(
            self.service.get_gift_card(card["id"])[
                "balance_cents"], 10000)

    def test_full_redemption_status(self):
        card = self.service.issue_gift_card(5000)
        job = self.job(items=self.items)
        self.service.add_payment(5000, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])
        self.assertEqual(
            self.service.get_gift_card(card["id"])["status"],
            "redeemed")

    def test_adjust_requires_reason(self):
        card = self.service.issue_gift_card(5000)
        self.assertFails(self.service.adjust_gift_card,
                         card["id"], 100)

    def test_adjust_balance(self):
        card = self.service.issue_gift_card(5000)
        adjusted = self.service.adjust_gift_card(
            card["id"], -1000, reason="goodwill correction")
        self.assertEqual(adjusted["balance_cents"], 4000)

    def test_cancel_pays_out(self):
        card = self.service.issue_gift_card(5000)
        cancelled = self.service.cancel_gift_card(card["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        payouts = self.service.list_payouts()
        self.assertEqual(payouts[0]["amount_cents"], 5000)

    def test_expire_cards(self):
        card = self.service.issue_gift_card(
            5000, expires_on="2026-02-01")
        self.clock.advance(days=40)
        result = self.service.expire_gift_cards()
        self.assertEqual(result["count"], 1)
        self.assertEqual(
            self.service.get_gift_card(card["id"])["status"],
            "expired")

    def test_ledger_chain(self):
        card = self.service.issue_gift_card(10000)
        job = self.job(items=self.items)
        self.service.add_payment(4000, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])
        ledger = self.service.gift_card_ledger(card["id"])
        self.assertEqual([e["balance_after_cents"]
                          for e in ledger], [10000, 6000])

    def test_duplicate_code_rejected(self):
        self.service.issue_gift_card(1000, code="PROMO1")
        self.assertFails(self.service.issue_gift_card, 1000,
                         code="PROMO1")


class InvoiceTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_issue_vat_split(self):
        job = self.job(items=self.items)  # total 18646, VAT 20%
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        self.assertEqual(invoice["gross_cents"], 18646)
        self.assertEqual(invoice["net_cents"]
                         + invoice["vat_cents"], 18646)
        self.assertEqual(invoice["net_cents"], 15538)

    def test_invoice_lines_sum_to_gross(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.assertEqual(
            sum(l["line_total_cents"] for l in invoice["lines"]),
            invoice["gross_cents"])

    def test_second_standard_invoice_rejected(self):
        job = self.job(items=self.items)
        self.service.issue_invoice(job_id=job["id"])
        self.assertFails(self.service.issue_invoice,
                         job_id=job["id"])

    def test_invoice_paid_status_syncs(self):
        job = self.ready_job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.assertEqual(invoice["status"], "paid")

    def test_supplementary_raises_total(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.service.supplementary_invoice(invoice["id"], 1000)
        detail = self.service.job_detail(job["id"])
        self.assertEqual(detail["total_cents"], 18646 + 1000)

    def test_supplementary_over_parent_rejected(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.assertFails(self.service.supplementary_invoice,
                         invoice["id"], 999999)

    def test_credit_lowers_total(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        credit = self.service.credit_invoice(invoice["id"], 1000)
        self.assertEqual(credit["gross_cents"], -1000)
        self.assertEqual(
            self.service.job_detail(job["id"])["total_cents"],
            18646 - 1000)

    def test_credit_over_net_rejected(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.assertFails(self.service.credit_invoice,
                         invoice["id"], 999999)

    def test_void_then_reissue_new_number(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.service.void_invoice(invoice["id"])
        reissued = self.service.issue_invoice(job_id=job["id"])
        self.assertEqual(reissued["number"], "INV-000002")

    def test_void_with_children_rejected(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.service.supplementary_invoice(invoice["id"], 1000)
        self.assertFails(self.service.void_invoice, invoice["id"])

    def test_total_change_blocked_when_invoiced(self):
        job = self.job(items=self.items)
        self.service.issue_invoice(job_id=job["id"])
        self.assertFails(self.service.add_job_line, job["id"],
                         {"service_code": "DESIGN"})

    def test_lookup_by_number(self):
        job = self.job(items=self.items)
        invoice = self.service.issue_invoice(job_id=job["id"])
        self.assertEqual(
            self.service.get_invoice_by_number(
                invoice["number"])["id"], invoice["id"])


class RetailTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_sell_hardware(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 2}])
        self.assertEqual(sale["total_cents"], 1300)
        self.assertEqual(
            self.service.get_inventory_by_sku("HW-KIT")["quantity"],
            48)

    def test_sell_moulding_by_millimetre(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["moulding"]["id"],
              "quantity": 2500}])
        # 2.5m at 1800c/m = 4500
        self.assertEqual(sale["total_cents"], 4500)
        self.assertEqual(
            self.service.get_inventory_by_sku(
                "MOULD-OAK-30")["quantity"], 60000 - 2500)

    def test_sell_for_sale_artwork(self):
        art = self.artwork(status="for_sale",
                           declared_value_cents=95000)
        sale = self.service.create_retail_sale(
            [{"artwork_id": art["id"]}])
        self.assertEqual(sale["total_cents"], 95000)
        self.assertEqual(
            self.service.get_artwork(art["id"])["status"], "sold")

    def test_sell_customer_artwork_rejected(self):
        customer = self.customer()
        art = self.artwork(customer["id"])
        self.assertFails(self.service.create_retail_sale,
                         [{"artwork_id": art["id"]}])

    def test_discount_bps(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 10}], discount_bps=1000)
        self.assertEqual(sale["total_cents"], 6500 - 650)

    def test_return_refunds_discounted_share(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 2},
             {"item_id": self.items["mat"]["id"], "quantity": 1,
              "unit_price_cents": 3000}],
            discount_cents=430)
        # subtotal 1300+3000=4300, discount 430 (10%)
        line = sale["lines"][0]
        result = self.service.return_retail_items(
            sale["id"], [{"line_id": line["id"], "quantity": 1}])
        self.assertEqual(result["refund_cents"], 585)
        self.assertEqual(result["status"], "partially_returned")

    def test_full_return_restocks(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 2}])
        line = sale["lines"][0]
        result = self.service.return_retail_items(
            sale["id"], [{"line_id": line["id"], "quantity": 2}])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["refund_cents"], 1300)
        self.assertEqual(
            self.service.get_inventory_by_sku("HW-KIT")["quantity"],
            50)

    def test_return_artwork_back_for_sale(self):
        art = self.artwork(status="for_sale",
                           declared_value_cents=95000)
        sale = self.service.create_retail_sale(
            [{"artwork_id": art["id"]}])
        line = sale["lines"][0]
        self.service.return_retail_items(
            sale["id"], [{"line_id": line["id"], "quantity": 1}])
        self.assertEqual(
            self.service.get_artwork(art["id"])["status"],
            "for_sale")

    def test_over_return_rejected(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 1}])
        line = sale["lines"][0]
        self.assertFails(
            self.service.return_retail_items, sale["id"],
            [{"line_id": line["id"], "quantity": 2}])

    def test_sale_idempotent(self):
        first = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 1}], idempotency_key="sale-1")
        second = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 1}], idempotency_key="sale-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            self.service.get_inventory_by_sku("HW-KIT")["quantity"],
            49)

    def test_insufficient_stock_rejected(self):
        self.assertFails(
            self.service.create_retail_sale,
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 999}])

    def test_invoice_retail_sale(self):
        sale = self.service.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 2}])
        invoice = self.service.issue_invoice(
            retail_sale_id=sale["id"])
        self.assertEqual(invoice["gross_cents"], 1300)


class ClaimTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_claim_freezes_declared_value(self):
        job = self.job(items=self.items)
        claim = self.service.add_claim(job["id"], 50000,
                                       kind="glass_damage")
        self.assertEqual(claim["frozen_declared_cents"], 80000)
        self.assertEqual(claim["cap_cents"], 80000)

    def test_approve_and_pay(self):
        job = self.job(items=self.items)
        claim = self.service.add_claim(job["id"], 50000)
        self.service.investigate_claim(claim["id"])
        approved = self.service.approve_claim(
            claim["id"], approved_cents=40000)
        self.assertEqual(approved["status"], "approved")
        paid = self.service.pay_claim(claim["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["paid_cents"], 40000)

    def test_aggregate_cap_enforced(self):
        job = self.job(items=self.items)
        first = self.service.add_claim(job["id"], 60000)
        second = self.service.add_claim(job["id"], 60000)
        self.service.approve_claim(first["id"],
                                   approved_cents=60000)
        self.assertFails(self.service.approve_claim, second["id"],
                         approved_cents=30000)

    def test_approve_over_claimed_rejected(self):
        job = self.job(items=self.items)
        claim = self.service.add_claim(job["id"], 10000)
        self.assertFails(self.service.approve_claim, claim["id"],
                         approved_cents=10001)

    def test_pay_unapproved_rejected(self):
        job = self.job(items=self.items)
        claim = self.service.add_claim(job["id"], 10000)
        self.assertFails(self.service.pay_claim, claim["id"])

    def test_reject_claim(self):
        job = self.job(items=self.items)
        claim = self.service.add_claim(job["id"], 10000)
        rejected = self.service.reject_claim(claim["id"])
        self.assertEqual(rejected["status"], "rejected")

    def test_partial_claim_payment(self):
        job = self.job(items=self.items)
        claim = self.service.add_claim(job["id"], 10000)
        self.service.approve_claim(claim["id"])
        partial = self.service.pay_claim(claim["id"],
                                         amount_cents=4000)
        self.assertEqual(partial["status"], "approved")
        self.assertEqual(partial["paid_cents"], 4000)
