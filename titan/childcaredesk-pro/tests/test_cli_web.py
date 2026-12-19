"""End-to-end tests for the CLI and the local web interface.

CLI tests drive ``childcaredesk.cli.main`` against a temporary database.
Web tests start the real HTTP server on an ephemeral port and talk to it
with ``http.client``.  All data is fictional.
"""

import contextlib
import http.client
import io
import os
import re
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

from childcaredesk import cli, services, web
from childcaredesk.store import Store

TOKEN = "test-token-123"


def run_cli(db_path, *args):
    """Run the CLI, returning (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--db", db_path, *args])
    return code, out.getvalue(), err.getvalue()


def first_id(text):
    match = re.search(r"\bid[=:]\s*(\d+)", text)
    assert match, f"no id= in output: {text!r}"
    return match.group(1)


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "test.db")

    def ok(self, *args):
        code, out, err = run_cli(self.db, *args)
        self.assertEqual(code, 0, f"{args} failed: {err}")
        return out

    def fails(self, *args):
        code, out, err = run_cli(self.db, *args)
        self.assertEqual(code, 1, f"{args} unexpectedly succeeded: {out}")
        self.assertIn("Error:", err)
        return err


class TestCliFlow(CliTestCase):
    def test_full_flow(self):
        self.assertIn("Initialized", self.ok("init"))

        out = self.ok("group", "add", "Sunshine", "--age-min-months", "24",
                      "--age-max-months", "60", "--capacity", "10",
                      "--ratio", "8")
        group_id = first_id(out)
        self.assertIn("Sunshine", self.ok("group", "list"))

        staff_id = first_id(self.ok("staff", "add", "Dana Levi",
                                    "--role", "lead",
                                    "--email", "dana@example.com"))
        self.assertIn("Dana Levi", self.ok("staff", "list"))
        self.ok("assign-staff", group_id, staff_id,
                "--start-date", "2026-09-01")

        guardian_id = first_id(self.ok("guardian", "add", "Noa Cohen",
                                       "--email", "noa@example.com",
                                       "--phone", "050-0000000"))
        self.assertIn("Noa Cohen", self.ok("guardian", "list"))

        plan_id = first_id(self.ok("plan", "add", "Standard",
                                   "--monthly", "500.00",
                                   "--registration", "50.00",
                                   "--sibling-discount-bp", "1000"))
        plan_list = self.ok("plan", "list")
        self.assertIn("Standard", plan_list)
        self.assertIn("500.00", plan_list)  # money via format_cents

        child_id = first_id(self.ok("child", "add", "Maya", "Cohen",
                                    "--date-of-birth", "2023-09-01"))
        self.assertIn("Maya", self.ok("child", "list"))
        self.ok("link-guardian", child_id, guardian_id,
                "--relationship", "mother", "--primary")
        self.ok("enroll", child_id, group_id, "--date", "2026-09-01",
                "--plan-id", plan_id)
        shown = self.ok("child", "show", child_id)
        self.assertIn("enrolled", shown)
        self.assertIn("Sunshine", shown)

        attendance_id = first_id(self.ok(
            "attendance", "record", child_id, "--date", "2026-09-01",
            "--check-in", "08:00"))
        self.assertIn("Maya", self.ok("attendance", "list",
                                      "--date", "2026-09-01"))
        out = self.ok("attendance", "check-out", attendance_id,
                      "--time", "16:30", "--guardian-id", guardian_id)
        self.assertIn("checked_out", out)

        out = self.ok("bill-month", "2026-09", "--due", "2026-09-10")
        self.assertIn("Created 1", out)
        self.assertIn("500.00", out)
        # Idempotent: a second run creates nothing.
        self.assertIn("Created 0",
                      self.ok("bill-month", "2026-09", "--due", "2026-09-10"))

        charge_id = first_id(self.ok("charge", "list",
                                     "--child-id", child_id))
        out = self.ok("pay", charge_id, "--amount", "200.00",
                      "--date", "2026-09-05", "--method", "card")
        self.assertIn("200.00", out)
        charges = self.ok("charge", "list", "--child-id", child_id)
        self.assertIn("partially_paid", charges)
        self.assertIn("300.00", charges)  # balance

        extra_id = first_id(self.ok(
            "charge", "add", child_id, "--kind", "activity",
            "--description", "Field trip", "--amount", "25.00",
            "--due", "2026-09-15"))
        self.assertTrue(extra_id.isdigit())

        dashboard = self.ok("dashboard", "--date", "2026-09-01")
        self.assertIn("center_name", dashboard)
        self.assertIn("Sunshine", dashboard)

        self.ok("set", "center_name", "Rainbow Center")
        self.assertIn("center_name=Rainbow Center", self.ok("settings"))
        self.assertIn("Rainbow Center",
                      self.ok("dashboard", "--date", "2026-09-01"))

        # Waitlist: second child, then promote into the group.
        child2_id = first_id(self.ok("child", "add", "Tom", "Bar",
                                     "--date-of-birth", "2023-10-01"))
        waitlist_id = first_id(self.ok(
            "waitlist", "add", child2_id, "--applied-date", "2026-08-20",
            "--desired-group-id", group_id, "--priority", "5"))
        self.assertIn("Tom", self.ok("waitlist", "list"))
        self.ok("waitlist", "promote", waitlist_id, "--date", "2026-09-02")
        self.assertIn("enrolled", self.ok("child", "show", child2_id))

        # Incidents, documents, daily notes.
        self.ok("incident", "add", child_id, "--date", "2026-09-01",
                "--description", "Tripped in the yard", "--type", "injury",
                "--severity", "low", "--guardian-notified")
        self.assertIn("Tripped", self.ok("incident", "list",
                                         "--child-id", child_id))
        self.ok("document", "add", child_id, "--title", "Immunization card",
                "--type", "immunization", "--issued-date", "2026-01-01",
                "--expiry-date", "2027-01-01")
        self.assertIn("Immunization", self.ok("document", "list",
                                              "--child-id", child_id))
        self.ok("note", "add", child_id, "--date", "2026-09-01",
                "--nap-minutes", "60", "--meal-quality", "most",
                "--mood", "happy", "--note", "Great day")
        self.assertIn("Great day", self.ok("note", "list",
                                           "--child-id", child_id))

        # Withdrawal.
        self.ok("withdraw", child2_id)
        self.assertIn("withdrawn", self.ok("child", "show", child2_id))

    def test_reports(self):
        self.ok("demo")
        for name in ("occupancy", "ratio", "arrears", "waitlist", "expiry",
                     "children"):
            out = self.ok("report", name, "--date", "2026-09-01")
            self.assertTrue(out.strip(), name)
        self.assertTrue(self.ok("report", "billing",
                                "--period", "2026-09").strip())
        self.assertTrue(self.ok("report", "attendance",
                                "--start", "2026-01-01",
                                "--end", "2026-12-31").strip())
        self.assertTrue(self.ok("report", "incidents",
                                "--start", "2026-01-01",
                                "--end", "2026-12-31").strip())
        self.fails("report", "billing")  # --period is required

    def test_demo_and_dashboard(self):
        out = self.ok("demo")
        self.assertIn("Demo data loaded", out)
        dashboard = self.ok("dashboard")
        self.assertIn("center_name", dashboard)
        self.assertIn("open_balance_cents", dashboard)
        # Demo refuses to load twice into a non-empty database.
        self.fails("demo")

    def test_export_import_round_trip(self):
        self.ok("group", "add", "Sunshine", "--age-min-months", "24",
                "--age-max-months", "60", "--capacity", "10")
        csv_text = self.ok("export", "groups")
        self.assertIn("name", csv_text.splitlines()[0])
        self.assertIn("Sunshine", csv_text)

        other_db = os.path.join(self.tmp.name, "other.db")
        csv_file = os.path.join(self.tmp.name, "groups.csv")
        with open(csv_file, "w", encoding="utf-8", newline="") as handle:
            handle.write(csv_text)
        code, out, err = run_cli(other_db, "import", "groups", csv_file)
        self.assertEqual(code, 0, err)
        self.assertIn("Imported 1", out)
        code, out, err = run_cli(other_db, "group", "list")
        self.assertEqual(code, 0, err)
        self.assertIn("Sunshine", out)
        # Re-importing the same ids must fail atomically.
        code, out, err = run_cli(other_db, "import", "groups", csv_file)
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)

    def test_errors_return_1(self):
        self.ok("init")
        self.fails("child", "show", "9999")            # not found
        self.fails("group", "add", "X", "--age-min-months", "60",
                   "--age-max-months", "24", "--capacity", "10")
        self.fails("plan", "add", "Bad", "--monthly", "not-money")
        self.fails("set", "no_such_key", "value")
        self.fails("export", "no_such_table")
        self.fails("import", "groups", "/nonexistent/file.csv")

    def test_unknown_command_and_missing_subcommand(self):
        code, out, err = run_cli(self.db, "frobnicate")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        code, out, err = run_cli(self.db)
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)

    def test_db_env_var(self):
        env_db = os.path.join(self.tmp.name, "env.db")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"CHILDCAREDESK_DB": env_db}):
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                code = cli.main(["init"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn(env_db, out.getvalue())
        self.assertTrue(os.path.exists(env_db))

    def test_help_returns_0(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("childcaredesk", out.getvalue())


class WebTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "web.db"))
        self.addCleanup(self.store.close)
        self._seed()
        self.server = web.make_server(self.store, "127.0.0.1", 0, TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _seed(self):
        store = self.store
        services.update_setting(
            store, "center_name", "<script>alert('center')</script>")
        group = services.create_group(
            store, "<script>alert('group')</script>", 24, 60, 10)
        self.group_id = group["id"]
        guardian = services.create_guardian(store, "Noa Cohen")
        self.guardian_id = guardian["id"]
        plan = services.create_tuition_plan(store, "Standard", "500.00")
        self.plan_id = plan["id"]
        child = services.create_child(
            store, "<b>Maya</b>", "Cohen", "2023-09-01")
        self.child_id = child["id"]
        services.link_guardian(store, self.child_id, self.guardian_id,
                               relationship="mother", is_primary=True)
        services.enroll_child(store, self.child_id, self.group_id,
                              "2026-09-01", plan_id=self.plan_id)
        attendance = services.record_attendance(
            store, self.child_id, "2026-09-01", check_in="08:00")
        self.attendance_id = attendance["id"]
        charge = services.create_charge(
            store, self.child_id, "other", "Fee <script>alert(1)</script>",
            "100.00", "2026-09-10")
        self.charge_id = charge["id"]

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read().decode("utf-8")
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def cookie_headers(self):
        return {"Cookie": f"{web.COOKIE_NAME}={TOKEN}"}

    def csrf_from(self, path):
        status, headers, body = self.request(
            "GET", path, headers=self.cookie_headers())
        self.assertEqual(status, 200, body)
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', body)
        self.assertIsNotNone(match, body)
        return match.group(1)

    def assert_security_headers(self, headers):
        self.assertIn("default-src 'none'",
                      headers.get("Content-Security-Policy", ""))
        self.assertIn("frame-ancestors 'none'",
                      headers.get("Content-Security-Policy", ""))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def post_form(self, path, fields, headers=None):
        body = urllib.parse.urlencode(fields)
        all_headers = {"Content-Type": "application/x-www-form-urlencoded"}
        all_headers.update(self.cookie_headers() if headers is None else headers)
        return self.request("POST", path, headers=all_headers, body=body)


class TestWebAuth(WebTestCase):
    def test_no_auth_is_401_with_security_headers(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assert_security_headers(headers)
        self.assertNotIn(TOKEN, body)

    def test_wrong_query_token_is_401(self):
        status, headers, body = self.request("GET", "/?token=wrong")
        self.assertEqual(status, 401)
        self.assert_security_headers(headers)

    def test_query_token_sets_httponly_cookie(self):
        status, headers, body = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(f"{web.COOKIE_NAME}={TOKEN}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assert_security_headers(headers)

    def test_cookie_and_bearer_auth(self):
        status, headers, body = self.request(
            "GET", "/groups", headers=self.cookie_headers())
        self.assertEqual(status, 200)
        status, headers, body = self.request(
            "GET", "/children",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        status, headers, body = self.request(
            "GET", "/children",
            headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)
        status, headers, body = self.request(
            "GET", "/children",
            headers={"Cookie": f"{web.COOKIE_NAME}=wrong"})
        self.assertEqual(status, 401)

    def test_bad_host_header_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest("GET", "/", skip_host=True)
            conn.putheader("Host", "evil.example.com")
            conn.putheader("Cookie", f"{web.COOKIE_NAME}={TOKEN}")
            conn.endheaders()
            response = conn.getresponse()
            body = response.read().decode("utf-8")
            self.assertEqual(response.status, 403, body)
            self.assert_security_headers(dict(response.getheaders()))
        finally:
            conn.close()


class TestWebPages(WebTestCase):
    def test_all_pages_render(self):
        for path in ("/", "/groups", "/children", "/attendance",
                     "/charges", "/waitlist", "/reports",
                     "/reports?period=2026-09"):
            status, headers, body = self.request(
                "GET", path, headers=self.cookie_headers())
            self.assertEqual(status, 200, f"{path}: {body[:200]}")
            self.assert_security_headers(headers)
            self.assertIn("ChildcareDesk Pro", body)

    def test_unknown_page_404(self):
        status, headers, body = self.request(
            "GET", "/nope", headers=self.cookie_headers())
        self.assertEqual(status, 404)
        self.assert_security_headers(headers)

    def test_user_data_is_escaped(self):
        status, headers, body = self.request(
            "GET", "/", headers=self.cookie_headers())
        self.assertEqual(status, 200)
        self.assertNotIn("<script>alert('center')", body)
        self.assertIn("&lt;script&gt;", body)

        status, headers, body = self.request(
            "GET", "/groups", headers=self.cookie_headers())
        self.assertNotIn("<script>alert('group')", body)
        self.assertIn("&lt;script&gt;", body)

        status, headers, body = self.request(
            "GET", "/children", headers=self.cookie_headers())
        self.assertNotIn("<b>Maya</b>", body)
        self.assertIn("&lt;b&gt;Maya&lt;/b&gt;", body)

        status, headers, body = self.request(
            "GET", "/charges", headers=self.cookie_headers())
        self.assertNotIn("Fee <script>", body)
        self.assertIn("100.00", body)  # money formatted


class TestWebPosts(WebTestCase):
    def test_payment_requires_csrf(self):
        fields = {"charge_id": str(self.charge_id),
                  "payment_date": "2026-09-05", "amount": "40.00",
                  "method": "cash"}
        status, headers, body = self.post_form("/charges/pay", fields)
        self.assertEqual(status, 403)
        self.assert_security_headers(headers)

        fields["csrf_token"] = "0" * 64
        status, headers, body = self.post_form("/charges/pay", fields)
        self.assertEqual(status, 403)

        charge = services.get_charge(self.store, self.charge_id)
        self.assertEqual(charge["paid_cents"], 0)

    def test_record_payment(self):
        csrf = self.csrf_from("/charges")
        status, headers, body = self.post_form("/charges/pay", {
            "csrf_token": csrf,
            "charge_id": str(self.charge_id),
            "payment_date": "2026-09-05",
            "amount": "40.00",
            "method": "card",
            "reference": "ref-1",
        })
        self.assertEqual(status, 303, body)
        self.assertEqual(headers.get("Location"), "/charges")
        self.assert_security_headers(headers)
        charge = services.get_charge(self.store, self.charge_id)
        self.assertEqual(charge["paid_cents"], 4000)
        self.assertEqual(charge["status"], "partially_paid")

    def test_payment_invalid_amount_is_400(self):
        csrf = self.csrf_from("/charges")
        status, headers, body = self.post_form("/charges/pay", {
            "csrf_token": csrf,
            "charge_id": str(self.charge_id),
            "payment_date": "2026-09-05",
            "amount": "<script>",
        })
        self.assertEqual(status, 400)
        self.assertNotIn("<script>", body.replace("&lt;script&gt;", ""))

    def test_check_out(self):
        csrf = self.csrf_from("/attendance")
        status, headers, body = self.post_form("/attendance/check-out", {
            "csrf_token": csrf,
            "attendance_id": str(self.attendance_id),
            "check_out_time": "16:30",
            "guardian_id": str(self.guardian_id),
        })
        self.assertEqual(status, 303, body)
        self.assertEqual(headers.get("Location"), "/attendance")
        rows = services.list_attendance(self.store, child_id=self.child_id)
        self.assertEqual(rows[0]["status"], "checked_out")

    def test_generate_monthly_tuition_idempotent(self):
        csrf = self.csrf_from("/charges")
        fields = {"csrf_token": csrf, "period": "2026-09",
                  "due_date": "2026-09-10"}
        for _ in range(2):
            status, headers, body = self.post_form(
                "/charges/bill-month", fields)
            self.assertEqual(status, 303, body)
            self.assertEqual(headers.get("Location"), "/charges")
        tuition = [c for c in services.list_charges(
            self.store, child_id=self.child_id) if c["kind"] == "tuition"]
        self.assertEqual(len(tuition), 1)
        self.assertEqual(tuition[0]["total_cents"], 50000)

    def test_oversized_body_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest("POST", "/charges/pay")
            conn.putheader("Cookie", f"{web.COOKIE_NAME}={TOKEN}")
            conn.putheader("Content-Type",
                           "application/x-www-form-urlencoded")
            conn.putheader("Content-Length", str(web.MAX_BODY_BYTES + 1))
            conn.endheaders()  # headers only; server must reject on length
            response = conn.getresponse()
            body = response.read().decode("utf-8")
            self.assertEqual(response.status, 413, body)
            self.assert_security_headers(dict(response.getheaders()))
        finally:
            conn.close()

    def test_post_without_auth_is_401(self):
        status, headers, body = self.post_form(
            "/charges/pay",
            {"csrf_token": "x", "charge_id": "1",
             "payment_date": "2026-09-05", "amount": "1.00"},
            headers={})
        self.assertEqual(status, 401)

    def test_make_server_requires_token(self):
        with self.assertRaises(ValueError):
            web.make_server(self.store, "127.0.0.1", 0, "")


if __name__ == "__main__":
    unittest.main()
