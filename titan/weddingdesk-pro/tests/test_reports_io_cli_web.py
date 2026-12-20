"""Reports, CSV import/export, backup/restore, CLI, web dashboard."""
import contextlib
import io
import json
import os
import tempfile
import threading
import urllib.error
import urllib.request

from helpers import ValidationError, WeddingTestCase
from weddingdesk import io_csv
from weddingdesk.cli import main, seed_demo
from weddingdesk.web import make_server, render_dashboard


class TestReports(WeddingTestCase):
    def test_summary_shape(self):
        summary = self.reports.summary()
        self.assertEqual(summary["weddings_total"], 1)
        self.assertEqual(summary["weddings_by_status"]["booked"], 1)
        self.assertEqual(summary["currency"], "USD")

    def test_summary_money(self):
        payment = self.svc.add_payment(self.wedding["id"],
                                       amount_cents=100000)
        self.svc.record_payment(payment["id"])
        self.svc.add_payment(self.wedding["id"], amount_cents=50000)
        self.book()
        summary = self.reports.summary()
        self.assertEqual(summary["client_collected_cents"], 100000)
        self.assertEqual(summary["client_outstanding_cents"], 50000)
        self.assertEqual(summary["vendor_due_cents"], 200000)
        self.assertEqual(summary["net_collected_cents"], 100000)

    def test_budget_vs_actual_report(self):
        self.svc.add_budget_line(self.wedding["id"], "venue",
                                 planned_cents=100000,
                                 actual_cents=120000)
        rows = self.reports.budget_vs_actual()
        self.assertEqual(rows[0]["actual_cents"], 120000)
        self.assertTrue(rows[0]["over_budget"])

    def test_vendor_payments_due(self):
        self.book()  # deposit due 2026-02-10, balance 2026-08-29
        due = self.reports.vendor_payments_due(days=30)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["label"], "deposit")
        self.assertEqual(due[0]["vendor_name"], "Rosewood Manor")
        self.assertFalse(due[0]["overdue"])

    def test_vendor_payments_due_overdue_flag(self):
        booking = self.book(vendor=self.caterer)
        payments = self.svc.list_payments(self.wedding["id"], "vendor")
        deposit = [p for p in payments
                   if p["vendor_booking_id"] == booking["id"]
                   and p["label"] == "deposit"][0]
        self.svc.store.update("payments", deposit["id"],
                              {"due_on": "2026-01-01"})
        due = self.reports.vendor_payments_due(days=30)
        self.assertTrue(due[0]["overdue"])

    def test_revenue_by_month(self):
        payment = self.svc.add_payment(self.wedding["id"],
                                       amount_cents=100000)
        self.svc.record_payment(payment["id"], paid_on="2026-02-10")
        self.svc.add_refund(self.wedding["id"], 10000)
        months = self.reports.revenue_by_month()
        self.assertEqual(months[0]["month"], "2026-02")
        self.assertEqual(months[0]["collected_cents"], 100000)
        self.assertEqual(months[0]["refunded_cents"], 10000)
        self.assertEqual(months[0]["net_cents"], 90000)

    def test_revenue_by_package(self):
        self.make_wedding(package_tier="luxury",
                          package_price_cents=1200000,
                          wedding_date="2026-10-03")
        rows = {r["package_tier"]: r
                for r in self.reports.revenue_by_package()}
        self.assertEqual(rows["full"]["booked_value_cents"], 600000)
        self.assertEqual(rows["luxury"]["weddings"], 1)

    def test_lead_conversion(self):
        self.make_wedding(status="lead", wedding_date="2027-01-01",
                          source="instagram")
        self.make_wedding(status="lead", wedding_date="2027-02-01",
                          source="instagram")
        conversion = self.reports.lead_conversion()
        self.assertEqual(conversion["leads"], 3)
        self.assertEqual(conversion["booked"], 1)
        self.assertEqual(conversion["conversion_percent"], 33)
        by_source = {r["source"]: r for r in conversion["by_source"]}
        self.assertEqual(by_source["instagram"]["conversion_percent"], 0)
        self.assertEqual(by_source["referral"]["conversion_percent"],
                         100)

    def test_lead_conversion_empty(self):
        from weddingdesk import Reports, WeddingService
        empty = Reports(WeddingService(":memory:"))
        self.assertIsNone(empty.lead_conversion()["conversion_percent"])

    def test_overdue_report(self):
        self.svc.add_task(self.wedding["id"], "Late",
                          due_on="2026-01-01")
        self.svc.add_payment(self.wedding["id"], amount_cents=1000,
                             due_on="2026-01-01")
        overdue = self.reports.overdue()
        self.assertEqual(len(overdue["tasks"]), 1)
        self.assertEqual(len(overdue["client_payments"]), 1)


