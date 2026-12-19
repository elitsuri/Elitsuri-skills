"""Tests for invoicedesk.io_csv and invoicedesk.web (SPEC sections 7-8)."""

import http.client
import re
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

from invoicedesk.domain import CatalogItem, Client, LineInput
from invoicedesk.errors import ValidationError
from invoicedesk.io_csv import (
    export_clients,
    export_invoices_csv,
    export_items,
    import_clients,
    import_items,
)
from invoicedesk.services import InvoiceService
from invoicedesk.store import Store
from invoicedesk.web import make_server

TOKEN = "test-token-0123456789abcdef"
CLIENT_HEADER = "name,email,phone,address,tax_id,payment_terms_days,notes"
ITEM_HEADER = "sku,name,unit_price_cents,tax_bps,active"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def make_store(test_case):
    tmp = tempfile.TemporaryDirectory()
    test_case.addCleanup(tmp.cleanup)
    store = Store(str(Path(tmp.name) / "test.db"))
    test_case.addCleanup(store.close)
    return store


class CsvClientTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)

    def test_export_empty_has_exact_header(self):
        self.assertEqual(export_clients(self.store), CLIENT_HEADER + "\n")

    def test_import_clients_happy_path(self):
        text = (
            CLIENT_HEADER + "\n"
            "Acme Ltd,ops@acme.example,+1 555 0100,1 Main St,TAX-1,14,First\n"
            "Beta Co,,,,,,\n"
        )
        result = import_clients(self.store, text)
        self.assertEqual(result.imported, 2)
        self.assertEqual(result.errors, [])
        clients = self.store.list_clients()
        self.assertEqual(clients[0].name, "Acme Ltd")
        self.assertEqual(clients[0].payment_terms_days, 14)
        self.assertEqual(clients[1].payment_terms_days, 30)  # default

    def test_client_round_trip_with_commas_and_quotes(self):
        self.store.add_client(Client(
            id=None, name='Acme, "Inc."', email="a@acme.example",
            address="1 Main St, Suite 2", notes='Says "hello", often',
            payment_terms_days=7,
        ))
        other = make_store(self)
        result = import_clients(other, export_clients(self.store))
        self.assertEqual((result.imported, result.errors), (1, []))
        clone = other.list_clients()[0]
        self.assertEqual(clone.name, 'Acme, "Inc."')
        self.assertEqual(clone.address, "1 Main St, Suite 2")
        self.assertEqual(clone.notes, 'Says "hello", often')
        self.assertEqual(clone.payment_terms_days, 7)

    def test_formula_cells_are_guarded_on_export(self):
        for prefix in "=+-@|%":
            self.store.add_client(Client(id=None, name=f"{prefix}SUM(A1:A2)"))
        exported = export_clients(self.store)
        for prefix in "=+-@|%":
            self.assertIn(f"'{prefix}SUM(A1:A2)", exported)

    def test_formula_cells_round_trip(self):
        names = [f"{p}payload" for p in "=+-@|%"]
        for name in names:
            self.store.add_client(Client(id=None, name=name, notes="=note"))
        other = make_store(self)
        result = import_clients(other, export_clients(self.store))
        self.assertEqual(result.errors, [])
        self.assertEqual([c.name for c in other.list_clients()], names)
        self.assertTrue(all(c.notes == "=note" for c in other.list_clients()))

    def test_import_strips_guard_quote(self):
        text = CLIENT_HEADER + "\n'=cmd,,'@handle,,,,'%pct\n"
        result = import_clients(self.store, text)
        self.assertEqual(result.imported, 1)
        client = self.store.list_clients()[0]
        self.assertEqual(client.name, "=cmd")
        self.assertEqual(client.phone, "@handle")
        self.assertEqual(client.notes, "%pct")

    def test_leading_apostrophe_before_text_is_preserved(self):
        text = CLIENT_HEADER + "\n'Acme,,,,,,\n"
        import_clients(self.store, text)
        self.assertEqual(self.store.list_clients()[0].name, "'Acme")

    def test_wrong_header_is_hard_error(self):
        with self.assertRaises(ValidationError):
            import_clients(self.store, "name,email\nAcme,a@b.example\n")
        with self.assertRaises(ValidationError):
            import_clients(self.store, "Name,email,phone,address,tax_id,payment_terms_days,notes\n")
        self.assertEqual(self.store.list_clients(), [])

    def test_empty_input_is_hard_error(self):
        with self.assertRaises(ValidationError):
            import_clients(self.store, "")
        with self.assertRaises(ValidationError):
            import_items(self.store, "   \n")

    def test_row_errors_collected_good_rows_imported(self):
        text = (
            CLIENT_HEADER + "\n"
            "Good One,,,,,30,\n"                    # row 2: ok
            "Bad Email,not-an-email,,,,30,\n"        # row 3: bad email
            "Bad Terms,,,,,thirty,\n"                # row 4: bad int
            "Too,Few,Columns\n"                      # row 5: wrong width
            ",,,,,30,\n"                             # row 6: empty name
            "Good Two,,,,,0,\n"                      # row 7: ok
        )
        result = import_clients(self.store, text)
        self.assertEqual(result.imported, 2)
        self.assertEqual(len(result.errors), 4)
        joined = "\n".join(result.errors)
        for row in (3, 4, 5, 6):
            self.assertIn(f"Row {row}:", joined)
        self.assertEqual(
            [c.name for c in self.store.list_clients()], ["Good One", "Good Two"]
        )

    def test_bom_and_blank_lines_tolerated(self):
        text = "\ufeff" + CLIENT_HEADER + "\n\nAcme,,,,,,\n\n"
        result = import_clients(self.store, text)
        self.assertEqual((result.imported, result.errors), (1, []))

    def test_oversized_input_rejected(self):
        text = CLIENT_HEADER + "\n" + ("A" * (1024 * 1024)) + ",,,,,,\n"
        with self.assertRaises(ValidationError):
            import_clients(self.store, text)

    def test_too_many_rows_rejected(self):
        rows = "\n".join(f"Client {i},,,,,," for i in range(5001))
        with self.assertRaises(ValidationError):
            import_clients(self.store, CLIENT_HEADER + "\n" + rows + "\n")
        self.assertEqual(self.store.list_clients(), [])

    def test_numbers_never_quote_prefixed(self):
        self.store.add_client(Client(id=None, name="Acme", payment_terms_days=30))
        exported = export_clients(self.store)
        self.assertIn(",30,", exported)
        self.assertNotIn("'30", exported)


class CsvItemTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)

    def test_export_empty_has_exact_header(self):
        self.assertEqual(export_items(self.store), ITEM_HEADER + "\n")

    def test_import_items_and_active_variants(self):
        text = (
            ITEM_HEADER + "\n"
            "SKU-1,Widget,1999,2000,true\n"
            "SKU-2,Gadget,500,,false\n"
            "SKU-3,Thing,0,0,1\n"
            "SKU-4,Other,100,500,yes\n"
            "SKU-5,Off,100,500,0\n"
        )
        result = import_items(self.store, text)
        self.assertEqual((result.imported, result.errors), (5, []))
        items = {i.sku: i for i in self.store.list_items()}
        self.assertTrue(items["SKU-1"].active)
        self.assertFalse(items["SKU-2"].active)
        self.assertEqual(items["SKU-2"].tax_bps, 0)
        self.assertTrue(items["SKU-3"].active)
        self.assertFalse(items["SKU-5"].active)

    def test_item_round_trip_including_formula_name(self):
        self.store.add_item(CatalogItem(
            id=None, sku="SKU-9", name="=HYPERLINK(x)", unit_price_cents=12345,
            tax_bps=750, active=False,
        ))
        exported = export_items(self.store)
        self.assertIn("'=HYPERLINK(x)", exported)
        self.assertIn(",12345,750,false", exported)
        other = make_store(self)
        result = import_items(other, exported)
        self.assertEqual((result.imported, result.errors), (1, []))
        clone = other.list_items()[0]
        self.assertEqual(clone.name, "=HYPERLINK(x)")
        self.assertFalse(clone.active)

    def test_item_row_errors_and_duplicate_sku(self):
        text = (
            ITEM_HEADER + "\n"
            "SKU-1,Widget,100,0,true\n"       # ok
            "SKU-1,Duplicate,100,0,true\n"    # duplicate sku
            "bad sku!,Broken,100,0,true\n"    # invalid sku
            "SKU-2,NegPrice,-5,0,true\n"      # negative price
            "SKU-3,FloatPrice,10.5,0,true\n"  # non-integer price
            "SKU-4,BadActive,100,0,maybe\n"   # bad boolean
        )
        result = import_items(self.store, text)
        self.assertEqual(result.imported, 1)
        self.assertEqual(len(result.errors), 5)
        self.assertEqual([i.sku for i in self.store.list_items()], ["SKU-1"])

    def test_item_wrong_header(self):
        with self.assertRaises(ValidationError):
            import_items(self.store, "sku,name,price\nSKU-1,Widget,100\n")


