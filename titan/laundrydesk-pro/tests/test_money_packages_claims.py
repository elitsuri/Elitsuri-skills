"""Payments, refunds, credit packs, loyalty, invoices, claims,
deliveries and routes."""
from helpers import ConflictError, LaundryTestCase, ValidationError


class PaymentTests(LaundryTestCase):
    def test_partial_then_full_payment(self):
        order = self.make_order()
        self.svc.add_payment(500, order_id=order["id"])
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 800)
        self.svc.add_payment(800, order_id=order["id"], method="card")
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 0)

    def test_overpayment_rejected(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1301, order_id=order["id"])

    def test_zero_and_negative_payment_rejected(self):
        order = self.make_order()
        for amount in (0, -100):
            with self.assertRaises(ValidationError):
                self.svc.add_payment(amount, order_id=order["id"])

    def test_float_payment_rejected(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            self.svc.add_payment(10.5, order_id=order["id"])

    def test_deposit_counts_toward_balance(self):
        order = self.make_order()
        self.svc.add_payment(300, order_id=order["id"], kind="deposit")
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 1000)

    def test_payment_on_cancelled_order_blocked(self):
        order = self.make_order()
        self.svc.cancel_order(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, order_id=order["id"])

    def test_payment_needs_order(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(100)

    def test_account_payment_within_credit(self):
        order = self.make_order()
        self.svc.add_payment(1300, order_id=order["id"],
                             method="account")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 1300)

    def test_account_payment_over_credit_rejected(self):
        poor = self.make_customer(credit_limit_cents=1000)
        order = self.make_order(customer=poor)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1300, order_id=order["id"],
                                 method="account")

    def test_account_settlement(self):
        order = self.make_ready_order()
        self.svc.pickup_order(order["id"], allow_balance=True)
        self.svc.add_payment(1300, customer_id=self.customer["id"],
                             kind="account-settlement", method="card")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 0)

    def test_account_settlement_overpay_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1, customer_id=self.customer["id"],
                                 kind="account-settlement")

    def test_account_settlement_cannot_be_on_account(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(100, customer_id=self.customer["id"],
                                 kind="account-settlement",
                                 method="account")

    def test_bad_method_rejected(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            self.svc.add_payment(100, order_id=order["id"],
                                 method="barter")


class RefundTests(LaundryTestCase):
    def test_refund_reopens_balance(self):
        order = self.make_order()
        self.pay_full(order["id"])
        self.svc.add_refund(order["id"], 300, reason="Stain remained")
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 300)

    def test_refund_over_paid_rejected(self):
        order = self.make_order()
        self.svc.add_payment(500, order_id=order["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_refund(order["id"], 501)

    def test_cumulative_refunds_capped(self):
        order = self.make_order()
        self.pay_full(order["id"])
        self.svc.add_refund(order["id"], 1000)
        with self.assertRaises(ConflictError):
            self.svc.add_refund(order["id"], 301)
        self.svc.add_refund(order["id"], 300)
        self.assertEqual(
            self.svc.get_order(order["id"])["refunded_cents"], 1300)

    def test_refund_without_payment_rejected(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.add_refund(order["id"], 1)


class PackageTests(LaundryTestCase):
    def sell(self, **kwargs):
        values = dict(face_value_cents=10000, price_paid_cents=9000)
        values.update(kwargs)
        return self.svc.sell_package(self.customer["id"], **values)

    def test_sell_package_records_payment_and_ledger(self):
        package = self.sell()
        self.assertEqual(package["balance_cents"], 10000)
        payments = self.svc.list_payments(kind="package")
        self.assertEqual(payments[0]["amount_cents"], 9000)
        ledger = self.svc.package_ledger(package["id"])
        self.assertEqual(ledger[0]["delta_cents"], 10000)

    def test_apply_package_pays_order(self):
        package = self.sell()
        order = self.make_order()
        result = self.svc.apply_package(package["id"], order["id"])
        self.assertEqual(result["order"]["balance_due_cents"], 0)
        self.assertEqual(result["package"]["balance_cents"], 8700)

    def test_apply_package_partial_amount(self):
        package = self.sell()
        order = self.make_order()
        result = self.svc.apply_package(package["id"], order["id"],
                                        amount_cents=500)
        self.assertEqual(result["order"]["balance_due_cents"], 800)

    def test_apply_over_package_balance_rejected(self):
        package = self.sell(face_value_cents=1000,
                            price_paid_cents=1000)
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.apply_package(package["id"], order["id"],
                                   amount_cents=1001)

    def test_apply_over_order_due_rejected(self):
        package = self.sell()
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.apply_package(package["id"], order["id"],
                                   amount_cents=1301)

    def test_apply_other_customers_package_rejected(self):
        package = self.sell()
        other = self.make_customer()
        order = self.make_order(customer=other)
        with self.assertRaises(ConflictError):
            self.svc.apply_package(package["id"], order["id"])

    def test_package_exactly_once_with_idempotency_key(self):
        package = self.sell()
        order = self.make_order()
        first = self.svc.apply_package(
            package["id"], order["id"], amount_cents=500,
            idempotency_key="req-1")
        second = self.svc.apply_package(
            package["id"], order["id"], amount_cents=500,
            idempotency_key="req-1")
        self.assertFalse(first["already_applied"])
        self.assertTrue(second["already_applied"])
        self.assertEqual(
            self.svc.get_package(package["id"])["balance_cents"], 9500)
        self.assertEqual(
            self.svc.get_order(order["id"])["package_applied_cents"],
            500)

    def test_idempotency_key_reuse_elsewhere_rejected(self):
        package = self.sell()
        order = self.make_order()
        other = self.make_order()
        self.svc.apply_package(package["id"], order["id"],
                               amount_cents=100,
                               idempotency_key="req-2")
        with self.assertRaises(ConflictError):
            self.svc.apply_package(package["id"], other["id"],
                                   amount_cents=100,
                                   idempotency_key="req-2")

    def test_package_exhausted_status(self):
        package = self.sell(face_value_cents=1300,
                            price_paid_cents=1300)
        order = self.make_order()
        result = self.svc.apply_package(package["id"], order["id"])
        self.assertEqual(result["package"]["status"], "exhausted")
        with self.assertRaises(ConflictError):
            self.svc.apply_package(package["id"],
                                   self.make_order()["id"])

    def test_expired_package_blocked_and_marked(self):
        package = self.sell(expires_on="2026-02-10")
        self.advance_clock(days=20)
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.apply_package(package["id"], order["id"])
        self.assertEqual(self.svc.get_package(package["id"])["status"],
                         "expired")

    def test_expire_packages_sweep(self):
        package = self.sell(expires_on="2026-02-10")
        self.advance_clock(days=20)
        self.assertEqual(self.svc.expire_packages(), [package["id"]])
        self.assertEqual(self.svc.expire_packages(), [])

    def test_sell_package_past_expiry_rejected(self):
        with self.assertRaises(ValidationError):
            self.sell(expires_on="2026-01-01")

    def test_cancel_package_refund_unused_prorata(self):
        package = self.sell()
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "quantity": 5}])
        self.svc.apply_package(package["id"], order["id"],
                               amount_cents=2500)
        result = self.svc.cancel_package(package["id"],
                                         refund_unused=True)
        # 7500/10000 of 9000 paid = 6750
        self.assertEqual(result["refund_cents"], 6750)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["balance_cents"], 0)

    def test_cancel_package_twice_blocked(self):
        package = self.sell()
        self.svc.cancel_package(package["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_package(package["id"])


class LoyaltyTests(LaundryTestCase):
    def test_redeem_loyalty_against_balance(self):
        self.svc.adjust_loyalty(self.customer["id"], 500, "promo")
        order = self.make_order()
        result = self.svc.redeem_loyalty(order["id"], 500)
        self.assertEqual(result["balance_due_cents"], 800)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])["loyalty_points"],
            0)

    def test_redeem_more_than_balance_rejected(self):
        self.svc.adjust_loyalty(self.customer["id"], 10, "promo")
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.redeem_loyalty(order["id"], 11)

    def test_redeem_more_than_due_rejected(self):
        self.svc.adjust_loyalty(self.customer["id"], 5000, "promo")
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.redeem_loyalty(order["id"], 1301)

    def test_loyalty_earned_once(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.svc.pickup_order(order["id"])
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])["loyalty_points"],
            13)


