"""CLI end-to-end and localhost dashboard."""
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import FrameTestCase
from framedesk.cli import COMMANDS, main
from framedesk.errors import ValidationError
from framedesk.web import render_dashboard, serve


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

    def run_json(self, *args):
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_command_count_over_100(self):
        self.assertGreaterEqual(len(COMMANDS), 100)

    def test_command_names_unique(self):
        names = [c[0] for c in COMMANDS]
        self.assertEqual(len(names), len(set(names)))

    def test_version(self):
        result = self.run_json("version")
        self.assertEqual(result["app"], "framedesk-pro")

    def test_demo_seed(self):
        result = self.run_json("demo-seed")
        self.assertEqual(result["jobs"], 3)
        summary = self.run_json("summary")
        self.assertEqual(summary["shop_name"],
                         "Atelier Frame Studio")

    def test_demo_seed_twice_rejected(self):
        self.run_json("demo-seed")
        code, _, err = self.run_cli("demo-seed")
        self.assertEqual(code, 2)
        self.assertIn("error", err)

    def test_full_workflow(self):
        self.run_json("service-add", "FRAME", "Framing",
                      "--category", "joining",
                      "--price-cents", "12000")
        customer = self.run_json(
            "customer-add", "Ada", "--phone", "555-0101",
            "--credit-limit-cents", "500000")
        moulding = self.run_json(
            "inventory-add", "MOULD-30", "Oak moulding",
            "--category", "moulding", "--unit", "mm",
            "--price-basis", "per_meter", "--quantity", "60000",
            "--retail-price-cents", "1800",
            "--profile-width-mm", "30")
        art = self.run_json(
            "artwork-add", "--customer-id", str(customer["id"]),
            "--title", "Harbour", "--width-mm", "400",
            "--height-mm", "300",
            "--declared-value-cents", "80000")
        job = self.run_json(
            "job-create", str(customer["id"]), str(art["id"]),
            "custom_frame", '[{"service_code":"FRAME"}]',
            "--mat-border-mm", "60", "--moulding-width-mm", "30",
            "--moulding-item-id", str(moulding["id"]))
        self.assertEqual(job["ticket_number"], "FRM-000001")
        self.run_json("job-advance", str(job["id"]), "design")
        self.run_json("job-approve-estimate", str(job["id"]))
        self.run_json("deposit-collect", str(job["id"]))
        self.run_json("job-advance", str(job["id"]), "cutting")
        cuts = self.run_json("job-cut-materials", str(job["id"]))
        self.assertEqual(len(cuts), 1)
        self.run_json("job-advance", str(job["id"]), "assembly")
        self.run_json("job-advance", str(job["id"]),
                      "quality_check")
        self.run_json("qc-log", str(job["id"]), "1")
        self.run_json("job-advance", str(job["id"]), "ready")
        detail = self.run_json("job-detail", str(job["id"]))
        self.run_json("payment-add",
                      str(detail["balance_cents"]),
                      "--job-id", str(job["id"]))
        invoice = self.run_json("invoice-issue", "--job-id",
                                str(job["id"]))
        self.assertEqual(invoice["status"], "paid")
        delivered = self.run_json("job-deliver", str(job["id"]))
        self.assertEqual(delivered["status"], "delivered")

    def test_geometry_command(self):
        geo = self.run_json("geometry", "400", "300",
                            "--mat-border-mm", "60",
                            "--moulding-width-mm", "30")
        self.assertEqual(geo["outer_width_mm"], 580)
        self.assertEqual(geo["glass_width_mm"], 518)

    def test_price_quote_command(self):
        quote = self.run_json(
            "price-quote", "400", "300", "--mat-border-mm", "60",
            "--moulding-price-per-meter-cents", "1800")
        self.assertEqual(quote["moulding_cents"], 4223)

    def test_domain_error_exit_code(self):
        code, _, err = self.run_cli("customer-show", "999")
        self.assertEqual(code, 2)
        self.assertIn("NOT_FOUND", err)

    def test_settings_round_trip(self):
        self.run_json("settings-set", "shop_name=My Studio",
                      "deposit_percent=25")
        settings = self.run_json("settings")
        self.assertEqual(settings["shop_name"], "My Studio")
        self.assertEqual(settings["deposit_percent"], "25")

    def test_bad_setting_rejected(self):
        code, _, _ = self.run_cli("settings-set", "vat_bps=99999")
        self.assertEqual(code, 2)

    def test_export_csv_command(self):
        self.run_json("customer-add", "Ada", "--phone", "555-0101")
        code, out, _ = self.run_cli("export", "customers")
        self.assertEqual(code, 0)
        self.assertIn("Ada", out)

    def test_backup_restore_commands(self):
        self.run_json("demo-seed")
        backup_path = os.path.join(self.tmp.name, "backup.json")
        self.run_json("backup", "--out", backup_path)
        self.assertTrue(os.path.exists(backup_path))
        result = self.run_json("restore", backup_path)
        self.assertEqual(result["restored"]["jobs"], 3)


class WebTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()
        self.ready_job(items=self.items)

    def test_dashboard_renders(self):
        html = render_dashboard(self.service)
        self.assertIn("FrameDesk Pro", html)
        self.assertIn("FRM-000001", html)

    def test_dashboard_escapes_html(self):
        self.service.update_settings(
            shop_name="<script>alert(1)</script>")
        html = render_dashboard(self.service)
        self.assertNotIn("<script>alert(1)</script>", html)

    def test_non_localhost_binding_refused(self):
        with self.assertRaises(ValidationError):
            serve(self.service, host="0.0.0.0", port=0)

    def test_http_endpoints(self):
        server = serve(self.service, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            def get(path, host=None):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                headers = {"Host": host} if host else {}
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                body = response.read().decode()
                conn.close()
                return response.status, body

            status, body = get("/health")
            self.assertEqual(status, 200)
            self.assertIn("framedesk-pro", body)
            status, body = get("/api/summary")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["jobs_active"], 1)
            status, _ = get("/api/jobs?status=ready")
            self.assertEqual(status, 200)
            status, _ = get("/nope")
            self.assertEqual(status, 404)
            status, _ = get("/", host="evil.example.com")
            self.assertEqual(status, 403)
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=5)
            conn.request("POST", "/api/summary", body="{}")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 405)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
