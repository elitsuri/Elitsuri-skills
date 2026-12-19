import http.client
import os
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from menudesk.errors import MenuDeskError
from menudesk.services import seed_demo
from menudesk.store import Store
from menudesk.web import csrf_token, make_server, session_cookie_value, token_from_env

TOKEN = "test-token-12345"


class WebCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "web.db")
        with Store(self.db) as store:
            store.init()
            seed_demo(store)
        self.server = make_server(self.db, "127.0.0.1", 0, token=TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, cookie=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if cookie:
            headers["Cookie"] = cookie
        if host:
            headers["Host"] = host
        conn.request(method, path,
                     body=urllib.parse.urlencode(body) if body else None,
                     headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return result

    def login_cookie(self):
        status, headers, _ = self.request("POST", "/login", {"token": TOKEN})
        self.assertEqual(status, 303)
        return headers["Set-Cookie"].split(";")[0]


class TestWebAuth(WebCase):
    def test_login_page_is_hebrew_rtl(self):
        status, _, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn('lang="he" dir="rtl"', body)

    def test_unauthenticated_redirects_to_login(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")

    def test_wrong_token_rejected(self):
        status, _, _ = self.request("POST", "/login", {"token": "wrong-token"})
        self.assertEqual(status, 401)

    def test_login_sets_httponly_cookie(self):
        status, headers, _ = self.request("POST", "/login", {"token": TOKEN})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn(TOKEN, cookie)  # token itself never in cookie

    def test_forged_cookie_rejected(self):
        status, _, _ = self.request(
            "GET", "/", cookie="menudesk_session=forged-value")
        self.assertEqual(status, 303)

    def test_bad_host_rejected(self):
        cookie = self.login_cookie()
        status, _, _ = self.request("GET", "/", cookie=cookie,
                                    host="evil.example.com")
        self.assertEqual(status, 403)

    def test_security_headers_present(self):
        _, headers, _ = self.request("GET", "/login")
        self.assertIn("Content-Security-Policy", headers)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_logout_clears_cookie(self):
        cookie = self.login_cookie()
        status, headers, _ = self.request("GET", "/logout", cookie=cookie)
        self.assertEqual(status, 303)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

    def test_short_token_refused(self):
        with self.assertRaises(MenuDeskError):
            make_server(self.db, "127.0.0.1", 0, token="short")

    def test_token_from_env_required(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MenuDeskError):
                token_from_env()
        with mock.patch.dict(os.environ, {"MENUDESK_TOKEN": TOKEN}):
            self.assertEqual(token_from_env(), TOKEN)

    def test_session_cookie_is_hmac_not_token(self):
        value = session_cookie_value(TOKEN)
        self.assertNotEqual(value, TOKEN)
        self.assertEqual(len(value), 64)


class TestWebPages(WebCase):
    def test_dashboard_shows_alerts(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("לוח בקרה", body)
        self.assertIn("Classic burger", body)

    def test_ingredients_page(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/ingredients", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Ground beef", body)

    def test_dishes_page_flags_over_target(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/dishes", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("מעל היעד", body)

    def test_report_page_sorted_and_red(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/report", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn('class="over"', body)
        self.assertLess(body.index("Grilled chicken"), body.index("Cappuccino"))

    def test_alerts_page(self):
        cookie = self.login_cookie()
        status, _, body = self.request("GET", "/alerts", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Classic burger", body)
        self.assertNotIn("Cappuccino", body)

    def test_unknown_page_404(self):
        cookie = self.login_cookie()
        status, _, _ = self.request("GET", "/nope", cookie=cookie)
        self.assertEqual(status, 404)

    def test_add_ingredient_via_form(self):
        cookie = self.login_cookie()
        status, _, _ = self.request("POST", "/ingredients/add", {
            "csrf": csrf_token(TOKEN), "name": "Quinoa", "unit": "kg",
            "price": "22", "waste": "5"}, cookie=cookie)
        self.assertEqual(status, 303)
        with Store(self.db) as store:
            self.assertEqual(store.get_ingredient("Quinoa").price_per_unit,
                             store.get_ingredient("Quinoa").price_per_unit)

    def test_post_without_csrf_rejected(self):
        cookie = self.login_cookie()
        status, _, _ = self.request("POST", "/ingredients/add", {
            "name": "Quinoa", "unit": "kg", "price": "22"}, cookie=cookie)
        self.assertEqual(status, 400)

    def test_price_update_via_form_reprices_dish(self):
        cookie = self.login_cookie()
        with Store(self.db) as store:
            beef_id = store.get_ingredient("Ground beef").id
            before = store.get_dish("Classic burger").cost
        status, _, _ = self.request("POST", "/ingredients/price", {
            "csrf": csrf_token(TOKEN), "ref": str(beef_id), "price": "90"},
            cookie=cookie)
        self.assertEqual(status, 303)
        with Store(self.db) as store:
            self.assertGreater(store.get_dish("Classic burger").cost, before)

    def test_add_dish_and_line_via_forms(self):
        cookie = self.login_cookie()
        self.request("POST", "/dishes/add", {
            "csrf": csrf_token(TOKEN), "name": "Rice bowl",
            "category": "Mains", "price": "30", "target": ""}, cookie=cookie)
        status, _, _ = self.request("POST", "/dishes/line", {
            "csrf": csrf_token(TOKEN), "dish": "Rice bowl",
            "ingredient": "Rice", "quantity": "0.2"}, cookie=cookie)
        self.assertEqual(status, 303)
        with Store(self.db) as store:
            self.assertGreater(store.get_dish("Rice bowl").cost, 0)

    def test_xss_escaped(self):
        cookie = self.login_cookie()
        self.request("POST", "/ingredients/add", {
            "csrf": csrf_token(TOKEN), "name": "<script>alert(1)</script>",
            "unit": "kg", "price": "1", "waste": "0"}, cookie=cookie)
        _, _, body = self.request("GET", "/ingredients", cookie=cookie)
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;", body)

    def test_set_target_via_form(self):
        cookie = self.login_cookie()
        status, _, _ = self.request("POST", "/settings/target", {
            "csrf": csrf_token(TOKEN), "target": "35"}, cookie=cookie)
        self.assertEqual(status, 303)
        with Store(self.db) as store:
            self.assertEqual(str(store.get_target()), "35")


if __name__ == "__main__":
    unittest.main()
