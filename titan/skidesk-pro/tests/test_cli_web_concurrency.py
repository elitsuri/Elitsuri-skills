import json
import os
import tempfile
import threading
import unittest
import urllib.request

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet)
from skidesk import SkiService
from skidesk.cli import main
from skidesk.web import make_server, render_page


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_full_counter_flow(self):
        code, out, _ = self.run_cli("customer-add", "Ada",
                                    "--waiver")
        self.assertEqual(code, 0)
        customer = json.loads(out)
        code, out, _ = self.run_cli(
            "equipment-add", "SKI-001", "skis",
            "--rate-day-cents", "4000", "--deposit-cents", "20000")
        self.assertEqual(code, 0)
        equip = json.loads(out)
        code, out, _ = self.run_cli(
            "rental-create", str(customer["id"]),
            "2026-12-26T09:00", "2026-12-27T09:00",
            "--item", str(equip["id"]))
        self.assertEqual(code, 0)
        rental = json.loads(out)
        self.assertEqual(rental["total_cents"], 4000)
        code, _out, err = self.run_cli("rental-checkout",
                                       str(rental["id"]))
        self.assertEqual(code, 1)  # deposit not collected
        self.assertIn("deposit", err)
        code, _, _ = self.run_cli("pay", "rental", str(rental["id"]),
                                  "20000", "--kind", "deposit")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("rental-checkout",
                                    str(rental["id"]))
        self.assertEqual(json.loads(out)["status"], "checked_out")
        code, out, _ = self.run_cli("rental-return", str(rental["id"]))
        self.assertEqual(json.loads(out)["status"], "returned")
        code, out, _ = self.run_cli("invoice-create", "rental",
                                    str(rental["id"]))
        invoice = json.loads(out)
        code, out, _ = self.run_cli("invoice-show",
                                    str(invoice["id"]))
        self.assertIn("INV-000001", out)
        code, out, _ = self.run_cli("report", "summary")
        self.assertEqual(json.loads(out)["counts"]["rentals"], 1)

    def test_job_and_sale_flow(self):
        self.run_cli("service-seed")
        self.run_cli("staff-add", "Sam", "--hourly-rate-cents", "3000")
        self.run_cli("product-add", "WAX-ALL", "Wax", "--stock", "10",
                     "--price-cents", "1500")
        code, out, _ = self.run_cli(
            "job-create", "--customer-equipment", "Skis",
            "--service", "WAX", "--technician-id", "1")
        self.assertEqual(code, 0)
        job = json.loads(out)
        code, out, _ = self.run_cli("job-advance", str(job["id"]),
                                    "in_progress")
        self.assertEqual(json.loads(out)["status"], "in_progress")
        code, out, _ = self.run_cli("sale-create", "--item",
                                    "WAX-ALL:2")
        self.assertEqual(json.loads(out)["total_cents"], 3000)
        code, out, _ = self.run_cli("export-products")
        self.assertIn("WAX-ALL", out)

    def test_backup_restore_cli(self):
        self.run_cli("customer-add", "Ada", "--waiver")
        backup = os.path.join(self.tmp.name, "backup.json")
        code, _, _ = self.run_cli("backup", backup)
        self.assertEqual(code, 0)
        self.run_cli("customer-add", "Bob")
        code, out, _ = self.run_cli("restore", backup)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("customer-list")
        self.assertEqual(len(json.loads(out)), 1)

    def test_error_exit_code(self):
        code, _out, err = self.run_cli("customer-show", "999")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)
        checked_out_rental(self.s, self.customer["id"],
                           self.fleet["skis"]["id"])

    def test_render_all_pages(self):
        for path in ("/", "/customers", "/fleet", "/rentals",
                     "/jobs", "/sales", "/reports"):
            page = render_page(self.s, path)
            self.assertIn("<html", page)
            self.assertIn("SkiDesk", page)
        self.assertIn("Maya Chen", render_page(self.s, "/customers"))
        self.assertIn("SKI-001", render_page(self.s, "/fleet"))
        self.assertIn("RNT-000001", render_page(self.s, "/rentals"))
        self.assertIsNone(render_page(self.s, "/nope"))

    def test_html_escaping(self):
        self.s.add_customer("<script>alert(1)</script>")
        page = render_page(self.s, "/customers")
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)

    def test_live_server_get_and_post(self):
        server = make_server(self.s, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(b"Dashboard", resp.read())
            data = b"name=Web+Customer&waiver_signed=1"
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/customers", data=data)
            with urllib.request.urlopen(request, timeout=5) as resp:
                self.assertIn(b"Web Customer", resp.read())
            with self.assertRaises(Exception):
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
        finally:
            server.shutdown()
            server.server_close()

    def test_non_localhost_bind_refused(self):
        with self.assertRaises(Exception):
            make_server(self.s, host="0.0.0.0", port=0)


class ConcurrencyTests(unittest.TestCase):
    def test_second_checkout_of_same_asset_fails(self):
        # Two reservations for disjoint periods; checkout of the
        # later one while the asset is still out must fail cleanly.
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s)
        from datetime import timedelta
        first = checked_out_rental(s, customer["id"], equip["id"],
                                   hours=24)
        second = make_rental(s, customer["id"], equip["id"], hours=24,
                             start=s.now() + timedelta(hours=24))
        s.record_payment("rental", second["id"], 20000,
                         kind="deposit")
        with self.assertRaises(Exception):
            s.checkout_rental(second["id"])
        s.return_rental(first["id"])
        s.clock.advance(hours=24)
        self.assertEqual(s.checkout_rental(second["id"])["status"],
                         "checked_out")

    def test_concurrent_payments_never_overcollect(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "race.db")
            setup = SkiService(db)
            customer = setup.add_customer("Ada", waiver_signed=True)
            equip = setup.add_equipment("SKI-001", "skis",
                                        rate_day_cents=1000)
            rental = setup.create_rental(
                customer["id"], [{"equipment_id": equip["id"]}],
                "2026-12-26T09:00", "2026-12-27T09:00")
            setup.close()
            results = []

            def pay():
                service = SkiService(db)
                try:
                    service.record_payment("rental", rental["id"],
                                           1000)
                    results.append("ok")
                except Exception:
                    results.append("rejected")
                finally:
                    service.close()

            threads = [threading.Thread(target=pay) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(results.count("ok"), 1)
            check = SkiService(db)
            self.assertEqual(
                check.get_rental(rental["id"])["paid_cents"], 1000)
            check.close()

    def test_foreign_db_file_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "foreign.db")
            with open(path, "w") as handle:
                handle.write("not a database")
            with self.assertRaises(Exception):
                SkiService(path)


if __name__ == "__main__":
    unittest.main()
