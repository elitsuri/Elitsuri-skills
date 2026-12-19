"""Regression tests for independent reviewer findings (NO-GO -> fixes 1–17).

Each class is mapped to finding numbers in the reviewer report. Demo data only.
"""

import contextlib
import http.client
import io
import os
import re
import sqlite3
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from stockdesk import cli, domain, io_csv, reports, services, web
from stockdesk.errors import ConflictError, ValidationError
from stockdesk.store import Store


def make_product(store, sku="DEMO-001", opening=0, **kw):
    data = {"sku": sku, "name": "דמו — מוצר", "cost_agorot": 100,
            "price_agorot": 200}
    data.update(kw)
    product = store.add_product(data)
    if opening:
        store.add_movement(product["id"], "purchase", opening,
                           unit_cost_agorot=100)
    return product


def make_sent_po(store, qty=10, sku="DEMO-001"):
    supplier = store.add_supplier({"name": "דמו — ספק"})
    product = make_product(store, sku=sku, supplier_id=supplier["id"])
    po = store.create_po(
        supplier["id"],
        [{"product_id": product["id"], "qty_ordered": qty,
          "unit_cost_agorot": 100}],
    )
    store.set_po_status(po["id"], "sent")
    return supplier, product, po


class ConcurrentReceiveAdjustTest(unittest.TestCase):
    """Finding 1: Concurrent receiving/matching does not duplicate inventory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "stockdesk.db")
        store = Store(self.db)
        self.supplier, self.product, self.po = make_sent_po(store, qty=10)
        store.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_connections_receive_same_po_only_once(self):
        barrier = threading.Barrier(2)
        results, errors = [], []

        def receive():
            store = Store(self.db)
            try:
                barrier.wait(timeout=10)
                results.append(services.receive_po(store, self.po["id"]))
            except Exception as exc:  # noqa: BLE001 - caught for testing
                errors.append(exc)
            finally:
                store.close()

        threads = [threading.Thread(target=receive) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertEqual(len(results), 1, errors)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], (ConflictError, ValidationError))
        store = Store(self.db)
        try:
            self.assertEqual(store.on_hand(self.product["id"]), 10)
            po = store.get_po(self.po["id"])
            self.assertEqual(po["status"], "received")
            self.assertEqual(po["items"][0]["qty_received"], 10)
        finally:
            store.close()

    def test_second_connection_sees_updated_remaining(self):
        a, b = Store(self.db), Store(self.db)
        try:
            services.receive_po(a, self.po["id"], {self.product["id"]: 6})
            with self.assertRaises(ValidationError):
                services.receive_po(b, self.po["id"], {self.product["id"]: 6})
            services.receive_po(b, self.po["id"], {self.product["id"]: 4})
            self.assertEqual(b.on_hand(self.product["id"]), 10)
        finally:
            a.close()
            b.close()

    def test_concurrent_adjust_same_target_counts_once(self):
        barrier = threading.Barrier(2)
        errors = []

        def adjust():
            store = Store(self.db)
            try:
                barrier.wait(timeout=10)
                services.adjust_stock(store, self.product["id"], 50)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                store.close()

        threads = [threading.Thread(target=adjust) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertEqual(errors, [])
        store = Store(self.db)
        try:
            self.assertEqual(store.on_hand(self.product["id"]), 50)
        finally:
            store.close()


class WebHarness(unittest.TestCase):
    """Real server on a free port + http.client requests."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "stockdesk.db")
        store = Store(self.db)
        self.product = make_product(store, opening=20)
        store.close()
        self.servers = []

    def tearDown(self):
        for server, thread in self.servers:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.tmp.cleanup()

    def start(self, **kwargs):
        kwargs.setdefault("host", "127.0.0.1")
        kwargs.setdefault("port", 0)
        store_path = kwargs.pop("store_path", self.db)
        server = web.make_server(store_path, **kwargs)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        return server.server_address[1]

    def request(self, port, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            if host is not None:
                conn.putrequest(method, path, skip_host=True)
                conn.putheader("Host", host)
                for key, value in (headers or {}).items():
                    conn.putheader(key, value)
                if body is not None:
                    conn.putheader(
                        "Content-Length", str(len(body.encode("utf-8"))))
                conn.endheaders(body.encode("utf-8") if body else None)
            else:
                conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return (response.status, dict(response.getheaders()),
                    response.read().decode("utf-8"))
        finally:
            conn.close()

    def csrf(self, port, headers=None):
        status, _, body = self.request(port, "GET", "/", headers=headers)
        self.assertEqual(status, 200)
        return re.search(r'name="csrf_token" value="([^"]+)"', body).group(1)

    def on_hand(self):
        store = Store(self.db)
        try:
            return store.on_hand(self.product["id"])
        finally:
            store.close()


class WebTokenCookieTest(WebHarness):
    """Findings 2, 4, 12: Hebrew token, cookie, no token in pages, PRG."""

    TOKEN = "טוקן-סודי-123"

    def test_hebrew_token_query_sets_cookie_and_pages_are_clean(self):
        port = self.start(token=self.TOKEN)
        quoted = urllib.parse.quote(self.TOKEN)
        status, headers, body = self.request(port, "GET", f"/?token={quoted}")
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("stockdesk_token=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)
        self.assertNotIn("Secure", cookie)  # Local HTTP — documented
        # The token does not appear in page links/forms.
        self.assertNotIn(self.TOKEN, body)
        self.assertNotIn("?token=", body)
        self.assertIn('action="/sale"', body)
        # Next request works only with the cookie.
        pair = cookie.split(";")[0]
        status, _, body = self.request(
            port, "GET", "/products", headers={"Cookie": pair})
        self.assertEqual(status, 200)
        self.assertNotIn("?token=", body)

    def test_hebrew_token_header_and_non_ascii_attacker(self):
        port = self.start(token=self.TOKEN)
        # The header on the wire is UTF-8 bytes; http.server decodes as latin-1.
        wire = self.TOKEN.encode("utf-8").decode("latin-1")
        status, headers, _ = self.request(
            port, "GET", "/", headers={"X-StockDesk-Token": wire})
        self.assertEqual(status, 200)
        self.assertIn("stockdesk_token=", headers.get("Set-Cookie", ""))
        # Invalid non-ASCII token: clean 401, the connection does not drop.
        bad = urllib.parse.quote("טוקן-אחר-לגמרי")
        status, _, _ = self.request(port, "GET", f"/?token={bad}")
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            port, "GET", "/",
            headers={"X-StockDesk-Token": "ééé".encode("utf-8").decode("latin-1")})
        self.assertEqual(status, 401)

    def test_non_ascii_csrf_is_403_not_dropped(self):
        port = self.start(token=self.TOKEN)
        quoted = urllib.parse.quote(self.TOKEN)
        _, headers, _ = self.request(port, "GET", f"/?token={quoted}")
        pair = headers["Set-Cookie"].split(";")[0]
        body = urllib.parse.urlencode(
            {"product_id": self.product["id"], "qty": 1,
             "csrf_token": "טוקן-מזויף"})
        status, _, _ = self.request(
            port, "POST", "/sale", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Cookie": pair})
        self.assertEqual(status, 403)
        self.assertEqual(self.on_hand(), 20)

    def test_prg_redirect_without_token_and_refresh_is_safe(self):
        port = self.start(token=self.TOKEN)
        quoted = urllib.parse.quote(self.TOKEN)
        _, headers, _ = self.request(port, "GET", f"/?token={quoted}")
        pair = headers["Set-Cookie"].split(";")[0]
        csrf = self.csrf(port, headers={"Cookie": pair})
        body = urllib.parse.urlencode(
            {"product_id": self.product["id"], "qty": 3, "csrf_token": csrf})
        status, headers, _ = self.request(
            port, "POST", "/sale", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Cookie": pair})
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertEqual(self.on_hand(), 17)
        # "Refresh" = GET / again; inventory does not change.
        status, _, _ = self.request(
            port, "GET", "/", headers={"Cookie": pair})
        self.assertEqual(status, 200)
        self.assertEqual(self.on_hand(), 17)

    def test_post_with_query_token_redirects_and_sets_cookie(self):
        port = self.start(token="s3cret")
        csrf = self.csrf(port, headers={"X-StockDesk-Token": "s3cret"})
        body = urllib.parse.urlencode(
            {"product_id": self.product["id"], "qty": 1, "csrf_token": csrf})
        status, headers, _ = self.request(
            port, "POST", "/sale?token=s3cret", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        self.assertIn("stockdesk_token=", headers.get("Set-Cookie", ""))


class WebAllowedHostsTest(WebHarness):
    """Finding 3: Host check even on 0.0.0.0 when allowed_hosts is present."""

    def test_allowed_hosts_enforced_on_wildcard_bind(self):
        port = self.start(host="0.0.0.0", token="s3cret",
                          allowed_hosts="myhost.local")
        status, _, _ = self.request(
            port, "GET", "/?token=s3cret", host=f"evil.example:{port}")
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            port, "GET", "/?token=s3cret", host=f"myhost.local:{port}")
        self.assertEqual(status, 200)

    def test_allowed_hosts_from_env(self):
        with mock.patch.dict(os.environ,
                             {"STOCKDESK_ALLOWED_HOSTS": "envhost.local"}):
            port = self.start(host="0.0.0.0", token="s3cret")
        status, _, _ = self.request(
            port, "GET", "/?token=s3cret", host=f"evil.example:{port}")
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            port, "GET", "/?token=s3cret", host=f"envhost.local:{port}")
        self.assertEqual(status, 200)

    def test_wildcard_without_allowed_hosts_still_requires_token(self):
        # Documented in SECURITY: without allowed_hosts there is no Host check on 0.0.0.0,
        # but token is still mandatory.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STOCKDESK_ALLOWED_HOSTS", None)
            port = self.start(host="0.0.0.0", token="s3cret")
        status, _, _ = self.request(
            port, "GET", "/", host=f"anything.example:{port}")
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            port, "GET", "/?token=s3cret", host=f"anything.example:{port}")
        self.assertEqual(status, 200)


class WebMethodsAndMemoryTest(WebHarness):
    """Findings 10, 11: :memory: works; unsupported methods are gated."""

    def test_memory_store_path_works(self):
        port = self.start(store_path=":memory:")
        status, _, body = self.request(port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("לוח בקרה", body)

    def test_shared_store_instance_across_threads(self):
        store = Store(":memory:")
        product = make_product(store, opening=5)
        port = self.start(store_path=store)
        status, _, body = self.request(port, "GET", "/products")
        self.assertEqual(status, 200)
        self.assertIn("DEMO-001", body)
        csrf = self.csrf(port)
        body = urllib.parse.urlencode(
            {"product_id": product["id"], "qty": 2, "csrf_token": csrf})
        status, headers, _ = self.request(
            port, "POST", "/sale", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(store.on_hand(product["id"]), 3)
        store.close()

    def test_unsupported_methods_gated_with_security_headers(self):
        port = self.start()
        for method in ("HEAD", "OPTIONS", "PUT", "DELETE", "PROPFIND"):
            status, headers, body = self.request(port, method, "/")
            self.assertEqual(status, 405, method)
            self.assertEqual(headers.get("Allow"), "GET, POST")
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            self.assertIn("Content-Security-Policy", headers)
            if method == "HEAD":
                self.assertEqual(body, "")
        status, _, _ = self.request(
            port, "OPTIONS", "/", host=f"evil.example:{port}")
        self.assertEqual(status, 403)

    def test_unsupported_method_without_token_is_401(self):
        port = self.start(token="s3cret")
        for method in ("HEAD", "OPTIONS", "PROPFIND"):
            status, headers, _ = self.request(port, method, "/")
            self.assertEqual(status, 401, method)
            self.assertIn("Content-Security-Policy", headers)


class ReportsEscapeTest(unittest.TestCase):
    """Finding 5: Product name does not convert to a link/image in Markdown."""

    def test_link_and_image_syntax_escaped(self):
        store = Store(":memory:")
        try:
            make_product(
                store,
                name="דמו — [לחץ כאן](http://evil.example) "
                     "![תמונה](http://evil.example/x.png) \\סוף",
                reorder_point=5,
            )
            for md in (reports.dashboard_md(store),
                       reports.low_stock_md(store)):
                self.assertNotIn("](", md)
                self.assertNotIn("![", md)
                self.assertIn("\\[לחץ כאן\\]", md)
                self.assertIn("\\!\\[תמונה\\]", md)
                self.assertIn("\\\\סוף", md)
        finally:
            store.close()


class NumericBoundsTest(unittest.TestCase):
    """Finding 6: Upper bound for numbers; clean errors in CSV and CLI."""

    def test_domain_cap(self):
        self.assertEqual(domain.require_int(10**12, "qty"), 10**12)
        self.assertEqual(domain.require_int(-10**12, "qty"), -10**12)
        for bad in (10**12 + 1, -10**12 - 1, 10**30):
            with self.assertRaises(ValidationError):
                domain.require_int(bad, "qty")
            with self.assertRaises(ValidationError):
                domain.validate_agorot(bad)

    def test_store_rejects_huge_without_overflow(self):
        store = Store(":memory:")
        try:
            with self.assertRaises(ValidationError):
                store.add_product({"sku": "BIG-001", "name": "דמו",
                                   "cost_agorot": 10**30})
            product = make_product(store)
            with self.assertRaises(ValidationError):
                store.add_movement(product["id"], "purchase", 10**30)
        finally:
            store.close()

    def test_csv_huge_number_is_row_error_and_import_continues(self):
        store = Store(":memory:")
        try:
            text = (
                "sku,name,cost_agorot\n"
                f"BIG-001,דמו — ענק,{'9' * 40}\n"
                "OKK-001,דמו — תקין,500\n"
                f"BIG-002,דמו — ענק2,{'9' * 5000}\n"
            )
            result = io_csv.import_products_csv(store, text)
            self.assertEqual(result["created"], 1)
            self.assertEqual([e["row"] for e in result["errors"]], [2, 4])
            self.assertEqual(
                store.get_product_by_sku("OKK-001")["cost_agorot"], 500)
        finally:
            store.close()

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_cli_db_is_directory_code_1_hebrew_no_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.run_cli(["--db", tmp, "init"])
        self.assertEqual(code, 1)
        self.assertIn("שגיאה", err)
        self.assertNotIn("Traceback", err)

    def test_cli_port_out_of_range_code_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "x.db")
            for port in ("99999", "-1", "65536"):
                code, _, err = self.run_cli(
                    ["--db", db, "serve", f"--port={port}"])
                self.assertEqual(code, 1, port)
                self.assertIn("שגיאה", err)
                self.assertNotIn("Traceback", err)

    def test_cli_huge_qty_code_1_no_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "x.db")
            code, _, err = self.run_cli(
                ["--db", db, "move", "--product", "1", "--kind",
                 "purchase", "--qty", str(10**30)])
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)


