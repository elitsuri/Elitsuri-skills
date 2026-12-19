import http.client
import re
import threading
import unittest
import urllib.parse
from datetime import datetime, timezone

from timedesk.errors import AuthError
from timedesk.services import TimeDeskService
from timedesk.store import Store
from timedesk.web import make_server

TOKEN = "test-token-0123456789abcdef"
UTC = timezone.utc


class WebTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.service = TimeDeskService(
            self.store,
            clock=lambda: datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
        )
        self.service.seed_demo()
        self.server = make_server(self.store, "127.0.0.1", 0, token=TOKEN,
                                  service=self.service)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def request(self, method, path, body=None, headers=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        if cookie:
            hdrs["Cookie"] = cookie
        if body is not None:
            hdrs.setdefault("Content-Type",
                            "application/x-www-form-urlencoded")
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        result = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return result

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def login(self):
        status, headers, page = self.request("GET", "/login")
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";")[0]
        csrf = re.search(r'name="csrf_token" value="([0-9a-f]+)"', page).group(1)
        body = urllib.parse.urlencode({"token": TOKEN, "csrf_token": csrf})
        status, headers, _ = self.request("POST", "/login", body, cookie=cookie)
        self.assertEqual(status, 303)
        return headers["Set-Cookie"].split(";")[0]

    def csrf_from(self, page):
        return re.search(r'name="csrf_token" value="([0-9a-f]+)"', page).group(1)


