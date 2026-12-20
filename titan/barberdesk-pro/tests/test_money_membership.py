"""Money: invoices, VAT, payments, tips, gift cards, refunds,
memberships, retail inventory, payroll."""
from helpers import BarberTestCase, ConflictError, NotFoundError, \
    ValidationError


class TestInvoicesPayments(BarberTestCase):
    def invoice(self, cents=10000, **kwargs):
        return self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": cents, "barber_id": self.marcus["id"]}],
            **kwargs)

    def test_invoice_totals_no_vat(self):
        invoice = self.invoice()
        self.assertEqual(invoice["total_cents"], 10000)
        self.assertEqual(invoice["status"], "open")
        self.assertEqual(invoice["balance_cents"], 10000)

    def test_invoice_vat_half_up(self):
        self.svc.set_setting("vat_bps", 2000)  # 20%
        invoice = self.invoice(9999)
        self.assertEqual(invoice["vat_cents"], 2000)  # 1999.8 -> 2000
        self.assertEqual(invoice["total_cents"], 11999)

    def test_invoice_discount(self):
        invoice = self.invoice(10000, discount_percent=10)
        self.assertEqual(invoice["discount_cents"], 1000)
        self.assertEqual(invoice["total_cents"], 9000)

    def test_discount_cap_enforced(self):
        with self.assertRaises(ValidationError):
            self.invoice(10000, discount_percent=31)

    def test_discount_at_cap_ok(self):
        invoice = self.invoice(10000, discount_percent=30)
        self.assertEqual(invoice["total_cents"], 7000)

    def test_invoice_empty_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [])

    def test_invoice_negative_line_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"kind": "service", "qty": 1, "unit_cents": -100}])

    def test_invoice_qty_math(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "product", "description": "Pomade", "qty": 3,
              "unit_cents": 1600}])
        self.assertEqual(invoice["subtotal_cents"], 4800)

    def test_pay_in_full_marks_paid(self):
        invoice = self.invoice()
        self.svc.record_payment(invoice["id"], 10000, method="card")
        paid = self.svc.invoice_with_balance(invoice["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["balance_cents"], 0)

    def test_partial_payments(self):
        invoice = self.invoice()
        self.svc.record_payment(invoice["id"], 4000)
        self.svc.record_payment(invoice["id"], 6000)
        self.assertEqual(
            self.svc.invoice_with_balance(invoice["id"])["status"],
            "paid")

    def test_overpayment_rejected(self):
        invoice = self.invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 10001)

    def test_zero_payment_rejected(self):
        invoice = self.invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 0)

    def test_deposit_method_not_external(self):
        invoice = self.invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100, method="deposit")

    def test_tip_tracked_separately(self):
        invoice = self.invoice()
        payment = self.svc.record_payment(
            invoice["id"], 10000, tip_cents=1500,
            barber_id=self.marcus["id"])
        self.assertEqual(payment["tip_cents"], 1500)
        self.assertEqual(
            self.svc.invoice_with_balance(invoice["id"])["paid_cents"],
            10000)

    def test_tip_needs_barber(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "other", "description": "Misc", "qty": 1,
              "unit_cents": 1000}])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 1000, tip_cents=100)

    def test_tip_only_payment(self):
        result = self.complete()
        payment = self.svc.record_payment(
            result["invoice"]["id"], 0, tip_cents=500,
            barber_id=self.marcus["id"])
        self.assertEqual(payment["tip_cents"], 500)

    def test_pay_void_invoice_rejected(self):
        invoice = self.invoice()
        self.svc.void_invoice(invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(invoice["id"], 100)


class TestRefunds(BarberTestCase):
    def paid_invoice(self, cents=10000, tip=0):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": cents, "barber_id": self.marcus["id"]}])
        payment = self.svc.record_payment(
            invoice["id"], cents, method="card", tip_cents=tip,
            barber_id=self.marcus["id"])
        return invoice, payment

    def test_full_refund(self):
        invoice, payment = self.paid_invoice()
        refund = self.svc.refund_payment(payment["id"])
        self.assertEqual(refund["amount_cents"], 10000)
        reopened = self.svc.invoice_with_balance(invoice["id"])
        self.assertEqual(reopened["status"], "open")
        self.assertEqual(reopened["balance_cents"], 10000)

    def test_partial_refund(self):
        invoice, payment = self.paid_invoice()
        self.svc.refund_payment(payment["id"], 2500)
        self.assertEqual(
            self.svc.invoice_with_balance(invoice["id"])["paid_cents"],
            7500)

    def test_refund_exceeds_paid_rejected(self):
        _invoice, payment = self.paid_invoice()
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"], 10001)

    def test_double_refund_capped(self):
        _invoice, payment = self.paid_invoice()
        self.svc.refund_payment(payment["id"], 6000)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"], 4001)
        self.svc.refund_payment(payment["id"], 4000)  # exact remainder ok

    def test_tip_refund(self):
        _invoice, payment = self.paid_invoice(tip=1000)
        refund = self.svc.refund_payment(payment["id"], 0, tip_cents=400)
        self.assertEqual(refund["tip_cents"], 400)

    def test_tip_refund_capped(self):
        _invoice, payment = self.paid_invoice(tip=1000)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"], 0, tip_cents=1001)

    def test_void_with_payments_needs_flag(self):
        invoice, _payment = self.paid_invoice()
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(invoice["id"])

    def test_void_refunds_payments(self):
        invoice, _payment = self.paid_invoice()
        voided = self.svc.void_invoice(invoice["id"],
                                       refund_payments=True)
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["paid_cents"], 0)

    def test_void_twice_rejected(self):
        invoice, _payment = self.paid_invoice()
        self.svc.void_invoice(invoice["id"], refund_payments=True)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(invoice["id"])


