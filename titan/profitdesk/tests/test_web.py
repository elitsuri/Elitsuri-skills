import http.client
import re
import threading
import unittest
import urllib.parse
from decimal import Decimal

from profitdesk.domain import Product
from profitdesk.errors import ValidationError
from profitdesk.services import seed_demo
from profitdesk.store import Store
from profitdesk.web import make_server

TOKEN = "test-token-0123456789abcdef"


class WebTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        seed_demo(self.store)
        self.server = make_server(self.store, host="127.0.0.1", port=0,
                                  token=TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02),
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = None
        all_headers = dict(headers or {})
        if body is not None:
            data = urllib.parse.urlencode(body)
            all_headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=data, headers=all_headers)
        response = conn.getresponse()
        payload = response.read().decode("utf-8")
        result = (response.status, dict(response.getheaders()), payload)
        conn.close()
        return result

    def login(self):
        status, headers, page = self.request("GET", "/login")
        self.assertEqual(status, 200)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        anon = headers["Set-Cookie"].split(";", 1)[0]
        status, headers, _ = self.request(
            "POST", "/login", {"csrf_token": csrf, "token": TOKEN},
            {"Cookie": anon})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        return {"Cookie": cookie}

    def csrf_from(self, headers, path="/"):
        status, _h, page = self.request("GET", path, headers=headers)
        self.assertEqual(status, 200)
        return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1), page

    # -- auth ---------------------------------------------------------
    def test_short_token_refused(self):
        with self.assertRaises(ValidationError):
            make_server(Store(":memory:"), port=0, token="short")

    def test_missing_token_refused(self):
        with self.assertRaises(ValidationError):
            make_server(Store(":memory:"), port=0, token="")

    def test_unauthenticated_redirects_to_login(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")

    def test_login_page_is_hebrew_rtl(self):
        status, _h, page = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn('lang="he" dir="rtl"', page)
        self.assertIn("כניסה", page)

    def test_wrong_token_rejected(self):
        _s, headers, page = self.request("GET", "/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        anon = headers["Set-Cookie"].split(";", 1)[0]
        status, _h, page = self.request(
            "POST", "/login", {"csrf_token": csrf, "token": "wrong-token-123456"},
            {"Cookie": anon})
        self.assertEqual(status, 200)
        self.assertIn("אסימון שגוי", page)

    def test_login_without_csrf_rejected(self):
        status, _h, _p = self.request("POST", "/login", {"token": TOKEN})
        self.assertEqual(status, 403)

    def test_bearer_auth(self):
        status, _h, page = self.request(
            "GET", "/", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIn("לוח בקרה", page)

    def test_bad_bearer_rejected(self):
        status, headers, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer nope-nope-nope"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login")

    def test_bad_host_rejected(self):
        status, _h, _p = self.request(
            "GET", "/", headers={"Host": "evil.example.com",
                                 "Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 400)

    def test_security_headers(self):
        _s, headers, _p = self.request("GET", "/login")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_session_cookie_flags(self):
        _s, headers, page = self.request("GET", "/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        anon = headers["Set-Cookie"].split(";", 1)[0]
        _s, headers, _p = self.request(
            "POST", "/login", {"csrf_token": csrf, "token": TOKEN},
            {"Cookie": anon})
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_logout_invalidates_session(self):
        headers = self.login()
        csrf, _page = self.csrf_from(headers)
        status, _h, _p = self.request("POST", "/logout",
                                      {"csrf_token": csrf}, headers)
        self.assertEqual(status, 303)
        status, _h, _p = self.request("GET", "/", headers=headers)
        self.assertEqual(status, 303)

    def test_post_without_csrf_rejected(self):
        headers = self.login()
        status, _h, _p = self.request(
            "POST", "/settings", {"business_type": "exempt"}, headers)
        self.assertEqual(status, 403)

    def test_unsupported_method(self):
        status, _h, _p = self.request(
            "PUT", "/", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 405)

    # -- pages and actions ---------------------------------------------
    def test_dashboard_hebrew_sorted_with_traffic_lights(self):
        headers = self.login()
        status, _h, page = self.request("GET", "/", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("רווחיות מוצרים", page)
        self.assertIn("ירוק", page)
        self.assertLess(page.index("DEMO-CANDLE"), page.index("DEMO-STICKER"))

    def test_create_product_via_web(self):
        headers = self.login()
        csrf, _page = self.csrf_from(headers, "/products/new")
        form = {
            "csrf_token": csrf, "sku": "WEB-1", "name": "מוצר מהרשת",
            "sale_price_incl_vat": "118", "product_cost": "59",
            "shipping_cost": "11.80", "packaging_cost": "5.90",
            "payment_fee_percent": "0", "returns_percent": "0",
            "ad_cost_per_sale": "11.80", "monthly_units": "5",
        }
        status, _h, _p = self.request("POST", "/products", form, headers)
        self.assertEqual(status, 303)
        self.assertIsNotNone(self.store.get_product("WEB-1", missing_ok=True))

    def test_create_invalid_product_shows_error(self):
        headers = self.login()
        csrf, _page = self.csrf_from(headers, "/products/new")
        form = {"csrf_token": csrf, "sku": "BAD", "name": "x",
                "sale_price_incl_vat": "-1", "product_cost": "0",
                "shipping_cost": "0", "packaging_cost": "0",
                "payment_fee_percent": "0", "returns_percent": "0",
                "ad_cost_per_sale": "0", "monthly_units": "0"}
        status, _h, page = self.request("POST", "/products", form, headers)
        self.assertEqual(status, 200)
        self.assertIn("שגיאה", page)
        self.assertIsNone(self.store.get_product("BAD", missing_ok=True))

    def test_preview_what_if_does_not_save(self):
        headers = self.login()
        csrf, page = self.csrf_from(headers, "/products/DEMO-MUG/edit")
        self.assertIn("מה-אם", page)
        product = self.store.get_product("DEMO-MUG")
        form = dict(product.to_dict())
        form["csrf_token"] = csrf
        form["sale_price_incl_vat"] = "118.00"
        status, _h, page = self.request(
            "POST", "/products/DEMO-MUG/preview", form, headers)
        self.assertEqual(status, 200)
        self.assertIn("לא נשמר", page)
        self.assertEqual(
            self.store.get_product("DEMO-MUG").sale_price_incl_vat,
            Decimal("59.00"))

    def test_update_product_via_web(self):
        headers = self.login()
        csrf, _page = self.csrf_from(headers, "/products/DEMO-MUG/edit")
        form = dict(self.store.get_product("DEMO-MUG").to_dict())
        form["csrf_token"] = csrf
        form["sale_price_incl_vat"] = "69.00"
        status, _h, _p = self.request(
            "POST", "/products/DEMO-MUG/update", form, headers)
        self.assertEqual(status, 303)
        self.assertEqual(
            self.store.get_product("DEMO-MUG").sale_price_incl_vat,
            Decimal("69.00"))

    def test_delete_product_via_web(self):
        headers = self.login()
        csrf, _page = self.csrf_from(headers, "/products/DEMO-MUG/edit")
        status, _h, _p = self.request(
            "POST", "/products/DEMO-MUG/delete",
            {"csrf_token": csrf}, headers)
        self.assertEqual(status, 303)
        self.assertIsNone(
            self.store.get_product("DEMO-MUG", missing_ok=True))

    def test_settings_switch_to_exempt_via_web(self):
        headers = self.login()
        csrf, page = self.csrf_from(headers, "/settings")
        self.assertIn("עוסק מורשה", page)
        self.assertIn("עוסק פטור", page)
        form = {"csrf_token": csrf, "business_type": "exempt",
                "vat_rate_percent": "18", "platform_monthly_fee": "118",
                "platform_monthly_orders": "100"}
        status, _h, _p = self.request("POST", "/settings", form, headers)
        self.assertEqual(status, 303)
        self.assertEqual(self.store.get_settings().business_type.value,
                         "exempt")

    def test_export_csv_via_web(self):
        headers = self.login()
        status, resp_headers, page = self.request(
            "GET", "/export.csv", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("text/csv", resp_headers["Content-Type"])
        self.assertIn("DEMO-CANDLE", page)

    def test_xss_name_escaped(self):
        self.store.add_product(Product(
            sku="XSS-1", name="<script>alert(1)</script>",
            sale_price_incl_vat=Decimal("10.00")))
        headers = self.login()
        _s, _h, page = self.request("GET", "/", headers=headers)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_unknown_page_404(self):
        headers = self.login()
        status, _h, _p = self.request("GET", "/nope", headers=headers)
        self.assertEqual(status, 404)

    def test_token_never_in_pages(self):
        headers = self.login()
        for path in ("/", "/settings", "/products/new"):
            _s, _h, page = self.request("GET", path, headers=headers)
            self.assertNotIn(TOKEN, page)


if __name__ == "__main__":
    unittest.main()