class CsvImportFixesTest(unittest.TestCase):
    """Findings 7, 13, 14."""

    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_supplier_update_joins_outer_transaction(self):
        supplier = self.store.add_supplier(
            {"name": "דמו — ספק", "phone": "050-0000000"})
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                result = io_csv.import_suppliers_csv(
                    self.store,
                    "name,phone\nדמו — ספק,050-1111111\n")
                self.assertEqual(result["updated"], 1)
                raise RuntimeError("rollback חיצוני")
        self.assertEqual(
            self.store.get_supplier(supplier["id"])["phone"], "050-0000000")

    def test_supplier_length_limits_on_update_and_create(self):
        self.store.add_supplier({"name": "דמו — ספק"})
        text = (
            "name,contact_name,phone,notes\n"
            f"דמו — ספק,{'א' * 501},050,{''}\n"
            f"דמו — חדש,איש,{'5' * 51},הערה\n"
            f"דמו — חדש2,איש,050,{'ה' * 1001}\n"
        )
        result = io_csv.import_suppliers_csv(self.store, text)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(len(result["errors"]), 3)

    def test_bad_product_row_leaves_no_orphan_supplier(self):
        text = (
            "sku,name,supplier_name,cost_agorot\n"
            "BAD-001,דמו — שגוי,דמו — ספק יתום,לא-מספר\n"
            f"BAD-002,דמו — שגוי2,דמו — ספק יתום2,{'9' * 30}\n"
        )
        result = io_csv.import_products_csv(self.store, text)
        self.assertEqual(result["created"], 0)
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual(self.store.list_suppliers(), [])

    def test_formula_guard_roundtrip_phone_and_name(self):
        self.store.add_supplier(
            {"name": "דמו — ספק", "phone": "+972-50-1234567"})
        make_product(self.store, name="+דמו מוצר")
        suppliers_csv = io_csv.export_suppliers_csv(self.store)
        products_csv = io_csv.export_products_csv(self.store)
        self.assertIn("'+972-50-1234567", suppliers_csv)
        self.assertIn("'+דמו מוצר", products_csv)
        fresh = Store(":memory:")
        try:
            io_csv.import_suppliers_csv(fresh, suppliers_csv)
            io_csv.import_products_csv(fresh, products_csv)
            self.assertEqual(
                fresh.list_suppliers()[0]["phone"], "+972-50-1234567")
            self.assertEqual(
                fresh.get_product_by_sku("DEMO-001")["name"], "+דמו מוצר")
        finally:
            fresh.close()

    def test_apostrophe_before_letter_is_preserved(self):
        result = io_csv.import_products_csv(
            self.store, "sku,name\nLEG-001,'שלום\n")
        self.assertEqual(result["created"], 1)
        self.assertEqual(
            self.store.get_product_by_sku("LEG-001")["name"], "'שלום")