class CsvInvoiceExportTests(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.service = InvoiceService(self.store)
        self.client = self.store.add_client(Client(id=None, name="=Evil Co"))

    def _issued_invoice(self):
        doc = self.service.create_document(
            "invoice", self.client.id,
            [LineInput("Work", 2, 10000, tax_bps=1000)],
        )
        return self.service.issue_invoice(doc.id, "2026-01-01")

    def test_invoice_export_amounts_and_status(self):
        doc = self._issued_invoice()
        # Gross: 2 * 10000 = 20000 net, 10% tax = 2000, gross 22000.
        self.service.record_payment(doc.id, 5000, "card", "2026-01-05")
        text = export_invoices_csv(self.service, "2026-01-10")
        lines = text.strip().split("\n")
        self.assertEqual(
            lines[0],
            "number,client_id,client_name,issue_date,due_date,status,"
            "currency,gross_cents,paid_cents,balance_cents",
        )
        self.assertEqual(len(lines), 2)
        self.assertIn(doc.number, lines[1])
        self.assertIn("partially_paid", lines[1])
        self.assertTrue(lines[1].endswith(",22000,5000,17000"))

    def test_invoice_export_guards_client_name_and_skips_quotes(self):
        self._issued_invoice()
        self.service.create_document(
            "quote", self.client.id, [LineInput("Work", 1, 100)]
        )
        text = export_invoices_csv(self.service, "2026-01-10")
        self.assertIn("'=Evil Co", text)
        self.assertEqual(len(text.strip().split("\n")), 2)  # header + invoice


class WebTestBase(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.server = make_server(self.store, "127.0.0.1", 0, TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = dict(headers or {})
        if cookie:
            all_headers["Cookie"] = cookie
        if isinstance(body, dict):
            body = urllib.parse.urlencode(body)
            all_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        conn.request(method, path, body=body, headers=all_headers)
        response = conn.getresponse()
        data = response.read().decode("utf-8", "replace")
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    @staticmethod
    def cookie_from(headers):
        raw = headers.get("Set-Cookie", "")
        return raw.split(";")[0] if raw else ""

    @staticmethod
    def csrf_from(body):
        match = CSRF_RE.search(body)
        assert match, "no CSRF token in page"
        return match.group(1)

    def login(self):
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        anon_cookie = self.cookie_from(headers)
        status, headers, _ = self.request(
            "POST", "/login",
            {"token": TOKEN, "csrf_token": self.csrf_from(body)},
            cookie=anon_cookie,
        )
        self.assertEqual(status, 303)
        cookie = self.cookie_from(headers)
        self.assertTrue(cookie)
        self.assertNotEqual(cookie, anon_cookie)  # rotated
        return cookie

    def csrf_for(self, cookie):
        status, _headers, body = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        return self.csrf_from(body)


class WebAuthTests(WebTestBase):
    def test_short_or_empty_token_refuses_to_start(self):
        with self.assertRaises(ValueError):
            make_server(self.store, "127.0.0.1", 0, "short")
        with self.assertRaises(ValueError):
            make_server(self.store, "127.0.0.1", 0, "")
        with self.assertRaises(ValueError):
            make_server(self.store, "127.0.0.1", 0, None)

    def test_unauthenticated_get_redirects_to_login(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/login")

    def test_unauthenticated_post_is_401(self):
        status, _headers, _ = self.request(
            "POST", "/clients", {"name": "Acme", "csrf_token": "x"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(self.store.list_clients(), [])

    def test_wrong_bearer_is_401(self):
        status, _h, _b = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong-token-value-123"}
        )
        self.assertEqual(status, 401)

    def test_bearer_auth_works(self):
        status, _h, body = self.request(
            "GET", "/", headers={"Authorization": f"Bearer {TOKEN}"}
        )
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)

    def test_login_page_cookie_flags_and_csrf(self):
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Max-Age=43200", cookie)
        self.assertTrue(self.csrf_from(body))

    def test_login_wrong_token_401(self):
        _s, headers, body = self.request("GET", "/login")
        status, _h, response_body = self.request(
            "POST", "/login",
            {"token": "wrong-token-value-123", "csrf_token": self.csrf_from(body)},
            cookie=self.cookie_from(headers),
        )
        self.assertEqual(status, 401)
        self.assertNotIn("Traceback", response_body)

    def test_login_success_rotates_session_and_csrf(self):
        _s, headers, body = self.request("GET", "/login")
        anon_cookie = self.cookie_from(headers)
        anon_csrf = self.csrf_from(body)
        status, headers, _ = self.request(
            "POST", "/login",
            {"token": TOKEN, "csrf_token": anon_csrf},
            cookie=anon_cookie,
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/")
        cookie = self.cookie_from(headers)
        self.assertNotEqual(cookie, anon_cookie)
        # Old anonymous session no longer authenticates.
        status, _h, _b = self.request("GET", "/", cookie=anon_cookie)
        self.assertEqual(status, 303)
        # New session works and carries a fresh CSRF token.
        self.assertNotEqual(self.csrf_for(cookie), anon_csrf)

    def test_login_throttling_exponential_delay(self):
        _s, headers, body = self.request("GET", "/login")
        cookie = self.cookie_from(headers)
        csrf = self.csrf_from(body)
        status, _h, _b = self.request(
            "POST", "/login",
            {"token": "wrong-token-value-123", "csrf_token": csrf},
            cookie=cookie,
        )
        self.assertEqual(status, 401)
        # Immediate retry, even with the right token, is throttled.
        status, headers, _b = self.request(
            "POST", "/login",
            {"token": TOKEN, "csrf_token": csrf},
            cookie=cookie,
        )
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", headers)
        # After the delay passes, login succeeds again.
        for entry in self.server.login_attempts.values():
            entry[1] = time.monotonic() - 1
        status, _h, _b = self.request(
            "POST", "/login",
            {"token": TOKEN, "csrf_token": csrf},
            cookie=cookie,
        )
        self.assertEqual(status, 303)

    def test_login_post_without_csrf_rejected(self):
        _s, headers, _body = self.request("GET", "/login")
        status, _h, _b = self.request(
            "POST", "/login", {"token": TOKEN},
            cookie=self.cookie_from(headers),
        )
        self.assertEqual(status, 403)

    def test_session_expiry(self):
        cookie = self.login()
        for session in self.server.sessions.values():
            session.expires_at = time.time() - 1
        status, headers, _b = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/login")

    def test_logout_flow(self):
        cookie = self.login()
        status, _h, body = self.request("GET", "/logout", cookie=cookie)
        self.assertEqual(status, 200)
        status, headers, _b = self.request(
            "POST", "/logout",
            {"csrf_token": self.csrf_from(body)},
            cookie=cookie,
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/login")
        self.assertIn("Max-Age=0", headers.get("Set-Cookie", ""))
        status, _h, _b = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 303)


class WebSecurityTests(WebTestBase):
    def test_csrf_missing_or_wrong_rejected(self):
        cookie = self.login()
        for form in ({"name": "Acme"}, {"name": "Acme", "csrf_token": "bogus"}):
            status, _h, _b = self.request("POST", "/clients", form, cookie=cookie)
            self.assertEqual(status, 403)
        self.assertEqual(self.store.list_clients(), [])

    def test_host_allowlist(self):
        status, _h, _b = self.request(
            "GET", "/login", headers={"Host": "evil.example.com"}
        )
        self.assertEqual(status, 403)
        status, _h, _b = self.request(
            "GET", "/login", headers={"Host": "127.0.0.1.evil.example.com"}
        )
        self.assertEqual(status, 403)
        for allowed in ("localhost", "127.0.0.1", "[::1]"):
            status, _h, _b = self.request(
                "GET", "/login", headers={"Host": allowed}
            )
            self.assertEqual(status, 200, allowed)

    def test_oversized_body_413(self):
        cookie = self.login()
        body = "x=" + "A" * (256 * 1024)
        status, _h, _b = self.request(
            "POST", "/clients", body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            cookie=cookie,
        )
        self.assertEqual(status, 413)

    def _raw_request(self, payload: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(payload)
            sock.settimeout(2)
            data = b""
            try:
                while b"\r\n\r\n" not in data or len(data) < 200:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                pass
            return data

    def test_missing_content_length_411(self):
        data = self._raw_request(
            b"POST /clients HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Connection: close\r\n\r\n"
        )
        self.assertIn(b"411", data.split(b"\r\n")[0])

    def test_invalid_content_length_400(self):
        for value in (b"abc", b"-5", b"1.5"):
            data = self._raw_request(
                b"POST /clients HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Type: application/x-www-form-urlencoded\r\n"
                b"Content-Length: " + value + b"\r\nConnection: close\r\n\r\n"
            )
            self.assertIn(b"400", data.split(b"\r\n")[0], value)

    def test_only_get_and_post(self):
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            status, headers, _b = self.request(method, "/")
            self.assertEqual(status, 405, method)
            self.assertEqual(headers.get("Allow"), "GET, POST")

    def test_security_headers_everywhere(self):
        cookie = self.login()
        for path, kwargs in (
            ("/login", {}),
            ("/", {"cookie": cookie}),
            ("/nope", {"cookie": cookie}),
        ):
            _status, headers, _body = self.request("GET", path, **kwargs)
            self.assertEqual(headers.get("Content-Security-Policy"), "default-src 'self'")
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
            self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_xss_client_name_escaped(self):
        self.store.add_client(Client(
            id=None, name="<script>alert(1)</script>",
            notes='"><img src=x onerror=alert(2)>',
        ))
        cookie = self.login()
        status, _h, body = self.request("GET", "/clients", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertNotIn("<script>alert(1)</script>", body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)

    def test_token_never_in_pages_or_links(self):
        cookie = self.login()
        self.store.add_client(Client(id=None, name="Acme"))
        for path in ("/", "/clients", "/items", "/documents", "/reports", "/login"):
            _s, headers, body = self.request("GET", path, cookie=cookie)
            self.assertNotIn(TOKEN, body, path)
            self.assertNotIn(TOKEN, headers.get("Location", ""), path)

    def test_wrong_content_type_415(self):
        cookie = self.login()
        status, _h, _b = self.request(
            "POST", "/clients", "name=Acme",
            headers={"Content-Type": "text/plain"},
            cookie=cookie,
        )
        self.assertEqual(status, 415)

    def test_thread_cap_returns_503(self):
        server = make_server(self.store, "127.0.0.1", 0, TOKEN, max_threads=1)
        port = server.server_address[1]
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        blocker = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            # Occupy the single handler thread with a partial request.
            blocker.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            time.sleep(0.3)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/login")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 503)
            conn.close()
        finally:
            blocker.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class WebFlowTests(WebTestBase):
    def test_create_client_via_form(self):
        cookie = self.login()
        status, headers, _b = self.request(
            "POST", "/clients",
            {
                "name": "Acme Ltd", "email": "ops@acme.example", "phone": "",
                "address": "", "tax_id": "", "payment_terms_days": "14",
                "notes": "", "csrf_token": self.csrf_for(cookie),
            },
            cookie=cookie,
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/clients")
        status, _h, body = self.request("GET", "/clients", cookie=cookie)
        self.assertIn("Acme Ltd", body)
        self.assertEqual(self.store.list_clients()[0].payment_terms_days, 14)

    def test_invalid_client_form_friendly_400(self):
        cookie = self.login()
        status, _h, body = self.request(
            "POST", "/clients",
            {"name": "", "csrf_token": self.csrf_for(cookie)},
            cookie=cookie,
        )
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)

    def test_create_item_via_form(self):
        cookie = self.login()
        status, headers, _b = self.request(
            "POST", "/items",
            {
                "sku": "SKU-1", "name": "Widget", "unit_price_cents": "1999",
                "tax_bps": "2000", "active": "on",
                "csrf_token": self.csrf_for(cookie),
            },
            cookie=cookie,
        )
        self.assertEqual((status, headers.get("Location")), (303, "/items"))
        item = self.store.list_items()[0]
        self.assertEqual((item.sku, item.unit_price_cents, item.active),
                         ("SKU-1", 1999, True))

    def test_create_issue_and_pay_invoice_end_to_end(self):
        cookie = self.login()
        csrf = self.csrf_for(cookie)
        self.request("POST", "/clients",
                     {"name": "Acme Ltd", "payment_terms_days": "30",
                      "csrf_token": csrf}, cookie=cookie)
        client_id = self.store.list_clients()[0].id
        status, headers, _b = self.request(
            "POST", "/documents",
            {
                "kind": "invoice", "client_id": str(client_id),
                "currency": "USD", "description": "Consulting",
                "quantity": "2", "unit_price_cents": "10000",
                "discount_bps": "0", "tax_bps": "1000", "notes": "",
                "source_document_id": "", "csrf_token": csrf,
            },
            cookie=cookie,
        )
        self.assertEqual(status, 303)
        detail_path = headers["Location"]
        self.assertRegex(detail_path, r"^/documents/\d+$")
        status, _h, body = self.request("GET", detail_path, cookie=cookie)
        self.assertIn("draft", body)
        self.assertIn("USD 220.00", body)  # 2*10000 + 10% tax
        # Issue it.
        status, _h, _b = self.request(
            "POST", detail_path + "/issue", {"csrf_token": csrf}, cookie=cookie
        )
        self.assertEqual(status, 303)
        status, _h, body = self.request("GET", detail_path, cookie=cookie)
        self.assertIn("INV-", body)
        # Pay in full.
        status, _h, _b = self.request(
            "POST", detail_path + "/pay",
            {
                "amount_cents": "22000", "method": "bank_transfer",
                "paid_on": "2026-01-15", "reference": "REF-1",
                "csrf_token": csrf,
            },
            cookie=cookie,
        )
        self.assertEqual(status, 303)
        status, _h, body = self.request("GET", detail_path, cookie=cookie)
        self.assertIn("paid", body)
        self.assertIn("USD 0.00", body)

    def test_void_invoice_via_form(self):
        service = InvoiceService(self.store)
        client = self.store.add_client(Client(id=None, name="Acme"))
        doc = service.create_document(
            "invoice", client.id, [LineInput("Work", 1, 5000)]
        )
        service.issue_invoice(doc.id, "2026-01-01")
        cookie = self.login()
        status, _h, _b = self.request(
            "POST", f"/documents/{doc.id}/void",
            {"csrf_token": self.csrf_for(cookie)}, cookie=cookie,
        )
        self.assertEqual(status, 303)
        self.assertEqual(self.store.get_document(doc.id).status, "void")

    def test_documents_filter_by_kind(self):
        service = InvoiceService(self.store)
        client = self.store.add_client(Client(id=None, name="Acme"))
        service.create_document("quote", client.id, [LineInput("Q", 1, 100)])
        service.create_document("invoice", client.id, [LineInput("I", 1, 100)])
        cookie = self.login()
        _s, _h, body = self.request(
            "GET", "/documents?kind=quote", cookie=cookie
        )
        self.assertIn("Draft #1", body)       # the quote row
        self.assertNotIn("Draft #2", body)    # the invoice is filtered out
        status, _h, _b = self.request(
            "GET", "/documents?kind=bogus", cookie=cookie
        )
        self.assertEqual(status, 400)

    def test_reports_page(self):
        cookie = self.login()
        status, _h, body = self.request("GET", "/reports", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Aging", body)
        self.assertIn("Dunning", body)

    def test_generate_recurring_via_form(self):
        cookie = self.login()
        status, headers, _b = self.request(
            "POST", "/generate-recurring",
            {"csrf_token": self.csrf_for(cookie)}, cookie=cookie,
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("Location"), "/?generated=0")

    def test_unknown_path_and_document_404_friendly(self):
        cookie = self.login()
        for path in ("/nope", "/documents/99999", "/documents/abc"):
            status, _h, body = self.request("GET", path, cookie=cookie)
            self.assertEqual(status, 404, path)
            self.assertNotIn("Traceback", body)

    def test_bearer_post_with_csrf_from_page(self):
        auth = {"Authorization": f"Bearer {TOKEN}"}
        status, _h, body = self.request("GET", "/clients", headers=auth)
        self.assertEqual(status, 200)
        status, _h, _b = self.request(
            "POST", "/clients",
            {"name": "Bearer Co", "csrf_token": self.csrf_from(body)},
            headers=auth,
        )
        self.assertEqual(status, 303)
        self.assertEqual(self.store.list_clients()[0].name, "Bearer Co")

    def test_dashboard_shows_counts(self):
        self.store.add_client(Client(id=None, name="Acme"))
        cookie = self.login()
        status, _h, body = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Clients", body)
        self.assertIn("Outstanding", body)


if __name__ == "__main__":
    unittest.main()
