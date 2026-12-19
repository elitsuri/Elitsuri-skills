import http.client
import re
import sys
import threading
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from realtydesk.store import Store, seed_demo  # noqa: E402
from realtydesk.web import MIN_TOKEN_LENGTH, make_server  # noqa: E402

TOKEN = "test-token-1234567890"


class WebTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        seed_demo(self.store)
        self.server = make_server(self.store, host="127.0.0.1", port=0,
                                  token=TOKEN)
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
        payload = None
        hdrs = dict(headers or {})
        if body is not None:
            payload = urllib.parse.urlencode(body, doseq=True)
            hdrs.setdefault("Content-Type",
                            "application/x-www-form-urlencoded")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return result

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def csrf_from(self, html_text):
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html_text)
        self.assertIsNotNone(match)
        return match.group(1)

    def login(self):
        _, _, page = self.request("GET", "/")
        csrf = self.csrf_from(page)
        status, headers, _ = self.request(
            "POST", "/login", {"csrf_token": csrf, "token": TOKEN})
        self.assertEqual(status, 303)
        return headers["Set-Cookie"].split(";")[0]

    # -- auth -------------------------------------------------------------
    def test_short_token_refused(self):
        with self.assertRaises(ValueError):
            make_server(Store(":memory:"), port=0, token="short")

    def test_min_token_length_constant(self):
        self.assertGreaterEqual(MIN_TOKEN_LENGTH, 16)

    def test_unauthenticated_gets_login(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assertIn("קוד גישה", body)
        self.assertIn('dir="rtl"', body)

    def test_wrong_bearer_rejected(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong-token-xx"})
        self.assertEqual(status, 401)

    def test_bearer_dashboard_hebrew_rtl(self):
        status, headers, body = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn('lang="he" dir="rtl"', body)
        self.assertIn("לוח בקרה", body)
        self.assertIn("מי להתקשר", body)

    def test_security_headers(self):
        _, headers, _ = self.request("GET", "/", headers=self.bearer())
        self.assertIn("Content-Security-Policy", headers)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def test_login_flow_cookie_httponly(self):
        _, _, page = self.request("GET", "/")
        csrf = self.csrf_from(page)
        status, headers, _ = self.request(
            "POST", "/login", {"csrf_token": csrf, "token": TOKEN})
        self.assertEqual(status, 303)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";")[0]
        status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)

    def test_login_wrong_token(self):
        _, _, page = self.request("GET", "/")
        csrf = self.csrf_from(page)
        status, _, body = self.request(
            "POST", "/login", {"csrf_token": csrf, "token": "nope-nope-nope"})
        self.assertEqual(status, 401)
        self.assertIn("שגוי", body)

    def test_login_without_csrf_rejected(self):
        status, _, _ = self.request("POST", "/login", {"token": TOKEN})
        self.assertEqual(status, 403)

    def test_token_never_in_pages(self):
        _, _, body = self.request("GET", "/clients", headers=self.bearer())
        self.assertNotIn(TOKEN, body)

    def test_bad_host_rejected(self):
        status, _, _ = self.request(
            "GET", "/", headers={**self.bearer(), "Host": "evil.example"})
        self.assertEqual(status, 400)

    def test_unknown_path_404(self):
        status, _, _ = self.request("GET", "/nope", headers=self.bearer())
        self.assertEqual(status, 404)

    def test_put_not_allowed(self):
        status, _, _ = self.request("PUT", "/", headers=self.bearer())
        self.assertEqual(status, 405)

    # -- pages ------------------------------------------------------------
    def test_clients_page_lists_and_form(self):
        status, _, body = self.request("GET", "/clients", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("הוספת לקוח", body)
        self.assertIn("לדוגמה", body)

    def test_properties_page(self):
        status, _, body = self.request("GET", "/properties",
                                       headers=self.bearer())
        self.assertIn("הוספת נכס", body)

    def test_matches_page_with_whatsapp_text(self):
        status, _, body = self.request("GET", "/matches", headers=self.bearer())
        self.assertIn("התאמות", body)
        self.assertIn("WhatsApp", body)
        self.assertIn("לא שולח", body)

    def test_due_page(self):
        status, _, body = self.request("GET", "/due", headers=self.bearer())
        self.assertIn("מי להתקשר", body)

    def test_report_page_plain_text(self):
        status, headers, body = self.request("GET", "/report",
                                             headers=self.bearer())
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn("לוח בקרה", body)

    # -- actions ----------------------------------------------------------
    def test_add_client_via_web_shows_matches(self):
        _, _, page = self.request("GET", "/clients", headers=self.bearer())
        csrf = self.csrf_from(page)
        status, _, body = self.request("POST", "/clients", {
            "csrf_token": csrf, "name": "לקוח חדש", "phone": "050-9999999",
            "kind": "buyer", "budget_max": "2400000", "areas": "רמת גן",
            "rooms_min": "4", "requirements": ["parking", "elevator"],
            "status": "new", "follow_up_date": "", "notes": "",
        }, headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("נכסים מתאימים", body)
        self.assertIn("ציון", body)

    def test_add_property_via_web_shows_clients(self):
        _, _, page = self.request("GET", "/properties", headers=self.bearer())
        csrf = self.csrf_from(page)
        status, _, body = self.request("POST", "/properties", {
            "csrf_token": csrf, "address": "רחוב חדש 1", "area": "רמת גן",
            "city": "רמת גן", "listing_type": "sale", "price": "2300000",
            "rooms": "4", "floor": "2", "total_floors": "6",
            "owner_name": "בעלים", "owner_phone": "050-8888888",
            "features": ["parking", "elevator"], "notes": "",
        }, headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("לקוחות מתאימים", body)

    def test_post_without_csrf_rejected(self):
        status, _, _ = self.request("POST", "/clients", {
            "name": "X", "phone": "050-1234567", "budget_max": "1000",
        }, headers=self.bearer())
        self.assertEqual(status, 403)

    def test_post_unauthenticated_rejected(self):
        status, _, _ = self.request("POST", "/clients", {"name": "X"})
        self.assertEqual(status, 401)

    def test_invalid_client_via_web_400(self):
        _, _, page = self.request("GET", "/clients", headers=self.bearer())
        csrf = self.csrf_from(page)
        status, _, _ = self.request("POST", "/clients", {
            "csrf_token": csrf, "name": "", "phone": "bad",
            "budget_max": "1000",
        }, headers=self.bearer())
        self.assertEqual(status, 400)

    def test_xss_escaped(self):
        _, _, page = self.request("GET", "/clients", headers=self.bearer())
        csrf = self.csrf_from(page)
        self.request("POST", "/clients", {
            "csrf_token": csrf, "name": "<script>alert(1)</script>",
            "phone": "050-1234567", "kind": "buyer",
            "budget_max": "1000000", "status": "new",
        }, headers=self.bearer())
        _, _, body = self.request("GET", "/clients", headers=self.bearer())
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;", body)

    def test_logout_invalidates_session(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/clients",
                                  headers={"Cookie": cookie})
        csrf = self.csrf_from(page)
        status, _, _ = self.request("POST", "/logout",
                                    {"csrf_token": csrf},
                                    headers={"Cookie": cookie})
        self.assertEqual(status, 303)
        status, _, _ = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
