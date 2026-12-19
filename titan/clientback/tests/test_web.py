import http.client
import re
import threading
import unittest
from datetime import date
from urllib.parse import urlencode

from clientback.errors import ClientBackError
from clientback.services import ClientBackService
from clientback.store import Store
from clientback.web import make_server

TOKEN = "test-token-0123456789abcdef"


class WebCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.store.init_schema()
        ClientBackService(self.store).seed_demo(date.today())
        self.server = make_server(self.store, "127.0.0.1", 0, TOKEN)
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
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        result = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return result

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def login(self):
        status, _, page = self.request("GET", "/login")
        self.assertEqual(status, 200)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        status, headers, _ = self.request(
            "POST", "/login",
            urlencode({"token": TOKEN, "csrf_token": csrf}))
        self.assertEqual(status, 302)
        return headers["Set-Cookie"].split(";")[0]


class TestWebAuth(WebCase):
    def test_short_token_refused(self):
        with self.assertRaises(ClientBackError):
            make_server(self.store, "127.0.0.1", 0, "short")

    def test_empty_token_refused(self):
        with self.assertRaises(ClientBackError):
            make_server(self.store, "127.0.0.1", 0, "")

    def test_unauthenticated_redirects_to_login(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/login")

    def test_wrong_bearer_rejected(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong-token-0123456789"})
        self.assertEqual(status, 302)

    def test_bearer_auth_works(self):
        status, _, page = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("לוח בקרה", page)

    def test_login_flow_and_cookie_flags(self):
        status, _, page = self.request("GET", "/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        status, headers, _ = self.request(
            "POST", "/login", urlencode({"token": TOKEN, "csrf_token": csrf}))
        self.assertEqual(status, 302)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])

    def test_login_wrong_token(self):
        status, _, page = self.request("GET", "/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        status, _, _ = self.request(
            "POST", "/login",
            urlencode({"token": "wrong-token-0123456789", "csrf_token": csrf}))
        self.assertEqual(status, 401)

    def test_login_without_csrf_rejected(self):
        status, _, _ = self.request("POST", "/login",
                                    urlencode({"token": TOKEN}))
        self.assertEqual(status, 403)

    def test_bad_host_rejected(self):
        status, _, _ = self.request("GET", "/", headers={
            **self.bearer(), "Host": "evil.example.com"})
        self.assertEqual(status, 403)

    def test_security_headers_present(self):
        status, headers, _ = self.request("GET", "/", headers=self.bearer())
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_token_not_in_page(self):
        _, _, page = self.request("GET", "/", headers=self.bearer())
        self.assertNotIn(TOKEN, page)

    def test_post_without_csrf_rejected(self):
        cookie = self.login()
        status, _, _ = self.request(
            "POST", "/mark-sent",
            urlencode({"client_id": "1", "kind": "winback"}),
            headers={"Cookie": cookie})
        self.assertEqual(status, 403)


class TestWebPages(WebCase):
    def test_dashboard_rtl_hebrew(self):
        _, _, page = self.request("GET", "/", headers=self.bearer())
        self.assertIn('dir="rtl"', page)
        self.assertIn('lang="he"', page)

    def test_due_page_lists_clients_with_messages(self):
        status, _, page = self.request("GET", "/due", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("מי להזמין חזרה היום", page)
        self.assertIn("דנה", page)

    def test_birthdays_page(self):
        status, _, page = self.request("GET", "/birthdays", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("ימי הולדת", page)

    def test_clients_page(self):
        status, _, page = self.request("GET", "/clients", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("לקוחות", page)

    def test_client_page(self):
        status, _, page = self.request("GET", "/client?id=1", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("דנה דוגמה", page)

    def test_report_page(self):
        status, _, page = self.request("GET", "/report", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("הלקוחות הנאמנות", page)

    def test_unknown_page_404(self):
        status, _, _ = self.request("GET", "/nope", headers=self.bearer())
        self.assertEqual(status, 404)

    def test_html_escaping(self):
        svc = ClientBackService(self.store)
        svc.add_client("<script>alert(1)</script>", today=date.today())
        _, _, page = self.request("GET", "/clients", headers=self.bearer())
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_add_client_via_form(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/clients", headers={"Cookie": cookie})
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        status, headers, _ = self.request(
            "POST", "/add-client",
            urlencode({"csrf_token": csrf, "name": "לקוחה חדשה",
                       "phone": "050-0000099", "birthday": ""}),
            headers={"Cookie": cookie})
        self.assertEqual(status, 302)
        self.assertEqual(self.store.count_clients(), 9)

    def test_mark_sent_via_form_removes_from_due(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/due", headers={"Cookie": cookie})
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        status, _, _ = self.request(
            "POST", "/mark-sent",
            urlencode({"csrf_token": csrf, "client_id": "1", "kind": "winback"}),
            headers={"Cookie": cookie})
        self.assertEqual(status, 302)
        due = ClientBackService(self.store).due_list(date.today())
        self.assertNotIn(1, [e.client.id for e in due])

    def test_logout_invalidates_session(self):
        cookie = self.login()
        _, _, page = self.request("GET", "/", headers={"Cookie": cookie})
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        self.request("POST", "/logout", urlencode({"csrf_token": csrf}),
                     headers={"Cookie": cookie})
        status, headers, _ = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/login")


if __name__ == "__main__":
    unittest.main()