class WebAuthTests(WebTestCase):
    def test_short_or_missing_token_refused(self):
        for bad in (None, "", "short", "x" * 15):
            with self.assertRaises(AuthError):
                make_server(Store(":memory:"), "127.0.0.1", 0, token=bad)

    def test_unauthenticated_redirects_to_login(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")

    def test_wrong_bearer_rejected(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong-token-000000"})
        self.assertEqual(status, 303)

    def test_bearer_auth_works(self):
        status, _, page = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn('dir="rtl"', page)
        self.assertIn("לוח בקרה", page)

    def test_login_flow_and_cookie_flags(self):
        status, headers, page = self.request("GET", "/login")
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        cookie = self.login()
        status, _, page = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)

    def test_login_wrong_token_401(self):
        _, headers, page = self.request("GET", "/login")
        cookie = headers["Set-Cookie"].split(";")[0]
        csrf = self.csrf_from(page)
        body = urllib.parse.urlencode(
            {"token": "wrong-token-00000000", "csrf_token": csrf})
        status, _, _ = self.request("POST", "/login", body, cookie=cookie)
        self.assertEqual(status, 401)

    def test_login_without_csrf_403(self):
        _, headers, _ = self.request("GET", "/login")
        cookie = headers["Set-Cookie"].split(";")[0]
        body = urllib.parse.urlencode({"token": TOKEN})
        status, _, _ = self.request("POST", "/login", body, cookie=cookie)
        self.assertEqual(status, 403)

    def test_host_header_allowlist(self):
        status, _, _ = self.request(
            "GET", "/", headers={**self.bearer(), "Host": "evil.example"})
        self.assertEqual(status, 403)

    def test_security_headers_present(self):
        _, headers, _ = self.request("GET", "/", headers=self.bearer())
        self.assertIn("default-src 'none'",
                      headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_token_never_in_pages(self):
        _, _, page = self.request("GET", "/", headers=self.bearer())
        self.assertNotIn(TOKEN, page)
        _, _, page = self.request("GET", "/login")
        self.assertNotIn(TOKEN, page)

    def test_post_without_csrf_403(self):
        cookie = self.login()
        body = urllib.parse.urlencode({"name": "Sneaky"})
        status, _, _ = self.request("POST", "/clients", body, cookie=cookie)
        self.assertEqual(status, 403)

    def test_method_not_allowed(self):
        status, _, _ = self.request("PUT", "/", headers=self.bearer())
        self.assertEqual(status, 405)

    def test_unknown_path_404(self):
        status, _, _ = self.request("GET", "/nope", headers=self.bearer())
        self.assertEqual(status, 404)

    def test_logout_invalidates_session(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/", cookie=cookie)
        csrf = self.csrf_from(page)
        body = urllib.parse.urlencode({"csrf_token": csrf})
        status, _, _ = self.request("POST", "/logout", body, cookie=cookie)
        self.assertEqual(status, 303)
        status, headers, _ = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")


class WebActionTests(WebTestCase):
    def test_dashboard_shows_demo_and_unbilled(self):
        _, _, page = self.request("GET", "/", headers=self.bearer())
        self.assertIn("טרם חויב", page)
        self.assertIn("הפעלת טיימר", page)

    def test_start_and_stop_timer_via_web(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/", cookie=cookie)
        csrf = self.csrf_from(page)
        body = urllib.parse.urlencode(
            {"csrf_token": csrf, "project_id": "1",
             "description": "Web work"})
        status, headers, _ = self.request("POST", "/timer/start", body,
                                          cookie=cookie)
        self.assertEqual(status, 303)
        self.assertTrue(self.service.timer_status()["running"])
        _, _, page = self.request("GET", "/", cookie=cookie)
        self.assertIn("טיימר רץ", page)
        self.assertIn("Web work", page)
        csrf = self.csrf_from(page)
        # Advance the service clock so stop accumulates time.
        self.service._clock = lambda: datetime(2026, 12, 20, 10, 0,
                                               tzinfo=UTC)
        body = urllib.parse.urlencode({"csrf_token": csrf})
        status, _, _ = self.request("POST", "/timer/stop", body, cookie=cookie)
        self.assertEqual(status, 303)
        self.assertFalse(self.service.timer_status()["running"])
        descriptions = [e["description"] for e in self.service.list_entries()]
        self.assertIn("Web work", descriptions)

    def test_add_client_and_project_via_web(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/clients", cookie=cookie)
        csrf = self.csrf_from(page)
        body = urllib.parse.urlencode(
            {"csrf_token": csrf, "name": "Web Client", "email": ""})
        status, _, _ = self.request("POST", "/clients", body, cookie=cookie)
        self.assertEqual(status, 303)
        self.assertIsNotNone(self.store.find_client_by_name("Web Client"))

    def test_add_manual_entry_via_web(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/entries", cookie=cookie)
        csrf = self.csrf_from(page)
        before = len(self.service.list_entries())
        body = urllib.parse.urlencode({
            "csrf_token": csrf, "project_id": "1", "date": "2026-12-20",
            "start_time": "09:00", "duration_minutes": "60",
            "description": "Manual web", "billable": "1",
        })
        status, _, _ = self.request("POST", "/entries", body, cookie=cookie)
        self.assertEqual(status, 303)
        self.assertEqual(len(self.service.list_entries()), before + 1)

    def test_report_page_and_print_view(self):
        _, _, page = self.request(
            "GET", "/report?client_id=1&month=2026-12", headers=self.bearer())
        self.assertIn("מע\"מ 18%", page)
        self.assertIn("סך הכול כולל מע\"מ", page)
        status, _, page = self.request(
            "GET", "/report?client_id=1&month=2026-12&print=1",
            headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("@media print", page)

    def test_user_data_escaped_in_pages(self):
        self.service.add_client("<script>alert(1)</script>")
        _, _, page = self.request("GET", "/clients", headers=self.bearer())
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_invalid_action_redirects_with_error(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/clients", cookie=cookie)
        csrf = self.csrf_from(page)
        body = urllib.parse.urlencode(
            {"csrf_token": csrf, "name": "", "email": ""})
        status, headers, _ = self.request("POST", "/clients", body,
                                          cookie=cookie)
        self.assertEqual(status, 303)
        self.assertIn("err=", headers["Location"])


if __name__ == "__main__":
    unittest.main()
