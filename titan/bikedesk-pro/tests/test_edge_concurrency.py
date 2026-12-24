import os
import tempfile
import threading
import unittest

from helpers import (advance_to_repair, make_job, make_service,
                     seed_bike, seed_catalog, seed_customer,
                     seed_parts)
from bikedesk import BikeService
from bikedesk.errors import BikeDeskError


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "concurrent.db")
        self.s = BikeService(self.db)
        seed_catalog(self.s)
        seed_parts(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def test_concurrent_payments_cannot_overcollect(self):
        results = []

        def pay():
            try:
                self.s.record_payment("job", self.job["id"], 8500)
                results.append("ok")
            except BikeDeskError:
                results.append("rejected")

        threads = [threading.Thread(target=pay) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(
            self.s.get_job(self.job["id"])["net_paid_cents"], 8500)

    def test_concurrent_consume_same_key_exactly_once(self):
        advance_to_repair(self.s, self.job["id"])
        errors = []

        def consume():
            try:
                self.s.consume_parts(
                    self.job["id"],
                    [{"sku": "CHAIN-11S", "quantity": 1}],
                    idempotency_key="shared-key")
            except BikeDeskError as error:
                errors.append(str(error))

        threads = [threading.Thread(target=consume) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        chain = self.s.get_part_by_sku("CHAIN-11S")
        self.assertEqual(chain["stock"], 23)

    def test_concurrent_stock_consumption_never_negative(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.adjust_stock(
            self.s.get_part_by_sku("CHAIN-11S")["id"], -23)
        results = []

        def consume(index):
            try:
                self.s.consume_parts(
                    self.job["id"],
                    [{"sku": "CHAIN-11S", "quantity": 1}],
                    idempotency_key=f"key-{index}")
                results.append("ok")
            except BikeDeskError:
                results.append("rejected")

        threads = [threading.Thread(target=consume, args=(i,))
                   for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(
            self.s.get_part_by_sku("CHAIN-11S")["stock"], 0)

    def test_rejected_operation_rolls_back(self):
        before = len(self.s.list_customers())
        with self.assertRaises(BikeDeskError):
            with self.s.store.transaction():
                self.s.add_customer("Ghost", phone="555-4242",
                                    email="ghost@example.com")
                raise BikeDeskError("boom")
        self.assertEqual(len(self.s.list_customers()), before)


class AdversarialInputTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])

    def test_sql_injection_strings_are_data(self):
        evil = "Robert'); DROP TABLE customers;--"
        customer = self.s.add_customer(evil, phone="555-6666",
                                       email="bobby@example.com")
        self.assertEqual(self.s.get_customer(customer["id"])["name"],
                         evil)
        self.assertEqual(len(self.s.list_customers()), 2)

    def test_nan_and_infinity_rejected(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(BikeDeskError):
                self.s.issue_gift_card(value)

    def test_huge_money_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.issue_gift_card(10**18)

    def test_string_money_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.issue_gift_card("10000")

    def test_nul_byte_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("Bad\x00Name", phone="555-1111")

    def test_very_long_text_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_customer("x" * 501, phone="555-1111")

    def test_unicode_names_ok(self):
        customer = self.s.add_customer("Zoë 🚲", phone="555-1212",
                                       email="zoe@example.com")
        self.assertEqual(customer["name"], "Zoë 🚲")

    def test_corrupt_database_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "corrupt.db")
            with open(path, "wb") as handle:
                handle.write(b"this is not sqlite at all" * 10)
            with self.assertRaises(BikeDeskError):
                BikeService(path)

    def test_foreign_database_file_refused(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "foreign.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE settings (key TEXT, value TEXT)")
            conn.execute("INSERT INTO settings VALUES "
                         "('app_marker', 'other-app')")
            conn.commit()
            conn.close()
            with self.assertRaises(BikeDeskError):
                BikeService(path)

    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shop.db")
            service = BikeService(path)
            seed_customer(service)
            service.close()
            reopened = BikeService(path)
            self.assertEqual(len(reopened.list_customers()), 1)
            reopened.close()


class DomainMathTests(unittest.TestCase):
    def test_percent_ceil(self):
        from bikedesk.domain import percent_ceil
        self.assertEqual(percent_ceil(8501, 30), 2551)
        self.assertEqual(percent_ceil(8500, 30), 2550)
        self.assertEqual(percent_ceil(0, 30), 0)

    def test_vat_split(self):
        from bikedesk.domain import vat_split
        self.assertEqual(vat_split(12000, 2000), (10000, 2000))
        self.assertEqual(vat_split(8500, 0), (8500, 0))
        net, vat = vat_split(999, 2000)
        self.assertEqual(net + vat, 999)

    def test_normalize_identifier_variants(self):
        from bikedesk.domain import normalize_identifier
        self.assertEqual(normalize_identifier("GC-0007"), "GC7")
        self.assertEqual(normalize_identifier("gc 7"), "GC7")
        self.assertEqual(normalize_identifier(" GC7 "), "GC7")
        self.assertEqual(normalize_identifier("WTU123456A"),
                         "WTU123456A")

    def test_format_money(self):
        from bikedesk.domain import format_money
        self.assertEqual(format_money(12345, "USD"), "USD 123.45")
        self.assertEqual(format_money(-50, "EUR"), "-EUR 0.50")


if __name__ == "__main__":
    unittest.main()
