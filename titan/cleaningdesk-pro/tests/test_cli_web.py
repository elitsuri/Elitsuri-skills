"""End-to-end tests for the CLI (cli.py) and web dashboard (web.py).

CLI tests drive ``cleaningdesk.cli.main`` against a temporary database
and capture stdout/stderr.  Web tests run the real server on an
ephemeral localhost port in a thread and talk to it with
``http.client``.  No network beyond localhost, no sleeps.
"""

import http.client
import io
import os
import re
import socket
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from cleaningdesk import services
from cleaningdesk.cli import main
from cleaningdesk.store import Store
from cleaningdesk.web import make_server


def run_cli(db, *argv):
    """Run the CLI with --db before the subcommand; return (code, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", str(db), *argv])
    return code, out.getvalue(), err.getvalue()


def created_id(output, label):
    match = re.search(rf"^{label} (\d+) created", output, re.MULTILINE)
    assert match, f"no '{label} <id> created' in output:\n{output}"
    return int(match.group(1))


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "test.db"

    def cli(self, *argv):
        return run_cli(self.db, *argv)

    def cli_ok(self, *argv):
        code, out, err = self.cli(*argv)
        self.assertEqual(code, 0, f"{argv} failed: {err}\n{out}")
        return out

    def make_client_site_cleaner(self):
        client_id = created_id(self.cli_ok(
            "client-add", "--name", "Acme Offices",
            "--email", "ops@acme.example.com", "--phone", "050-000-0201"),
            "client")
        site_id = created_id(self.cli_ok(
            "site-add", "--client-id", str(client_id), "--name", "HQ",
            "--address", "1 Example Road", "--area-sqm", "200"), "site")
        cleaner_id = created_id(self.cli_ok(
            "cleaner-add", "--name", "Casey Cleaner",
            "--hourly-rate", "45.50"), "cleaner")
        return client_id, site_id, cleaner_id


class TestCliBasics(CliTestCase):
    def test_init_and_empty_lists(self):
        out = self.cli_ok("init")
        self.assertIn("initialized database", out)
        self.assertTrue(self.db.exists())
        self.assertIn("(none)", self.cli_ok("client-list"))
        self.assertIn("(none)", self.cli_ok("job-list"))
        self.assertIn("(none)", self.cli_ok("low-stock"))

    def test_demo_then_dashboard_and_lists(self):
        out = self.cli_ok("demo")
        self.assertIn("demo data seeded", out)
        self.assertIn("clients: 3", out)
        dashboard = self.cli_ok("dashboard")
        self.assertIn("clients: 3", dashboard)
        self.assertIn("outstanding_cents:", dashboard)
        clients = self.cli_ok("client-list")
        self.assertIn("Northwind Offices", clients)
        # Demo is not repeatable.
        code, _, err = self.cli("demo")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_db_env_var_and_db_after_subcommand(self):
        env_db = Path(self.tmp.name) / "env.db"
        with mock.patch.dict(os.environ, {"CLEANINGDESK_DB": str(env_db)}):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["init"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertTrue(env_db.exists())
        # --db after the subcommand is accepted too.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["client-list", "--db", str(self.db)])
        self.assertEqual(code, 0, err.getvalue())

    def test_no_subcommand_is_usage_error(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", str(self.db)])
        self.assertEqual(code, 2)

    def test_missing_required_argument_exits_2(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", str(self.db), "client-add"])
        self.assertEqual(ctx.exception.code, 2)


class TestCliWorkflow(CliTestCase):
    def test_full_plan_job_billing_flow(self):
        client_id, site_id, cleaner_id = self.make_client_site_cleaner()

        self.assertIn("Acme Offices", self.cli_ok("client-list"))
        self.assertIn("Acme Offices",
                      self.cli_ok("client-list", "--search", "acme"))
        self.assertIn("HQ", self.cli_ok(
            "site-list", "--client-id", str(client_id)))
        cleaner_list = self.cli_ok("cleaner-list")
        self.assertIn("Casey Cleaner", cleaner_list)
        self.assertIn("45.50", cleaner_list)  # money formatted

        plan_id = created_id(self.cli_ok(
            "plan-add", "--site-id", str(site_id), "--name", "Weekly HQ",
            "--frequency-days", "7", "--start-date", "2026-01-05",
            "--start-time", "09:00", "--duration-minutes", "120",
            "--price", "100.00",
            "--checklist", "Kitchen", "--checklist", "Bathrooms"), "plan")
        self.assertIn("Weekly HQ", self.cli_ok("plan-list"))

        out = self.cli_ok("generate", "--plan-id", str(plan_id),
                          "--from-date", "2026-01-05",
                          "--to-date", "2026-01-19")
        self.assertIn("created: 3", out)
        job_ids = [int(x) for x in
                   re.search(r"job_ids: ([\d, ]+)", out).group(1).split(",")]
        self.assertEqual(len(job_ids), 3)
        # Generation is idempotent.
        out = self.cli_ok("generate", "--plan-id", str(plan_id),
                          "--from-date", "2026-01-05",
                          "--to-date", "2026-01-19")
        self.assertIn("created: 0", out)
        self.assertIn("skipped_existing: 3", out)

        job_id = job_ids[0]
        self.assertIn("2026-01-05", self.cli_ok("job-list"))
        self.cli_ok("job-assign", str(job_id),
                    "--cleaner-id", str(cleaner_id))
        show = self.cli_ok("job-show", str(job_id))
        self.assertIn("Kitchen", show)
        self.assertIn("status: scheduled", show)

        self.cli_ok("job-start", str(job_id))
        # Undone checklist blocks completion without --force.
        code, _, err = self.cli("job-complete", str(job_id))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        # Tick every checklist item (ids parsed from job-show output).
        show = self.cli_ok("job-show", str(job_id))
        item_ids = []
        for label in ("Kitchen", "Bathrooms"):
            for line in show.splitlines():
                if label in line:
                    item_ids.append(int(re.search(r"(\d+)", line).group(1)))
                    break
        self.assertEqual(len(item_ids), 2)
        for item_id in item_ids:
            self.assertIn("done", self.cli_ok("checklist-done", str(item_id)))
        out = self.cli_ok("job-complete", str(job_id))
        self.assertIn("completed", out)
        # Terminal state cannot transition again.
        code, _, _ = self.cli("job-start", str(job_id))
        self.assertEqual(code, 1)

        # Bill 100.00 net + 18% tax = 118.00, pay in two instalments.
        charge_id = created_id(self.cli_ok("bill-job", str(job_id)), "charge")
        show = self.cli_ok("charge-show", str(charge_id))
        self.assertIn("total_cents: 118.00", show)
        self.assertIn("status: open", show)
        self.cli_ok("pay", str(charge_id), "--amount", "18.00",
                    "--method", "cash", "--reference", "rcpt-1")
        show = self.cli_ok("charge-show", str(charge_id))
        self.assertIn("status: partial", show)
        self.assertIn("outstanding_cents: 100.00", show)
        # Overpayment is rejected.
        code, _, err = self.cli("pay", str(charge_id), "--amount", "100.01")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.cli_ok("pay", "--charge-id", str(charge_id),
                    "--amount", "100.00")
        show = self.cli_ok("charge-show", str(charge_id))
        self.assertIn("status: paid", show)
        self.assertIn("outstanding_cents: 0.00", show)
        self.assertIn("paid", self.cli_ok("charge-list",
                                          "--status", "paid"))
        statement = self.cli_ok("statement", str(client_id))
        self.assertIn("Acme Offices", statement)

    def test_manual_job_cancel_and_no_access(self):
        _, site_id, _ = self.make_client_site_cleaner()
        job_id = created_id(self.cli_ok(
            "job-add", "--site-id", str(site_id), "--date", "2026-02-02",
            "--start-time", "10:00", "--duration-minutes", "60",
            "--price", "80.00"), "job")
        self.assertIn("cancelled", self.cli_ok("job-cancel", str(job_id)))
        job_id = created_id(self.cli_ok(
            "job-add", "--site-id", str(site_id), "--date", "2026-02-03",
            "--start-time", "10:00", "--duration-minutes", "60",
            "--price", "80.00"), "job")
        self.assertIn("no_access",
                      self.cli_ok("job-no-access", str(job_id)))
        code, _, _ = self.cli("job-complete", str(job_id), "--force")
        self.assertEqual(code, 1)

    def test_supplies_issues_inspection(self):
        _, site_id, _ = self.make_client_site_cleaner()
        job_id = created_id(self.cli_ok(
            "job-add", "--site-id", str(site_id), "--date", "2026-02-02",
            "--start-time", "10:00", "--duration-minutes", "60",
            "--price", "80.00"), "job")
        self.cli_ok("job-complete", str(job_id), "--force")

        supply_id = created_id(self.cli_ok(
            "supply-add", "--name", "Floor cleaner", "--unit", "bottle",
            "--stock-qty", "5", "--reorder-level", "2",
            "--unit-cost", "12.50"), "supply")
        self.assertIn("Floor cleaner", self.cli_ok("supply-list"))
        self.assertIn("(none)", self.cli_ok("low-stock"))
        self.cli_ok("supply-consume", "--job-id", str(job_id),
                    "--supply-id", str(supply_id), "--qty", "3")
        self.assertIn("Floor cleaner", self.cli_ok("low-stock"))
        self.cli_ok("supply-adjust", str(supply_id), "--delta", "10",
                    "--reason", "restock")
        self.assertIn("(none)", self.cli_ok("low-stock"))
        # Stock cannot go negative.
        code, _, _ = self.cli("supply-adjust", str(supply_id),
                              "--delta", "-999", "--reason", "oops")
        self.assertEqual(code, 1)

        inspection = self.cli_ok(
            "inspect-add", "--job-id", str(job_id),
            "--inspector", "Pat Inspector", "--score", "88")
        self.assertIn("inspection", inspection)
        self.assertIn("88", inspection)

        issue_id = created_id(self.cli_ok(
            "issue-add", "--site-id", str(site_id),
            "--description", "Broken lock", "--severity", "high"), "issue")
        self.assertIn("Broken lock",
                      self.cli_ok("issue-list", "--status", "open"))
        self.cli_ok("issue-resolve", str(issue_id))
        self.assertIn("(none)", self.cli_ok("issue-list", "--status", "open"))

    def test_charge_add_and_void(self):
        client_id, _, _ = self.make_client_site_cleaner()
        charge_id = created_id(self.cli_ok(
            "charge-add", "--client-id", str(client_id),
            "--description", "Deep clean", "--net", "200.00",
            "--discount", "20.00"), "charge")
        show = self.cli_ok("charge-show", str(charge_id))
        # (200 - 20) * 1.18 = 212.40
        self.assertIn("total_cents: 212.40", show)
        self.assertIn("void", self.cli_ok("charge-void", str(charge_id)))
        code, _, _ = self.cli("pay", str(charge_id), "--amount", "1.00")
        self.assertEqual(code, 1)

    def test_reports(self):
        self.cli_ok("demo")
        for argv in (
            ("dashboard",),
            ("schedule",),
            ("schedule", "--date-from", "2020-01-01",
             "--date-to", "2030-01-01"),
            ("workload",),
            ("revenue", "--months", "6"),
            ("arrears",),
            ("profitability",),
            ("quality",),
            ("statement", "1"),
        ):
            out = self.cli_ok(*argv)
            self.assertTrue(out.strip(), f"{argv} produced no output")
        revenue = self.cli_ok("revenue", "--months", "3")
        self.assertIn("month", revenue)
        self.assertIn("billed_cents", revenue)


class TestCliExportImport(CliTestCase):
    def test_export_table_stdout_and_file(self):
        self.make_client_site_cleaner()
        out = self.cli_ok("export", "clients")
        self.assertIn("id,name,email", out)
        self.assertIn("Acme Offices", out)
        target = Path(self.tmp.name) / "clients.csv"
        self.cli_ok("export", "clients", "--output", str(target))
        self.assertIn("Acme Offices", target.read_text(encoding="utf-8"))

    def test_export_all_and_import_round_trip(self):
        self.cli_ok("demo")
        out_dir = Path(self.tmp.name) / "dump"
        out = self.cli_ok("export", "--all", "--dir", str(out_dir))
        self.assertIn("exported clients", out)
        self.assertTrue((out_dir / "clients.csv").exists())
        self.assertTrue((out_dir / "jobs.csv").exists())

        other_db = Path(self.tmp.name) / "other.db"
        code, out, err = run_cli(other_db, "import", "clients",
                                 str(out_dir / "clients.csv"))
        self.assertEqual(code, 0, err)
        self.assertIn("imported 3 rows into clients", out)
        code, out, err = run_cli(other_db, "client-list")
        self.assertEqual(code, 0, err)
        self.assertIn("Northwind Offices", out)

    def test_export_formula_injection_guard(self):
        self.cli_ok("client-add", "--name", "=SUM(A1:A2)")
        out = self.cli_ok("export", "clients")
        self.assertIn("'=SUM(A1:A2)", out)

    def test_import_errors(self):
        bad = Path(self.tmp.name) / "bad.csv"
        bad.write_text("wrong,header\n1,2\n", encoding="utf-8")
        code, _, err = self.cli("import", "clients", str(bad))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        code, _, err = self.cli("import", "clients",
                                str(Path(self.tmp.name) / "missing.csv"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_export_argument_errors(self):
        code, _, err = self.cli("export")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        code, _, _ = self.cli("export", "--all")
        self.assertEqual(code, 1)
        code, _, _ = self.cli("export", "no_such_table")
        self.assertEqual(code, 1)


class TestCliErrors(CliTestCase):
    def test_not_found_and_validation_errors(self):
        for argv in (
            ("job-show", "9999"),
            ("charge-show", "9999"),
            ("statement", "9999"),
            ("site-add", "--client-id", "9999", "--name", "Nowhere"),
            ("client-add", "--name", "Bad Email", "--email", "not-an-email"),
            ("generate", "--plan-id", "9999", "--from-date", "2026-01-01",
             "--to-date", "2026-01-31"),
            ("pay", "9999", "--amount", "1.00"),
            ("checklist-done", "9999"),
        ):
            code, _, err = self.cli(*argv)
            self.assertEqual(code, 1, f"{argv} should fail")
            self.assertTrue(err.startswith("error:"), f"{argv}: {err!r}")

    def test_conflicting_job_rejected(self):
        _, site_id, cleaner_id = self.make_client_site_cleaner()
        self.cli_ok("job-add", "--site-id", str(site_id),
                    "--date", "2026-03-02", "--start-time", "09:00",
                    "--duration-minutes", "120", "--price", "100.00",
                    "--cleaner-id", str(cleaner_id))
        code, _, err = self.cli(
            "job-add", "--site-id", str(site_id), "--date", "2026-03-02",
            "--start-time", "10:00", "--duration-minutes", "60",
            "--price", "50.00", "--cleaner-id", str(cleaner_id))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


# ---------------------------------------------------------------------------
# Web tests
# ---------------------------------------------------------------------------

TOKEN = "test-token-1234567890"


class WebTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = str(Path(cls.tmp.name) / "web.db")
        store = Store(cls.db)
        try:
            services.seed_demo(store)
            # A completed, billed job so payment forms have a target.
            client = services.add_client(store, "Web Client")
            site = services.add_site(store, client["id"], "Web Site")
            job = services.add_job(store, site["id"], "2026-01-05",
                                   "09:00", 60, "100.00")
            services.complete_job(store, job["id"], force=True)
            charge = services.bill_job(store, job["id"])
            cls.site_id = site["id"]
            cls.charge_id = charge["id"]
        finally:
            store.close()
        cls.server = make_server(cls.db, host="127.0.0.1", port=0,
                                 token=TOKEN)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read().decode("utf-8", errors="replace")
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def login_cookie(self):
        status, headers, _ = self.request(
            "POST", "/login", body=urlencode({"token": TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";")[0]

    def csrf_from(self, path, headers):
        status, _, body = self.request("GET", path, headers=headers)
        self.assertEqual(status, 200)
        match = re.search(r"name='csrf' value='([0-9a-f]+)'", body)
        self.assertIsNotNone(match, f"no csrf field on {path}")
        return match.group(1)

    def post_form(self, path, fields, headers):
        merged = {"Content-Type": "application/x-www-form-urlencoded"}
        merged.update(headers)
        return self.request("POST", path, body=urlencode(fields),
                            headers=merged)


class TestWebAuth(WebTestCase):
    def test_unauthenticated_root_shows_login(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Log in", body)
        self.assertIn("name='token'", body)

    def test_unauthenticated_pages_401(self):
        for path in ("/clients", "/jobs", "/charges", "/schedule",
                     "/supplies", "/issues"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 401, path)
        status, _, _ = self.request(
            "POST", "/clients", body=urlencode({"name": "Nope"}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 401)

    def test_wrong_token_and_wrong_bearer(self):
        status, _, body = self.post_form("/login", {"token": "wrong"}, {})
        self.assertEqual(status, 401)
        self.assertIn("Invalid token", body)
        status, _, _ = self.request(
            "GET", "/clients",
            headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)

    def test_login_flow_and_cookie_auth(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/",
                                       headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)
        self.assertIn("clients", body)

    def test_bearer_auth_pages(self):
        for path, marker in (
            ("/", "Dashboard"), ("/schedule", "Schedule"),
            ("/clients", "Northwind Offices"), ("/jobs", "Jobs"),
            ("/charges", "Charges"), ("/supplies", "Supplies"),
            ("/issues", "Issues"),
        ):
            status, _, body = self.request("GET", path, headers=self.bearer())
            self.assertEqual(status, 200, path)
            self.assertIn(marker, body, path)

    def test_unknown_page_404_and_method_405(self):
        status, _, _ = self.request("GET", "/nope", headers=self.bearer())
        self.assertEqual(status, 404)
        status, _, _ = self.request("PUT", "/clients", headers=self.bearer())
        self.assertEqual(status, 405)

    def test_host_rejection(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)
        # Even with valid auth, a foreign Host is rejected.
        headers = self.bearer()
        headers["Host"] = "evil.example.com"
        status, _, _ = self.request("GET", "/clients", headers=headers)
        self.assertEqual(status, 403)
        # localhost is allowed.
        status, _, _ = self.request(
            "GET", "/clients",
            headers={**self.bearer(), "Host": f"localhost:{self.port}"})
        self.assertEqual(status, 200)

    def test_security_headers(self):
        for path, headers in (("/", {}), ("/clients", self.bearer()),
                              ("/clients", {})):
            status, response_headers, _ = self.request(
                "GET", path, headers=headers)
            self.assertEqual(
                response_headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(response_headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(
                response_headers.get("Referrer-Policy"), "no-referrer")
            self.assertIn("default-src 'self'",
                          response_headers.get("Content-Security-Policy", ""))


class TestWebForms(WebTestCase):
    def test_csrf_rejection_and_add_client_with_escaping(self):
        cookie = self.login_cookie()
        headers = {"Cookie": cookie}
        # POST without the CSRF field is rejected.
        status, _, _ = self.post_form(
            "/clients", {"name": "No CSRF Co"}, headers)
        self.assertEqual(status, 403)
        # Wrong CSRF value is rejected too.
        status, _, _ = self.post_form(
            "/clients", {"name": "No CSRF Co", "csrf": "0" * 64}, headers)
        self.assertEqual(status, 403)

        csrf = self.csrf_from("/clients", headers)
        evil_name = "<script>alert(1)</script>"
        status, response_headers, _ = self.post_form(
            "/clients", {"name": evil_name, "csrf": csrf}, headers)
        self.assertEqual(status, 303)
        self.assertEqual(response_headers.get("Location"), "/clients")
        status, _, body = self.request("GET", "/clients", headers=headers)
        self.assertEqual(status, 200)
        self.assertNotIn(evil_name, body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)

    def test_add_and_complete_job(self):
        headers = self.bearer()
        csrf = self.csrf_from("/jobs", headers)
        status, _, _ = self.post_form("/jobs", {
            "csrf": csrf, "site_id": str(self.site_id),
            "scheduled_date": "2027-05-03", "start_time": "09:00",
            "duration_minutes": "60", "price": "90.00",
            "cleaner_id": "", "notes": "web job", "checklist": "",
        }, headers)
        self.assertEqual(status, 303)
        conn = sqlite3.connect(self.db)
        try:
            job_id = conn.execute(
                "SELECT MAX(id) FROM jobs").fetchone()[0]
        finally:
            conn.close()
        # Completing without CSRF is rejected.
        status, _, _ = self.post_form(
            f"/jobs/{job_id}/complete", {"force": "1"}, headers)
        self.assertEqual(status, 403)
        status, _, _ = self.post_form(
            f"/jobs/{job_id}/complete",
            {"csrf": csrf, "force": "1"}, headers)
        self.assertEqual(status, 303)
        status, _, body = self.request(
            "GET", "/jobs?status=completed", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn(str(job_id), body)

    def test_record_payment(self):
        headers = self.bearer()
        csrf = self.csrf_from("/charges", headers)
        # Charge total is 118.00; overpayment is a 400, exact pays off.
        status, _, _ = self.post_form("/payments", {
            "csrf": csrf, "charge_id": str(self.charge_id),
            "amount": "999.00", "method": "transfer",
        }, headers)
        self.assertEqual(status, 400)
        status, _, _ = self.post_form("/payments", {
            "csrf": csrf, "charge_id": str(self.charge_id),
            "amount": "118.00", "method": "card",
            "reference": "web-pay-1",
        }, headers)
        self.assertEqual(status, 303)
        status, _, body = self.request(
            "GET", "/charges?status=paid", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn(str(self.charge_id), body)

    def test_invalid_form_data_400(self):
        headers = self.bearer()
        csrf = self.csrf_from("/clients", headers)
        status, _, _ = self.post_form(
            "/clients", {"csrf": csrf, "name": ""}, headers)
        self.assertEqual(status, 400)

    def test_body_cap_413(self):
        # Declare an oversized body but send only the headers; the
        # server must reject from Content-Length alone.
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=10) as sock:
            request = (
                "POST /login HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                "Content-Type: application/x-www-form-urlencoded\r\n"
                f"Content-Length: {1024 * 1024 + 1}\r\n"
                "Connection: close\r\n\r\n"
            )
            sock.sendall(request.encode("ascii"))
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        response = b"".join(chunks).decode("utf-8", errors="replace")
        self.assertIn(" 413 ", response.splitlines()[0])
        self.assertIn("X-Content-Type-Options: nosniff", response)


class TestWebTokenGeneration(unittest.TestCase):
    def test_generated_token_when_none_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "gen.db")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("CLEANINGDESK_TOKEN", None)
                server = make_server(db, host="127.0.0.1", port=0)
            try:
                self.assertTrue(server.token)
                self.assertTrue(server.token_generated)
            finally:
                server.server_close()

    def test_env_token_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "env.db")
            with mock.patch.dict(os.environ,
                                 {"CLEANINGDESK_TOKEN": "env-token-1234567890"}):
                server = make_server(db, host="127.0.0.1", port=0)
            try:
                self.assertEqual(server.token, "env-token-1234567890")
                self.assertFalse(server.token_generated)
            finally:
                server.server_close()


if __name__ == "__main__":
    unittest.main()