class TestGiftCardsCredit(BarberTestCase):
    def test_create_and_check(self):
        card = self.svc.create_gift_card("GIFT-1", 5000)
        self.assertEqual(card["balance_cents"], 5000)
        self.assertEqual(
            self.svc.gift_card_by_code("GIFT-1")["balance_cents"], 5000)

    def test_duplicate_code_rejected(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        with self.assertRaises(ValidationError):
            self.svc.create_gift_card("GIFT-1", 1000)

    def test_redeem_partial(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 3500}])
        self.svc.record_payment(invoice["id"], 3500, method="gift_card",
                                gift_card_code="GIFT-1")
        self.assertEqual(
            self.svc.gift_card_by_code("GIFT-1")["balance_cents"], 1500)

    def test_redeem_over_balance_rejected(self):
        self.svc.create_gift_card("GIFT-1", 1000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 3500}])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 3500,
                                    method="gift_card",
                                    gift_card_code="GIFT-1")

    def test_expired_gift_card_rejected(self):
        # Creating an already-expired card is rejected (review minor);
        # create a valid one and let it expire instead.
        with self.assertRaises(ValidationError):
            self.svc.create_gift_card("OLD", 5000, expires_on="2026-01-01")
        self.svc.create_gift_card("OLD", 5000, expires_on="2026-02-10")
        from datetime import timedelta
        from helpers import NOW
        self._now = NOW + timedelta(days=30)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 1000}])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 1000,
                                    method="gift_card",
                                    gift_card_code="OLD")

    def test_gift_card_refund_restores_balance(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 3500}])
        payment = self.svc.record_payment(
            invoice["id"], 3500, method="gift_card",
            gift_card_code="GIFT-1")
        self.svc.refund_payment(payment["id"], 1000)
        self.assertEqual(
            self.svc.gift_card_by_code("GIFT-1")["balance_cents"], 2500)

    def test_unknown_gift_card(self):
        with self.assertRaises(NotFoundError):
            self.svc.gift_card_by_code("NOPE")

    def test_client_credit_spend(self):
        self.svc.add_client_credit(self.client["id"], 2000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 3500}])
        self.svc.record_payment(invoice["id"], 2000,
                                method="client_credit")
        self.assertEqual(self.svc.client_balance_cents(self.client["id"]),
                         0)
        self.assertEqual(
            self.svc.invoice_with_balance(invoice["id"])["balance_cents"],
            1500)

    def test_client_credit_insufficient(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 3500}])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    method="client_credit")

    def test_client_credit_refund_restores(self):
        self.svc.add_client_credit(self.client["id"], 2000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"kind": "service", "description": "Cut", "qty": 1,
              "unit_cents": 2000}])
        payment = self.svc.record_payment(invoice["id"], 2000,
                                          method="client_credit")
        self.svc.refund_payment(payment["id"])
        self.assertEqual(self.svc.client_balance_cents(self.client["id"]),
                         2000)


