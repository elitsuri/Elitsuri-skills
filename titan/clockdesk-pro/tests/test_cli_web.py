import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout

from helpers import make_service, seed_catalog, seed_customer
from clockdesk.cli import COMMANDS, main
from clockdesk.errors import ValidationError
from clockdesk.web import render_dashboard, serve


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_command_count_over_100(self):
        self.assertGreaterEqual(len(COMMANDS), 100)
        names = [c[0] for c in COMMANDS]
        self.assertEqual(len(names), len(set(names)))

    def test_help_exits_zero(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("customer-add", out.getvalue())

    def test_no_command_prints_help(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("ClockDesk", out)

    def test_version_command(self):
        code, out, _ = self.run_cli("version")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["app"], "clockdesk-pro")

    def test_end_to_end_flow(self):
        code, out, _ = self.run_cli(
            "customer-add", "Eleanor Hart", "--phone", "555-0141",
            "--email", "eleanor@example.com",
            "--credit-limit-cents", "200000")
        self.assertEqual(code, 0)
        customer_id = json.loads(out)["id"]
        code, out, _ = self.run_cli(
            "service-add", "OVERHAUL", "Full overhaul",
            "--category", "overhaul", "--price-cents", "85000")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli(
            "clock-add", "--customer-id", str(customer_id),
            "--type", "longcase", "--maker", "Grignion",
            "--circa-year", "1765",
            "--declared-value-cents", "1200000")
        self.assertEqual(code, 0)
        clock_id = json.loads(out)["id"]
        code, out, _ = self.run_cli(
            "job-create", str(customer_id), str(clock_id),
            "full_overhaul",
            '[{"service_code": "OVERHAUL", "quantity": 1}]')
        self.assertEqual(code, 0)
        job = json.loads(out)
        self.assertEqual(job["ticket_number"], "JOB-000001")
        for args in (("job-advance", "1", "assessment"),
                     ("job-approve-estimate", "1"),
                     ("deposit-collect", "1"),
                     ("job-advance", "1", "in_workshop"),
                     ("job-advance", "1", "testing")):
            code, _, err = self.run_cli(*args)
            self.assertEqual(code, 0, err)
        # Regulation gate blocks ready without readings.
        code, _, err = self.run_cli("job-advance", "1", "ready")
        self.assertEqual(code, 2)
        self.assertIn("regulation", err)
        code, out, _ = self.run_cli("summary")
        self.assertEqual(json.loads(out)["jobs_active"], 1)

    def test_domain_error_exit_code_2(self):
        code, _, err = self.run_cli("customer-show", "999")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["code"], "NOT_FOUND")

    def test_demo_seed_and_reports(self):
        code, out, err = self.run_cli("demo-seed")
        self.assertEqual(code, 0, err)
        counts = json.loads(out)
        self.assertEqual(counts["customers"], 4)
        self.assertEqual(counts["jobs"], 3)
        for report in ("summary", "report-revenue", "report-jobs",
                       "report-clocks", "report-inventory",
                       "report-technicians", "report-end-of-day"):
            code, _, err = self.run_cli(report)
            self.assertEqual(code, 0, f"{report}: {err}")

    def test_export_import_backup_restore_via_cli(self):
        self.run_cli("demo-seed")
        csv_path = os.path.join(self.tmp.name, "customers.csv")
        code, _, err = self.run_cli("export", "customers",
                                    "--out", csv_path)
        self.assertEqual(code, 0, err)
        with open(csv_path, encoding="utf-8") as handle:
            self.assertIn("Eleanor Hart", handle.read())
        backup_path = os.path.join(self.tmp.name, "backup.json")
        code, _, err = self.run_cli("backup", "--out", backup_path)
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("restore", backup_path)
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["restored"])

    def test_settings_set_via_cli(self):
        code, out, _ = self.run_cli(
            "settings-set", "shop_name=Heritage Clocks",
            "vat_bps=1000")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["vat_bps"], "1000")


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        seed_customer(self.svc)

    def test_dashboard_renders(self):
        html = render_dashboard(self.svc)
        self.assertIn("ClockDesk Pro", html)
        self.assertIn("active jobs", html)

    def test_dashboard_escapes_html(self):
        self.svc.update_settings(shop_name="<script>alert(1)</script>")
        html = render_dashboard(self.svc)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_serve_refuses_non_localhost(self):
        with self.assertRaises(ValidationError):
            serve(self.svc, host="0.0.0.0", port=8765)

    def test_http_endpoints(self):
        server = serve(self.svc, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health",
                    timeout=5) as response:
                payload = json.loads(response.read())
            self.assertEqual(payload["status"], "ok")
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/summary",
                    timeout=5) as response:
                summary = json.loads(response.read())
            self.assertEqual(summary["customers"], 1)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/",
                    timeout=5) as response:
                self.assertIn(b"ClockDesk", response.read())
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
