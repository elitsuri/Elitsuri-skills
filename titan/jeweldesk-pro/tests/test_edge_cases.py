import os
import tempfile
import threading
import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_piece,
                     seed_customer, seed_inventory)
from jeweldesk import JewelService
from jeweldesk.domain import bps_of, format_money, percent_of
from jeweldesk.errors import ConflictError, ValidationError


class MoneyMathTests(unittest.TestCase):
    def test_bps_of_rounds_half_up(self):
        self.assertEqual(bps_of(10000, 500), 500)
        self.assertEqual(bps_of(333, 5000), 167)
        self.assertEqual(bps_of(0, 5000), 0)

    def test_percent_of_rounds_up(self):
        self.assertEqual(percent_of(85001, 50), 42501)
        self.assertEqual(percent_of(85000, 50), 42500)
        self.assertEqual(percent_of(0, 50), 0)

    def test_format_money(self):
        self.assertEqual(format_money(12345, "USD"), "123.45 USD")
        self.assertEqual(format_money(-50, "USD"), "-0.50 USD")
        self.assertEqual(format_money(10000, "JPY"), "10000 JPY")
        self.assertEqual(format_money(0, "EUR"), "0.00 EUR")

    def test_format_money_rejects_float(self):
        with self.assertRaises(ValidationError):
            format_money(10.5, "USD")


class StoreTests(unittest.TestCase):
    def test_file_database_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pieces.db")
            svc = JewelService(path)
            svc.add_customer("Eleanor Hart", phone="555-0141")
            svc.close()
            reopened = JewelService(path)
            self.assertEqual(len(reopened.list_customers()), 1)
            reopened.close()

    def test_foreign_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "not-a-db.txt")
            with open(path, "w") as handle:
                handle.write("hello")
            with self.assertRaises(ValidationError):
                JewelService(path)

    def test_concurrent_payments_never_overcollect(self):
        svc = make_service()
        seed_catalog(svc)
        customer = seed_customer(svc)
        piece = seed_piece(svc, customer["id"])
        job = make_job(svc, customer["id"], piece["id"])
        errors = []

        def pay():
            try:
                svc.add_payment(85000, job_id=job["id"])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=pay) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        detail = svc.job_detail(job["id"])
        self.assertEqual(detail["paid_cents"], 85000)
        self.assertEqual(len(errors), 7)

    def test_failed_operation_rolls_back(self):
        svc = make_service()
        seed_catalog(svc)
        customer = seed_customer(svc)
        piece = seed_piece(svc, customer["id"])
        with self.assertRaises(ValidationError):
            svc.create_job(customer["id"], piece["id"],
                           "custom_commission",
                           [{"service_code": "COMMISSION",
                             "quantity": 1},
                            {"description": "bad line"}])
        self.assertEqual(svc.list_jobs(), [])


class AdversarialInputTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])

    def test_infinity_amount_rejected(self):
        job = make_job(self.svc, self.customer["id"],
                       self.piece["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_payment(float("inf"), job_id=job["id"])

    def test_huge_amount_rejected(self):
        job = make_job(self.svc, self.customer["id"],
                       self.piece["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_payment(10 ** 13, job_id=job["id"])

    def test_string_amount_rejected(self):
        job = make_job(self.svc, self.customer["id"],
                       self.piece["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_payment("100", job_id=job["id"])

    def test_sql_injection_in_name_is_inert(self):
        evil = self.svc.add_customer(
            "Robert'); DROP TABLE customers;--", phone="555-6666")
        self.assertEqual(
            self.svc.get_customer(evil["id"])["name"],
            "Robert'); DROP TABLE customers;--")
        self.assertEqual(len(self.svc.list_customers()), 2)

    def test_unicode_names(self):
        customer = self.svc.add_customer("Renée Müller",
                                         phone="555-1234")
        self.assertEqual(customer["name"], "Renée Müller")

    def test_very_long_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("x" * 500, phone="555-1234")

    def test_demo_seed_rejects_unknown_section(self):
        with self.assertRaises(ValidationError):
            self.svc.seed_demo({"secrets": []})


class LifecycleEdgeTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])

    def test_new_job_after_collection_allowed(self):
        job = make_job(self.svc, self.customer["id"],
                       self.piece["id"])
        advance_to_ready(self.svc, job["id"])
        pay_in_full(self.svc, job["id"])
        self.svc.collect_job(job["id"])
        second = make_job(self.svc, self.customer["id"],
                          self.piece["id"], code="RESIZE",
                          kind="ring_resize")
        self.assertEqual(second["ticket_number"], "JOB-000002")
        history = self.svc.piece_history(self.piece["id"])
        self.assertEqual(history["job_count"], 2)

    def test_deactivate_customer_with_open_job_blocked(self):
        make_job(self.svc, self.customer["id"], self.piece["id"])
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])

    def test_restringing_piece_stays_with_owner(self):
        job = make_job(self.svc, self.customer["id"],
                       self.piece["id"], code="RESTRING",
                       kind="restringing",
                       site_address="1 High Street")
        self.assertEqual(
            self.svc.get_piece(self.piece["id"])["status"],
            "in_studio")  # registered in studio at intake
        self.assertEqual(job["kind"], "restringing")

    def test_multi_currency_jobs_not_mixed_in_summary(self):
        make_job(self.svc, self.customer["id"], self.piece["id"])
        piece2 = seed_piece(self.svc, self.customer["id"],
                            piece_type="necklace", currency="EUR")
        make_job(self.svc, self.customer["id"], piece2["id"],
                 currency="EUR")
        from jeweldesk import Reports
        summary = Reports(self.svc).summary()
        self.assertEqual(summary["receivable_by_currency"],
                         {"USD": 85000, "EUR": 85000})


if __name__ == "__main__":
    unittest.main()
