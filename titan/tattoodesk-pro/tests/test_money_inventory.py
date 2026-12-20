"""Quotes, invoices, payments, gift cards, deposits applied, inventory."""
import unittest

from helpers import TattooTestCase
from tattoodesk.errors import ConflictError, NotFoundError, ValidationError


class QuoteTests(TattooTestCase):
    def test_quote_center_and_range(self):
        q = self.svc.create_quote(self.client["id"], 180,
                                  hourly_rate_cents=12000, size_cm2=200)
        self.assertEqual(q["center_cents"], 36000)
        self.assertEqual(q["low_cents"], 28800)
        self.assertEqual(q["high_cents"], 43200)
    def test_quote_uses_artist_rate(self):
        q = self.svc.create_quote(self.client["id"], 60,
                                  artist_id=self.leo["id"])
        self.assertEqual(q["center_cents"], 15000)
    def test_quote_uses_service_rate_and_min(self):
        q = self.svc.create_quote(self.client["id"], 15,
                                  service_id=self.hourly["id"])
        self.assertEqual(q["center_cents"], 8000)  # minimum charge
        self.assertGreaterEqual(q["low_cents"], 8000)
    def test_quote_needs_rate(self):
        with self.assertRaises(ValidationError):
            self.svc.create_quote(self.client["id"], 60)
    def test_quote_bad_minutes(self):
        with self.assertRaises(ValidationError):
            self.svc.create_quote(self.client["id"], 0, hourly_rate_cents=100)
    def test_quote_status_flow(self):
        q = self.svc.create_quote(self.client["id"], 60,
                                  hourly_rate_cents=12000)
        accepted = self.svc.set_quote_status(q["id"], "accepted")
        self.assertEqual(accepted["status"], "accepted")
        with self.assertRaises(ValidationError):
            self.svc.set_quote_status(q["id"], "declined")


class InvoiceTests(TattooTestCase):
    def line(self, **kw):
        base = dict(description="Tattoo session", qty=1,
                    unit_price_cents=10000)
        base.update(kw); return base
    def test_invoice_totals_no_vat(self):
        inv = self.svc.create_invoice(self.client["id"], [self.line()])
        self.assertEqual(inv["subtotal_cents"], 10000)
        self.assertEqual(inv["total_cents"], 10000)
        self.assertEqual(inv["balance_cents"], 10000)
    def test_invoice_with_vat(self):
        self.svc.set_setting("vat_bps", "1700")
        inv = self.svc.create_invoice(self.client["id"], [self.line()])
        self.assertEqual(inv["vat_cents"], 1700)
        self.assertEqual(inv["total_cents"], 11700)
    def test_invoice_multi_line_qty(self):
        inv = self.svc.create_invoice(self.client["id"], [
            self.line(), self.line(description="Balm", qty=2,
                                   unit_price_cents=1500)])
        self.assertEqual(inv["subtotal_cents"], 13000)
    def test_invoice_empty_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [])
    def test_invoice_bad_qty(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [self.line(qty=0)])
    def test_invoice_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"],
                                    [self.line(unit_price_cents=-1)])
    def test_invoice_due_date(self):
        inv = self.svc.create_invoice(self.client["id"], [self.line()])
        self.assertEqual(inv["due_on"], "2026-02-16")
    def test_invoice_product_line_decrements_stock(self):
        before = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        self.svc.create_invoice(self.client["id"], [self.line(
            description="Balm", qty=3, unit_price_cents=1500,
            product_id=self.balm["id"])])
        after = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        self.assertEqual(after, before - 3)
    def test_invoice_insufficient_stock(self):
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(self.client["id"], [self.line(
                qty=999, product_id=self.balm["id"])])
    def test_invoice_appointment_client_mismatch(self):
        appt = self.book()
        other = self.make_client()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(other["id"], [self.line()],
                                    appointment_id=appt["id"])
    def test_apply_deposit_to_invoice(self):
        appt = self.ready_appointment()  # 3000 deposit paid
        self.complete(appt)  # deposit applies only after completion (C3)
        inv = self.svc.create_invoice(self.client["id"], [self.line()],
                                      appointment_id=appt["id"],
                                      apply_deposit=True)
        self.assertEqual(inv["deposit_applied_cents"], 3000)
        self.assertEqual(inv["balance_cents"], 7000)
    def test_apply_deposit_capped_at_total(self):
        appt = self.ready_appointment()
        self.complete(appt)
        inv = self.svc.create_invoice(
            self.client["id"], [self.line(unit_price_cents=2000)],
            appointment_id=appt["id"], apply_deposit=True)
        self.assertEqual(inv["deposit_applied_cents"], 2000)
        self.assertEqual(inv["balance_cents"], 0)
    def test_apply_deposit_without_balance_rejected(self):
        appt = self.book()  # deposit not paid
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [self.line()],
                                    appointment_id=appt["id"],
                                    apply_deposit=True)
    def test_void_invoice_restocks(self):
        inv = self.svc.create_invoice(self.client["id"], [self.line(
            qty=2, unit_price_cents=1500, product_id=self.balm["id"])])
        before = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        self.svc.void_invoice(inv["id"])
        after = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        self.assertEqual(after, before + 2)
    def test_void_paid_invoice_rejected(self):
        inv = self.svc.create_invoice(self.client["id"], [self.line()])
        self.svc.record_payment(inv["id"], 100)
        with self.assertRaises(ValidationError):
            self.svc.void_invoice(inv["id"])