class MovementAndPoGateTest(unittest.TestCase):
    """Findings 8, 9."""

    def setUp(self):
        self.store = Store(":memory:")
        self.product = make_product(self.store, opening=10)

    def tearDown(self):
        self.store.close()

    def test_movement_sign_by_kind(self):
        pid = self.product["id"]
        for kind, qty in (("purchase", -1), ("return", -1),
                          ("sale", 1), ("damage", 1)):
            with self.subTest(kind=kind, qty=qty):
                with self.assertRaises(ValidationError):
                    self.store.add_movement(pid, kind, qty)
        self.store.add_movement(pid, "return", 2)
        self.store.add_movement(pid, "damage", -1)
        self.store.add_movement(pid, "adjustment", -1)
        self.store.add_movement(pid, "adjustment", 1)
        self.store.add_movement(pid, "count", -1)
        self.assertEqual(self.store.on_hand(pid), 10)

    def test_sale_and_adjust_on_inactive_rejected(self):
        self.store.deactivate_product(self.product["id"])
        with self.assertRaises(ConflictError):
            services.record_sale(self.store, self.product["id"], 1)
        with self.assertRaises(ConflictError):
            services.adjust_stock(self.store, self.product["id"], 5)
        with self.assertRaises(ConflictError):
            services.adjust_stock(self.store, self.product["id"], 10)
        self.assertEqual(self.store.on_hand(self.product["id"]), 10)

    def test_set_po_status_received_requires_full_receipt(self):
        _, product, po = make_sent_po(self.store, qty=4, sku="DEMO-777")
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "received")
        services.receive_po(self.store, po["id"], {product["id"]: 2})
        with self.assertRaises(ConflictError):
            self.store.set_po_status(po["id"], "received")
        updated = services.receive_po(self.store, po["id"])
        self.assertEqual(updated["status"], "received")
        self.assertIsNotNone(updated["received_at"])