class TestCsv(WeddingTestCase):
    def test_guest_round_trip(self):
        table = self.make_table(name="Table 1")
        guest = self.make_guest(name="Ava Thompson",
                                rsvp_status="confirmed", meal="beef",
                                plus_one=True, household="Thompson")
        self.svc.seat_guest(guest["id"], table["id"])
        text = io_csv.export_guests(self.svc, self.wedding["id"])
        other = self.make_wedding(wedding_date="2026-10-03")
        self.svc.add_table(other["id"], "Table 1", 10)
        result = io_csv.import_guests(self.svc, other["id"], text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"], [])
        imported = self.svc.list_guests(other["id"])[0]
        self.assertEqual(imported["name"], "Ava Thompson")
        self.assertEqual(imported["plus_one"], 1)
        self.assertIsNotNone(imported["table_id"])

    def test_guest_import_bad_rows_reported(self):
        text = ("name,rsvp_status,meal\n"
                "Good Guest,confirmed,beef\n"
                ",confirmed,beef\n"
                "Bad Meal,confirmed,lobster\n")
        result = io_csv.import_guests(self.svc, self.wedding["id"], text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4])

    def test_guest_import_unknown_table(self):
        text = "name,rsvp_status,table\nAva,confirmed,Table 99\n"
        result = io_csv.import_guests(self.svc, self.wedding["id"], text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_csv_unknown_column_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_guests(self.svc, self.wedding["id"],
                                 "name,favorite_color\nAva,blue\n")

    def test_csv_empty_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_vendors(self.svc, "  ")

    def test_vendor_round_trip(self):
        text = io_csv.export_vendors(self.svc)
        result = io_csv.import_vendors(self.svc, text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(len(self.svc.list_vendors()), 4)

    def test_vendor_import_bad_rating(self):
        text = "name,category,rating\nX,photo,9\n"
        result = io_csv.import_vendors(self.svc, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_budget_round_trip(self):
        self.svc.add_budget_line(self.wedding["id"], "venue",
                                 description="Hall",
                                 planned_cents=850000,
                                 actual_cents=800000)
        text = io_csv.export_budget(self.svc, self.wedding["id"])
        self.assertIn("8500.00", text)
        other = self.make_wedding(wedding_date="2026-10-03")
        result = io_csv.import_budget(self.svc, other["id"], text)
        self.assertEqual(result["imported"], 1)
        line = self.svc.list_budget_lines(other["id"])[0]
        self.assertEqual(line["planned_cents"], 850000)

    def test_budget_import_bad_money(self):
        text = "category,planned\nvenue,lots\n"
        result = io_csv.import_budget(self.svc, self.wedding["id"], text)
        self.assertEqual(result["imported"], 0)

    def test_payment_round_trip(self):
        self.book()
        payment = self.svc.add_payment(self.wedding["id"],
                                       amount_cents=180000,
                                       label="deposit",
                                       due_on="2026-02-10")
        self.svc.record_payment(payment["id"], paid_on="2026-02-09")
        text = io_csv.export_payments(self.svc, self.wedding["id"])
        other = self.make_wedding(wedding_date="2026-10-03")
        self.book(wedding=other)
        result = io_csv.import_payments(self.svc, other["id"], text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["imported"], 3)
        paid = [p for p in self.svc.list_payments(other["id"])
                if p["paid_on"]]
        self.assertEqual(len(paid), 1)

    def test_payment_import_unbooked_vendor(self):
        text = ("kind,label,amount,vendor\n"
                "vendor,deposit,100.00,Nobody\n")
        result = io_csv.import_payments(self.svc, self.wedding["id"],
                                        text)
        self.assertEqual(result["imported"], 0)


class TestBackup(WeddingTestCase):
    def test_backup_restore_round_trip(self):
        self.book()
        self.make_guest(rsvp_status="confirmed")
        text = io_csv.backup(self.svc)
        payload = json.loads(text)
        self.assertEqual(payload["app"], "weddingdesk-pro")
        # Wipe by adding noise, then restore.
        self.make_wedding(wedding_date="2027-01-01")
        counts = io_csv.restore(self.svc, text)
        self.assertEqual(counts["weddings"], 1)
        self.assertEqual(len(self.svc.list_weddings()), 1)
        self.assertEqual(len(self.svc.list_guests(self.wedding["id"])),
                         1)

    def test_restore_wrong_app_rejected_and_data_intact(self):
        text = json.dumps({"app": "other", "schema_version": 1,
                           "tables": {}})
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, text)
        self.assertEqual(len(self.svc.list_weddings()), 1)

    def test_restore_bad_json_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, "{not json")

    def test_restore_broken_reference_rejected(self):
        text = io_csv.backup(self.svc)
        payload = json.loads(text)
        payload["tables"]["guests"] = [{
            "id": 99, "wedding_id": 4242, "name": "Ghost"}]
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))
        self.assertEqual(len(self.svc.list_weddings()), 1)

    def test_restore_bad_types_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["weddings"][0]["guest_estimate"] = 1.5
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))

    def test_restore_unknown_table_rejected(self):
        payload = json.loads(io_csv.backup(self.svc))
        payload["tables"]["secrets"] = []
        with self.assertRaises(ValidationError):
            io_csv.restore(self.svc, json.dumps(payload))


