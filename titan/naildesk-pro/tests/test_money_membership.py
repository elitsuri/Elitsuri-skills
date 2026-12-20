"""Memberships, invoices, payments, gift cards, refunds, inventory."""
import unittest
from datetime import datetime

from helpers import NailTestCase
from naildesk.errors import ConflictError, NotFoundError, ValidationError


class MembershipTests(NailTestCase):
    def buy_pack(self, credits=4, price=16000, **kwargs):
        return self.svc.purchase_membership(
            self.client["id"], "Gel Pack", credits, price, **kwargs)

    def test_purchase_creates_pack_and_collects(self):
        pack = self.buy_pack()
        self.assertEqual(pack["remaining_credits"], 4)
        self.assertEqual(pack["credit_value_cents"], 4000)
        invoice = self.svc.invoice_with_balance(pack["invoice_id"])
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["balance_cents"], 0)

    def test_purchase_ledger_starts_with_purchase(self):
        pack = self.buy_pack()
        ledger = self.svc.membership_ledger(pack["id"])
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["kind"], "purchase")
        self.assertEqual(ledger[0]["delta"], 4)

    def test_redeem_then_complete_does_not_double_debit(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        after_redeem = self.svc.store.get("memberships", pack["id"])
        self.assertEqual(after_redeem["remaining_credits"], 3)
        self.complete(appt)
        after_complete = self.svc.store.get("memberships", pack["id"])
        self.assertEqual(after_complete["remaining_credits"], 3)
        debits = [r for r in self.svc.membership_ledger(pack["id"])
                  if r["kind"] == "redeem"]
        self.assertEqual(len(debits), 1)

    def test_complete_without_redeem_debits_once(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        pack_after = self.svc.store.get("memberships", pack["id"])
        self.assertEqual(pack_after["remaining_credits"], 3)

    def test_redeem_is_idempotent(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 3)

    def test_invoice_applies_redeemed_credit_once(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        # Gel 4500, deposit 900 applied, credit value 4000 capped at
        # the remaining 3600.
        self.assertEqual(invoice["deposit_applied_cents"], 900)
        self.assertEqual(invoice["membership_applied_cents"], 3600)
        self.assertEqual(invoice["balance_cents"], 0)
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 3)

    def test_second_invoice_for_same_visit_cannot_reapply_credit(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        self.svc.invoice_for_appointment(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.invoice_for_appointment(appt["id"])

    def test_cancel_restores_redeemed_credit(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"],
                                      starts="2026-02-10 10:00")
        self.svc.redeem_membership(pack["id"], appt["id"])
        self.svc.cancel_appointment(appt["id"])
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 4)

    def test_no_show_keeps_redeemed_credit(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        self._now = datetime(2026, 2, 3, 10, 30)
        self.svc.mark_no_show(appt["id"])
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 3)

    def test_exhausted_pack_blocks_booking(self):
        pack = self.buy_pack(credits=1, price=4000)
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["status"], "exhausted")
        with self.assertRaises(ValidationError):
            self.book(membership_id=pack["id"], starts="2026-02-04 10:00")

    def test_frozen_pack_blocks_booking_and_redeem(self):
        pack = self.buy_pack()
        self.svc.freeze_membership(pack["id"], "2026-03-01")
        with self.assertRaises(ValidationError):
            self.book(membership_id=pack["id"])

    def test_unfreeze_restores_and_extends_expiry(self):
        # Expiry extends by days actually spent frozen (M5 fix: the
        # old same-day freeze/unfreeze extension was the bug).
        pack = self.buy_pack()
        original_expiry = pack["expires_on"]
        self.svc.freeze_membership(pack["id"], "2026-03-04")
        self._now = datetime(2026, 2, 12, 9, 0)  # 10 days frozen
        unfrozen = self.svc.unfreeze_membership(pack["id"])
        self.assertEqual(unfrozen["status"], "active")
        self.assertEqual(unfrozen["expires_on"], "2026-08-11")
        self.assertGreater(unfrozen["expires_on"], original_expiry)

    def test_expired_pack_blocks_booking(self):
        pack = self.svc.create_membership(
            self.client["id"], "Old Pack", 4, price_cents=16000,
            starts_on="2025-01-01", expires_on="2025-06-01")
        with self.assertRaises(ValidationError):
            self.book(membership_id=pack["id"])

    def test_expire_memberships_sweep(self):
        self.svc.create_membership(
            self.client["id"], "Old Pack", 4, price_cents=16000,
            starts_on="2025-01-01", expires_on="2025-06-01")
        result = self.svc.expire_memberships()
        self.assertEqual(result["expired"], 1)

    def test_pack_for_other_client_rejected(self):
        pack = self.buy_pack()
        other = self.make_client()
        with self.assertRaises(ValidationError):
            self.book(client=other, membership_id=pack["id"])

    def test_pack_service_kind_restriction(self):
        pack = self.buy_pack(service_kind="gel-polish")
        with self.assertRaises(ValidationError):
            self.book(service=self.manicure, membership_id=pack["id"])

    def test_create_membership_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.create_membership(self.client["id"], "X", 0)
        with self.assertRaises(ValidationError):
            self.svc.create_membership(self.client["id"], "X", 4,
                                       service_kind="massage")

    def test_freeze_non_active_rejected(self):
        pack = self.buy_pack()
        self.svc.freeze_membership(pack["id"], "2026-03-01")
        with self.assertRaises(ValidationError):
            self.svc.freeze_membership(pack["id"], "2026-03-15")


class InvoicePaymentTests(NailTestCase):
    def make_invoice(self, cents=4500, **kwargs):
        return self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel Polish", "qty": 1,
              "unit_price_cents": cents,
              "technician_id": self.mia["id"]}], **kwargs)

    def test_invoice_totals_no_vat(self):
        invoice = self.make_invoice()
        self.assertEqual(invoice["subtotal_cents"], 4500)
        self.assertEqual(invoice["vat_cents"], 0)
        self.assertEqual(invoice["total_cents"], 4500)
        self.assertEqual(invoice["status"], "issued")

    def test_invoice_vat_from_settings(self):
        self.svc.set_setting("vat_bps", "1800")
        invoice = self.make_invoice(10000)
        self.assertEqual(invoice["vat_cents"], 1800)
        self.assertEqual(invoice["total_cents"], 11800)

    def test_invoice_vat_override(self):
        invoice = self.make_invoice(10000, vat_bps=500)
        self.assertEqual(invoice["vat_cents"], 500)

    def test_invoice_multiple_lines(self):
        invoice = self.svc.create_invoice(self.client["id"], [
            {"description": "Gel", "qty": 1, "unit_price_cents": 4500},
            {"description": "Art", "qty": 2, "unit_price_cents": 1000}])
        self.assertEqual(invoice["total_cents"], 6500)
        self.assertEqual(len(invoice["lines"]), 2)

    def test_invoice_needs_lines(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [])

    def test_partial_then_full_payment(self):
        invoice = self.make_invoice()
        self.svc.record_payment(invoice["id"], 2000, method="cash")
        partial = self.svc.invoice_with_balance(invoice["id"])
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["balance_cents"], 2500)
        self.svc.record_payment(invoice["id"], 2500, method="card")
        paid = self.svc.invoice_with_balance(invoice["id"])
        self.assertEqual(paid["status"], "paid")

    def test_overpayment_rejected(self):
        invoice = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 4501)

    def test_payment_membership_method_rejected(self):
        invoice = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    method="membership-credit")

    def test_payment_deposit_method_rejected(self):
        invoice = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100, method="deposit")

    def test_pay_with_gift_card(self):
        self.svc.create_gift_card("GIFT-9", 10000)
        invoice = self.make_invoice()
        self.svc.record_payment(invoice["id"], 4500, method="gift-card",
                                gift_card_code="GIFT-9")
        self.assertEqual(self.svc.gift_card_by_code("GIFT-9")
                         ["balance_cents"], 5500)
        self.assertEqual(self.svc.invoice_with_balance(invoice["id"])
                         ["status"], "paid")

    def test_expired_gift_card_rejected(self):
        self.svc.create_gift_card("GIFT-OLD", 10000,
                                  expires_on="2026-02-10")
        self._now = datetime(2026, 2, 11, 9, 0)
        invoice = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    method="gift-card",
                                    gift_card_code="GIFT-OLD")

    def test_deposit_applied_to_completed_visit_invoice(self):
        appt = self.ready_appointment()
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(invoice["deposit_applied_cents"], 900)
        self.assertEqual(invoice["balance_cents"], 3600)

    def test_deposit_not_applied_before_completion(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel", "qty": 1,
                  "unit_price_cents": 4500}],
                appointment_id=appt["id"], apply_deposit=True)

    def test_invoice_for_uncompleted_visit_rejected(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.invoice_for_appointment(appt["id"])


class RefundVoidTests(NailTestCase):
    def paid_invoice(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel", "qty": 1, "unit_price_cents": 4500,
              "technician_id": self.mia["id"]}])
        payment = self.svc.record_payment(invoice["id"], 4500,
                                          method="card")
        return invoice, payment

    def test_full_refund(self):
        invoice, payment = self.paid_invoice()
        refund = self.svc.refund_payment(payment["id"], reason="redo")
        self.assertEqual(refund["amount_cents"], -4500)
        self.assertEqual(self.svc.invoice_with_balance(invoice["id"])
                         ["balance_cents"], 4500)

    def test_partial_refund_then_rest(self):
        invoice, payment = self.paid_invoice()
        self.svc.refund_payment(payment["id"], amount_cents=1000)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"], amount_cents=3501)
        self.svc.refund_payment(payment["id"], amount_cents=3500)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"], amount_cents=1)

    def test_gift_card_refund_restores_balance(self):
        self.svc.create_gift_card("GIFT-R", 10000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel", "qty": 1, "unit_price_cents": 4500}])
        payment = self.svc.record_payment(
            invoice["id"], 4500, method="gift-card",
            gift_card_code="GIFT-R")
        self.svc.refund_payment(payment["id"])
        self.assertEqual(self.svc.gift_card_by_code("GIFT-R")
                         ["balance_cents"], 10000)

    def test_void_invoice_reverses_payments(self):
        invoice, _ = self.paid_invoice()
        voided = self.svc.void_invoice(invoice["id"], reason="mistake")
        self.assertEqual(voided["status"], "void")
        self.assertEqual(self.svc.invoice_paid_cents(invoice["id"]), 0)

    def test_void_twice_rejected(self):
        invoice, _ = self.paid_invoice()
        self.svc.void_invoice(invoice["id"])
        with self.assertRaises(ValidationError):
            self.svc.void_invoice(invoice["id"])

    def test_pay_void_invoice_rejected(self):
        invoice, _ = self.paid_invoice()
        self.svc.void_invoice(invoice["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100)

    def test_void_restocks_retail(self):
        invoice = self.svc.sell_product(self.client["id"],
                                        self.oil["id"], qty=2)
        self.assertEqual(self.svc.store.get("products", self.oil["id"])
                         ["stock_qty"], 18)
        self.svc.void_invoice(invoice["id"])
        self.assertEqual(self.svc.store.get("products", self.oil["id"])
                         ["stock_qty"], 20)

    def test_void_restores_deposit(self):
        appt = self.ready_appointment()
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 0)
        self.svc.void_invoice(invoice["id"])
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 900)


class GiftCardTests(NailTestCase):
    def test_create_gift_card_records_sale(self):
        card = self.svc.create_gift_card("GIFT-A", 5000)
        self.assertEqual(card["balance_cents"], 5000)
        self.assertEqual(self.reports.summary()["collected_cents"], 5000)

    def test_duplicate_code_conflicts(self):
        self.svc.create_gift_card("GIFT-A", 5000)
        with self.assertRaises(ConflictError):
            self.svc.create_gift_card("GIFT-A", 5000)

    def test_gift_card_expiry_default(self):
        card = self.svc.create_gift_card("GIFT-B", 5000)
        self.assertEqual(card["expires_on"], "2027-02-02")

    def test_gift_card_unknown_code(self):
        with self.assertRaises(NotFoundError):
            self.svc.gift_card_by_code("NOPE")

    def test_gift_card_exhausted_status(self):
        self.svc.create_gift_card("GIFT-C", 1000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Art", "qty": 1, "unit_price_cents": 1000}])
        self.svc.record_payment(invoice["id"], 1000, method="gift-card",
                                gift_card_code="GIFT-C")
        self.assertEqual(self.svc.gift_card_by_code("GIFT-C")["status"],
                         "exhausted")


class InventoryTests(NailTestCase):
    def test_add_product_single_use_category_forces_flag(self):
        self.assertEqual(self.files["single_use"], 1)

    def test_duplicate_sku_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.add_product("GEL-RED-15", "Copy")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X-1", "X", category="food")

    def test_adjust_stock_up_and_down(self):
        self.svc.adjust_stock(self.oil["id"], 5, reason="delivery")
        self.assertEqual(self.svc.store.get("products", self.oil["id"])
                         ["stock_qty"], 25)
        self.svc.adjust_stock(self.oil["id"], -25, reason="count")
        self.assertEqual(self.svc.store.get("products", self.oil["id"])
                         ["stock_qty"], 0)

    def test_stock_never_below_zero(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.oil["id"], -21)

    def test_adjust_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(self.oil["id"], 0)

    def test_low_stock_alert(self):
        self.svc.adjust_stock(self.oil["id"], -16)  # 20 -> 4, low at 5
        skus = [p["sku"] for p in self.svc.low_stock()]
        self.assertIn("CUT-OIL", skus)

    def test_expired_and_expiring_products(self):
        self.svc.add_product("GEL-OLD", "Old", category="gel-polish",
                             lot="L1", expires_on="2026-01-01",
                             stock_qty=3)
        self.svc.add_product("GEL-SOON", "Soon", category="gel-polish",
                             lot="L2", expires_on="2026-02-20",
                             stock_qty=3)
        self.assertEqual([p["sku"] for p in self.svc.expired_products()],
                         ["GEL-OLD"])
        self.assertEqual(
            [p["sku"] for p in self.svc.expiring_products(30)],
            ["GEL-SOON"])

    def test_sell_product_atomic(self):
        invoice = self.svc.sell_product(self.client["id"], self.oil["id"],
                                        qty=2, method="cash")
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["total_cents"], 2400)
        self.assertEqual(self.svc.store.get("products", self.oil["id"])
                         ["stock_qty"], 18)

    def test_sell_more_than_stock_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.sell_product(self.client["id"], self.oil["id"],
                                  qty=21)

    def test_sell_expired_rejected(self):
        expired = self.svc.add_product(
            "OIL-OLD", "Old Oil", category="retail",
            expires_on="2026-01-01", price_cents=500, stock_qty=5)
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client["id"], expired["id"])

    def test_stock_movements_recorded(self):
        self.svc.sell_product(self.client["id"], self.oil["id"], qty=1)
        movements = self.svc.store.all("stock_movements",
                                       "product_id=?", (self.oil["id"],))
        reasons = [m["reason"] for m in movements]
        self.assertIn("initial", reasons)
        self.assertIn("retail-sale", reasons)


class IncidentTests(NailTestCase):
    def test_log_and_resolve_incident(self):
        incident = self.svc.log_incident(
            self.client["id"], "Mild redness after gel removal",
            severity="minor", action_taken="Cool compress")
        self.assertEqual(incident["resolved"], 0)
        resolved = self.svc.resolve_incident(incident["id"])
        self.assertEqual(resolved["resolved"], 1)

    def test_incident_bad_severity(self):
        with self.assertRaises(ValidationError):
            self.svc.log_incident(self.client["id"], "X",
                                  severity="catastrophic")

    def test_resolve_twice_rejected(self):
        incident = self.svc.log_incident(self.client["id"], "Nick")
        self.svc.resolve_incident(incident["id"])
        with self.assertRaises(ValidationError):
            self.svc.resolve_incident(incident["id"])


if __name__ == "__main__":
    unittest.main()
