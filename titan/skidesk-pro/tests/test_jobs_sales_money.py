import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from skidesk import ConflictError, NotFoundError, ValidationError


class JobTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.tech, self.senior = seed_staff(self.s)
        self.wax, self.gloves, self.goggles = seed_products(self.s)
        self.s.seed_service_catalog()

    def make_job(self, **kwargs):
        kwargs.setdefault("customer_id", self.customer["id"])
        kwargs.setdefault("customer_equipment", "Customer skis 170")
        kwargs.setdefault("services", [{"code": "FULL-TUNE"}])
        kwargs.setdefault("technician_id", self.tech["id"])
        return self.s.create_job(**kwargs)

    def test_seed_catalog_idempotent(self):
        self.assertEqual(self.s.seed_service_catalog(), [])
        codes = [s["code"] for s in self.s.list_services()]
        for code in ("WAX", "EDGE", "FULL-TUNE", "BIND-MOUNT",
                     "BIND-TEST", "BASE-REPAIR"):
            self.assertIn(code, codes)

    def test_create_job_pricing(self):
        job = self.make_job(parts=[{"sku": "WAX-ALL", "quantity": 2}],
                            rush_fee_cents=1000)
        self.assertEqual(job["ticket_number"], "JOB-000001")
        self.assertEqual(job["services_cents"], 6500)
        self.assertEqual(job["parts_cents"], 3000)
        self.assertEqual(job["total_cents"], 6500 + 3000 + 1000)
        self.assertEqual(self.s.get_product(self.wax["id"])["stock"],
                         28)

    def test_create_job_validation(self):
        bad = [
            lambda: self.s.create_job(services=[{"code": "WAX"}]),
            lambda: self.make_job(services=[]),
            lambda: self.make_job(services=[{"code": "NOPE"}]),
            lambda: self.make_job(parts=[{"sku": "NOPE"}]),
            lambda: self.make_job(
                parts=[{"sku": "WAX-ALL", "quantity": 999}]),
            lambda: self.make_job(promised_on="2020-01-01"),
            lambda: self.make_job(rush_fee_cents=-1),
            lambda: self.make_job(technician_id=9999),
        ]
        for fn in bad:
            with self.assertRaises(Exception):
                fn()
        # Nothing consumed by failed jobs.
        self.assertEqual(self.s.get_product(self.wax["id"])["stock"],
                         30)

    def test_fleet_equipment_job_moves_to_maintenance(self):
        equip = seed_equipment(self.s)
        job = self.s.create_job(equipment_id=equip["id"],
                                services=[{"code": "WAX"}],
                                technician_id=self.tech["id"])
        self.assertEqual(self.s.get_equipment(equip["id"])["status"],
                         "maintenance")
        for status in ("in_progress", "quality_check", "ready"):
            self.s.advance_job(job["id"], status)
        self.s.record_payment("job", job["id"], job["total_cents"])
        self.s.advance_job(job["id"], "picked_up")
        self.assertEqual(self.s.get_equipment(equip["id"])["status"],
                         "available")

    def test_rented_equipment_cannot_enter_workshop(self):
        equip = seed_equipment(self.s)
        checked_out_rental(self.s, self.customer["id"], equip["id"])
        with self.assertRaises(ConflictError):
            self.s.create_job(equipment_id=equip["id"],
                              services=[{"code": "WAX"}])

    def test_pipeline_guards(self):
        job = self.make_job()
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "picked_up")
        self.s.advance_job(job["id"], "in_progress")
        self.s.advance_job(job["id"], "quality_check")
        self.s.advance_job(job["id"], "in_progress")  # rework
        self.s.advance_job(job["id"], "quality_check")
        self.s.advance_job(job["id"], "ready")
        with self.assertRaises(ConflictError):  # unpaid
            self.s.advance_job(job["id"], "picked_up")
        self.s.record_payment("job", job["id"], job["total_cents"])
        done = self.s.advance_job(job["id"], "picked_up")
        self.assertEqual(done["status"], "picked_up")
        self.assertIsNotNone(done["picked_up_at"])

    def test_start_requires_technician(self):
        job = self.s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Board", services=[{"code": "WAX"}])
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "in_progress")
        self.s.assign_technician(job["id"], self.tech["id"])
        self.assertEqual(
            self.s.advance_job(job["id"], "in_progress")["status"],
            "in_progress")

    def test_cancel_restocks_parts(self):
        job = self.make_job(parts=[{"sku": "WAX-ALL", "quantity": 3}])
        self.assertEqual(self.s.get_product(self.wax["id"])["stock"],
                         27)
        cancelled = self.s.cancel_job(job["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self.s.get_product(self.wax["id"])["stock"],
                         30)

    def test_cancel_with_payment_blocked(self):
        job = self.make_job()
        self.s.record_payment("job", job["id"], 1000)
        with self.assertRaises(ConflictError):
            self.s.cancel_job(job["id"])

    def test_add_part_recomputes_total(self):
        job = self.make_job()
        updated = self.s.add_job_part(job["id"], sku="WAX-ALL",
                                      quantity=1)
        self.assertEqual(updated["total_cents"], 6500 + 1500)
        self.assertEqual(self.s.get_product(self.wax["id"])["stock"],
                         29)
        with self.assertRaises(ConflictError):
            self.s.add_job_part(job["id"], sku="WAX-ALL",
                                quantity=999)

    def test_overdue_flag(self):
        job = self.make_job(promised_on="2026-12-21")
        self.assertFalse(job["overdue"])
        self.s.clock.advance(days=2)
        self.assertTrue(self.s.get_job(job["id"])["overdue"])
        self.assertEqual(len(self.s.list_jobs(overdue_only=True)), 1)

    def test_labor_logging(self):
        job = self.make_job()
        updated = self.s.log_labor(job["id"], 45)
        self.assertEqual(updated["labor_minutes"], 45)
        with self.assertRaises(ValidationError):
            self.s.log_labor(job["id"], 0)

    def test_job_discount_and_tax(self):
        self.s.set_setting("tax_bps", 1000)
        job = self.make_job(discount_bps=1000,
                            discount_reason="regular")
        # 6500 - 650 = 5850, tax 585
        self.assertEqual(job["total_cents"], 6435)


class SaleTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.wax, self.gloves, self.goggles = seed_products(self.s)

    def test_create_sale_decrements_stock(self):
        sale = self.s.create_sale(
            [{"sku": "GLV-M", "quantity": 2}, {"sku": "WAX-ALL"}],
            customer_id=self.customer["id"])
        self.assertEqual(sale["subtotal_cents"], 2 * 4999 + 1500)
        self.assertEqual(self.s.get_product(self.gloves["id"])
                         ["stock"], 10)

    def test_sale_validation(self):
        bad = [
            lambda: self.s.create_sale([]),
            lambda: self.s.create_sale([{"sku": "NOPE"}]),
            lambda: self.s.create_sale(
                [{"sku": "GOG-1", "quantity": 99}]),
            lambda: self.s.create_sale(
                [{"sku": "GLV-M", "quantity": 0}]),
            lambda: self.s.create_sale(
                [{"sku": "GLV-M", "quantity": -1}]),
        ]
        for fn in bad:
            with self.assertRaises(Exception):
                fn()
        self.assertEqual(self.s.get_product(self.gloves["id"])
                         ["stock"], 12)

    def test_duplicate_lines_aggregate_stock_check(self):
        with self.assertRaises(ConflictError):
            self.s.create_sale([{"sku": "GOG-1", "quantity": 3},
                                {"sku": "GOG-1", "quantity": 2}])

    def test_return_restocks_and_refunds(self):
        sale = self.s.create_sale([{"sku": "GLV-M", "quantity": 2}])
        self.s.record_payment("sale", sale["id"], sale["total_cents"])
        result = self.s.return_sale_items(
            sale["id"], [{"sku": "GLV-M", "quantity": 1}])
        self.assertEqual(result["status"], "partially_returned")
        self.assertEqual(result["refund_cents"], 4999)
        self.assertEqual(self.s.get_product(self.gloves["id"])
                         ["stock"], 11)
        result = self.s.return_sale_items(
            sale["id"], [{"sku": "GLV-M", "quantity": 1}])
        self.assertEqual(result["status"], "returned")
        with self.assertRaises(ConflictError):
            self.s.return_sale_items(sale["id"], [{"sku": "GLV-M"}])

    def test_return_more_than_sold(self):
        sale = self.s.create_sale([{"sku": "GLV-M"}])
        with self.assertRaises(ConflictError):
            self.s.return_sale_items(
                sale["id"], [{"sku": "GLV-M", "quantity": 2}])
        with self.assertRaises(ValidationError):
            self.s.return_sale_items(sale["id"], [{"sku": "WAX-ALL"}])

    def test_sale_discount_tax_return_share(self):
        self.s.set_setting("tax_bps", 1000)
        sale = self.s.create_sale(
            [{"sku": "WAX-ALL", "quantity": 2}],
            discount_cents=300, discount_reason="promo")
        # subtotal 3000 - 300 = 2700 + 270 tax = 2970
        self.assertEqual(sale["total_cents"], 2970)
        self.s.record_payment("sale", sale["id"], 2970)
        result = self.s.return_sale_items(
            sale["id"], [{"sku": "WAX-ALL", "quantity": 1}])
        self.assertEqual(result["refund_cents"], 1485)

    def test_low_stock_listing(self):
        low = self.s.list_products(low_stock_only=True)
        self.assertEqual([p["sku"] for p in low], ["GOG-1"])

    def test_adjust_stock(self):
        self.assertEqual(
            self.s.adjust_stock(self.wax["id"], 10)["stock"], 40)
        with self.assertRaises(ConflictError):
            self.s.adjust_stock(self.wax["id"], -999)
        with self.assertRaises(ValidationError):
            self.s.adjust_stock(self.wax["id"], 0)


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)
        self.rental = make_rental(self.s, self.customer["id"],
                                  self.fleet["skis"]["id"])

    def test_partial_payments_and_balance(self):
        self.s.record_payment("rental", self.rental["id"], 1500)
        view = self.s.get_rental(self.rental["id"])
        self.assertEqual(view["paid_cents"], 1500)
        self.assertEqual(view["balance_cents"], 2500)
        self.s.record_payment("rental", self.rental["id"], 2500,
                              method="card")
        self.assertEqual(self.s.get_rental(self.rental["id"])
                         ["balance_cents"], 0)

    def test_overpayment_rejected(self):
        with self.assertRaises(ConflictError):
            self.s.record_payment("rental", self.rental["id"], 4001)
        with self.assertRaises(ConflictError):
            self.s.record_payment("rental", self.rental["id"], 20001,
                                  kind="deposit")

    def test_payment_validation(self):
        bad = [
            lambda: self.s.record_payment("rental", self.rental["id"],
                                          0),
            lambda: self.s.record_payment("rental", self.rental["id"],
                                          -5),
            lambda: self.s.record_payment("rental", self.rental["id"],
                                          10.5),
            lambda: self.s.record_payment("rental", self.rental["id"],
                                          100, method="bitcoin"),
            lambda: self.s.record_payment("rental", self.rental["id"],
                                          100, method="gift_card"),
            lambda: self.s.record_payment("invoice", 1, 100),
            lambda: self.s.record_payment("job", 1, 100,
                                          kind="deposit"),
        ]
        for fn in bad:
            with self.assertRaises(Exception):
                fn()

    def test_refund_limits(self):
        self.s.record_payment("rental", self.rental["id"], 4000)
        with self.assertRaises(ConflictError):
            self.s.refund_payment("rental", self.rental["id"], 4001)
        self.s.refund_payment("rental", self.rental["id"], 1000)
        self.assertEqual(self.s.get_rental(self.rental["id"])
                         ["balance_cents"], 1000)

    def test_pay_cancelled_rental_rejected(self):
        self.s.cancel_rental(self.rental["id"])
        with self.assertRaises(ConflictError):
            self.s.record_payment("rental", self.rental["id"], 100)


class GiftCardTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)
        self.rental = make_rental(self.s, self.customer["id"],
                                  self.fleet["skis"]["id"])

    def test_issue_and_redeem_partial(self):
        card = self.s.issue_gift_card(10000)
        self.assertEqual(card["code"], "GIFT-000001")
        self.assertEqual(card["balance_cents"], 10000)
        self.s.redeem_gift_card(card["code"], "rental",
                                self.rental["id"], 1500)
        self.assertEqual(self.s.get_gift_card(card["code"])
                         ["balance_cents"], 8500)
        self.assertEqual(self.s.get_rental(self.rental["id"])
                         ["paid_cents"], 1500)

    def test_redeem_limits(self):
        card = self.s.issue_gift_card(1000)
        with self.assertRaises(ConflictError):  # over balance
            self.s.redeem_gift_card(card["code"], "rental",
                                    self.rental["id"], 1001)
        big = self.s.issue_gift_card(99999)
        with self.assertRaises(ConflictError):  # over rental balance
            self.s.redeem_gift_card(big["code"], "rental",
                                    self.rental["id"], 4001)
        with self.assertRaises(NotFoundError):
            self.s.get_gift_card("GIFT-999999")

    def test_expiry_and_void(self):
        card = self.s.issue_gift_card(5000, expires_on="2026-12-25")
        self.s.clock.advance(days=10)
        self.assertTrue(self.s.get_gift_card(card["code"])["expired"])
        with self.assertRaises(ConflictError):
            self.s.redeem_gift_card(card["code"], "rental",
                                    self.rental["id"], 100)
        card2 = self.s.issue_gift_card(5000)
        voided = self.s.void_gift_card(card2["code"], "lost")
        self.assertEqual(voided["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.s.void_gift_card(card2["code"], "again")
        with self.assertRaises(ConflictError):
            self.s.redeem_gift_card(card2["code"], "rental",
                                    self.rental["id"], 100)

    def test_refund_to_card(self):
        card = self.s.issue_gift_card(10000)
        self.s.redeem_gift_card(card["code"], "rental",
                                self.rental["id"], 2000)
        with self.assertRaises(ConflictError):
            self.s.refund_to_gift_card(card["code"], "rental",
                                       self.rental["id"], 2001)
        self.s.refund_to_gift_card(card["code"], "rental",
                                   self.rental["id"], 2000)
        self.assertEqual(self.s.get_gift_card(card["code"])
                         ["balance_cents"], 10000)
        self.assertEqual(self.s.get_rental(self.rental["id"])
                         ["paid_cents"], 0)

    def test_custom_code_duplicate(self):
        self.s.issue_gift_card(1000, code="HOLIDAY-1")
        with self.assertRaises(ConflictError):
            self.s.issue_gift_card(1000, code="holiday-1")


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)
        self.rental = make_rental(self.s, self.customer["id"],
                                  self.fleet["skis"]["id"])

    def test_sequential_numbering_never_reused(self):
        first = self.s.create_invoice("rental", self.rental["id"])
        self.assertEqual(first["number"], "INV-000001")
        with self.assertRaises(ConflictError):
            self.s.create_invoice("rental", self.rental["id"])
        self.s.void_invoice(first["id"], "wrong amount")
        second = self.s.create_invoice("rental", self.rental["id"])
        self.assertEqual(second["number"], "INV-000002")
        with self.assertRaises(ConflictError):
            self.s.void_invoice(first["id"], "again")

    def test_invoice_totals_and_text(self):
        self.s.set_setting("tax_bps", 1000)
        rental = make_rental(self.s, self.customer["id"],
                             self.fleet["boots"]["id"])
        invoice = self.s.create_invoice("rental", rental["id"])
        self.assertEqual(invoice["subtotal_cents"], 1500)
        self.assertEqual(invoice["tax_cents"], 150)
        self.assertEqual(invoice["total_cents"], 1650)
        text = self.s.invoice_text(invoice["id"])
        self.assertIn(invoice["number"], text)
        self.assertIn("BOT-001", text)
        self.assertIn("TOTAL:", text)

    def test_invoice_for_job_and_sale(self):
        self.s.seed_service_catalog()
        job = self.s.create_job(customer_id=self.customer["id"],
                                customer_equipment="Skis",
                                services=[{"code": "WAX"}])
        wax, _g, _go = seed_products(self.s)
        sale = self.s.create_sale([{"sku": "WAX-ALL"}])
        self.assertEqual(
            self.s.create_invoice("job", job["id"])["total_cents"],
            2500)
        self.assertEqual(
            self.s.create_invoice("sale", sale["id"])["total_cents"],
            1500)
        self.assertEqual(len(self.s.list_invoices()), 2)
        self.assertEqual(self.s.find_invoice("INV-000001")["ref_type"],
                         "job")


if __name__ == "__main__":
    unittest.main()
