"""CLI, dashboard and concurrency safety."""
import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_fleet, seed_products)
from divedesk import DiveService
from divedesk.cli import main as cli_main
from divedesk.errors import ConflictError, DiveDeskError
from divedesk.web import make_server, render_page


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "dive.db")

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_main(["--db", self.db, *args])
        return code, out.getvalue()

    def test_demo_seed_and_summary(self):
        code, out = self._run("demo-seed")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["seeded"])
        code, out = self._run("report", "summary")
        summary = json.loads(out)
        self.assertEqual(summary["counts"]["customers"], 3)
        self.assertEqual(summary["counts"]["equipment"], 11)

    def test_demo_seed_idempotent(self):
        self._run("demo-seed")
        _code, out = self._run("demo-seed")
        self.assertFalse(json.loads(out)["seeded"])

    def test_cli_customer_equipment_rental_flow(self):
        _code, out = self._run(
            "customer-add", "Maya Chen", "--cert-level",
            "open_water", "--waiver")
        customer = json.loads(out)
        _code, out = self._run(
            "equipment-add", "BCD-001", "bcd", "--rate-day-cents",
            "2500", "--deposit-cents", "20000",
            "--service-due-on", "2027-12-01")
        self.assertEqual(json.loads(out)["asset_code"], "BCD-001")
        now = datetime.now(timezone.utc)
        _code, out = self._run(
            "rental-create", str(customer["id"]), "BCD-001:day",
            now.isoformat(), (now + timedelta(days=1)).isoformat(),
            "--planned-max-depth-m", "18")
        rental = json.loads(out)
        self.assertEqual(rental["total_cents"], 2500)
        code, out = self._run("pay", "rental", str(rental["id"]),
                              "20000", "--kind", "deposit",
                              "--method", "card")
        self.assertEqual(code, 0)
        code, out = self._run("rental-checkout", str(rental["id"]))
        self.assertEqual(json.loads(out)["status"], "checked_out")

    def test_cli_error_returns_nonzero(self):
        code, _out = self._run("customer-show", "999")
        self.assertEqual(code, 1)

    def test_cli_invoice_print(self):
        self._run("demo-seed")
        _code, out = self._run("invoice-create", "rental", "1")
        invoice = json.loads(out)
        code, out = self._run("invoice-print", str(invoice["id"]))
        self.assertEqual(code, 0)
        self.assertIn("INV-000001", out)
        self.assertIn("Blue Reef Dive Center", out)

    def test_cli_backup_and_restore(self):
        self._run("demo-seed")
        backup_path = os.path.join(self.tmp.name, "backup.json")
        code, _out = self._run("backup", "--out", backup_path)
        self.assertEqual(code, 0)
        other_db = os.path.join(self.tmp.name, "other.db")
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_main(["--db", other_db, "restore",
                             backup_path])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["restored"])

    def test_cli_export_csv(self):
        self._run("demo-seed")
        code, out = self._run("export-csv", "equipment")
        self.assertEqual(code, 0)
        self.assertIn("BCD-001", out)
        self.assertIn("vip_expires_on", out.splitlines()[0])

    def test_cli_fill_and_trip(self):
        self._run("demo-seed")
        code, out = self._run("fill-list", "--gas", "nitrox")
        fills = json.loads(out)
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["mod_m"], 33)
        code, out = self._run("trip-manifest", "1")
        self.assertEqual(json.loads(out)["total_seats"], 0)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)

    def test_render_all_pages(self):
        for path in ("/", "/customers", "/fleet", "/rentals",
                     "/fills", "/jobs", "/courses", "/trips",
                     "/sales", "/reports"):
            page = render_page(self.svc, path)
            self.assertIsNotNone(page, path)
            self.assertIn("<html", page)

    def test_render_unknown_page(self):
        self.assertIsNone(render_page(self.svc, "/nope"))

    def test_html_escaping(self):
        self.svc.add_customer("<script>alert(1)</script>",
                              email="x@example.com")
        page = render_page(self.svc, "/customers")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_dashboard_shows_safety_counts(self):
        page = render_page(self.svc, "/")
        self.assertIn("Tank tests due", page)
        self.assertIn("Service due", page)

    def test_server_get_and_post(self):
        server = make_server(self.svc, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("GET", "/")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn(b"Dashboard", response.read())
            body = "name=New+Diver&cert_level=open_water" \
                   "&waiver_signed=1"
            conn.request(
                "POST", "/customers", body=body,
                headers={"Content-Type":
                         "application/x-www-form-urlencoded",
                         "Origin": f"http://127.0.0.1:{port}"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
            names = [c["name"] for c in self.svc.list_customers()]
            self.assertIn("New Diver", names)
        finally:
            server.shutdown()
            server.server_close()

    def test_server_refuses_cross_site_post(self):
        server = make_server(self.svc, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request(
                "POST", "/customers", body="name=Evil",
                headers={"Content-Type":
                         "application/x-www-form-urlencoded",
                         "Origin": "http://evil.example.com"})
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
            names = [c["name"] for c in self.svc.list_customers()]
            self.assertNotIn("Evil", names)
        finally:
            server.shutdown()
            server.server_close()


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "dive.db")
        self.svc = DiveService(self.db)
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def _race(self, fn, count=8):
        results = []

        def worker():
            try:
                fn()
                results.append("ok")
            except DiveDeskError:
                results.append("error")

        threads = [threading.Thread(target=worker)
                   for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return results

    def test_concurrent_payments_collect_exactly_once(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        results = self._race(lambda: self.svc.record_payment(
            "rental", rental["id"], 2500, method="card"))
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(
            self.svc.get_rental(rental["id"])["paid_cents"], 2500)

    def test_concurrent_checkout_one_wins(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        results = self._race(
            lambda: self.svc.checkout_rental(rental["id"]))
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["bcd"]["id"])["rental_count"], 1)

    def test_concurrent_gift_redeem_never_negative(self):
        card = self.svc.issue_gift_card(2500)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        results = self._race(lambda: self.svc.redeem_gift_card(
            card["code"], "rental", rental["id"], 2500))
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"], 0)

    def test_concurrent_stock_adjust(self):
        product = self.svc.find_product("ORING-KIT")
        results = self._race(lambda: self.svc.adjust_stock(
            product["id"], -10, reason="race"), count=8)
        self.assertEqual(results.count("ok"), 4)
        self.assertEqual(
            self.svc.find_product("ORING-KIT")["stock"], 0)

    def test_corrupt_database_refused(self):
        path = os.path.join(self.tmp.name, "junk.db")
        with open(path, "wb") as handle:
            handle.write(b"this is not sqlite at all")
        with self.assertRaises(Exception):
            DiveService(path)


if __name__ == "__main__":
    unittest.main()
