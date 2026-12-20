"""POS-lite sales, wholesale invoices, arrears, staff shifts."""

import unittest
from datetime import date, timedelta

from helpers import (
    future,
    make_customer,
    make_product,
    make_service,
    produce,
)

from bakerydesk import reports
from bakerydesk.errors import ConflictError, ValidationError


class SaleTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, price=2000, yield_qty=10)
        produce(self.service, self.product, batches=2)  # 20 units

    def sell(self, qty=3, **kwargs):
        return self.service.create_sale(
            [{"product_id": self.product["id"], "qty": qty}], **kwargs)

    def test_sale_decrements_finished(self):
        sale = self.sell(3)
        self.assertEqual(sale["gross_cents"], 6000)
        self.assertEqual(self.service.finished_qty(self.product["id"]), 17)

    def test_sale_vat_split(self):
        sale = self.sell(1)
        self.assertEqual(sale["net_cents"] + sale["vat_cents"],
                         sale["gross_cents"])

    def test_sale_paid_in_full_by_default(self):
        sale = self.sell(2)
        self.assertEqual(sale["paid_cents"], 4000)
        self.assertEqual(sale["balance_cents"], 0)

    def test_sale_beyond_stock_conflict(self):
        with self.assertRaises(ConflictError):
            self.sell(21)
        self.assertEqual(self.service.finished_qty(self.product["id"]), 20)

    def test_sale_partial_payment_arrears(self):
        customer = make_customer(self.service)
        sale = self.sell(5, customer_id=customer["id"], paid_cents=4000)
        self.assertEqual(sale["balance_cents"], 6000)

    def test_partial_sale_needs_customer(self):
        with self.assertRaises(ValidationError):
            self.sell(5, paid_cents=4000)

    def test_sale_overpaid_conflict(self):
        with self.assertRaises(ConflictError):
            self.sell(1, paid_cents=2001)

    def test_wholesale_discount_on_sale(self):
        customer = make_customer(self.service, kind="wholesale",
                                 tier="gold")
        sale = self.sell(10, customer_id=customer["id"])
        self.assertEqual(sale["subtotal_cents"], 20000)
        self.assertEqual(sale["discount_cents"], 4000)
        self.assertEqual(sale["gross_cents"], 16000)

    def test_line_discount_override(self):
        sale = self.service.create_sale([{
            "product_id": self.product["id"], "qty": 10,
            "discount_percent": 5}])
        self.assertEqual(sale["gross_cents"], 19000)

    def test_multi_line_sale(self):
        other = make_product(self.service, price=1000, yield_qty=10)
        produce(self.service, other, batches=1, days=2)
        sale = self.service.create_sale([
            {"product_id": self.product["id"], "qty": 2},
            {"product_id": other["id"], "qty": 3}])
        self.assertEqual(sale["gross_cents"], 7000)
        self.assertEqual(len(sale["lines"]), 2)

    def test_same_product_twice_aggregates_stock_check(self):
        with self.assertRaises(ConflictError):
            self.service.create_sale([
                {"product_id": self.product["id"], "qty": 15},
                {"product_id": self.product["id"], "qty": 10}])

    def test_empty_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.create_sale([])

    def test_pay_arrears_later(self):
        customer = make_customer(self.service)
        sale = self.sell(5, customer_id=customer["id"], paid_cents=0)
        result = self.service.record_sale_payment(sale["id"], 10000)
        self.assertEqual(result["sale"]["balance_cents"], 0)

    def test_sale_overpay_later_conflict(self):
        customer = make_customer(self.service)
        sale = self.sell(5, customer_id=customer["id"], paid_cents=9000)
        with self.assertRaises(ConflictError):
            self.service.record_sale_payment(sale["id"], 1001)

    def test_void_sale_restores_stock(self):
        customer = make_customer(self.service)
        sale = self.sell(4, customer_id=customer["id"], paid_cents=0)
        voided = self.service.void_sale(sale["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(self.service.finished_qty(self.product["id"]), 20)

    def test_void_paid_sale_blocked_until_refund(self):
        sale = self.sell(2)
        with self.assertRaises(ConflictError):
            self.service.void_sale(sale["id"])
        self.service.record_sale_payment(sale["id"], 4000, kind="refund")
        voided = self.service.void_sale(sale["id"])
        self.assertEqual(voided["status"], "void")

    def test_fefo_allocation_oldest_expiry_first(self):
        # First batch (20) expires before a second, later batch.
        produce(self.service, self.product, batches=1, days=3)
        batches_before = self.service.finished_stock(self.product["id"])
        self.sell(15)
        batches_after = {
            b["id"]: b["qty_remaining"]
            for b in self.service.finished_stock(self.product["id"])}
        first = batches_before[0]
        self.assertEqual(batches_after[first["id"]],
                         first["qty_remaining"] - 15)


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, price=2000, yield_qty=10)
        produce(self.service, self.product, batches=3)  # 30 units
        self.cafe = make_customer(self.service, name="Cafe",
                                  kind="wholesale", tier="silver")

    def invoice(self, qty=10, **kwargs):
        return self.service.create_invoice(
            self.cafe["id"],
            [{"product_id": self.product["id"], "qty": qty}], **kwargs)

    def test_invoice_totals_with_tier_discount(self):
        invoice = self.invoice(10)
        self.assertEqual(invoice["subtotal_cents"], 20000)
        self.assertEqual(invoice["gross_cents"], 17000)
        self.assertEqual(invoice["status"], "open")
        self.assertEqual(invoice["balance_cents"], 17000)

    def test_invoice_decrements_stock(self):
        self.invoice(10)
        self.assertEqual(self.service.finished_qty(self.product["id"]), 20)

    def test_invoice_due_date_default_30_days(self):
        invoice = self.invoice(1, issued_on="2027-01-01")
        self.assertEqual(invoice["due_on"], "2027-01-31")

    def test_invoice_due_before_issue_rejected(self):
        with self.assertRaises(ValidationError):
            self.invoice(1, issued_on="2027-01-10", due_on="2027-01-01")

    def test_invoice_beyond_stock_conflict(self):
        with self.assertRaises(ConflictError):
            self.invoice(31)

    def test_pay_invoice_in_full_marks_paid(self):
        invoice = self.invoice(10)
        result = self.service.record_invoice_payment(
            invoice["id"], invoice["gross_cents"])
        self.assertEqual(result["invoice"]["status"], "paid")
        self.assertEqual(result["invoice"]["balance_cents"], 0)

    def test_partial_payment_stays_open(self):
        invoice = self.invoice(10)
        result = self.service.record_invoice_payment(invoice["id"], 7000)
        self.assertEqual(result["invoice"]["status"], "open")
        self.assertEqual(result["invoice"]["balance_cents"], 10000)

    def test_refund_reopens_paid_invoice(self):
        invoice = self.invoice(10)
        self.service.record_invoice_payment(
            invoice["id"], invoice["gross_cents"])
        result = self.service.record_invoice_payment(
            invoice["id"], 1000, kind="refund")
        self.assertEqual(result["invoice"]["status"], "open")

    def test_invoice_overpay_conflict(self):
        invoice = self.invoice(1)
        with self.assertRaises(ConflictError):
            self.service.record_invoice_payment(
                invoice["id"], invoice["gross_cents"] + 1)

    def test_void_invoice_restores_stock(self):
        invoice = self.invoice(10)
        voided = self.service.void_invoice(invoice["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(self.service.finished_qty(self.product["id"]), 30)

    def test_credit_limit_blocks_invoice(self):
        limited = make_customer(
            self.service, name="Small Cafe", kind="wholesale",
            tier="standard", credit_limit_cents=5000)
        with self.assertRaises(ConflictError):
            self.service.create_invoice(
                limited["id"],
                [{"product_id": self.product["id"], "qty": 10}])

    def test_credit_limit_counts_outstanding(self):
        limited = make_customer(
            self.service, name="Small Cafe", kind="wholesale",
            tier="standard", credit_limit_cents=20000)
        self.service.create_invoice(
            limited["id"], [{"product_id": self.product["id"], "qty": 5}])
        # First invoice gross 9000; second of 10 = 18000 -> over limit.
        with self.assertRaises(ConflictError):
            self.service.create_invoice(
                limited["id"],
                [{"product_id": self.product["id"], "qty": 10}])


class ArrearsTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, price=2000, yield_qty=10)
        produce(self.service, self.product, batches=3)
        self.cafe = make_customer(self.service, name="Cafe",
                                  kind="wholesale", tier="standard")

    def test_arrears_aging_buckets(self):
        today = date.today()
        self.service.create_invoice(
            self.cafe["id"], [{"product_id": self.product["id"], "qty": 5}],
            issued_on=today - timedelta(days=45),
            due_on=today - timedelta(days=15))
        aging = reports.arrears_aging(self.service, on_date=today)
        self.assertEqual(aging["count"], 1)
        bucket = [b for b in aging["buckets"] if b["bucket"] == "1_30"][0]
        self.assertEqual(bucket["balance_cents"], 9000)
        self.assertEqual(aging["total_cents"], 9000)

    def test_paid_invoice_not_in_arrears(self):
        invoice = self.service.create_invoice(
            self.cafe["id"], [{"product_id": self.product["id"], "qty": 5}])
        self.service.record_invoice_payment(
            invoice["id"], invoice["gross_cents"])
        self.assertEqual(reports.arrears(self.service), [])

    def test_unpaid_sale_in_arrears(self):
        self.service.create_sale(
            [{"product_id": self.product["id"], "qty": 2}],
            customer_id=self.cafe["id"], paid_cents=0,
            sold_on=date.today() - timedelta(days=70))
        rows = reports.arrears(self.service)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "sale")
        self.assertEqual(rows[0]["bucket"], "61_90")


class StaffShiftTests(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.baker = self.service.add_staff(
            "Head Baker", role="head_baker", hourly_rate_cents=6500)

    def test_add_staff(self):
        self.assertEqual(self.baker["role"], "head_baker")

    def test_duplicate_staff_phone(self):
        self.service.add_staff("A", phone="050-1111111")
        with self.assertRaises(ConflictError):
            self.service.add_staff("B", phone="0501111111")

    def test_assign_shift_cost(self):
        start = future(1, hour=4)
        shift = self.service.assign_shift(
            self.baker["id"], start, start + timedelta(hours=8))
        self.assertEqual(shift["cost_cents"], 8 * 6500)
        self.assertEqual(shift["minutes"], 480)

    def test_overlapping_shift_conflict(self):
        start = future(1, hour=4)
        self.service.assign_shift(self.baker["id"], start,
                                  start + timedelta(hours=8))
        with self.assertRaises(ConflictError):
            self.service.assign_shift(
                self.baker["id"], start + timedelta(hours=4),
                start + timedelta(hours=10))

    def test_back_to_back_shifts_ok(self):
        start = future(1, hour=4)
        self.service.assign_shift(self.baker["id"], start,
                                  start + timedelta(hours=4))
        shift = self.service.assign_shift(
            self.baker["id"], start + timedelta(hours=4),
            start + timedelta(hours=8))
        self.assertEqual(shift["status"], "assigned")

    def test_different_staff_same_time_ok(self):
        other = self.service.add_staff("Assistant", role="assistant")
        start = future(1, hour=4)
        self.service.assign_shift(self.baker["id"], start,
                                  start + timedelta(hours=8))
        shift = self.service.assign_shift(
            other["id"], start, start + timedelta(hours=8))
        self.assertEqual(shift["staff_name"], "Assistant")

    def test_cancelled_shift_frees_slot(self):
        start = future(1, hour=4)
        shift = self.service.assign_shift(
            self.baker["id"], start, start + timedelta(hours=8))
        self.service.update_shift_status(shift["id"], "cancelled")
        again = self.service.assign_shift(
            self.baker["id"], start, start + timedelta(hours=8))
        self.assertEqual(again["status"], "assigned")

    def test_shift_over_24h_rejected(self):
        start = future(1, hour=4)
        with self.assertRaises(ValidationError):
            self.service.assign_shift(
                self.baker["id"], start, start + timedelta(hours=25))

    def test_shift_end_before_start(self):
        start = future(1, hour=4)
        with self.assertRaises(ValidationError):
            self.service.assign_shift(self.baker["id"], start, start)

    def test_staff_hours_report(self):
        start = future(1, hour=4)
        self.service.assign_shift(self.baker["id"], start,
                                  start + timedelta(hours=8))
        rows = reports.staff_hours(self.service)
        self.assertEqual(rows[0]["minutes"], 480)
        self.assertEqual(rows[0]["cost_cents"], 52000)


if __name__ == "__main__":
    unittest.main()
