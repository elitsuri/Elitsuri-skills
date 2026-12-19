"""reports + web tests: Hebrew reports with escaping, and secure local web server."""

import http.client
import re
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

from stockdesk import reports, web
from stockdesk.store import Store

EVIL_PRODUCT = "דמו — <script>alert(1)</script>|מוצר"
EVIL_SUPPLIER = "דמו — ספק <b>א</b>|ראשי"
EVIL_CATEGORY = "דמו — <b>קטג</b>|x"


def seed(store: Store) -> dict:
    """Demo data only, including dangerous characters for escape testing."""
    store.init_schema()
    supplier = store.add_supplier(
        {
            "name": EVIL_SUPPLIER,
            "contact_name": "דמו — איש <i>קשר</i>",
            "email": "demo@example.com",
            "phone": "050-0000000",
            "lead_time_days": 3,
        }
    )
    low = store.add_product(
        {
            "sku": "DEMO-001",
            "name": EVIL_PRODUCT,
            "category": EVIL_CATEGORY,
            "supplier_id": supplier["id"],
            "cost_agorot": 12345,
            "price_agorot": 19900,
            "reorder_point": 5,
            "reorder_qty": 10,
        }
    )
    plenty = store.add_product(
        {
            "sku": "DEMO-002",
            "name": "דמו — מוצר שני",
            "category": "דמו — כללי",
            "supplier_id": supplier["id"],
            "cost_agorot": 500,
            "price_agorot": 900,
            "reorder_point": 1,
            "reorder_qty": 5,
        }
    )
    store.add_movement(low["id"], "purchase", 2, unit_cost_agorot=12345)
    store.add_movement(plenty["id"], "purchase", 20, unit_cost_agorot=500)
    po = store.create_po(
        supplier["id"],
        [
            {
                "product_id": low["id"],
                "qty_ordered": 10,
                "unit_cost_agorot": 12345,
            }
        ],
        expected_date="2026-12-25",
        note="דמו — הערה <u>|</u>",
    )
    store.set_po_status(po["id"], "sent")
    return {"supplier": supplier, "low": low, "plenty": plenty, "po": po}


class ReportsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = Store(":memory:")
        self.data = seed(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def test_dashboard_hebrew_sections_and_escape(self) -> None:
        md = reports.dashboard_md(self.store)
        for heading in ("לוח בקרה", "מדדים", "מלאי נמוך", "תוכנית הזמנה",
                        "שווי מלאי", "הזמנות רכש פתוחות"):
            self.assertIn(heading, md)
        self.assertIn('dir="rtl"', md)
        # HTML and | escaping of user data
        self.assertIn("&lt;script&gt;", md)
        self.assertNotIn("<script>", md)
        self.assertNotIn("</script>", md)
        self.assertIn("\\|מוצר", md)
        self.assertIn("&lt;b&gt;", md)  # Vendor/category name
        self.assertIn("DEMO-001", md)
        self.assertIn("₪", md)

    def test_low_stock_md(self) -> None:
        md = reports.low_stock_md(self.store)
        self.assertIn("מלאי נמוך", md)
        self.assertIn("DEMO-001", md)
        self.assertNotIn("DEMO-002", md)
        self.assertIn("&lt;script&gt;", md)
        self.assertNotIn("<script>", md)
        self.assertIn("\\|", md)

    def test_valuation_md_totals_and_category_escape(self) -> None:
        md = reports.valuation_md(self.store)
        self.assertIn("שווי מלאי", md)
        # Cost: 2*12345 + 20*500 = 34690 agorot; Sale: 2*19900 + 20*900 = 57800
        self.assertIn("346.90 ₪", md)
        self.assertIn("578.00 ₪", md)
        self.assertIn("&lt;b&gt;קטג&lt;/b&gt;\\|x", md)
        self.assertNotIn("<b>קטג</b>", md)

    def test_purchase_order_md(self) -> None:
        md = reports.purchase_order_md(self.store, self.data["po"]["id"])
        self.assertIn("הזמנת רכש", md)
        self.assertIn("נשלחה", md)
        self.assertIn("2026-12-25", md)
        # Total: 10 * 12345 = 123450 agorot
        self.assertIn("1,234.50 ₪", md)
        self.assertIn("&lt;script&gt;", md)
        self.assertNotIn("<script>", md)
        self.assertIn("\\|", md)
        self.assertIn("&lt;u&gt;", md)  # Order note
        self.assertNotIn("<u>", md)

    def test_empty_store_reports_do_not_crash(self) -> None:
        empty = Store(":memory:")
        try:
            empty.init_schema()
            dashboard = reports.dashboard_md(empty)
            self.assertIn("אין פריטים במלאי נמוך", dashboard)
            self.assertIn("אין הזמנות רכש פתוחות", dashboard)
            self.assertIn("מלאי נמוך", reports.low_stock_md(empty))
            self.assertIn("שווי מלאי", reports.valuation_md(empty))
        finally:
            empty.close()


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = str(Path(cls.tmp.name) / "stockdesk.db")
        store = Store(cls.db_path)
        try:
            cls.data = seed(store)
        finally:
            store.close()
        cls.server = web.make_server(cls.db_path, host="127.0.0.1", port=0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def request(self, method, path, body=None, headers=None, host=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=10)
        try:
            if host is not None:
                conn.putrequest(method, path, skip_host=True)
                conn.putheader("Host", host)
                for key, value in (headers or {}).items():
                    conn.putheader(key, value)
                if body is not None:
                    conn.putheader("Content-Length", str(len(body.encode("utf-8"))))
                conn.endheaders(body.encode("utf-8") if body else None)
            else:
                conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            text = response.read().decode("utf-8")
            return response.status, dict(response.getheaders()), text
        finally:
            conn.close()

    def csrf_token(self, path="/", port=None, headers=None) -> str:
        status, _, body = self.request("GET", path, headers=headers, port=port)
        self.assertEqual(status, 200)
        match = re.search(r'name="csrf_token" value="([^"]+)"', body)
        self.assertIsNotNone(match, "טופס חייב להכיל CSRF token")
        return match.group(1)

    def on_hand(self, product_id: int) -> int:
        store = Store(self.db_path)
        try:
            return store.on_hand(product_id)
        finally:
            store.close()

    def post_form(self, path, fields, port=None):
        body = urllib.parse.urlencode(fields)
        return self.request(
            "POST",
            path,
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            port=port,
        )

    def test_dashboard_200_rtl_security_headers_no_script(self) -> None:
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('lang="he"', body)
        self.assertIn('dir="rtl"', body)
        self.assertIn("לוח בקרה", body)
        self.assertEqual(
            headers.get("Content-Security-Policy"),
            "default-src 'none'; style-src 'unsafe-inline'",
        )
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertNotIn("<script", body.lower())
        # Dangerous user data appears escaped only
        self.assertIn("&lt;script&gt;", body)
        self.assertNotIn("<script>alert", body)

    def test_get_pages(self) -> None:
        for path, needle in (
            ("/products", "DEMO-002"),
            ("/low-stock", "DEMO-001"),
            ("/pos", "נשלחה"),
        ):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(needle, body, path)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            self.assertNotIn("<script", body.lower())
        status, _, _ = self.request("GET", "/no-such-page")
        self.assertEqual(status, 404)

    def test_foreign_host_rejected_403(self) -> None:
        status, _, _ = self.request(
            "GET", "/", host=f"evil.example:{self.port}"
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/", host="evil.example")
        self.assertEqual(status, 403)

    def test_post_without_csrf_403_and_no_change(self) -> None:
        product_id = self.data["plenty"]["id"]
        before = self.on_hand(product_id)
        status, _, _ = self.post_form(
            "/sale", {"product_id": product_id, "qty": 1}
        )
        self.assertEqual(status, 403)
        status, _, _ = self.post_form(
            "/sale",
            {"product_id": product_id, "qty": 1, "csrf_token": "wrong-token"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.on_hand(product_id), before)

    def test_post_sale_changes_inventory(self) -> None:
        product_id = self.data["plenty"]["id"]
        before = self.on_hand(product_id)
        csrf = self.csrf_token()
        status, headers, _ = self.post_form(
            "/sale",
            {"product_id": product_id, "qty": 2, "csrf_token": csrf},
        )
        # PRG (reviewer finding): Successful POST = 303 redirect to /, refreshing does not resubmit.
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertEqual(self.on_hand(product_id), before - 2)

    def test_post_adjust_changes_inventory(self) -> None:
        product_id = self.data["low"]["id"]
        csrf = self.csrf_token()
        status, headers, _ = self.post_form(
            "/adjust",
            {"product_id": product_id, "to": 7, "csrf_token": csrf},
        )
        # PRG (reviewer finding): Successful POST = 303 redirect to /.
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertEqual(self.on_hand(product_id), 7)

    def test_post_validation_errors_are_400_not_500(self) -> None:
        csrf = self.csrf_token()
        product_id = self.data["plenty"]["id"]
        for path, fields in (
            ("/sale", {"product_id": product_id, "qty": "abc"}),
            ("/sale", {"product_id": product_id, "qty": 0}),
            ("/sale", {"product_id": product_id, "qty": 999999}),
            ("/adjust", {"product_id": product_id, "to": -1}),
            ("/adjust", {"product_id": "xyz", "to": 3}),
        ):
            status, _, body = self.post_form(
                path, {**fields, "csrf_token": csrf}
            )
            self.assertEqual(status, 400, (path, fields, body))

    def test_token_required_when_configured(self) -> None:
        server = web.make_server(
            self.db_path, host="127.0.0.1", port=0, token="s3cret-token"
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, _, _ = self.request("GET", "/", port=port)
            self.assertEqual(status, 401)
            status, _, _ = self.request("GET", "/?token=wrong", port=port)
            self.assertEqual(status, 401)
            status, headers, body = self.request(
                "GET", "/?token=s3cret-token", port=port
            )
            self.assertEqual(status, 200)
            self.assertIn("לוח בקרה", body)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            status, _, _ = self.request(
                "GET",
                "/",
                headers={"X-StockDesk-Token": "s3cret-token"},
                port=port,
            )
            self.assertEqual(status, 200)
            # POST without a token is also rejected before CSRF
            status, _, _ = self.post_form(
                "/sale",
                {"product_id": self.data["plenty"]["id"], "qty": 1},
                port=port,
            )
            self.assertEqual(status, 401)
        finally:
            server.shutdown()
            server.server_close()

    def test_non_loopback_without_token_raises_value_error(self) -> None:
        for host in ("0.0.0.0", "192.0.2.10", "::"):
            with self.assertRaises(ValueError, msg=host):
                web.make_server(self.db_path, host=host, port=0)

    def test_non_loopback_with_token_binds_and_requires_token(self) -> None:
        server = web.make_server(
            self.db_path, host="0.0.0.0", port=0, token="s3cret-token"
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, _, _ = self.request("GET", "/", port=port)
            self.assertEqual(status, 401)
            status, _, body = self.request(
                "GET", "/?token=s3cret-token", port=port
            )
            self.assertEqual(status, 200)
            self.assertIn("לוח בקרה", body)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