class InvoiceTests(LaundryTestCase):
    def test_invoice_sequential_numbers(self):
        first = self.svc.create_invoice(self.make_order()["id"])
        second = self.svc.create_invoice(self.make_order()["id"])
        self.assertEqual(first["number"], "INV-0001")
        self.assertEqual(second["number"], "INV-0002")

    def test_invoice_total_and_lines(self):
        order = self.make_order(rush="express", discount_cents=100)
        invoice = self.svc.create_invoice(order["id"])
        self.assertEqual(invoice["total_cents"], order["total_cents"])
        self.assertEqual(
            sum(line["amount_cents"] for line in invoice["lines"]),
            invoice["total_cents"])

    def test_invoice_vat_split(self):
        self.svc.update_settings(vat_bps="2000")  # 20%
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "quantity": 1, "unit_price_cents": 12000}])
        invoice = self.svc.create_invoice(order["id"])
        self.assertEqual(invoice["subtotal_cents"], 10000)
        self.assertEqual(invoice["vat_cents"], 2000)
        self.assertEqual(invoice["total_cents"], 12000)

    def test_duplicate_invoice_blocked(self):
        order = self.make_order()
        self.svc.create_invoice(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(order["id"])

    def test_void_then_reissue_uses_new_number(self):
        order = self.make_order()
        invoice = self.svc.create_invoice(order["id"])
        self.svc.set_invoice_status(invoice["id"], "void")
        reissued = self.svc.create_invoice(order["id"])
        self.assertEqual(reissued["number"], "INV-0002")

    def test_pay_invoice_records_payment(self):
        order = self.make_order()
        invoice = self.svc.create_invoice(order["id"])
        self.svc.set_invoice_status(invoice["id"], "paid",
                                    method="card")
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 0)

    def test_pay_invoice_already_paid_order_no_double(self):
        order = self.make_order()
        self.pay_full(order["id"])
        invoice = self.svc.create_invoice(order["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.assertEqual(
            self.svc.get_order(order["id"])["paid_cents"], 1300)

    def test_paid_invoice_cannot_void_or_reopen(self):
        order = self.make_order()
        invoice = self.svc.create_invoice(order["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "void")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "open")

    def test_invoice_cancelled_order_blocked(self):
        order = self.make_order()
        self.svc.cancel_order(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(order["id"])


class ClaimTests(LaundryTestCase):
    def make_claim(self, **kwargs):
        order = kwargs.pop("order", None) or self.make_order()
        values = dict(kind="damage",
                      description="Button torn off",
                      claimed_cents=5000)
        values.update(kwargs)
        return self.svc.add_claim(order["id"], **values), order

    def test_claim_cap_is_multiple_of_cleaning_charge(self):
        claim, _ = self.make_claim()
        # subtotal 1300, cap multiple 10
        self.assertEqual(claim["cap_cents"], 13000)
        self.assertEqual(claim["status"], "open")

    def test_claim_garment_level_charge(self):
        order = self.make_order()
        claim, _ = self.make_claim(
            order=order, garment_id=order["garments"][0]["id"])
        self.assertEqual(claim["cleaning_charge_cents"], 1300)

    def test_approve_over_cap_rejected(self):
        claim, _ = self.make_claim(claimed_cents=999999)
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim["id"], "approved",
                                      approved_cents=13001)

    def test_approve_over_claimed_rejected(self):
        claim, _ = self.make_claim(claimed_cents=1000)
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim["id"], "approved",
                                      approved_cents=1001)

    def test_approve_defaults_to_min_claim_cap(self):
        claim, _ = self.make_claim(claimed_cents=999999)
        approved = self.svc.set_claim_status(claim["id"], "approved")
        self.assertEqual(approved["approved_cents"], 13000)

    def test_claim_flow_investigate_approve_pay(self):
        claim, _ = self.make_claim()
        self.svc.set_claim_status(claim["id"], "investigating")
        self.svc.set_claim_status(claim["id"], "approved",
                                  approved_cents=2000)
        paid = self.svc.pay_claim(claim["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["paid_cents"], 2000)

    def test_pay_unapproved_claim_blocked(self):
        claim, _ = self.make_claim()
        with self.assertRaises(ConflictError):
            self.svc.pay_claim(claim["id"])

    def test_partial_claim_payments_capped(self):
        claim, _ = self.make_claim()
        self.svc.set_claim_status(claim["id"], "approved",
                                  approved_cents=2000)
        self.svc.pay_claim(claim["id"], amount_cents=1500)
        with self.assertRaises(ConflictError):
            self.svc.pay_claim(claim["id"], amount_cents=501)
        paid = self.svc.pay_claim(claim["id"], amount_cents=500)
        self.assertEqual(paid["status"], "paid")

    def test_rejected_claim_is_final(self):
        claim, _ = self.make_claim()
        self.svc.set_claim_status(claim["id"], "rejected")
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim["id"], "approved")

    def test_claim_bad_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_claim(kind="rudeness")


class DeliveryTests(LaundryTestCase):
    def schedule(self, order=None, **kwargs):
        order = order or self.make_order(delivery_requested=True)
        values = dict(kind="delivery",
                      scheduled_at="2026-02-03T10:00:00+00:00")
        values.update(kwargs)
        return self.svc.schedule_delivery(order["id"], **values), order

    def test_schedule_delivery_defaults_from_customer(self):
        stop, _ = self.schedule()
        self.assertEqual(stop["address"], self.customer["address"])
        self.assertEqual(stop["zone"], "north")
        self.assertEqual(stop["status"], "scheduled")

    def test_schedule_in_past_rejected(self):
        with self.assertRaises(ValidationError):
            self.schedule(scheduled_at="2026-01-01T10:00:00+00:00")

    def test_delivery_fee_free_over_threshold(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "quantity": 10}])
        stop, _ = self.schedule(order=order)
        self.assertEqual(stop["fee_cents"], 0)

    def test_complete_delivery_hands_over_ready_order(self):
        order = self.make_ready_order(delivery_requested=True)
        self.pay_full(order["id"])
        stop, _ = self.schedule(order=order)
        self.svc.set_delivery_status(stop["id"], "en-route")
        done = self.svc.set_delivery_status(stop["id"], "completed")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "delivered")

    def test_complete_delivery_before_ready_blocked(self):
        stop, order = self.schedule()
        with self.assertRaises(ConflictError):
            self.svc.set_delivery_status(stop["id"], "completed")
        self.assertEqual(self.svc.get_delivery(stop["id"])["status"],
                         "scheduled")

    def test_failed_delivery_can_reschedule(self):
        stop, _ = self.schedule()
        self.svc.set_delivery_status(stop["id"], "failed")
        again = self.svc.set_delivery_status(stop["id"], "scheduled")
        self.assertEqual(again["status"], "scheduled")

    def test_completed_delivery_is_final(self):
        order = self.make_ready_order(delivery_requested=True)
        self.pay_full(order["id"])
        stop, _ = self.schedule(order=order)
        self.svc.set_delivery_status(stop["id"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.set_delivery_status(stop["id"], "cancelled")

    def test_route_groups_same_day_zone(self):
        stop1, _ = self.schedule()
        stop2, _ = self.schedule()
        route = self.svc.create_route(
            "2026-02-03", "north", [stop1["id"], stop2["id"]],
            driver_id=self.driver["id"])
        self.assertEqual(route["delivery_ids"],
                         [stop1["id"], stop2["id"]])
        self.assertEqual(
            self.svc.get_delivery(stop1["id"])["route_id"],
            route["id"])

    def test_route_wrong_zone_rejected(self):
        stop, _ = self.schedule()
        with self.assertRaises(ConflictError):
            self.svc.create_route("2026-02-03", "south", [stop["id"]])

    def test_route_wrong_day_rejected(self):
        stop, _ = self.schedule()
        with self.assertRaises(ConflictError):
            self.svc.create_route("2026-02-04", "north", [stop["id"]])

    def test_route_non_driver_rejected(self):
        stop, _ = self.schedule()
        with self.assertRaises(ConflictError):
            self.svc.create_route("2026-02-03", "north", [stop["id"]],
                                  driver_id=self.presser["id"])

    def test_route_double_assignment_rejected(self):
        stop, _ = self.schedule()
        self.svc.create_route("2026-02-03", "north", [stop["id"]])
        with self.assertRaises(ConflictError):
            self.svc.create_route("2026-02-03", "north", [stop["id"]])

    def test_route_max_stops_enforced(self):
        self.svc.update_settings(max_route_stops="1")
        stop1, _ = self.schedule()
        stop2, _ = self.schedule()
        with self.assertRaises(ConflictError):
            self.svc.create_route("2026-02-03", "north",
                                  [stop1["id"], stop2["id"]])
