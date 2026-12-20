"""Two connections racing: last credit, last slot, stock, gift card,
invoice payment. Exactly one racer may win each time."""
import os
import tempfile
import threading
import unittest
from datetime import datetime

from helpers import ALL_DAYS, NOW
from spadesk import SpaService
from spadesk.errors import SpaError


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "spa.db")
        self.a = SpaService(self.db, clock=lambda: NOW)
        self.b = SpaService(self.db, clock=lambda: NOW)
        self.room = self.a.add_room("Lotus", "massage")
        self.room2 = self.a.add_room("Orchid", "massage")
        self.maya = self.a.add_therapist("Maya", ["swedish"],
                                         availability=ALL_DAYS)
        self.noa = self.a.add_therapist("Noa", ["swedish"],
                                        availability=ALL_DAYS)
        self.swedish = self.a.add_service(
            "Swedish 60", 60, 28000, buffer_minutes=15,
            required_specialty="swedish", room_type="massage")
        self.plan1 = self.a.add_package_plan("Single", 1, 25000,
                                             valid_days=90)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.tmp.cleanup()

    def client(self, name):
        return self.a.add_client(
            name, consent_signed_on="2026-01-05",
            consent_expires_on="2028-12-31")

    def race(self, fn_a, fn_b):
        barrier = threading.Barrier(2)
        results = []

        def run(fn):
            barrier.wait(timeout=10)
            try:
                results.append(("ok", fn()))
            except SpaError as exc:
                results.append(("error", str(exc)))
        threads = [threading.Thread(target=run, args=(fn_a,)),
                   threading.Thread(target=run, args=(fn_b,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return results

    def assert_one_winner(self, results):
        outcomes = sorted(r[0] for r in results)
        self.assertEqual(outcomes, ["error", "ok"], results)

    def test_last_room_slot(self):
        c1, c2 = self.client("One"), self.client("Two")
        results = self.race(
            lambda: self.a.book_appointment(
                c1["id"], self.swedish["id"], self.room["id"],
                self.maya["id"], "2026-02-03T10:00:00"),
            lambda: self.b.book_appointment(
                c2["id"], self.swedish["id"], self.room["id"],
                self.noa["id"], "2026-02-03T10:00:00"))
        self.assert_one_winner(results)
        self.assertEqual(len(self.a.list_appointments()), 1)

    def test_last_credit(self):
        client = self.client("One")
        self.a.purchase_package(client["id"], self.plan1["id"])
        results = self.race(
            lambda: self.a.book_appointment(
                client["id"], self.swedish["id"], self.room["id"],
                self.maya["id"], "2026-02-03T10:00:00",
                use_credit=True),
            lambda: self.b.book_appointment(
                client["id"], self.swedish["id"], self.room2["id"],
                self.noa["id"], "2026-02-03T12:00:00",
                use_credit=True))
        self.assert_one_winner(results)
        balance = self.a.client_credit_balance(client["id"])
        self.assertEqual(balance["usable_credits"], 0)

    def test_last_stock_item(self):
        product = self.a.add_product("OIL", "Oil", 1000, stock=1)
        results = self.race(
            lambda: self.a.sell_retail([(product["id"], 1)]),
            lambda: self.b.sell_retail([(product["id"], 1)]))
        self.assert_one_winner(results)
        self.assertEqual(self.a.list_products()[0]["stock"], 0)

    def test_gift_card_balance(self):
        self.a.issue_gift_card(10000, code="G1")
        inv1 = self.a.create_invoice(None, [("X", 1, 10000)])
        inv2 = self.a.create_invoice(None, [("Y", 1, 10000)])
        results = self.race(
            lambda: self.a.pay_invoice(
                inv1["id"], method="gift_card", gift_card_code="G1"),
            lambda: self.b.pay_invoice(
                inv2["id"], method="gift_card", gift_card_code="G1"))
        self.assert_one_winner(results)
        self.assertEqual(
            self.a.get_gift_card(code="G1")["balance_cents"], 0)

    def test_invoice_payment(self):
        invoice = self.a.create_invoice(None, [("X", 1, 10000)])
        results = self.race(
            lambda: self.a.pay_invoice(invoice["id"]),
            lambda: self.b.pay_invoice(invoice["id"]))
        self.assert_one_winner(results)
        got = self.a.get_invoice(invoice["id"])
        self.assertEqual(got["paid_cents"], 10000)
        self.assertEqual(got["status"], "paid")


if __name__ == "__main__":
    unittest.main()
