import os
import tempfile
import unittest

from helpers import (advance_to, make_job, make_service, pay_in_full,
                     seed_catalog, seed_customer, seed_inventory)
from watchdesk import ConflictError, ValidationError, WatchService


class EdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
    def test_corrupt_db_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.db")
            with open(path, "wb") as handle:
                handle.write(b"not a database at all........")
            with self.assertRaises(ValidationError):
                WatchService(path)
    def test_foreign_sqlite_refused(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "other.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE t (x INTEGER)")
            conn.commit()
            conn.close()
            with self.assertRaises(ValidationError):
                WatchService(path)
    def test_failed_job_create_rolls_back(self):
        with self.assertRaises(Exception):
            self.svc.create_job(self.customer["id"], [
                {"kind": "wristwatch", "serial": "RB-1",
                 "lines": [{"service_code": "BATTERY"}]},
                {"kind": "wristwatch", "serial": "RB-2",
                 "lines": [{"service_code": "CLOCK-OH"}]}])
        self.assertEqual(len(self.svc.list_jobs()), 0)
        self.assertEqual(len(self.svc.list_watches()), 0)
    def test_deactivate_customer_with_balance_blocked(self):
        make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])
    def test_deactivate_customer_with_account_blocked(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        self.svc.pickup_job(job["id"], allow_account=True)
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])
    def test_credit_limit_below_balance_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(10000, job_id=job["id"],
                             method="account")
        with self.assertRaises(ValidationError):
            self.svc.update_customer(
                self.customer["id"], credit_limit_cents=5000)
    def test_zero_total_warranty_job_pickup(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        self.svc.pickup_job(job["id"])
        rework = self.svc.create_warranty_rework(job["id"])
        advance_to(self.svc, rework["id"], "ready")
        detail = self.svc.pickup_job(rework["id"])
        self.assertEqual(detail["status"], "picked_up")
    def test_jpy_job_money(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY", currency="JPY")
        self.assertEqual(job["currency"], "JPY")
        self.svc.add_payment(2500, job_id=job["id"])
        self.assertEqual(
            self.svc.job_detail(job["id"])["balance_cents"], 0)
    def test_huge_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     lines=[{"service_code": "BATTERY",
                             "quantity": 10 ** 9}])
    def test_bool_quantity_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     lines=[{"service_code": "BATTERY",
                             "quantity": True}])
    def test_notes_too_long_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Long", phone="555-0002",
                                  notes="x" * 5000)
    def test_assignment_cancel(self):
        from helpers import seed_staff
        master, _counter = seed_staff(self.svc)
        job = make_job(self.svc, self.customer["id"])
        assignment = self.svc.assign_staff(job["id"],
                                           master["id"])
        cancelled = self.svc.cancel_assignment(assignment["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.cancel_assignment(assignment["id"])
    def test_qc_records_listed(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "quality_check")
        self.svc.record_qc(job["id"], "fail")
        advance_to(self.svc, job["id"], "ready")
        records = self.svc.list_qc_records(job_id=job["id"])
        self.assertEqual([r["result"] for r in records],
                         ["fail", "pass"])
    def test_retail_duplicate_lines_rejected(self):
        seed_inventory(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.create_retail_sale(
                [{"sku": "STRAP-20"}, {"sku": "STRAP-20"}])
    def test_gift_card_unknown_code(self):
        with self.assertRaises(Exception):
            self.svc.gift_card_balance("GC-999999")
    def test_invoice_due_days_setting(self):
        self.svc.update_settings(invoice_due_days="14")
        job = make_job(self.svc, self.customer["id"])
        invoice = self.svc.create_invoice(job_id=job["id"])
        self.assertEqual(invoice["due_on"], "2026-03-16")
    def test_statement_open_balance_grouped(self):
        make_job(self.svc, self.customer["id"], code="BATTERY",
                 currency="EUR")
        statement = self.svc.customer_statement(
            self.customer["id"])
        groups = statement["open_job_balance_by_currency"]
        self.assertEqual(groups[0]["currency"], "EUR")
        self.assertEqual(groups[0]["amount_cents"], 2500)


if __name__ == "__main__":
    unittest.main()
