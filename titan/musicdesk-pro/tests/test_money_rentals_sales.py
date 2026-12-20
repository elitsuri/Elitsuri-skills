"""Payments, invoices, balances, rentals, accessory sales, practice."""
import unittest

from helpers import (future_date, make_enrolled, make_service,
                     make_student, past_date)

from musicdesk.errors import ConflictError, ValidationError


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.ctx = make_enrolled(self.svc, price_cents=150000)

    def test_partial_then_full_payment(self):
        self.svc.record_payment(50000,
                                enrollment_id=self.ctx["enrollment"]["id"])
        enrollment = self.svc.get_enrollment(
            self.ctx["enrollment"]["id"])
        self.assertEqual(enrollment["paid_cents"], 50000)
        self.assertEqual(enrollment["balance_cents"], 100000)
        self.svc.record_payment(100000,
                                enrollment_id=self.ctx["enrollment"]["id"])
        invoice = self.svc.get_invoice(
            self.ctx["enrollment"]["invoice_id"])
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["balance_cents"], 0)

    def test_overpayment_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.record_payment(
                150001, enrollment_id=self.ctx["enrollment"]["id"])

    def test_zero_and_negative_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                0, enrollment_id=self.ctx["enrollment"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                -100, enrollment_id=self.ctx["enrollment"]["id"])

    def test_payment_needs_target(self):
        with self.assertRaises(ValidationError):
            self.svc.record_payment(1000)

    def test_bad_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                1000, enrollment_id=self.ctx["enrollment"]["id"],
                method="barter")

    def test_pay_by_invoice(self):
        payment = self.svc.record_payment(
            1000, invoice_id=self.ctx["enrollment"]["invoice_id"])
        self.assertEqual(payment["amount_cents"], 1000)
        self.assertEqual(payment["student_id"],
                         self.ctx["student"]["id"])

    def test_refund(self):
        self.svc.record_payment(50000,
                                enrollment_id=self.ctx["enrollment"]["id"])
        refund = self.svc.record_refund(
            self.ctx["enrollment"]["invoice_id"], 20000)
        self.assertEqual(refund["amount_cents"], -20000)
        invoice = self.svc.get_invoice(
            self.ctx["enrollment"]["invoice_id"])
        self.assertEqual(invoice["paid_cents"], 30000)
        self.assertEqual(invoice["status"], "open")

    def test_refund_more_than_paid_rejected(self):
        self.svc.record_payment(10000,
                                enrollment_id=self.ctx["enrollment"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_refund(
                self.ctx["enrollment"]["invoice_id"], 10001)

    def test_manual_invoice(self):
        invoice = self.svc.create_invoice(
            self.ctx["student"]["id"], 30000, kind="fee",
            description="Recital fee",
            due_on=future_date(7).isoformat())
        self.assertEqual(invoice["balance_cents"], 30000)
        self.assertFalse(invoice["overdue"])

    def test_overdue_invoice_detection(self):
        invoice = self.svc.create_invoice(
            self.ctx["student"]["id"], 30000,
            issued_on=past_date(40).isoformat(),
            due_on=past_date(10).isoformat())
        self.assertTrue(self.svc.get_invoice(invoice["id"])["overdue"])
        # The enrollment invoice (due yesterday) is overdue too.
        overdue_ids = [i["id"] for i in self.svc.overdue_invoices()]
        self.assertIn(invoice["id"], overdue_ids)
        self.assertEqual(len(overdue_ids), 2)

    def test_void_unpaid_invoice(self):
        invoice = self.svc.create_invoice(self.ctx["student"]["id"],
                                          30000)
        voided = self.svc.void_invoice(invoice["id"], "mistake")
        self.assertEqual(voided["status"], "void")
        with self.assertRaises(ConflictError):
            self.svc.record_payment(1000, invoice_id=invoice["id"])

    def test_void_paid_invoice_rejected(self):
        invoice = self.svc.create_invoice(self.ctx["student"]["id"],
                                          30000)
        self.svc.record_payment(1000, invoice_id=invoice["id"])
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(invoice["id"])

    def test_student_balance(self):
        balance = self.svc.student_balance(self.ctx["student"]["id"])
        self.assertEqual(balance["balance_cents"], 150000)
        self.assertEqual(balance["open_invoices"], 1)

    def test_outstanding_balances_sorted(self):
        other = make_student(self.svc)
        self.svc.create_invoice(other["id"], 500000)
        rows = self.svc.outstanding_balances()
        self.assertEqual(rows[0]["student_id"], other["id"])
        self.assertEqual(len(rows), 2)

    def test_list_payments_filters(self):
        self.svc.record_payment(10000,
                                enrollment_id=self.ctx["enrollment"]["id"],
                                paid_on=past_date(5).isoformat())
        self.svc.record_payment(10000,
                                enrollment_id=self.ctx["enrollment"]["id"])
        self.assertEqual(len(self.svc.list_payments(
            student_id=self.ctx["student"]["id"])), 2)
        self.assertEqual(len(self.svc.list_payments(
            start=past_date(2))), 1)


class RentalTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.student = make_student(self.svc, instrument="violin")
        self.item = self.svc.add_rental_instrument(
            "Violin 3/4 #1", instrument="violin", serial="VN-1",
            deposit_cents=30000, rent_cents=8000)

    def test_add_instrument(self):
        self.assertEqual(self.item["status"], "available")

    def test_duplicate_serial_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_rental_instrument(
                "Violin #2", instrument="violin", serial="VN-1")

    def test_negative_deposit_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_rental_instrument(
                "Cello", instrument="cello", deposit_cents=-1)

    def test_rent_creates_invoice(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=38000)
        self.assertEqual(rental["status"], "active")
        invoice = self.svc.get_invoice(rental["invoice_id"])
        self.assertEqual(invoice["total_cents"], 38000)
        self.assertEqual(invoice["status"], "paid")
        item = self.svc.get_rental_instrument(self.item["id"])
        self.assertEqual(item["status"], "rented")

    def test_double_rent_prevented(self):
        self.svc.rent_instrument(self.item["id"], self.student["id"])
        other = make_student(self.svc, instrument="violin")
        with self.assertRaises(ConflictError):
            self.svc.rent_instrument(self.item["id"], other["id"])

    def test_rent_maintenance_instrument_rejected(self):
        self.svc.set_rental_instrument_status(self.item["id"],
                                              "maintenance")
        with self.assertRaises(ConflictError):
            self.svc.rent_instrument(self.item["id"],
                                     self.student["id"])

    def test_rent_overpay_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.rent_instrument(self.item["id"],
                                     self.student["id"],
                                     paid_cents=999999)

    def test_return_on_time_full_deposit(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=38000,
            rented_on=past_date(20).isoformat(),
            due_on=future_date(10).isoformat())
        returned = self.svc.return_instrument(rental["id"])
        self.assertEqual(returned["status"], "returned")
        self.assertEqual(returned["deposit_refund_cents"], 30000)
        self.assertEqual(returned["late_fee_cents"], 0)
        item = self.svc.get_rental_instrument(self.item["id"])
        self.assertEqual(item["status"], "available")

    def test_return_late_fee_from_deposit(self):
        self.svc.set_setting("rental_late_fee_cents_per_day", "500")
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=38000,
            rented_on=past_date(40).isoformat(),
            due_on=past_date(10).isoformat())
        returned = self.svc.return_instrument(rental["id"])
        self.assertEqual(returned["late_fee_cents"], 5000)
        self.assertEqual(returned["deposit_refund_cents"], 25000)

    def test_return_damage_beyond_deposit_invoices_excess(self):
        rental = self.svc.rent_instrument(
            self.item["id"], self.student["id"], paid_cents=38000,
            rented_on=past_date(5).isoformat(),
            due_on=future_date(5).isoformat())
        returned = self.svc.return_instrument(
            rental["id"], damage_fee_cents=45000)
        self.assertEqual(returned["deposit_refund_cents"], 0)
        self.assertIsNotNone(returned["fee_invoice_id"])
        invoice = self.svc.get_invoice(returned["fee_invoice_id"])
        self.assertEqual(invoice["total_cents"], 15000)

    def test_return_twice_rejected(self):
        rental = self.svc.rent_instrument(self.item["id"],
                                          self.student["id"])
        self.svc.return_instrument(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_instrument(rental["id"])

    def test_overdue_rentals_list(self):
        self.svc.rent_instrument(
            self.item["id"], self.student["id"],
            rented_on=past_date(40).isoformat(),
            due_on=past_date(1).isoformat())
        overdue = self.svc.overdue_rentals()
        self.assertEqual(len(overdue), 1)
        self.assertTrue(overdue[0]["overdue"])


class SalesTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.student = make_student(self.svc, instrument="guitar")
        self.strings = self.svc.add_product(
            "Guitar strings", sku="STR", price_cents=4500,
            stock_qty=10, low_stock_qty=3)
        self.pick = self.svc.add_product(
            "Pick", sku="PCK", price_cents=500, stock_qty=50)

    def test_sell_decrements_stock(self):
        sale = self.svc.sell_accessories(
            [(self.strings["id"], 2), (self.pick["id"], 3)],
            student_id=self.student["id"])
        self.assertEqual(sale["total_cents"], 2 * 4500 + 3 * 500)
        self.assertEqual(
            self.svc.get_product(self.strings["id"])["stock_qty"], 8)
        invoice = self.svc.get_invoice(sale["invoice_id"])
        self.assertEqual(invoice["status"], "paid")

    def test_sell_more_than_stock_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.sell_accessories([(self.strings["id"], 11)])
        self.assertEqual(
            self.svc.get_product(self.strings["id"])["stock_qty"], 10)

    def test_sell_partial_payment_leaves_balance(self):
        sale = self.svc.sell_accessories(
            [(self.strings["id"], 1)], student_id=self.student["id"],
            paid_cents=2000)
        invoice = self.svc.get_invoice(sale["invoice_id"])
        self.assertEqual(invoice["balance_cents"], 2500)

    def test_unpaid_sale_needs_student(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_accessories([(self.strings["id"], 1)],
                                      paid_cents=0)

    def test_sell_empty_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_accessories([])

    def test_sell_duplicate_product_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_accessories(
                [(self.strings["id"], 1), (self.strings["id"], 1)])

    def test_adjust_stock(self):
        updated = self.svc.adjust_stock(self.strings["id"], 5,
                                        reason="delivery")
        self.assertEqual(updated["stock_qty"], 15)

    def test_adjust_stock_below_zero_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.strings["id"], -11)

    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_product("Other strings", sku="STR")

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("Bad", price_cents=-1)

    def test_low_stock_list(self):
        self.svc.adjust_stock(self.strings["id"], -8)
        low = self.svc.list_products(low_stock_only=True)
        self.assertEqual([p["id"] for p in low], [self.strings["id"]])

    def test_inactive_product_cannot_sell(self):
        self.svc.update_product(self.pick["id"], active=False)
        with self.assertRaises(ConflictError):
            self.svc.sell_accessories([(self.pick["id"], 1)])


class PracticeTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.student = make_student(self.svc)

    def test_log_practice(self):
        entry = self.svc.log_practice(self.student["id"], 30)
        self.assertEqual(entry["minutes"], 30)
        self.assertEqual(entry["instrument"], "piano")

    def test_duplicate_day_rejected(self):
        self.svc.log_practice(self.student["id"], 30)
        with self.assertRaises(ConflictError):
            self.svc.log_practice(self.student["id"], 20)

    def test_update_practice(self):
        entry = self.svc.log_practice(self.student["id"], 30)
        updated = self.svc.update_practice(entry["id"], minutes=45)
        self.assertEqual(updated["minutes"], 45)

    def test_future_practice_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_practice(
                self.student["id"], 30,
                practiced_on=future_date(1).isoformat())

    def test_absurd_minutes_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_practice(self.student["id"], 2000)
        with self.assertRaises(ValidationError):
            self.svc.log_practice(self.student["id"], 0)

    def test_delete_practice(self):
        entry = self.svc.log_practice(self.student["id"], 30)
        self.svc.delete_practice(entry["id"])
        self.assertEqual(self.svc.list_practice(
            student_id=self.student["id"]), [])


if __name__ == "__main__":
    unittest.main()
