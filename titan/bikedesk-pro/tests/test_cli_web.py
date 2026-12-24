import http.client
import json
import os
import tempfile
import threading
import unittest

from helpers import make_service, seed_catalog, seed_customer
from bikedesk.cli import COMMANDS, main
from bikedesk.errors import BikeDeskError
from bikedesk.web import render_dashboard, serve


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        return main(["--db", self.db, *args])

    def test_command_count(self):
        self.assertGreaterEqual(len(COMMANDS), 130)
        names = [c[0] for c in COMMANDS]
        self.assertEqual(len(names), len(set(names)))

    def test_version_and_settings(self):
        self.assertEqual(self.run_cli("version"), 0)
        self.assertEqual(self.run_cli("settings"), 0)
        self.assertEqual(
            self.run_cli("settings-set", "shop_name=Loop Cycles"), 0)

    def test_full_job_flow_via_cli(self):
        self.assertEqual(self.run_cli(
            "customer-add", "Maya Chen", "--phone", "555-0111",
            "--email", "maya@example.com",
            "--credit-limit-cents", "100000"), 0)
        self.assertEqual(self.run_cli(
            "labor-add", "TUNE", "Full tune-up", "--job-kind",
            "tune_up", "--flat-cents", "8500"), 0)
        self.assertEqual(self.run_cli(
            "bike-add", "--customer-id", "1", "--serial", "WTU123",
            "--brand", "Trek", "--declared-value-cents", "120000"), 0)
        self.assertEqual(self.run_cli(
            "job-create", "1", "1", "tune_up",
            '[{"service_code": "TUNE"}]'), 0)
        self.assertEqual(self.run_cli("job-advance", "1",
                                      "diagnosed"), 0)
        self.assertEqual(self.run_cli("job-set-estimate", "1",
                                      "8500"), 0)
        self.assertEqual(self.run_cli("job-approve-estimate", "1"), 0)
        self.assertEqual(self.run_cli("job-collect-deposit", "1"), 0)
        self.assertEqual(self.run_cli("job-advance", "1",
                                      "in_repair"), 0)
        self.assertEqual(self.run_cli("job-advance", "1",
                                      "quality_check"), 0)
        # QC gate refuses ready before a passing check.
        self.assertEqual(self.run_cli("job-advance", "1", "ready"), 2)
        self.assertEqual(self.run_cli("job-qc-log", "1", "95"), 0)
        self.assertEqual(self.run_cli("job-advance", "1", "ready"), 0)
        self.assertEqual(self.run_cli(
            "payment-record", "job", "1", "5950"), 0)
        self.assertEqual(self.run_cli("invoice-issue", "job", "1"), 0)
        self.assertEqual(self.run_cli("job-deliver", "1"), 0)
        self.assertEqual(self.run_cli("summary"), 0)

    def test_domain_error_exit_code_2(self):
        self.assertEqual(self.run_cli("customer-show", "999"), 2)

    def test_demo_seed_and_backup_restore(self):
        self.assertEqual(self.run_cli("demo-seed"), 0)
        self.assertEqual(self.run_cli("demo-seed"), 0)  # no-op
        backup = os.path.join(self.tmp.name, "backup.json")
        self.assertEqual(self.run_cli("backup", "--out", backup), 0)
        other_db = os.path.join(self.tmp.name, "other.db")
        self.assertEqual(main(["--db", other_db, "restore", backup]),
                         0)
        self.assertEqual(main(["--db", other_db, "summary"]), 0)

    def test_csv_export_import_via_cli(self):
        self.assertEqual(self.run_cli("demo-seed"), 0)
        out = os.path.join(self.tmp.name, "customers.csv")
        self.assertEqual(self.run_cli("csv-export", "customers",
                                      "--out", out), 0)
        other_db = os.path.join(self.tmp.name, "other.db")
        self.assertEqual(main(["--db", other_db, "csv-import",
                               "customers", out]), 0)

    def test_missing_file_exit_code(self):
        self.assertEqual(self.run_cli("restore", "/nonexistent/x.json"),
                         2)

    def test_reports_via_cli(self):
        self.assertEqual(self.run_cli("demo-seed"), 0)
        for name in ("report-revenue", "report-wip",
                     "report-inventory", "report-end-of-day"):
            self.assertEqual(self.run_cli(name), 0, name)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_customer(self.s)
        self.server = serve(self.s, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        body = response.read().decode()
        conn.close()
        return response.status, body

    def test_dashboard_html(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("BikeDesk Pro", body)

    def test_health_and_api(self):
        status, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")
        status, body = self.request("GET", "/api/summary")
        self.assertEqual(json.loads(body)["customers"], 1)

    def test_not_found(self):
        status, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)

    def test_post_rejected_read_only(self):
        status, _ = self.request("POST", "/")
        self.assertEqual(status, 405)

    def test_foreign_host_rejected(self):
        status, _ = self.request("GET", "/",
                                 headers={"Host": "evil.example.com"})
        self.assertEqual(status, 400)

    def test_non_localhost_bind_refused(self):
        with self.assertRaises(BikeDeskError):
            serve(self.s, host="0.0.0.0", port=0)

    def test_dashboard_escapes_html(self):
        self.s.update_settings(shop_name="<script>alert(1)</script>")
        body = render_dashboard(self.s)
        self.assertNotIn("<script>alert", body)
        self.assertIn("&lt;script&gt;", body)


if __name__ == "__main__":
    unittest.main()
