"""Reports, CSV, backup/restore, demo seed, CLI, web dashboard."""
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer

from helpers import DojoTestCase, ValidationError
from dojodesk import DojoService
from dojodesk.cli import main as cli_main
from dojodesk.io_csv import (backup_dict, export_table_csv,
                             import_products_csv, import_students_csv,
                             restore_backup, seed_demo, write_backup)
from dojodesk.web import make_handler, render_dashboard, \
    render_students

DEMO_PATH = os.path.join(os.path.dirname(__file__), "..", "examples",
                         "demo-data.json")


class TestReports(DojoTestCase):
    def test_revenue_collected(self):
        s = self.student()  # invoice 32000 issued 2026-01-05
        inv = self.svc.list_invoices(student_id=s["id"])[0]
        self.svc.record_payment(inv["id"], 32000, paid_on="2026-02-02")
        report = self.reports.revenue("2026-02-01", "2026-02-28")
        self.assertEqual(report["collected_cents"], 32000)
        self.assertEqual(report["by_method_cents"], {"card": 32000})

    def test_revenue_outstanding(self):
        self.student()
        report = self.reports.revenue("2026-02-01", "2026-02-28")
        self.assertEqual(report["outstanding_cents"], 32000)

    def test_utilization(self):
        sess = self.session(capacity=10)
        for _ in range(4):
            self.svc.book(sess["id"], self.student()["id"])
        report = self.reports.utilization("2026-02-01", "2026-02-28")
        self.assertEqual(report["booked"], 4)
        self.assertAlmostEqual(report["fill_rate"], 0.4)

    def test_utilization_empty(self):
        report = self.reports.utilization("2027-01-01", "2027-01-31")
        self.assertIsNone(report["fill_rate"])

    def test_attendance_show_rate(self):
        sess = self.session()
        b1 = self.svc.book(sess["id"], self.student()["id"])
        b2 = self.svc.book(sess["id"], self.student()["id"])
        self.svc.check_in(b1["id"], now="2026-02-03T18:00:00")
        self.svc.mark_no_show(b2["id"], now="2026-02-03T19:00:00")
        report = self.reports.attendance("2026-02-01", "2026-02-28")
        self.assertEqual(report["checked_in"], 1)
        self.assertEqual(report["no_show"], 1)
        self.assertAlmostEqual(report["show_rate"], 0.5)
        self.assertEqual(report["show_rate_denominator"], 2)

    def test_retention(self):
        self.student()
        lapsed = self.student(plan=False)
        self.svc.sell_membership(lapsed["id"], self.monthly["id"],
                                 starts_on="2025-11-01")
        report = self.reports.retention(on_date="2026-02-02")
        self.assertEqual(report["with_current_membership"], 1)
        self.assertEqual(report["lapsed_without_renewal"], 1)
        self.assertAlmostEqual(report["retention_rate"], 0.5)

    def test_rank_distribution(self):
        self.student(rank="green")
        self.student(rank="green")
        self.student(rank="white", discipline="judo")
        dist = self.reports.rank_distribution()
        self.assertEqual(dist["by_discipline_rank"]["karate:green"], 2)
        self.assertEqual(dist["active_students"], 3)

    def test_expiring_waivers(self):
        self.student(waiver_expires_on="2026-02-20")
        self.student(waiver_expires_on="2028-12-31")
        report = self.reports.expiring(30, on_date="2026-02-02")
        self.assertEqual(len(report["waivers"]), 1)
        self.assertFalse(report["waivers"][0]["expired"])

    def test_expiring_flags_already_expired(self):
        self.student(waiver_signed_on="2025-01-05", waiver_expires_on="2026-01-01")
        report = self.reports.expiring(30, on_date="2026-02-02")
        self.assertTrue(report["waivers"][0]["expired"])

    def test_grading_report_empty(self):
        report = self.reports.grading()
        self.assertIsNone(report["pass_rate"])
        self.assertEqual(report["pass_rate_denominator"], 0)

    def test_summary_shape(self):
        self.student()
        summary = self.reports.summary()
        self.assertEqual(summary["students_active"], 1)
        self.assertIn("revenue_month", summary)


