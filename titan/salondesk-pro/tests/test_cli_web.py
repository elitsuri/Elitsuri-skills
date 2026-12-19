"""Integration tests for the CLI and web interface."""
import http.client
import io
import re
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from salondesk.cli import fmt_cents, main  # noqa: E402
from salondesk.store import Store  # noqa: E402
from salondesk.web import make_server  # noqa: E402


def run_cli(db, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", str(db), *argv])
    return code, out.getvalue(), err.getvalue()


def created_id(output, label):
    match = re.search(rf"{label} (\d+) created\.", output)
    assert match, f"no {label} id in: {output!r}"
    return int(match.group(1))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_fmt_cents(self):
        self.assertEqual(fmt_cents(12345), "123.45")
        self.assertEqual(fmt_cents(0), "0.00")
        self.assertEqual(fmt_cents(5), "0.05")
        self.assertEqual(fmt_cents(-250), "-2.50")

    def test_demo_and_dashboard(self):
        code, out, _ = run_cli(self.db, "demo")
        self.assertEqual(code, 0, out)
        code, out, err = run_cli(self.db, "dashboard")
        self.assertEqual(code, 0, err)
        self.assertIn("Dashboard", out)
        code, out, _ = run_cli(self.db, "clients")
        self.assertEqual(code, 0)
        self.assertTrue(out.strip())

    def test_book_complete_pay_flow(self):
        code, out, err = run_cli(self.db, "add-client", "--name", "Alice Example",
                                 "--phone", "050-0000000")
        self.assertEqual(code, 0, err)
        client = created_id(out, "Client")

        code, out, err = run_cli(self.db, "add-stylist", "--name", "Sam Stylist")
        self.assertEqual(code, 0, err)
        stylist = created_id(out, "Stylist")

        code, out, err = run_cli(self.db, "add-service", "--name", "Haircut",
                                 "--duration-min", "45", "--price-cents", "12000")
        self.assertEqual(code, 0, err)
        service = created_id(out, "Service")

        code, out, err = run_cli(self.db, "add-station", "--name", "Chair 1")
        self.assertEqual(code, 0, err)
        station = created_id(out, "Station")

        code, out, err = run_cli(
            self.db, "book", "--client", str(client), "--stylist", str(stylist),
            "--service", str(service), "--station", str(station),
            "--start", "2099-01-05T10:00")
        self.assertEqual(code, 0, err)
        match = re.search(r"Appointment (\d+) booked\.", out)
        self.assertIsNotNone(match, out)
        appointment = int(match.group(1))

        code, out, err = run_cli(self.db, "appointments")
        self.assertEqual(code, 0, err)
        self.assertIn(str(appointment), out)

        code, out, err = run_cli(self.db, "complete", str(appointment))
        self.assertEqual(code, 0, err)
        self.assertIn("completed", out)
        match = re.search(r"Charge (\d+) created\.", out)
        self.assertIsNotNone(match, out)
        charge = int(match.group(1))

        code, out, err = run_cli(self.db, "charges", "--client", str(client))
        self.assertEqual(code, 0, err)
        self.assertIn(str(charge), out)

        code, out, err = run_cli(self.db, "arrears")
        self.assertEqual(code, 0, err)

        # Pay a generous amount only if partial/overpay rules allow it;
        # otherwise pay the exact listed total via the charges output.
        amounts = re.findall(r"total_cents=(\d+) cents", out) or \
            re.findall(r"total_cents=(\d+) cents",
                       run_cli(self.db, "charges")[1])
        if amounts:
            total_cents = int(amounts[0])
        else:
            total_cents = 12000
        code, out, err = run_cli(self.db, "pay", str(charge),
                                 "--amount-cents", str(total_cents),
                                 "--method", "card")
        self.assertEqual(code, 0, err)
        self.assertIn("recorded", out)

        code, out, err = run_cli(self.db, "statement", str(client))
        self.assertEqual(code, 0, err)

    def test_export_and_snapshot(self):
        run_cli(self.db, "demo")
        code, out, err = run_cli(self.db, "export", "clients")
        self.assertEqual(code, 0, err)
        self.assertIn(",", out)
        out_file = Path(self.tmp.name) / "snapshot.json"
        code, out, err = run_cli(self.db, "snapshot-export",
                                 "--out", str(out_file))
        self.assertEqual(code, 0, err)
        self.assertTrue(out_file.read_text(encoding="utf-8").strip())

    def test_error_returns_1(self):
        code, out, err = run_cli(self.db, "cancel", "999999")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)


