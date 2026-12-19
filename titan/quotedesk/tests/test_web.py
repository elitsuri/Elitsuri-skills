import http.client
import threading
import unittest
import urllib.parse

from quotedesk.errors import AuthError
from quotedesk.services import QuoteService
from quotedesk.store import Store
from quotedesk.web import make_server

TOKEN = "test-token-1234567890"


class WebTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = QuoteService(self.store)
        self.svc.seed_demo()
        self.server = make_server(self.store, self.svc, "127.0.0.1", 0, TOKEN)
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

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def login(self):
        status, headers, body = self.request("GET", "/login")
        cookie = headers["Set-Cookie"].split(";")[0]
        csrf = body.split('name="csrf_token" value="')[1].split('"')[0]
        form = urllib.parse.urlencode({"token": TOKEN, "csrf_token": csrf})
        status, headers, _ = self.request(
            "POST", "/login", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 303)
        return headers["Set-Cookie"].split(";")[0]

    def csrf_from(self, path, cookie):
        status, _, body = self.request("GET", path, headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        return body.split('name="csrf_token" value="')[1].split('"')[0]


class WebAuthTests(WebTestCase):
    def test_short_token_refused(self):
        with self.assertRaises(AuthError):
            make_server(self.store, self.svc, "127.0.0.1", 0, "short")

    def test_missing_token_refused(self):
        with self.assertRaises(AuthError):
            make_server(self.store, self.svc, "127.0.0.1", 0, "")

    def test_unauthenticated_redirects_to_login(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")

    def test_wrong_bearer_rejected(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong-token-000000"})
        self.assertEqual(status, 303)

    def test_bearer_auth_works(self):
        status, _, body = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("לוח בקרה", body)

    def test_login_flow_and_cookie_flags(self):
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        cookie = self.login()
        status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)

    def test_login_wrong_token_401(self):
        _, headers, body = self.request("GET", "/login")
        cookie = headers["Set-Cookie"].split(";")[0]
        csrf = body.split('name="csrf_token" value="')[1].split('"')[0]
        form = urllib.parse.urlencode({"token": "wrong", "csrf_token": csrf})
        status, _, _ = self.request(
            "POST", "/login", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 401)

    def test_post_without_csrf_forbidden(self):
        cookie = self.login()
        form = urllib.parse.urlencode({"name": "X", "unit_price": "1"})
        status, _, _ = self.request(
            "POST", "/catalog", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 403)

    def test_bad_host_forbidden(self):
        status, _, _ = self.request("GET", "/", headers={
            **self.bearer(), "Host": "evil.example.com"})
        self.assertEqual(status, 403)

    def test_security_headers(self):
        _, headers, _ = self.request("GET", "/", headers=self.bearer())
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_token_never_in_pages(self):
        for path in ("/", "/quotes", "/catalog", "/profile", "/login"):
            _, _, body = self.request("GET", path, headers=self.bearer())
            self.assertNotIn(TOKEN, body)

    def test_put_method_rejected(self):
        status, _, _ = self.request("PUT", "/", headers=self.bearer())
        self.assertEqual(status, 405)

    def test_unknown_page_404(self):
        status, _, _ = self.request("GET", "/nope", headers=self.bearer())
        self.assertEqual(status, 404)

    def test_logout_invalidates_session(self):
        cookie = self.login()
        csrf = self.csrf_from("/", cookie)
        form = urllib.parse.urlencode({"csrf_token": csrf})
        status, _, _ = self.request(
            "POST", "/logout", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 303)
        status, headers, _ = self.request("GET", "/",
                                          headers={"Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")


class WebPageTests(WebTestCase):
    def test_dashboard_hebrew_rtl(self):
        _, _, body = self.request("GET", "/", headers=self.bearer())
        self.assertIn('dir="rtl"', body)
        self.assertIn("אינה חשבונית מס", body)

    def test_quotes_list(self):
        _, _, body = self.request("GET", "/quotes", headers=self.bearer())
        self.assertIn("QD-", body)

    def test_quote_detail_and_print(self):
        _, _, body = self.request("GET", "/quote?id=1", headers=self.bearer())
        self.assertIn("הצעת מחיר", body)
        status, _, body = self.request("GET", "/print?id=1",
                                       headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("אינו חשבונית מס", body)

    def test_catalog_page(self):
        _, _, body = self.request("GET", "/catalog", headers=self.bearer())
        self.assertIn("קטלוג מחירים", body)

    def test_reminders_page(self):
        _, _, body = self.request("GET", "/reminders?days=7",
                                  headers=self.bearer())
        self.assertIn("תזכורות", body)

    def test_new_quote_form(self):
        _, _, body = self.request("GET", "/quotes/new", headers=self.bearer())
        self.assertIn("הצעת מחיר חדשה", body)

    def test_create_quote_via_web(self):
        cookie = self.login()
        csrf = self.csrf_from("/quotes/new", cookie)
        form = urllib.parse.urlencode({
            "csrf_token": csrf, "client_name": "Web Client",
            "desc_0": "Job", "qty_0": "2", "price_0": "500",
            "discount_percent": "10", "sent": "on"})
        status, headers, _ = self.request(
            "POST", "/quotes/new", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 303)
        quote = self.store.list_quotes(search="Web Client")[0]
        self.assertEqual(str(quote["grand_total"]), "1062.00")
        self.assertEqual(quote["status"], "sent")

    def test_create_catalog_via_web(self):
        cookie = self.login()
        csrf = self.csrf_from("/catalog", cookie)
        form = urllib.parse.urlencode({
            "csrf_token": csrf, "name": "New job", "unit_price": "123"})
        status, _, _ = self.request(
            "POST", "/catalog", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertEqual(len(self.store.list_catalog(search="New job")), 1)

    def test_status_change_via_web(self):
        cookie = self.login()
        csrf = self.csrf_from("/quote?id=1", cookie)
        form = urllib.parse.urlencode({
            "csrf_token": csrf, "id": "1", "status": "approved"})
        status, _, _ = self.request(
            "POST", "/quote/status", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertEqual(self.store.get_quote(1)["status"], "approved")

    def test_profile_update_via_web(self):
        cookie = self.login()
        csrf = self.csrf_from("/profile", cookie)
        form = urllib.parse.urlencode({
            "csrf_token": csrf, "business_name": "Web Biz",
            "dealer_number": "512345678", "phone": "", "email": "",
            "address": "", "logo_path": "", "number_prefix": "QD",
            "default_payment_terms": "", "default_validity_days": "30",
            "default_vat_rate": "18"})
        status, _, _ = self.request(
            "POST", "/profile", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertEqual(self.svc.profile()["business_name"], "Web Biz")

    def test_invalid_input_shows_error_not_traceback(self):
        cookie = self.login()
        csrf = self.csrf_from("/quotes/new", cookie)
        form = urllib.parse.urlencode({
            "csrf_token": csrf, "client_name": "",
            "desc_0": "Job", "qty_0": "1", "price_0": "10"})
        status, _, body = self.request(
            "POST", "/quotes/new", form,
            {"Content-Type": "application/x-www-form-urlencoded",
             "Cookie": cookie})
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)


if __name__ == "__main__":
    unittest.main()
