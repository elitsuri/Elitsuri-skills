"""Invoices, payments, VAT, retail stock, equipment loans, payroll."""
import unittest

from helpers import ConflictError, DojoTestCase, ValidationError


class TestInvoices(DojoTestCase):
    def test_create_invoice_totals(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900),
                                                ("Belt", 2, 1200)])
        self.assertEqual(inv["subtotal_cents"], 8300)
        self.assertEqual(inv["total_cents"], 8300)
        self.assertEqual(inv["balance_cents"], 8300)

    def test_invoice_with_vat(self):
        self.svc.set_setting("vat_bps", 1700)
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 10000)])
        self.assertEqual(inv["tax_cents"], 1700)
        self.assertEqual(inv["total_cents"], 11700)

    def test_invoice_dict_lines(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(
            s["id"], [{"description": "Gi", "qty": 1,
                       "unit_price_cents": 5900}])
        self.assertEqual(inv["lines"][0]["description"], "Gi")

    def test_invoice_empty_lines(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.student()["id"], [])

    def test_invoice_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.student()["id"],
                                    [("X", 1, -100)])

    def test_invoice_float_price(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.student()["id"],
                                    [("X", 1, 10.5)])

    def test_pay_full(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        self.svc.record_payment(inv["id"], 5900)
        paid = self.svc.get_invoice(inv["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["balance_cents"], 0)

    def test_pay_partial(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        self.svc.record_payment(inv["id"], 2000)
        partial = self.svc.get_invoice(inv["id"])
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["balance_cents"], 3900)

    def test_overpayment_blocked(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(inv["id"], 5901)

    def test_payment_zero_blocked(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 0)

    def test_payment_bad_method(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 100, method="barter")

    def test_void_invoice(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        voided = self.svc.void_invoice(inv["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["balance_cents"], 0)

    def test_void_paid_invoice_blocked(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        self.svc.record_payment(inv["id"], 100)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(inv["id"])

    def test_pay_void_blocked(self):
        s = self.student(plan=False)
        inv = self.svc.create_invoice(s["id"], [("Gi", 1, 5900)])
        self.svc.void_invoice(inv["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(inv["id"], 100)

    def test_student_balance(self):
        s = self.student()  # pack invoice 32000 open
        self.assertEqual(self.svc.student_balance(s["id"]), 32000)
        inv = self.svc.list_invoices(student_id=s["id"])[0]
        self.svc.record_payment(inv["id"], 32000)
        self.assertEqual(self.svc.student_balance(s["id"]), 0)


class TestRetail(DojoTestCase):
    def setUp(self):
        super().setUp()
        self.gi = self.svc.add_product("GI-160", "Karate Gi 160",
                                       5900, stock=5, category="gi")

    def test_add_product(self):
        self.assertEqual(self.gi["stock"], 5)

    def test_add_product_duplicate_sku(self):
        with self.assertRaises(ConflictError):
            self.svc.add_product("GI-160", "Other Gi", 100)

    def test_add_product_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X-1", "Thing", 100, category="food")

    def test_sell_product_decrements_stock(self):
        s = self.student(plan=False)
        result = self.svc.sell_product(self.gi["id"], qty=2,
                                       student_id=s["id"])
        self.assertEqual(result["product"]["stock"], 3)
        self.assertEqual(result["invoice"]["total_cents"], 11800)

    def test_sell_more_than_stock(self):
        with self.assertRaises(ConflictError):
            self.svc.sell_product(self.gi["id"], qty=6)

    def test_sell_zero_qty(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.gi["id"], qty=0)

    def test_restock(self):
        updated = self.svc.restock(self.gi["id"], 10)
        self.assertEqual(updated["stock"], 15)

    def test_low_stock_list(self):
        self.svc.sell_product(self.gi["id"], qty=4)
        low = self.svc.list_products(low_stock=2)
        self.assertEqual([p["sku"] for p in low], ["GI-160"])


class TestEquipmentLoans(DojoTestCase):
    def setUp(self):
        super().setUp()
        self.loaner = self.svc.add_equipment("Loaner Gi #1", "gi",
                                             deposit_cents=3000)

    def test_loan_and_return_full_deposit(self):
        s = self.student()
        loan = self.svc.loan_equipment(self.loaner["id"], s["id"],
                                       due_on="2026-02-10")
        self.assertEqual(loan["deposit_cents"], 3000)
        self.assertEqual(self.svc.list_equipment(
            status="on_loan")[0]["id"], self.loaner["id"])
        returned = self.svc.return_equipment(loan["id"],
                                             returned_on="2026-02-09")
        self.assertEqual(returned["deposit_returned_cents"], 3000)
        self.assertIsNone(returned["withheld_invoice_id"])
        self.assertEqual(len(self.svc.list_equipment(
            status="available")), 1)

    def test_loan_unavailable_blocked(self):
        s = self.student()
        self.svc.loan_equipment(self.loaner["id"], s["id"])
        with self.assertRaises(ConflictError):
            self.svc.loan_equipment(self.loaner["id"],
                                    self.student()["id"])

    def test_return_with_damage_withholds(self):
        s = self.student()
        loan = self.svc.loan_equipment(self.loaner["id"], s["id"])
        returned = self.svc.return_equipment(
            loan["id"], deposit_returned_cents=1000,
            condition_notes="Torn sleeve")
        # Withheld deposit is deducted from cash already held, not
        # invoiced a second time.
        self.assertEqual(returned["withheld_cents"], 2000)
        self.assertIsNone(returned["withheld_invoice_id"])
        self.assertEqual(self.svc.student_balance(s["id"]), 32000)

    def test_return_more_than_deposit_blocked(self):
        s = self.student()
        loan = self.svc.loan_equipment(self.loaner["id"], s["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_equipment(loan["id"],
                                      deposit_returned_cents=3001)

    def test_return_twice_blocked(self):
        s = self.student()
        loan = self.svc.loan_equipment(self.loaner["id"], s["id"])
        self.svc.return_equipment(loan["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_equipment(loan["id"])

    def test_loan_due_before_loaned(self):
        with self.assertRaises(ValidationError):
            self.svc.loan_equipment(self.loaner["id"],
                                    self.student()["id"],
                                    loaned_on="2026-02-10",
                                    due_on="2026-02-01")


class TestPayroll(DojoTestCase):
    def test_payroll_fee_and_share(self):
        sess = self.session()  # karate 2000c, Akira fee 6000, 10% share
        for _ in range(5):
            self.svc.book(sess["id"], self.student()["id"])
        payroll = self.svc.instructor_payroll(
            self.akira["id"], "2026-02-01", "2026-02-28",
            as_of="2026-02-28T23:59:00")
        self.assertEqual(payroll["sessions_taught"], 1)
        self.assertEqual(payroll["fees_cents"], 6000)
        self.assertEqual(payroll["attributed_revenue_cents"], 10000)
        self.assertEqual(payroll["revenue_share_cents"], 1000)
        self.assertEqual(payroll["total_pay_cents"], 7000)

    def test_payroll_excludes_cancelled(self):
        sess = self.session()
        self.svc.cancel_session(sess["id"])
        payroll = self.svc.instructor_payroll(
            self.akira["id"], "2026-02-01", "2026-02-28")
        self.assertEqual(payroll["sessions_taught"], 0)
        self.assertEqual(payroll["total_pay_cents"], 0)

    def test_payroll_window_filter(self):
        self.session()
        payroll = self.svc.instructor_payroll(
            self.akira["id"], "2026-03-01", "2026-03-31")
        self.assertEqual(payroll["sessions_taught"], 0)

    def test_payroll_bad_window(self):
        with self.assertRaises(ValidationError):
            self.svc.instructor_payroll(self.akira["id"],
                                        "2026-03-01", "2026-02-01")


if __name__ == "__main__":
    unittest.main()