class WebTests(unittest.TestCase):
    TOKEN = "test-token-1234567890"

    def setUp(self):
        self.store = Store(":memory:")
        self.server = make_server(self.store, host="127.0.0.1", port=0,
                                  token=self.TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        result = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return result

    def auth_headers(self):
        return {"Authorization": f"Bearer {self.TOKEN}"}

    def login_cookie(self):
        status, headers, _ = self.request(
            "POST", "/login", body=urlencode({"token": self.TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn(self.TOKEN, cookie)
        return cookie.split(";")[0]

    def csrf_from(self, path, headers):
        status, _, body = self.request("GET", path, headers=headers)
        self.assertEqual(status, 200, body)
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', body)
        self.assertIsNotNone(match, body)
        return match.group(1)

    def test_unauthenticated_401_and_headers(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assertIn("Access token", body)
        self.assertNotIn(self.TOKEN, body)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'self'",
                      headers.get("Content-Security-Policy", ""))
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")

    def test_bad_token_rejected(self):
        status, _, _ = self.request(
            "POST", "/login", body=urlencode({"token": "wrong-token-value"}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 401)
        # A token in the URL is never accepted (POST-only sign-in).
        status, headers, _ = self.request(
            "GET", f"/login?token={self.TOKEN}")
        self.assertEqual(status, 200)
        self.assertNotIn("Set-Cookie", headers)
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)

    def test_login_cookie_and_dashboard(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)
        self.assertNotIn(self.TOKEN, body)
        status, _, body = self.request("GET", "/", headers=self.auth_headers())
        self.assertEqual(status, 200)

    def test_csrf_required_and_add_client(self):
        headers = self.auth_headers()
        body = urlencode({"name": "No Csrf"})
        status, _, _ = self.request(
            "POST", "/clients", body=body,
            headers={**headers,
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)

        csrf = self.csrf_from("/clients", headers)
        body = urlencode({"name": "Web Client", "csrf_token": csrf})
        status, resp_headers, _ = self.request(
            "POST", "/clients", body=body,
            headers={**headers,
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(resp_headers.get("Location"), "/clients")

        status, _, body = self.request("GET", "/clients", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("Web Client", body)

    def test_xss_escaping(self):
        headers = self.auth_headers()
        csrf = self.csrf_from("/clients", headers)
        payload = "<script>alert(1)</script>"
        body = urlencode({"name": payload, "csrf_token": csrf})
        status, _, _ = self.request(
            "POST", "/clients", body=body,
            headers={**headers,
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        status, _, body = self.request("GET", "/clients", headers=headers)
        self.assertEqual(status, 200)
        self.assertNotIn(payload, body)
        self.assertIn("&lt;script&gt;", body)

    def test_pages_ok(self):
        for path in ("/clients", "/appointments", "/charges", "/products",
                     "/reports"):
            status, _, body = self.request("GET", path,
                                           headers=self.auth_headers())
            self.assertEqual(status, 200, f"{path}: {body[:200]}")
        status, _, _ = self.request("GET", "/nope", headers=self.auth_headers())
        self.assertEqual(status, 404)

    def test_body_too_large_413(self):
        headers = {**self.auth_headers(),
                   "Content-Type": "application/x-www-form-urlencoded"}
        status, _, _ = self.request("POST", "/clients",
                                    body="x" * (64 * 1024 + 1),
                                    headers=headers)
        self.assertEqual(status, 413)

    def test_generated_token(self):
        server = make_server(Store(":memory:"), host="127.0.0.1", port=0)
        try:
            self.assertTrue(server.access_token)
            self.assertGreaterEqual(len(server.access_token), 20)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
