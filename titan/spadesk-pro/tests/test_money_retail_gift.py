"""Invoices, VAT, payments, refunds, retail, gift cards, payroll."""
import unittest
from datetime import datetime, timedelta

from helpers import NOW, SpaTestCase
from spadesk.errors import ConflictError, NotFoundError, ValidationError


class InvoiceTests(SpaTestCase):
    def invoice(self, net=10000, **kwargs):
        return self.svc.create_invoice(
            kwargs.pop("client_id", None),
            [{"description": "Thing", "qty": 1,
              "unit_net_cents": net}], **kwargs)
    def test_vat_added_on_top(self):
        self.svc.set_settings({"tax_rate_bps": 1700})
        invoice = self.invoice(10000)
        self.assertEqual(invoice["tax_cents"], 1700)
        self.assertEqual(invoice["total_cents"], 11700)
        self.assertEqual(invoice["status"], "open")
    def test_vat_round_half_up(self):
        self.svc.set_settings({"tax_rate_bps": 1700})
        self.assertEqual(self.invoice(1050)["tax_cents"], 179)
    def test_zero_invoice_is_paid(self):
        self.assertEqual(self.invoice(0)["status"], "paid")
    def test_multi_line_qty(self):
        invoice = self.svc.create_invoice(None, [
            ("A", 2, 1000), ("B", 3, 500)])
        self.assertEqual(invoice["net_cents"], 3500)
        self.assertEqual(len(invoice["lines"]), 2)
    def test_empty_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(None, [])
    def test_bad_kind(self):
        with self.assertRaises(ValidationError):
            self.invoice(kind="lottery")
    def test_due_date_default_14_days(self):
        self.assertEqual(self.invoice()["due_on"], "2026-02-16")
    def test_partial_then_full_payment(self):
        invoice = self.invoice(10000)
        payment = self.svc.pay_invoice(invoice["id"],
                                       amount_cents=4000)
        self.assertEqual(payment["invoice"]["status"], "partial")
        self.assertEqual(payment["invoice"]["balance_cents"], 6000)
        payment = self.svc.pay_invoice(invoice["id"])
        self.assertEqual(payment["invoice"]["status"], "paid")
        self.assertEqual(payment["invoice"]["balance_cents"], 0)
    def test_overpayment_rejected(self):
        invoice = self.invoice(10000)
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(invoice["id"], amount_cents=10001)
    def test_pay_paid_invoice_rejected(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(invoice["id"], amount_cents=1)
    def test_pay_zero_rejected(self):
        invoice = self.invoice(10000)
        with self.assertRaises(ValidationError):
            self.svc.pay_invoice(invoice["id"], amount_cents=0)
    def test_bad_method(self):
        invoice = self.invoice(10000)
        with self.assertRaises(ValidationError):
            self.svc.pay_invoice(invoice["id"], method="barter")
    def test_refund_partial(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"])
        refund = self.svc.refund_invoice(invoice["id"],
                                         amount_cents=3000)
        self.assertEqual(refund["invoice"]["status"], "partial")
        self.assertEqual(refund["invoice"]["paid_cents"], 7000)
    def test_refund_capped_at_paid(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"], amount_cents=4000)
        with self.assertRaises(ConflictError):
            self.svc.refund_invoice(invoice["id"], amount_cents=4001)
    def test_refund_unpaid_rejected(self):
        invoice = self.invoice(10000)
        with self.assertRaises(ConflictError):
            self.svc.refund_invoice(invoice["id"], amount_cents=1)
    def test_refund_all_reopens(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"])
        refund = self.svc.refund_invoice(invoice["id"])
        self.assertEqual(refund["invoice"]["status"], "open")
    def test_void_unpaid(self):
        invoice = self.invoice(10000)
        voided = self.svc.void_invoice(invoice["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["balance_cents"], 0)
    def test_void_paid_rejected(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"], amount_cents=100)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(invoice["id"])
    def test_pay_void_rejected(self):
        invoice = self.invoice(10000)
        self.svc.void_invoice(invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(invoice["id"])
    def test_write_off(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"], amount_cents=2500)
        written = self.svc.write_off_invoice(invoice["id"])
        self.assertEqual(written["status"], "written_off")
        self.assertEqual(written["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(invoice["id"])
    def test_write_off_paid_rejected(self):
        invoice = self.invoice(10000)
        self.svc.pay_invoice(invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.write_off_invoice(invoice["id"])
    def test_list_filters(self):
        client = self.client()
        self.invoice(client_id=client["id"], kind="retail")
        self.invoice()
        self.assertEqual(len(self.svc.list_invoices(
            client_id=client["id"])), 1)
        self.assertEqual(len(self.svc.list_invoices(
            kind="retail")), 1)
        self.assertEqual(len(self.svc.list_invoices(
            status="open")), 2)


class GiftCardTests(SpaTestCase):
    def test_issue_creates_no_invoice(self):
        before = len(self.svc.list_invoices())
        card = self.svc.issue_gift_card(10000, code="G1")
        self.assertEqual(card["balance_cents"], 10000)
        self.assertEqual(len(self.svc.list_invoices()), before)
    def test_issue_auto_code(self):
        card = self.svc.issue_gift_card(5000)
        self.assertTrue(card["code"].startswith("SPA-"))
    def test_issue_duplicate_code(self):
        self.svc.issue_gift_card(5000, code="G1")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(5000, code="G1")
    def test_issue_nonpositive(self):
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card(0)
    def test_issue_past_expiry(self):
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card(5000, expires_on="2020-01-01")
    def test_redeem_partial_and_deplete(self):
        self.svc.issue_gift_card(10000, code="G1")
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        self.svc.pay_invoice(invoice["id"], method="gift_card",
                             gift_card_code="G1")
        card = self.svc.get_gift_card(code="G1")
        self.assertEqual(card["balance_cents"], 4000)
        self.assertEqual(card["status"], "active")
        invoice2 = self.svc.create_invoice(
            None, [("Thing", 1, 4000)])
        self.svc.pay_invoice(invoice2["id"], method="gift_card",
                             gift_card_code="G1")
        card = self.svc.get_gift_card(code="G1")
        self.assertEqual(card["balance_cents"], 0)
        self.assertEqual(card["status"], "depleted")
    def test_redeem_insufficient_balance(self):
        self.svc.issue_gift_card(1000, code="G1")
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(invoice["id"], method="gift_card",
                                 gift_card_code="G1")
        # Nothing moved.
        self.assertEqual(
            self.svc.get_gift_card(code="G1")["balance_cents"], 1000)
        self.assertEqual(
            self.svc.get_invoice(invoice["id"])["status"], "open")
    def test_redeem_expired_card(self):
        self.svc.issue_gift_card(10000, code="G1",
                                 expires_on="2026-02-10")
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        with self.assertRaises(ConflictError):
            self.svc.pay_invoice(
                invoice["id"], method="gift_card", gift_card_code="G1",
                now=NOW + timedelta(days=30))
    def test_redeem_unknown_card(self):
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        with self.assertRaises(NotFoundError):
            self.svc.pay_invoice(invoice["id"], method="gift_card",
                                 gift_card_code="NOPE")
    def test_gift_payment_requires_code(self):
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        with self.assertRaises(ValidationError):
            self.svc.pay_invoice(invoice["id"], method="gift_card")
    def test_cash_refund_of_gift_payment_rejected(self):
        self.svc.issue_gift_card(10000, code="G1")
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        self.svc.pay_invoice(invoice["id"], method="gift_card",
                             gift_card_code="G1")
        with self.assertRaises(ConflictError):
            self.svc.refund_invoice(invoice["id"], amount_cents=100,
                                    method="cash")
    def test_gift_refund_restores_card(self):
        self.svc.issue_gift_card(6000, code="G1")
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 6000)])
        self.svc.pay_invoice(invoice["id"], method="gift_card",
                             gift_card_code="G1")
        self.assertEqual(
            self.svc.get_gift_card(code="G1")["status"], "depleted")
        self.svc.refund_invoice(invoice["id"], method="gift_card",
                                gift_card_code="G1")
        card = self.svc.get_gift_card(code="G1")
        self.assertEqual(card["balance_cents"], 6000)
        self.assertEqual(card["status"], "active")
    def test_cancel_card_forfeits_balance(self):
        self.svc.issue_gift_card(10000, code="G1")
        cancelled = self.svc.cancel_gift_card(code="G1")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.cancel_gift_card(code="G1")
    def test_ledger_matches_balance(self):
        self.svc.issue_gift_card(10000, code="G1")
        invoice = self.svc.create_invoice(
            None, [("Thing", 1, 2500)])
        self.svc.pay_invoice(invoice["id"], method="gift_card",
                             gift_card_code="G1")
        card = self.svc.get_gift_card(code="G1")
        self.assertEqual(
            sum(e["delta_cents"] for e in card["ledger"]),
            card["balance_cents"])


class RetailTests(SpaTestCase):
    def setUp(self):
        super().setUp()
        self.oil = self.svc.add_product("OIL", "Argan Oil", 8900,
                                        stock=10,
                                        low_stock_threshold=3)
        self.candle = self.svc.add_product("CANDLE", "Soy Candle",
                                           5900, stock=2,
                                           low_stock_threshold=5)
    def test_sell_decrements_stock_and_invoices(self):
        sale = self.svc.sell_retail([(self.oil["id"], 2)])
        self.assertEqual(sale["invoice"]["net_cents"], 17800)
        self.assertEqual(sale["items"][0]["stock_after"], 8)
    def test_sell_with_immediate_payment(self):
        sale = self.svc.sell_retail([(self.oil["id"], 1)],
                                    pay_method="card")
        self.assertEqual(sale["invoice"]["status"], "paid")
    def test_sell_insufficient_stock_atomic(self):
        with self.assertRaises(ConflictError):
            self.svc.sell_retail([(self.oil["id"], 1),
                                  (self.candle["id"], 5)])
        products = {p["sku"]: p for p in self.svc.list_products()}
        self.assertEqual(products["OIL"]["stock"], 10)
        self.assertEqual(self.svc.list_invoices(kind="retail"), [])
    def test_sell_inactive_product(self):
        self.svc.update_product(self.oil["id"], active=False)
        with self.assertRaises(ConflictError):
            self.svc.sell_retail([(self.oil["id"], 1)])
    def test_sell_duplicate_product_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_retail([(self.oil["id"], 1),
                                  (self.oil["id"], 1)])
    def test_sell_empty_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_retail([])
    def test_sell_with_gift_card(self):
        self.svc.issue_gift_card(20000, code="G1")
        sale = self.svc.sell_retail([(self.oil["id"], 1)],
                                    pay_method="gift_card",
                                    gift_card_code="G1")
        self.assertEqual(sale["invoice"]["status"], "paid")
        self.assertEqual(
            self.svc.get_gift_card(code="G1")["balance_cents"],
            20000 - 8900)
    def test_sell_gift_card_insufficient_rolls_back_stock(self):
        self.svc.issue_gift_card(100, code="G1")
        with self.assertRaises(ConflictError):
            self.svc.sell_retail([(self.oil["id"], 1)],
                                 pay_method="gift_card",
                                 gift_card_code="G1")
        products = {p["sku"]: p for p in self.svc.list_products()}
        self.assertEqual(products["OIL"]["stock"], 10)
    def test_low_stock_listing(self):
        low = self.svc.list_products(low_stock_only=True)
        self.assertEqual([p["sku"] for p in low], ["CANDLE"])


class PayrollTests(SpaTestCase):
    def complete(self, appt):
        start = datetime.fromisoformat(appt["starts_at"])
        self.svc.check_in(appt["id"],
                          now=start - timedelta(minutes=30))
        self.svc.complete_appointment(
            appt["id"], now=start + timedelta(minutes=70))
    def test_payroll_fee_plus_share(self):
        appt = self.book()  # Maya: fee 9000, 10% of 28000 = 2800
        self.complete(appt)
        payroll = self.reports.payroll(
            from_dt="2026-02-01T00:00:00", to_dt="2026-03-01T00:00:00")
        self.assertEqual(payroll["total_cents"], 11800)
        entry = payroll["therapists"][0]
        self.assertEqual(entry["treatments"], 1)
        self.assertEqual(entry["fees_cents"], 9000)
        self.assertEqual(entry["share_cents"], 2800)
    def test_payroll_only_completed(self):
        self.book()  # stays booked
        payroll = self.reports.payroll(
            from_dt="2026-02-01T00:00:00", to_dt="2026-03-01T00:00:00")
        self.assertEqual(payroll["total_cents"], 0)
    def test_payroll_couples_split(self):
        appt = self.book(service=self.couples, room=self.couples_room,
                         therapist=self.adam,
                         therapist2_id=self.sara["id"])
        self.complete(appt)
        payroll = self.reports.payroll(
            from_dt="2026-02-01T00:00:00", to_dt="2026-03-01T00:00:00")
        by_name = {e["name"]: e for e in payroll["therapists"]}
        # Price 52000 split: 26000 each. Adam 8% = 2080, fee 8500.
        self.assertEqual(by_name["Adam Rosen"]["total_cents"],
                         8500 + 2080)
        # Sara 10% = 2600, fee 8000.
        self.assertEqual(by_name["Sara Azulay"]["total_cents"],
                         8000 + 2600)
    def test_payroll_period_filter(self):
        appt = self.book()
        self.complete(appt)
        payroll = self.reports.payroll(
            from_dt="2026-03-01T00:00:00", to_dt="2026-04-01T00:00:00")
        self.assertEqual(payroll["total_cents"], 0)


if __name__ == "__main__":
    unittest.main()