class CliOutAndSeedAndIndexTest(unittest.TestCase):
    """Findings 15, 16, 17."""

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_out_pointing_at_db_rejected_and_db_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "stockdesk.db")
            code, _, _ = self.run_cli(["--db", db, "seed-demo"])
            self.assertEqual(code, 0)
            for argv in (["dashboard", "--out", db],
                         ["export", "products", "--out", db],
                         ["po-doc", "1", "--out", db]):
                code, _, err = self.run_cli(["--db", db, *argv])
                self.assertEqual(code, 1, argv)
                self.assertIn("שגיאה", err)
            code, out, _ = self.run_cli(
                ["--db", db, "list", "products", "--json"])
            self.assertEqual(code, 0)
            self.assertIn("DEMO-001", out)

    def test_seed_demo_atomic_on_mid_failure(self):
        store = Store(":memory:")
        try:
            store.conn.execute(
                "CREATE TRIGGER fail_seed BEFORE INSERT ON products"
                " WHEN NEW.sku = 'DEMO-003'"
                " BEGIN SELECT RAISE(ABORT, 'boom'); END")
            # The trigger drops INSERT; add_product converts IntegrityError
            # to ConflictError — bottom line: nothing remains from the seeding.
            with self.assertRaises((sqlite3.Error, ConflictError)):
                services.seed_demo(store)
            self.assertEqual(store.list_products(), [])
            self.assertEqual(store.list_suppliers(), [])
            self.assertEqual(store.list_pos(), [])
            store.conn.execute("DROP TRIGGER fail_seed")
            result = services.seed_demo(store)
            self.assertTrue(result["seeded"])
            self.assertEqual(len(store.list_products()), 6)
        finally:
            store.close()

    def test_schema_indexes_exist(self):
        store = Store(":memory:")
        try:
            names = {row[0] for row in store.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertIn("idx_stock_movements_product", names)
            self.assertIn("idx_purchase_order_items_po", names)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
