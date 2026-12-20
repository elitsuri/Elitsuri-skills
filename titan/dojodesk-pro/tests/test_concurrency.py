"""Concurrency: parallel bookings/payments cannot oversell."""
import os
import tempfile
import threading
import unittest
from datetime import datetime

from helpers import DojoTestCase  # noqa: F401
from dojodesk import DojoService
from dojodesk.errors import DojoError

NOW = datetime(2026, 2, 2, 9, 0)
ALL_DAYS = {day: [["08:00", "21:00"]] for day in (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday")}


class TestConcurrency(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "dojo.db")
        svc = DojoService(self.db, clock=lambda: NOW)
        self.area = svc.add_area("Tatami", "tatami", capacity=30)
        self.instructor = svc.add_instructor(
            "Akira", ["karate"], availability=ALL_DAYS)
        self.class_type = svc.add_class_type("Karate", "karate", 60,
                                             price_cents=2000)
        self.plan = svc.add_plan("Pack", kind="pack", credits=10,
                                 price_cents=10000, valid_days=365)
        svc.close()

    def tearDown(self):
        self._tmp.cleanup()

    def _service(self):
        return DojoService(self.db, clock=lambda: NOW)

    def _make_student(self, svc, name):
        s = svc.add_student(name, waiver_expires_on="2028-12-31",
                            medical_expires_on="2028-12-31",
                            protective_gear=True)
        svc.sell_membership(s["id"], self.plan["id"],
                            starts_on="2026-01-05")
        return s

    def test_parallel_booking_last_spot(self):
        svc = self._service()
        session = svc.create_session(
            self.class_type["id"], self.instructor["id"],
            self.area["id"], "2026-02-03T18:00:00", capacity=1)
        students = [self._make_student(svc, f"Racer {i}")
                    for i in range(8)]
        svc.close()
        results, errors = [], []

        def race(student_id):
            local = self._service()
            try:
                results.append(local.book(session["id"], student_id))
            except DojoError as exc:
                errors.append(str(exc))
            finally:
                local.close()

        threads = [threading.Thread(target=race, args=(s["id"],))
                   for s in students]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 7)

    def test_parallel_credit_spend_never_negative(self):
        svc = self._service()
        student = self._make_student(svc, "Spender")
        # Drain to exactly 1 credit.
        membership = svc.list_memberships(
            student_id=student["id"])[0]
        svc.adjust_credits(membership["id"], -9)
        sessions = []
        for day in (3, 4, 5, 6):
            sessions.append(svc.create_session(
                self.class_type["id"], self.instructor["id"],
                self.area["id"], f"2026-02-0{day}T18:00:00"))
        svc.close()
        results, errors = [], []

        def race(session_id):
            local = self._service()
            try:
                results.append(local.book(session_id, student["id"]))
            except DojoError as exc:
                errors.append(str(exc))
            finally:
                local.close()

        threads = [threading.Thread(target=race, args=(s["id"],))
                   for s in sessions]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(results), 1)
        check = self._service()
        try:
            self.assertEqual(check.credit_balance(student["id"]), 0)
        finally:
            check.close()

    def test_parallel_payments_no_overpay(self):
        svc = self._service()
        student = self._make_student(svc, "Payer")
        invoice = svc.create_invoice(student["id"],
                                     [("Gi", 1, 10000)])
        svc.close()
        results, errors = [], []

        def race():
            local = self._service()
            try:
                results.append(local.record_payment(invoice["id"],
                                                    10000))
            except DojoError as exc:
                errors.append(str(exc))
            finally:
                local.close()

        threads = [threading.Thread(target=race) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 5)

    def test_parallel_stock_sale(self):
        svc = self._service()
        product = svc.add_product("GI-1", "Gi", 5900, stock=1)
        svc.close()
        results, errors = [], []

        def race():
            local = self._service()
            try:
                results.append(local.sell_product(product["id"]))
            except DojoError as exc:
                errors.append(str(exc))
            finally:
                local.close()

        threads = [threading.Thread(target=race) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(results), 1)
        check = self._service()
        try:
            self.assertEqual(check.list_products()[0]["stock"], 0)
        finally:
            check.close()


if __name__ == "__main__":
    unittest.main()