class TestMemberships(BarberTestCase):
    def pack_plan(self, **kwargs):
        values = dict(plan_type="pack", price_cents=27000, credits=10,
                      valid_days=365)
        values.update(kwargs)
        return self.svc.add_membership_plan("10-Cut Pack", **values)

    def test_pack_requires_credits(self):
        with self.assertRaises(ValidationError):
            self.svc.add_membership_plan("Bad", plan_type="pack",
                                         credits=0)

    def test_monthly_requires_cap(self):
        with self.assertRaises(ValidationError):
            self.svc.add_membership_plan("Bad", plan_type="monthly",
                                         fair_use_cap=0)

    def test_sell_pack_charges_and_credits(self):
        plan = self.pack_plan()
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        self.assertEqual(membership["credits_remaining"], 10)
        self.assertEqual(membership["invoice"]["status"], "paid")
        self.assertEqual(membership["invoice"]["total_cents"], 27000)

    def test_redeem_pack_decrements(self):
        plan = self.pack_plan()
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book()
        result = self.complete(appt, membership_id=membership["id"])
        self.assertEqual(result["invoice"]["total_cents"], 0)
        updated = self.svc.get_membership(membership["id"])
        self.assertEqual(updated["credits_remaining"], 9)

    def test_redeem_other_client_rejected(self):
        plan = self.pack_plan()
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book(client=self.make_client())
        with self.assertRaises(ValidationError):
            self.svc.redeem_membership(membership["id"], appt["id"])

    def test_redeem_no_credits_left(self):
        plan = self.pack_plan(credits=1)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        self.complete(self.book(), membership_id=membership["id"])
        appt = self.book(starts="2026-02-04T10:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])

    def test_monthly_fair_use_cap(self):
        plan = self.svc.add_membership_plan(
            "Fade Club", plan_type="monthly", price_cents=5900,
            fair_use_cap=2, valid_days=365, category="cut")
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        for day in (3, 4):
            self.complete(
                self.book(starts=f"2026-02-0{day}T10:00:00+00:00"),
                membership_id=membership["id"])
        appt = self.book(starts="2026-02-05T10:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])

    def test_monthly_category_restriction(self):
        plan = self.svc.add_membership_plan(
            "Fade Club", plan_type="monthly", price_cents=5900,
            fair_use_cap=4, category="cut")
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book(service=self.beard)
        with self.assertRaises(ValidationError):
            self.svc.redeem_membership(membership["id"], appt["id"])

    def test_freeze_blocks_redeem_and_extends_expiry(self):
        plan = self.pack_plan(valid_days=30)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        self.svc.freeze_membership(membership["id"])
        appt = self.book()
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])
        from datetime import timedelta
        from helpers import NOW
        self._now = NOW + timedelta(days=10)
        unfrozen = self.svc.unfreeze_membership(membership["id"])
        self.assertEqual(unfrozen["frozen_days_credited"], 10)
        self.assertEqual(unfrozen["expires_on"], "2026-03-14")

    def test_expired_membership_cannot_redeem(self):
        plan = self.pack_plan(valid_days=1)
        # Selling an already-expired membership is rejected (review
        # minor); sell a valid one and let it expire instead.
        with self.assertRaises(ValidationError):
            self.svc.sell_membership(
                self.client["id"], plan["id"], starts_on="2026-01-01")
        membership = self.svc.sell_membership(
            self.client["id"], plan["id"], starts_on="2026-02-02")
        from datetime import timedelta
        from helpers import NOW
        self._now = NOW + timedelta(days=30)
        self.svc.log_sanitation(self.chair["id"])
        appt = self.book(starts="2026-03-05T10:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])

    def test_family_plan_shared_credits(self):
        spouse = self.make_client("Partner")
        plan = self.svc.add_membership_plan(
            "Family Pack", plan_type="family", price_cents=32000,
            credits=12)
        membership = self.svc.sell_membership(
            self.client["id"], plan["id"],
            family_client_ids=[spouse["id"]])
        appt = self.book(client=spouse)
        result = self.complete(appt, membership_id=membership["id"])
        self.assertEqual(result["invoice"]["total_cents"], 0)

    def test_family_members_on_pack_rejected(self):
        plan = self.pack_plan()
        with self.assertRaises(ValidationError):
            self.svc.sell_membership(
                self.client["id"], plan["id"],
                family_client_ids=[self.make_client()["id"]])

    def test_cancel_membership(self):
        plan = self.pack_plan()
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        cancelled = self.svc.cancel_membership(membership["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.cancel_membership(membership["id"])

    def test_add_credits_top_up(self):
        plan = self.pack_plan(credits=2)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        updated = self.svc.add_membership_credits(membership["id"], 3)
        self.assertEqual(updated["credits_remaining"], 5)


class TestInventoryRetail(BarberTestCase):
    def test_add_product_opening_stock(self):
        product = self.svc.add_product("NEW-1", "New Thing", stock_qty=5)
        self.assertEqual(product["stock_qty"], 5)
        movements = self.svc.store.all("stock_movements",
                                       "product_id=?", (product["id"],))
        self.assertEqual(len(movements), 1)

    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("POM-MATTE", "Copy")

    def test_bad_product_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X-1", "X", category="food")

    def test_adjust_stock(self):
        updated = self.svc.adjust_stock(self.pomade["id"], 5, "purchase")
        self.assertEqual(updated["stock_qty"], 15)

    def test_adjust_stock_below_zero_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.pomade["id"], -11, "waste")

    def test_sell_product_decrements_and_invoices(self):
        invoice = self.svc.sell_product(self.pomade["id"], qty=2,
                                        client_id=self.client["id"])
        self.assertEqual(invoice["total_cents"], 3200)
        self.assertEqual(invoice["status"], "paid")
        product = self.svc.store.get("products", self.pomade["id"])
        self.assertEqual(product["stock_qty"], 8)

    def test_sell_more_than_stock_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.sell_product(self.pomade["id"], qty=11)

    def test_sell_attached_to_appointment(self):
        appt = self.book()
        invoice = self.svc.sell_product(self.oil["id"],
                                        appointment_id=appt["id"])
        self.assertEqual(invoice["client_id"], self.client["id"])
        self.assertEqual(invoice["lines"][0]["barber_id"],
                         self.marcus["id"])

    def test_low_stock_report(self):
        low = self.svc.low_stock()
        self.assertEqual([p["sku"] for p in low], ["OIL-BEARD"])

    def test_void_retail_invoice_restocks(self):
        invoice = self.svc.sell_product(self.pomade["id"], qty=2)
        self.svc.void_invoice(invoice["id"], refund_payments=True)
        product = self.svc.store.get("products", self.pomade["id"])
        self.assertEqual(product["stock_qty"], 10)


class TestPayroll(BarberTestCase):
    def test_commission_on_collected(self):
        self.complete(tip_cents=500)  # 3500 collected, marcus 45%
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08", hours=0)
        self.assertEqual(result["commissionable_cents"], 3500)
        self.assertEqual(result["commission_cents"], 1575)
        self.assertEqual(result["tips_cents"], 500)
        self.assertEqual(result["total_cents"], 2075)

    def test_commission_excludes_unpaid(self):
        appt = self.book()
        self.complete(appt, pay=False)
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08", hours=0)
        self.assertEqual(result["commission_cents"], 0)

    def test_commission_reduced_by_refund(self):
        result = self.complete()
        payment = result["invoice"]["payments"][0]
        self.svc.refund_payment(payment["id"], 1500)
        payroll = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                   "2026-02-08", hours=0)
        self.assertEqual(payroll["commissionable_cents"], 2000)
        self.assertEqual(payroll["commission_cents"], 900)

    def test_hourly_base_scheduled(self):
        # Mon 2026-02-02 .. Sun 2026-02-08, 13h/day * 7 = 91h at 1500
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08")
        self.assertEqual(result["scheduled_minutes"], 91 * 60)
        self.assertEqual(result["base_cents"], 91 * 1500)

    def test_hourly_base_excludes_days_off(self):
        self.svc.add_time_off(self.marcus["id"], "2026-02-03",
                              "2026-02-03")
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08")
        self.assertEqual(result["scheduled_minutes"], 78 * 60)

    def test_hourly_base_override(self):
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08", hours=10.5)
        self.assertEqual(result["base_cents"], 15750)

    def test_retail_excluded_by_default(self):
        self.svc.sell_product(self.pomade["id"], qty=1,
                              barber_id=self.marcus["id"])
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08", hours=0)
        self.assertEqual(result["commission_cents"], 0)

    def test_retail_included_when_configured(self):
        self.svc.set_setting("commission_on_retail", 1)
        self.svc.sell_product(self.pomade["id"], qty=1,
                              barber_id=self.marcus["id"])
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08", hours=0)
        self.assertEqual(result["commissionable_cents"], 1600)

    def test_fees_excluded_by_default(self):
        appt = self.book()
        self.svc.mark_no_show(appt["id"])
        invoice = self.svc.list_invoices()[0]
        self.svc.record_payment(invoice["id"], invoice["balance_cents"])
        result = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                  "2026-02-08", hours=0)
        self.assertEqual(result["commission_cents"], 0)

    def test_payroll_all_active_barbers(self):
        results = self.svc.payroll_all("2026-02-02", "2026-02-08")
        self.assertEqual(len(results), 3)

    def test_payroll_bad_period(self):
        with self.assertRaises(ValidationError):
            self.svc.payroll(self.marcus["id"], "2026-02-08",
                             "2026-02-02")