class TestCsvIo(DojoTestCase):
    def test_export_students_csv(self):
        self.student(name="Csv Person")
        text = export_table_csv(self.svc, "students")
        self.assertIn("Csv Person", text)
        self.assertTrue(text.startswith("id,name,"))

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            export_table_csv(self.svc, "secrets")

    def test_import_students(self):
        text = ("name,email,discipline,rank,waiver_expires_on\n"
                "Imported One,one@example.com,judo,yellow,2028-12-31\n"
                "Imported Two,two@example.com,bjj,blue,2028-12-31\n")
        result = import_students_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 2)
        self.assertEqual(result["errors"], [])

    def test_import_students_row_errors_collected(self):
        text = ("name,discipline\n"
                "Good One,karate\n"
                "Bad One,capoeira\n")
        result = import_students_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["line"], 3)

    def test_import_students_missing_name_column(self):
        with self.assertRaises(ValidationError):
            import_students_csv(self.svc, "email\na@b.com\n")

    def test_import_products(self):
        text = ("sku,name,category,price_cents,stock\n"
                "GI-1,Gi One,gi,5900,4\n")
        result = import_products_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(result["created"][0]["stock"], 4)

    def test_import_products_bad_price(self):
        text = "sku,name,price_cents\nGI-1,Gi One,cheap\n"
        result = import_products_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 0)
        self.assertEqual(len(result["errors"]), 1)


class TestBackupRestore(DojoTestCase):
    def test_backup_restore_round_trip(self):
        s = self.student(name="Backup Person")
        self.book(student=s)
        data = backup_dict(self.svc)
        other = DojoService(":memory:")
        try:
            result = restore_backup(other, data)
            self.assertGreater(result["rows"], 0)
            names = [x["name"] for x in other.list_students()]
            self.assertIn("Backup Person", names)
            self.assertEqual(len(other.list_bookings()), 1)
        finally:
            other.close()

    def test_write_backup_atomic_file(self):
        self.student()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "backup.json")
            write_backup(self.svc, path)
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertIn("students", data["tables"])
            self.assertEqual(os.listdir(tmp), ["backup.json"])

    def test_restore_rejects_bad_json(self):
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, "{not json")

    def test_restore_rejects_unknown_table(self):
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, {"tables": {"secrets": []}})

    def test_restore_rejects_unknown_column(self):
        data = backup_dict(self.svc)
        data["tables"]["students"] = [{"id": 1, "password": "x"}]
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, data)

    def test_restore_fk_violation_rolls_back(self):
        self.student(name="Keep Me")
        data = backup_dict(self.svc)
        data["tables"]["bookings"] = [{
            "id": 99, "session_id": 999, "student_id": 999,
            "status": "confirmed", "credits_used": 0,
            "membership_id": None, "invoice_id": None,
            "checked_in_at": "", "created_at": ""}]
        with self.assertRaises(Exception):
            restore_backup(self.svc, data)
        names = [x["name"] for x in self.svc.list_students()]
        self.assertIn("Keep Me", names)


class TestDemoSeed(DojoTestCase):
    def test_seed_demo(self):
        fresh = DojoService(":memory:")
        try:
            with open(DEMO_PATH, encoding="utf-8") as fh:
                counts = seed_demo(fresh, json.load(fh))
        finally:
            fresh.close()
        self.assertEqual(counts["areas"], 4)
        self.assertEqual(counts["instructors"], 3)
        self.assertEqual(counts["students"], 3)
        self.assertEqual(counts["sessions"], 3)
        self.assertEqual(counts["products"], 3)


class TestCli(DojoTestCase):
    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_init_and_seed_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            code, out, _ = self._run_cli(["--db", db, "init"])
            self.assertEqual(code, 0)
            self.assertIn("business_name", out)
            code, out, _ = self._run_cli(
                ["--db", db, "seed-demo", DEMO_PATH])
            self.assertEqual(code, 0)
            self.assertIn('"students": 3', out)
            code, out, _ = self._run_cli(
                ["--db", db, "report", "summary"])
            self.assertEqual(code, 0)
            self.assertIn("students_active", out)

    def test_cli_add_student_and_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            code, out, _ = self._run_cli(
                ["--db", db, "add-student", "Cli Person",
                 "--waiver-expires-on", "2028-12-31"])
            self.assertEqual(code, 0)
            self.assertIn("Cli Person", out)
            code, out, _ = self._run_cli(["--db", db, "list-students"])
            self.assertEqual(code, 0)
            self.assertIn("Cli Person", out)

    def test_cli_error_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            code, _, err = self._run_cli(
                ["--db", db, "balance", "9999"])
            self.assertEqual(code, 1)
            self.assertIn("error:", err)

    def test_cli_no_command(self):
        code, out, _ = self._run_cli([])
        self.assertEqual(code, 2)


class TestWeb(DojoTestCase):
    def test_dashboard_escapes_html(self):
        self.svc.set_setting("business_name",
                             "<script>alert(1)</script>")
        page = render_dashboard(self.svc)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_students_page_escapes_names(self):
        self.student(name="<b>Evil</b>")
        page = render_students(self.svc)
        self.assertNotIn("<b>Evil</b>", page)
        self.assertIn("&lt;b&gt;", page)

    def test_http_server_endpoints(self):
        self.student()
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            for path in ("/", "/students", "/sessions", "/reports",
                         "/api/summary", "/health"):
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}{path}",
                        timeout=5) as resp:
                    self.assertEqual(resp.status, 200, path)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