class PaymentTests(TattooTestCase):
    def make_invoice(self, cents=10000):
        return self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=cents)])
    def test_partial_then_full(self):
        inv = self.make_invoice()
        part = self.svc.record_payment(inv["id"], 4000)
        self.assertEqual(part["balance_cents"], 6000)
        self.assertEqual(part["status"], "issued")
        full = self.svc.record_payment(inv["id"], 6000)
        self.assertEqual(full["balance_cents"], 0)
        self.assertEqual(full["status"], "paid")
    def test_overpayment_rejected(self):
        inv = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 10001)
    def test_pay_paid_invoice_rejected(self):
        inv = self.make_invoice()
        self.svc.record_payment(inv["id"], 10000)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1)
    def test_pay_void_invoice_rejected(self):
        inv = self.make_invoice()
        self.svc.void_invoice(inv["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1)
    def test_bad_method_rejected(self):
        inv = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 100, method="crypto")
    def test_zero_payment_rejected(self):
        inv = self.make_invoice()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 0)


class GiftCardTests(TattooTestCase):
    def test_create_and_redeem_partial(self):
        card = self.svc.create_gift_card("GIFT-1", 5000)
        inv = self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=8000)])
        self.svc.record_payment(inv["id"], 5000, method="gift_card",
                                gift_card_code="GIFT-1")
        updated = self.svc.gift_card_by_code("GIFT-1")
        self.assertEqual(updated["balance_cents"], 0)
        self.assertEqual(updated["status"], "redeemed")
        self.assertEqual(card["initial_cents"], 5000)
    def test_duplicate_code_rejected(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        with self.assertRaises(ConflictError):
            self.svc.create_gift_card("GIFT-1", 5000)
    def test_insufficient_balance_rejected(self):
        self.svc.create_gift_card("GIFT-2", 1000)
        inv = self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=8000)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 2000, method="gift_card",
                                    gift_card_code="GIFT-2")
    def test_expired_card_rejected(self):
        # Creating an already-expired card is now rejected outright
        # (review M5); a card that expires later is rejected at
        # redemption time.
        with self.assertRaises(ValidationError):
            self.svc.create_gift_card("GIFT-3", 5000, expires_on="2026-01-01")
        self.svc.create_gift_card("GIFT-3", 5000, expires_on="2026-02-10")
        inv = self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=8000)])
        from datetime import datetime
        self._now = datetime(2026, 2, 11, 9, 0)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1000, method="gift_card",
                                    gift_card_code="GIFT-3")
    def test_unknown_card(self):
        with self.assertRaises(NotFoundError):
            self.svc.gift_card_by_code("NOPE")
    def test_gift_card_method_needs_code(self):
        inv = self.svc.create_invoice(self.client["id"], [dict(
            description="Work", qty=1, unit_price_cents=8000)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1000, method="gift_card")


class InventoryTests(TattooTestCase):
    def test_add_product_initial_movement(self):
        p = self.svc.add_product("INK-RED", "Red Ink", category="ink",
                                 stock_qty=5)
        moves = self.svc.store.all("stock_movements", "product_id=?", (p["id"],))
        self.assertEqual(moves[0]["delta"], 5)
    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_product("AFT-BALM", "Copy")
    def test_jewelry_needs_material(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("JWL-X", "Ring", category="jewelry")
    def test_bad_material_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("JWL-Y", "Ring", category="jewelry",
                                 material="plastic")
    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X-1", "Thing", category="furniture")
    def test_adjust_stock_up(self):
        p = self.svc.adjust_stock(self.balm["id"], 5, "delivery")
        self.assertEqual(p["stock_qty"], 25)
    def test_adjust_stock_down(self):
        p = self.svc.adjust_stock(self.balm["id"], -5, "damage")
        self.assertEqual(p["stock_qty"], 15)
    def test_adjust_below_zero_blocked(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.balm["id"], -999)
    def test_adjust_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(self.balm["id"], 0)
    def test_low_stock_detection(self):
        self.svc.adjust_stock(self.balm["id"], -16)  # 20 -> 4, threshold 5
        skus = [p["sku"] for p in self.svc.low_stock()]
        self.assertIn("AFT-BALM", skus)
    def test_sell_product_paid_invoice(self):
        inv = self.svc.sell_product(self.client["id"], self.balm["id"], qty=2)
        self.assertEqual(inv["status"], "paid")
        self.assertEqual(inv["total_cents"], 3000)
        self.assertEqual(
            self.svc.store.get("products", self.balm["id"])["stock_qty"], 18)


if __name__ == "__main__":
    unittest.main()
