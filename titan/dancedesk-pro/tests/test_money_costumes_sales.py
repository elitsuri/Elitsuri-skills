import unittest

from helpers import DanceTestCase
from dancedesk.errors import ConflictError, ValidationError


class InvoicePaymentTests(DanceTestCase):
    def _invoice(self, amount=10000):
        student = self.student()
        return student, self.svc.create_invoice(
            student["id"], amount, kind="fee",
            description="Test fee", issued_on="2026-02-01",
            due_on="2026-02-15")

    def test_partial_payment(self):
        _, invoice = self._invoice()
        payment = self.svc.record_payment(invoice["id"], 4000)
        self.assertEqual(payment["invoice"]["balance_cents"], 6000)
        self.assertEqual(payment["invoice"]["status"], "open")

    def test_full_payment_marks_paid(self):
        _, invoice = self._invoice()
        payment = self.svc.record_payment(invoice["id"], 10000)
        self.assertEqual(payment["invoice"]["status"], "paid")

    def test_overpayment_rejected(self):
        _, invoice = self._invoice()
        with self.assertRaises(ConflictError):
            self.svc.record_payment(invoice["id"], 10001)

    def test_pay_paid_invoice_rejected(self):
        _, invoice = self._invoice()
        self.svc.record_payment(invoice["id"], 10000)
        with self.assertRaises(ConflictError):
            self.svc.record_payment(invoice["id"], 1)

    def test_refund_reopens_invoice(self):
        _, invoice = self._invoice()
        self.svc.record_payment(invoice["id"], 10000)
        refund = self.svc.refund_payment(invoice["id"], 3000)
        self.assertEqual(refund["invoice"]["status"], "open")
        self.assertEqual(refund["invoice"]["balance_cents"], 3000)

    def test_refund_more_than_paid_rejected(self):
        _, invoice = self._invoice()
        self.svc.record_payment(invoice["id"], 4000)
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(invoice["id"], 4001)

    def test_void_unpaid_invoice(self):
        _, invoice = self._invoice()
        voided = self.svc.void_invoice(invoice["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["balance_cents"], 0)

    def test_void_paid_invoice_rejected(self):
        _, invoice = self._invoice()
        self.svc.record_payment(invoice["id"], 100)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(invoice["id"])

    def test_pay_void_invoice_rejected(self):
        _, invoice = self._invoice()
        self.svc.void_invoice(invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(invoice["id"], 100)

    def test_invoice_due_before_issued_rejected(self):
        student = self.student()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(student["id"], 100,
                                    issued_on="2026-02-10",
                                    due_on="2026-02-01")

    def test_student_balance(self):
        student, e = self.enrolled_student()
        balance = self.svc.student_balance(student["id"])
        self.assertEqual(balance["outstanding_cents"], 32000)
        self.svc.record_payment(e["invoice_id"], 32000)
        balance = self.svc.student_balance(student["id"])
        self.assertEqual(balance["outstanding_cents"], 0)


class CostumeTests(DanceTestCase):
    def _costume(self, **kwargs):
        kwargs.setdefault("quantity", 3)
        kwargs.setdefault("deposit_cents", 15000)
        kwargs.setdefault("rental_cents", 6000)
        return self.svc.add_costume("Swan tutu", size="M", **kwargs)

    def test_loan_creates_rental_invoice_deposit_separate(self):
        student = self.student()
        costume = self._costume()
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        self.assertEqual(loan["deposit_cents"], 15000)
        invoice = self.svc.get_invoice(loan["rental_invoice_id"])
        self.assertEqual(invoice["amount_cents"], 6000)
        self.assertEqual(invoice["kind"], "costume_rental")

    def test_loan_reduces_availability(self):
        student = self.student()
        costume = self._costume()
        self.svc.loan_costume(costume["id"], student["id"],
                              "2026-02-10", quantity=2,
                              loaned_on="2026-02-01")
        refreshed = self.svc.get_costume(costume["id"])
        self.assertEqual(refreshed["available_qty"], 1)

    def test_loan_more_than_available_rejected(self):
        student = self.student()
        costume = self._costume()
        with self.assertRaises(ConflictError):
            self.svc.loan_costume(costume["id"], student["id"],
                                  "2026-02-10", quantity=4,
                                  loaned_on="2026-02-01")

    def test_return_on_time_full_deposit_back(self):
        student = self.student()
        costume = self._costume()
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        returned = self.svc.return_costume(loan["id"],
                                           returned_on="2026-02-10")
        self.assertEqual(returned["deposit_refunded_cents"], 15000)
        self.assertEqual(returned["late_fee_cents"], 0)
        self.assertIsNone(returned["fee_invoice_id"])

    def test_return_late_fee_from_deposit(self):
        student = self.student()
        costume = self._costume()
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        returned = self.svc.return_costume(loan["id"],
                                           returned_on="2026-02-13")
        # 3 days x 500 default late fee.
        self.assertEqual(returned["late_fee_cents"], 1500)
        self.assertEqual(returned["deposit_applied_cents"], 1500)
        self.assertEqual(returned["deposit_refunded_cents"], 13500)
        fee_invoice = self.svc.get_invoice(returned["fee_invoice_id"])
        self.assertEqual(fee_invoice["status"], "paid")

    def test_return_damage_beyond_deposit_leaves_balance(self):
        student = self.student()
        costume = self._costume(deposit_cents=1000)
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        returned = self.svc.return_costume(
            loan["id"], returned_on="2026-02-10",
            damage_fee_cents=5000, damage_notes="Torn skirt")
        self.assertEqual(returned["deposit_refunded_cents"], 0)
        fee_invoice = self.svc.get_invoice(returned["fee_invoice_id"])
        self.assertEqual(fee_invoice["balance_cents"], 4000)
        self.assertEqual(fee_invoice["status"], "open")

    def test_return_twice_rejected(self):
        student = self.student()
        costume = self._costume()
        loan = self.svc.loan_costume(costume["id"], student["id"],
                                     "2026-02-10",
                                     loaned_on="2026-02-01")
        self.svc.return_costume(loan["id"], returned_on="2026-02-09")
        with self.assertRaises(ConflictError):
            self.svc.return_costume(loan["id"],
                                    returned_on="2026-02-09")

    def test_overdue_loans_listed(self):
        student = self.student()
        costume = self._costume()
        self.svc.loan_costume(costume["id"], student["id"],
                              "2026-02-10", loaned_on="2026-02-01")
        overdue = self.svc.list_costume_loans(
            overdue_only=True, today="2026-02-15")
        self.assertEqual(len(overdue), 1)
        self.assertEqual(overdue[0]["costume_name"], "Swan tutu")


class RetailTests(DanceTestCase):
    def _product(self, **kwargs):
        kwargs.setdefault("stock_qty", 10)
        kwargs.setdefault("low_stock_qty", 2)
        return self.svc.add_product("SHOE-38", "Ballet shoes 38",
                                    6500, category="shoes", **kwargs)

    def test_sale_decrements_stock_and_invoices(self):
        student = self.student()
        product = self._product()
        sale = self.svc.sell(
            [{"product_id": product["id"], "quantity": 2}],
            student_id=student["id"], sold_on="2026-02-01")
        self.assertEqual(sale["total_cents"], 13000)
        self.assertEqual(
            self.svc.get_product(product["id"])["stock_qty"], 8)
        invoice = self.svc.get_invoice(sale["invoice_id"])
        self.assertEqual(invoice["kind"], "retail")

    def test_sale_insufficient_stock_rejected_atomically(self):
        product = self._product(stock_qty=1)
        other = self.svc.add_product("BAG", "Dance bag", 100,
                                     stock_qty=5)
        with self.assertRaises(ConflictError):
            self.svc.sell([
                {"product_id": other["id"], "quantity": 1},
                {"product_id": product["id"], "quantity": 2}])
        self.assertEqual(self.svc.get_product(other["id"])["stock_qty"],
                         5)

    def test_duplicate_sku_rejected(self):
        self._product()
        with self.assertRaises(ConflictError):
            self.svc.add_product("shoe-38", "Copy", 100)

    def test_low_stock_flag(self):
        product = self._product(stock_qty=2, low_stock_qty=2)
        self.assertTrue(product["low_stock"])
        self.assertEqual(
            len(self.svc.list_products(low_stock_only=True)), 1)

    def test_adjust_stock(self):
        product = self._product()
        updated = self.svc.adjust_stock(product["id"], 5)
        self.assertEqual(updated["stock_qty"], 15)

    def test_adjust_stock_below_zero_rejected(self):
        product = self._product(stock_qty=1)
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(product["id"], -2)

    def test_empty_sale_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sell([])


class PerformanceTests(DanceTestCase):
    def _performance(self, **kwargs):
        kwargs.setdefault("ticket_price_cents", 3500)
        kwargs.setdefault("ticket_capacity", 100)
        return self.svc.add_performance(
            "Spring Recital", "2026-06-20T19:00",
            venue="Community Theatre", **kwargs)

    def test_assign_cast(self):
        performance = self._performance()
        student = self.student()
        cast = self.svc.assign_cast(performance["id"], student["id"],
                                    role="Lead Swan", piece="Finale")
        self.assertEqual(cast["role"], "Lead Swan")

    def test_duplicate_cast_same_piece_rejected(self):
        performance = self._performance()
        student = self.student()
        self.svc.assign_cast(performance["id"], student["id"],
                             piece="Finale")
        with self.assertRaises(ConflictError):
            self.svc.assign_cast(performance["id"], student["id"],
                                 piece="Finale")

    def test_same_student_two_pieces_ok(self):
        performance = self._performance()
        student = self.student()
        self.svc.assign_cast(performance["id"], student["id"],
                             piece="Opening")
        second = self.svc.assign_cast(performance["id"], student["id"],
                                      piece="Finale")
        self.assertEqual(second["piece"], "Finale")

    def test_assign_costume_to_cast(self):
        performance = self._performance()
        student = self.student()
        cast = self.svc.assign_cast(performance["id"], student["id"],
                                    piece="Finale")
        costume = self.svc.add_costume("Swan tutu", size="M",
                                       quantity=5)
        assignment = self.svc.assign_costume(cast["id"], costume["id"])
        self.assertEqual(assignment["size"], "M")
        listed = self.svc.list_cast(performance["id"])
        self.assertEqual(listed[0]["costumes"][0]["costume_name"],
                         "Swan tutu")

    def test_sell_tickets(self):
        performance = self._performance()
        sale = self.svc.sell_tickets(performance["id"], 4,
                                     buyer_name="Family")
        self.assertEqual(sale["total_cents"], 14000)
        refreshed = self.svc.get_performance(performance["id"])
        self.assertEqual(refreshed["tickets_remaining"], 96)

    def test_oversell_tickets_rejected(self):
        performance = self._performance(ticket_capacity=3)
        with self.assertRaises(ConflictError):
            self.svc.sell_tickets(performance["id"], 4)

    def test_cancel_unpaid_ticket_sale_releases_seats(self):
        performance = self._performance(ticket_capacity=3)
        sale = self.svc.sell_tickets(performance["id"], 3)
        self.svc.cancel_ticket_sale(sale["id"])
        refreshed = self.svc.get_performance(performance["id"])
        self.assertEqual(refreshed["tickets_remaining"], 3)

    def test_cancel_paid_tickets_needs_refund_flag(self):
        performance = self._performance()
        sale = self.svc.sell_tickets(performance["id"], 2)
        self.svc.record_payment(sale["invoice_id"], 7000)
        with self.assertRaises(ConflictError):
            self.svc.cancel_ticket_sale(sale["id"])
        refunded = self.svc.cancel_ticket_sale(sale["id"], refund=True)
        self.assertEqual(refunded["status"], "refunded")
        invoice = self.svc.get_invoice(sale["invoice_id"])
        self.assertEqual(invoice["paid_cents"], 0)

    def test_cancelled_performance_rejects_cast_and_tickets(self):
        performance = self._performance()
        self.svc.set_performance_status(performance["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.sell_tickets(performance["id"], 1)
        with self.assertRaises(ConflictError):
            self.svc.assign_cast(performance["id"],
                                 self.student()["id"])


if __name__ == "__main__":
    unittest.main()