class TestCli(WeddingTestCase):
    def setUp(self):
        super().setUp()
        fd, self.db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(self.db)

    def tearDown(self):
        super().tearDown()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suffix):
                os.unlink(self.db + suffix)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_cli_demo_and_summary(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0)
        self.assertIn('"seeded": true', out)
        code, out, _ = self.run_cli("demo")
        self.assertIn('"seeded": false', out)  # idempotent
        code, out, _ = self.run_cli("report", "summary")
        self.assertEqual(code, 0)
        summary = json.loads(out)
        self.assertEqual(summary["weddings_total"], 4)

    def test_cli_wedding_flow(self):
        code, out, _ = self.run_cli(
            "wedding-add", "Emma Wilson", "--partner2", "Jack Murphy",
            "--date", "2027-06-12", "--venue", "Rosewood Manor",
            "--venue-capacity", "180", "--guests", "140",
            "--price", "6500.00", "--status", "booked")
        self.assertEqual(code, 0, out)
        wedding = json.loads(out)
        code, out, _ = self.run_cli("payment-schedule",
                                    str(wedding["id"]))
        self.assertEqual(code, 0)
        schedule = json.loads(out)
        self.assertEqual(sum(p["amount_cents"] for p in schedule),
                         650000)
        code, out, _ = self.run_cli("checklist", str(wedding["id"]))
        self.assertEqual(len(json.loads(out)), 23)

    def test_cli_error_exit_code(self):
        code, _, err = self.run_cli("wedding-show", "9999")
        self.assertEqual(code, 1)
        self.assertIn("NOT_FOUND", err)

    def test_cli_guest_and_seating(self):
        self.run_cli("demo")
        code, out, _ = self.run_cli("rsvp-summary", "1")
        summary = json.loads(out)
        self.assertGreater(summary["confirmed_heads"], 0)
        code, out, _ = self.run_cli("seating", "1")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), 3)

    def test_cli_invoice(self):
        self.run_cli("demo")
        code, out, _ = self.run_cli(
            "invoice-create", "1", "Deposit|1|1950.00;Travel|2|50.00")
        self.assertEqual(code, 0, out)
        invoice = json.loads(out)
        self.assertEqual(invoice["number"], "INV-0001")
        self.assertEqual(invoice["total_cents"], 205000)

    def test_cli_export_import_files(self):
        self.run_cli("demo")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "guests.csv")
            code, _, _ = self.run_cli("export-guests", "1",
                                      "--out", path)
            self.assertEqual(code, 0)
            self.assertTrue(os.path.getsize(path) > 0)
            backup_path = os.path.join(tmp, "backup.json")
            code, _, _ = self.run_cli("backup", "--out", backup_path)
            self.assertEqual(code, 0)
            code, out, _ = self.run_cli("restore", backup_path)
            self.assertEqual(code, 0, out)

    def test_seed_demo_counts(self):
        from weddingdesk import WeddingService
        service = WeddingService(":memory:")
        result = seed_demo(service)
        self.assertTrue(result["seeded"])
        self.assertEqual(result["counts"]["weddings"], 4)
        self.assertGreaterEqual(result["counts"]["guests"], 20)
        self.assertFalse(seed_demo(service)["seeded"])
        service.close()


class TestWeb(WeddingTestCase):
    def test_dashboard_renders(self):
        self.book()
        html = render_dashboard(self.svc)
        self.assertIn("WeddingDesk", html)
        self.assertIn("Upcoming weddings", html)

    def test_dashboard_escapes_html(self):
        self.svc.update_settings(business_name="<script>alert(1)</script>")
        html = render_dashboard(self.svc)
        self.assertNotIn("<script>alert", html)
        self.assertIn("&lt;script&gt;", html)

    def test_server_round_trip(self):
        server = make_server(self.svc, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as response:
                self.assertEqual(response.status, 200)
                body = response.read().decode()
            self.assertIn("Dashboard", body)
            for path in ("/weddings", "/vendors", "/reports"):
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}{path}",
                        timeout=5) as response:
                    self.assertEqual(response.status, 200)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/", data=b"x=1", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(ctx.exception.code, 405)
        finally:
            server.shutdown()
            server.server_close()

    def test_non_localhost_bind_refused(self):
        with self.assertRaises(ValidationError):
            make_server(self.svc, "0.0.0.0", 0)