class TestMoneyEdgeCases(BarberTestCase):
    def test_payroll_net_of_vat_and_discount(self):
        self.svc.set_setting("vat_bps", 2000)
        appt = self.book()
        result = self.complete(appt, discount_percent=10)
        # 3500 -10% = 3150 net, +20% VAT = 3780 collected.
        self.assertEqual(result["invoice"]["total_cents"], 3780)
        payroll = self.svc.payroll(self.marcus["id"], "2026-02-02",
                                   "2026-02-08", hours=0)
        self.assertEqual(payroll["commissionable_cents"], 3150)

    def test_membership_covers_service_not_addon(self):
        plan = self.svc.add_membership_plan("Pack", plan_type="pack",
                                            price_cents=10000, credits=5)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book()
        self.svc.add_addon(appt["id"], self.beard["id"])
        result = self.complete(appt, membership_id=membership["id"])
        self.assertEqual(result["invoice"]["total_cents"], 1800)

    def test_excess_deposit_credited_on_complete(self):
        service = self.svc.add_service(
            "Premium Cut", "cut", duration_minutes=40, price_cents=4000,
            deposit_percent=100)
        appt = self.book(service=service)
        self.svc.pay_deposit(appt["id"], 4000)
        result = self.complete(appt, discount_percent=25, pay=False)
        self.assertEqual(result["invoice"]["total_cents"], 3000)
        self.assertEqual(result["invoice"]["balance_cents"], 0)
        self.assertEqual(self.svc.client_balance_cents(self.client["id"]),
                         1000)
