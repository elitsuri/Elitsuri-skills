import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import make_service, seed_catalog, seed_customer
from keydesk.cli import COMMANDS, main
from keydesk.web import make_handler, render_dashboard


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "shop.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_command_count(self):
        self.assertGreaterEqual(len(COMMANDS), 110)
        names = [name for name, _h, _a, _f in COMMANDS]
        self.assertEqual(len(names), len(set(names)))

    def test_demo_and_summary_flow(self):
        code, out, _ = self.run_cli("demo")
        self.assertEqual(code, 0, out)
        code, out, _ = self.run_cli("report-summary")
        summary = json.loads(out)
        self.assertGreater(summary["jobs_total"], 0)
        code, out, _ = self.run_cli("demo")  # idempotent
        self.assertTrue(json.loads(out)["already_present"])

    def test_full_job_flow(self):
        self.run_cli("customer-add", "--name", "Emma Wilson",
                     "--phone", "555-0201")
        self.run_cli("service-add", "--code", "KEY-HOUSE",
                     "--name", "House key", "--category",
                     "key_cutting", "--unit", "key",
                     "--price-cents", "900")
        code, out, err = self.run_cli(
            "job-create", "--customer-id", "1", "--kind",
            "key_cutting", "--lines",
            '[{"service_code": "KEY-HOUSE", "quantity": 2}]',
            "--key-type", "house", "--key-origin", "duplication")
        self.assertEqual(code, 0, err)
        job = json.loads(out)
        self.assertEqual(job["ticket_number"], "J-000001")
        code, out, _ = self.run_cli("deposit-collect", "--job-id",
                                    "1")
        self.assertEqual(json.loads(out)["amount_cents"], 900)
        code, out, _ = self.run_cli("payment-add", "--job-id", "1",
                                    "--amount-cents", "900")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("invoice-issue", "--job-id", "1")
        self.assertEqual(json.loads(out)["number"], "INV-000001")
        code, out, _ = self.run_cli("report-end-of-day")
        self.assertEqual(code, 0)

    def test_error_exit_code_and_json(self):
        code, _out, err = self.run_cli("customer-show", "--id",
                                       "999")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(err)["code"], "NOT_FOUND")

    def test_backup_restore_export_via_cli(self):
        self.run_cli("demo")
        code, out, _ = self.run_cli("backup")
        self.assertEqual(code, 0)
        backup_path = os.path.join(self.tmp.name, "backup.json")
        with open(backup_path, "w", encoding="utf-8") as handle:
            handle.write(out)
        other_db = os.path.join(self.tmp.name, "other.db")
        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            code = main(["--db", other_db, "restore", "--file",
                         backup_path])
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("export", "--kind", "customers")
        self.assertIn("Emma Wilson", out)

    def test_corrupt_db_refused(self):
        bad = os.path.join(self.tmp.name, "bad.db")
        with open(bad, "wb") as handle:
            handle.write(b"not a database at all")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", bad, "init"])
        self.assertEqual(code, 1)
        self.assertIn("refusing", err.getvalue())


class WebTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)

    def test_dashboard_renders_and_escapes(self):
        self.s.add_customer("<script>alert(1)</script>",
                            phone="555-6666")
        self.s.update_settings(shop_name="<b>Keys</b> & Co")
        html = render_dashboard(self.s)
        self.assertIn("&lt;b&gt;Keys&lt;/b&gt; &amp; Co", html)
        self.assertNotIn("<script>alert", html)
        self.assertIn("KeyDesk Pro dashboard", html)

    def test_handler_host_and_method_rules(self):
        handler_cls = make_handler(self.s)

        class Fake(handler_cls):
            def __init__(self, host, path="/", command="GET"):
                self.headers = {"Host": host}
                self.path = path
                self.command = command
                self.sent = []
                self.wfile = io.BytesIO()

            def send_response(self, status):
                self.sent.append(status)

            def send_header(self, *args):
                pass

            def end_headers(self):
                pass

        ok = Fake("127.0.0.1:8774")
        ok.do_GET()
        self.assertEqual(ok.sent, [200])
        evil = Fake("evil.example.com")
        evil.do_GET()
        self.assertEqual(evil.sent, [403])
        post = Fake("localhost", command="POST")
        post.do_POST()
        self.assertEqual(post.sent, [405])
        missing = Fake("localhost", path="/nope")
        missing.do_GET()
        self.assertEqual(missing.sent, [404])
        health = Fake("localhost", path="/health")
        health.do_GET()
        self.assertEqual(health.sent, [200])


if __name__ == "__main__":
    unittest.main()
