import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from timedesk.cli import main


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "td.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def seed_client_project(self):
        self.run_cli("add-client", "Northwind Studio")
        self.run_cli("add-project", "1", "Brand website",
                     "--rate", "280", "--rounding", "6")


class CliBasicTests(CliTestCase):
    def test_init(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("Database ready", out)

    def test_seed_demo_then_dashboard(self):
        code, out, _ = self.run_cli("seed-demo")
        self.assertEqual(code, 0)
        self.assertIn("3 clients", out)
        code, out, _ = self.run_cli("seed-demo")
        self.assertIn("already seeded", out)
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("Unbilled:", out)

    def test_add_client_and_list(self):
        code, out, _ = self.run_cli("add-client", "Acme", "--email", "a@b.co")
        self.assertEqual(code, 0)
        self.assertIn("Client #1: Acme", out)
        _, out, _ = self.run_cli("clients")
        self.assertIn("Acme <a@b.co>", out)

    def test_duplicate_client_exit_1(self):
        self.run_cli("add-client", "Acme")
        code, _, err = self.run_cli("add-client", "Acme")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_add_project_and_list(self):
        self.seed_client_project()
        _, out, _ = self.run_cli("projects")
        self.assertIn("Brand website", out)
        self.assertIn("₪280.00/h", out)

    def test_json_output(self):
        self.seed_client_project()
        code, out, _ = self.run_cli("--json", "projects")
        # --json is a global flag and must precede the subcommand; the
        # helper puts --db first, so this becomes: --db X --json projects
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data[0]["hourly_rate"], "280.00")


class CliTimerTests(CliTestCase):
    def setUp(self):
        super().setUp()
        self.seed_client_project()

    def test_start_status_stop_flow(self):
        code, out, _ = self.run_cli(
            "start", "1", "--description", "Layout",
            "--at", "2026-12-19T09:00:00+00:00")
        self.assertEqual(code, 0)
        self.assertIn("Timer started", out)
        _, out, _ = self.run_cli("status", "--at", "2026-12-19T10:35:00+00:00")
        self.assertIn("Running: Northwind Studio / Brand website", out)
        self.assertIn("Elapsed: 1:35:00", out)
        code, out, _ = self.run_cli("stop", "--at", "2026-12-19T10:35:00+00:00")
        self.assertEqual(code, 0)
        self.assertIn("₪448.00", out)
        _, out, _ = self.run_cli("status")
        self.assertIn("No timer running", out)

    def test_double_start_fails_and_switch_works(self):
        self.run_cli("start", "1", "--at", "2026-12-19T09:00:00+00:00")
        code, _, err = self.run_cli("start", "1")
        self.assertEqual(code, 1)
        self.assertIn("already running", err)
        code, out, _ = self.run_cli(
            "start", "1", "--switch", "--at", "2026-12-19T10:00:00+00:00")
        self.assertEqual(code, 0)
        self.assertIn("Stopped previous timer", out)

    def test_stop_and_discard_when_idle_fail(self):
        self.assertEqual(self.run_cli("stop")[0], 1)
        self.assertEqual(self.run_cli("discard")[0], 1)

    def test_discard_flow(self):
        self.run_cli("start", "1", "--at", "2026-12-19T09:00:00+00:00")
        code, out, _ = self.run_cli("discard")
        self.assertEqual(code, 0)
        self.assertIn("nothing saved", out)
        _, out, _ = self.run_cli("entries")
        self.assertIn("No entries", out)


class CliEntryReportTests(CliTestCase):
    def setUp(self):
        super().setUp()
        self.seed_client_project()
        self.run_cli("add-entry", "1", "--date", "2026-12-19",
                     "--minutes", "95", "--description", "Layout")

    def test_entries_listing(self):
        _, out, _ = self.run_cli("entries", "--month", "2026-12")
        self.assertIn("Layout", out)
        self.assertIn("1.60h", out)

    def test_report_text(self):
        code, out, _ = self.run_cli("report", "--client", "1",
                                    "--month", "2026-12")
        self.assertEqual(code, 0)
        self.assertIn("Subtotal before VAT: ₪448.00", out)
        self.assertIn("VAT 18%: ₪80.64", out)
        self.assertIn("Total including VAT: ₪528.64", out)

    def test_report_html_file(self):
        path = os.path.join(self.tmp.name, "report.html")
        code, out, _ = self.run_cli("report", "--client", "1",
                                    "--month", "2026-12",
                                    "--format", "html", "--out", path)
        self.assertEqual(code, 0)
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn('dir="rtl"', content)

    def test_report_pdf_file(self):
        path = os.path.join(self.tmp.name, "report.pdf")
        code, _, _ = self.run_cli("report", "--client", "1",
                                  "--month", "2026-12",
                                  "--format", "pdf", "--out", path)
        self.assertEqual(code, 0)
        with open(path, "rb") as fh:
            self.assertTrue(fh.read().startswith(b"%PDF-"))

    def test_report_mark_billed(self):
        code, _, err = self.run_cli("report", "--client", "1",
                                    "--month", "2026-12", "--mark-billed")
        self.assertEqual(code, 0)
        self.assertIn("Marked 1 entry", err)
        _, out, _ = self.run_cli("entries", "--unbilled")
        self.assertIn("No entries", out)

    def test_delete_entry(self):
        code, out, _ = self.run_cli("delete-entry", "1")
        self.assertEqual(code, 0)
        self.assertIn("deleted", out)
        self.assertEqual(self.run_cli("delete-entry", "1")[0], 1)

    def test_export_import_round_trip(self):
        path = os.path.join(self.tmp.name, "entries.csv")
        code, _, _ = self.run_cli("export", "entries", "--out", path)
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("import", "entries", path)
        self.assertEqual(code, 0)
        self.assertIn("0 created, 1 skipped", out)

    def test_alerts_command(self):
        # Sunday 2026-12-20 11:00 UTC, nothing started that day (entry
        # is on the 19th) -> NO_TIMER_TODAY.
        _, out, _ = self.run_cli("alerts", "--at", "2026-12-20T11:00:00+00:00")
        self.assertIn("NO_TIMER_TODAY", out)

    def test_config_show_and_set(self):
        _, out, _ = self.run_cli("config")
        self.assertIn("long_timer_hours = 4", out)
        code, out, _ = self.run_cli("config", "long_timer_hours", "2")
        self.assertEqual(code, 0)
        self.assertIn("long_timer_hours = 2", out)
        self.assertEqual(self.run_cli("config", "bogus", "1")[0], 1)

    def test_set_rate(self):
        code, out, _ = self.run_cli("set-rate", "1", "--rate", "300")
        self.assertEqual(code, 0)
        self.assertIn("₪300.00/h", out)

    def test_bad_month_fails(self):
        code, _, err = self.run_cli("report", "--client", "1",
                                    "--month", "2026-13")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
