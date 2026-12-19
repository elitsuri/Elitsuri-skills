"""Tests for bookdesk.io_csv and bookdesk.web.

Web tests run the real server on an ephemeral port and talk to it with
http.client, exercising the login flow, CSRF, Host allowlist, body cap,
booking actions, and HTML escaping end to end.  All names are fictional
demo data.
"""

from __future__ import annotations

import csv
import http.client
import io
import re
import threading
import unittest
from urllib.parse import urlencode

from bookdesk import io_csv, web
from bookdesk.errors import AuthError, ValidationError
from bookdesk.services import BookDeskService
from bookdesk.store import Store

TOKEN = "test-token-0123456789abcdef"
DAY = "2027-01-04"  # a Monday; hours are seeded for every weekday anyway


def _rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

class CustomerCsvTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_export_customers_header_and_row(self):
        self.store.add_customer(
            "Alice Example", email="alice@example.com",
            phone="555-0100", notes="Prefers mornings",
        )
        text = io_csv.export_customers(self.store)
        rows = _rows(text)
        self.assertEqual(rows[0], ["id", "name", "email", "phone", "notes"])
        self.assertEqual(
            rows[1],
            ["1", "Alice Example", "alice@example.com", "555-0100",
             "Prefers mornings"],
        )
        self.assertTrue(text.endswith("\n"))

    def test_import_customers_without_id_column(self):
        text = (
            "name,email,phone,notes\n"
            "Alice Example,alice@example.com,555-0100,First\n"
            "Bob Example,,,\n"
        )
        imported, errors = io_csv.import_customers(self.store, text)
        self.assertEqual((imported, errors), (2, []))
        names = [c.name for c in self.store.list_customers()]
        self.assertEqual(names, ["Alice Example", "Bob Example"])

    def test_import_customers_id_is_ignored(self):
        text = "id,name,email,phone,notes\n99,Alice Example,,,\n"
        imported, errors = io_csv.import_customers(self.store, text)
        self.assertEqual((imported, errors), (1, []))
        customer = self.store.list_customers()[0]
        self.assertNotEqual(customer.id, 99)

    def test_customer_round_trip_with_special_characters(self):
        self.store.add_customer(
            'Doe, "Johnny" Example',
            email="johnny@example.com",
            phone="+1 (555) 010-2030",
            notes="Line one\nLine two, with comma",
        )
        self.store.add_customer("Plain Example")
        exported = io_csv.export_customers(self.store)
        other = Store(":memory:")
        self.addCleanup(other.close)
        imported, errors = io_csv.import_customers(other, exported)
        self.assertEqual((imported, errors), (2, []))
        original = sorted(
            (c.name, c.email, c.phone, c.notes)
            for c in self.store.list_customers()
        )
        copied = sorted(
            (c.name, c.email, c.phone, c.notes)
            for c in other.list_customers()
        )
        self.assertEqual(original, copied)

    def test_formula_cells_are_guarded_on_export(self):
        for name in ("=2+5", "+cmd", "-cmd", "@cmd"):
            self.store.add_customer(name)
        rows = _rows(io_csv.export_customers(self.store))
        exported_names = {row[1] for row in rows[1:]}
        self.assertEqual(
            exported_names, {"'=2+5", "'+cmd", "'-cmd", "'@cmd"}
        )

    def test_formula_round_trip_including_leading_quotes(self):
        names = ["=2+5", "'=2+5", "''=2+5", "+cmd", "@cmd", "Normal Name"]
        for name in names:
            self.store.add_customer(name)
        other = Store(":memory:")
        self.addCleanup(other.close)
        imported, errors = io_csv.import_customers(
            other, io_csv.export_customers(self.store)
        )
        self.assertEqual((imported, errors), (len(names), []))
        self.assertEqual(
            sorted(c.name for c in other.list_customers()), sorted(names)
        )

    def test_guard_covers_tab_and_carriage_return(self):
        self.assertEqual(io_csv._guard("\tcmd"), "'\tcmd")
        self.assertEqual(io_csv._guard("\rcmd"), "'\rcmd")
        self.assertEqual(io_csv._unguard("'\tcmd"), "\tcmd")
        self.assertEqual(io_csv._unguard("'\rcmd"), "\rcmd")
        self.assertEqual(io_csv._guard("safe"), "safe")
        self.assertEqual(io_csv._unguard("'safe"), "'safe")

    def test_wrong_customer_header_raises(self):
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.store, "name,email\nAlice,a@b.c\n")
        self.assertEqual(self.store.list_customers(), [])

    def test_bad_rows_reported_good_rows_imported(self):
        text = (
            "name,email,phone,notes\n"
            "Alice Example,alice@example.com,,\n"
            ",noname@example.com,,\n"
            "Bad Email,not-an-email,,\n"
            "Too,Few\n"
            "Bob Example,bob@example.com,,\n"
        )
        imported, errors = io_csv.import_customers(self.store, text)
        self.assertEqual(imported, 2)
        self.assertEqual(len(errors), 3)
        self.assertTrue(errors[0].startswith("row 3:"))
        self.assertTrue(errors[1].startswith("row 4:"))
        self.assertTrue(errors[2].startswith("row 5:"))
        self.assertEqual(
            [c.name for c in self.store.list_customers()],
            ["Alice Example", "Bob Example"],
        )

    def test_row_limit_raises_before_importing(self):
        lines = ["name,email,phone,notes"] + [
            f"Customer {i},,," for i in range(io_csv.MAX_IMPORT_ROWS + 1)
        ]
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.store, "\n".join(lines))
        self.assertEqual(self.store.list_customers(), [])

    def test_oversized_cell_is_row_error(self):
        text = "name,email,phone,notes\n" + "x" * 1001 + ",,,\n"
        imported, errors = io_csv.import_customers(self.store, text)
        self.assertEqual(imported, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("1000", errors[0])

    def test_non_text_and_empty_input_raise(self):
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.store, b"name,email,phone,notes\n")
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.store, "")

    def test_header_only_and_blank_lines_and_bom(self):
        imported, errors = io_csv.import_customers(
            self.store, "\ufeffname,email,phone,notes\n\n\n"
        )
        self.assertEqual((imported, errors), (0, []))

    def test_reimport_creates_duplicates(self):
        text = "name,email,phone,notes\nAlice Example,,,\n"
        io_csv.import_customers(self.store, text)
        io_csv.import_customers(self.store, text)
        self.assertEqual(len(self.store.list_customers()), 2)


class ServiceCsvTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_export_services_header_and_inactive(self):
        service = self.store.add_service(
            "Haircut", 60, 5000, buffer_minutes=10, deposit_cents=1000
        )
        self.store.set_service_active(service.id, False)
        rows = _rows(io_csv.export_services(self.store))
        self.assertEqual(
            rows[0],
            ["id", "name", "duration_minutes", "price_cents",
             "buffer_minutes", "deposit_cents", "active"],
        )
        self.assertEqual(
            rows[1], ["1", "Haircut", "60", "5000", "10", "1000", "false"]
        )

    def test_service_round_trip_preserves_active_flag(self):
        active = self.store.add_service("=Deluxe Cut", 45, 7500)
        inactive = self.store.add_service("Old Service", 30, 3000,
                                          deposit_cents=500)
        self.store.set_service_active(inactive.id, False)
        other = Store(":memory:")
        self.addCleanup(other.close)
        imported, errors = io_csv.import_services(
            other, io_csv.export_services(self.store)
        )
        self.assertEqual((imported, errors), (2, []))
        by_name = {s.name: s for s in other.list_services()}
        self.assertTrue(by_name["=Deluxe Cut"].active)
        self.assertEqual(by_name["=Deluxe Cut"].duration_minutes, 45)
        self.assertFalse(by_name["Old Service"].active)
        self.assertEqual(by_name["Old Service"].deposit_cents, 500)
        self.assertNotEqual(by_name["=Deluxe Cut"].id, active.id + 100)

    def test_import_services_without_id(self):
        text = (
            "name,duration_minutes,price_cents,buffer_minutes,"
            "deposit_cents,active\n"
            "Massage,90,12000,15,2000,true\n"
        )
        imported, errors = io_csv.import_services(self.store, text)
        self.assertEqual((imported, errors), (1, []))
        service = self.store.list_services()[0]
        self.assertEqual(
            (service.duration_minutes, service.price_cents,
             service.buffer_minutes, service.deposit_cents, service.active),
            (90, 12000, 15, 2000, True),
        )

    def test_service_bad_rows_reported(self):
        text = (
            "name,duration_minutes,price_cents,buffer_minutes,"
            "deposit_cents,active\n"
            "Good,60,5000,0,0,true\n"
            "Float Price,60,50.00,0,0,true\n"
            "Deposit Too Big,60,5000,0,6000,true\n"
            "Bad Active,60,5000,0,0,maybe\n"
            "Too Short,2,5000,0,0,true\n"
            "Huge Number,60,999999999999,0,0,true\n"
        )
        imported, errors = io_csv.import_services(self.store, text)
        self.assertEqual(imported, 1)
        self.assertEqual(len(errors), 5)
        self.assertEqual(
            [s.name for s in self.store.list_services()], ["Good"]
        )

    def test_wrong_service_header_raises(self):
        with self.assertRaises(ValidationError):
            io_csv.import_services(self.store, "name,price\nCut,5000\n")
        self.assertEqual(self.store.list_services(), [])


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------

class WebTestBase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.service = BookDeskService(self.store)
        self.customer = self.service.create_customer("Alice Example")
        self.other_customer = self.service.create_customer("Bob Example")
        self.offering = self.service.create_service(
            "Haircut", 60, 5000, buffer_minutes=0, deposit_cents=1000
        )
        self.resource = self.service.create_resource("Sam Example", "staff")
        for weekday in range(7):
            self.service.set_hours(self.resource.id, weekday, 540, 1020)
        self.server = web.make_server(self.service, "127.0.0.1", 0, TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        self.addCleanup(self._shutdown)

    def _shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        all_headers = dict(headers or {})
        payload = raw
        if body is not None:
            payload = urlencode(body).encode("utf-8")
            all_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        elif raw is not None:
            all_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        try:
            conn.request(method, path, body=payload, headers=all_headers)
            response = conn.getresponse()
            text = response.read().decode("utf-8", "replace")
            response_headers = {
                key.lower(): value for key, value in response.getheaders()
            }
            return response.status, response_headers, text
        finally:
            conn.close()

    @staticmethod
    def csrf_from(body: str) -> str:
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', body)
        assert match, "no CSRF token found in page"
        return match.group(1)

    @staticmethod
    def cookie_from(headers: dict) -> str:
        set_cookie = headers.get("set-cookie", "")
        match = re.match(r"(bd_session=[A-Za-z0-9_-]+)", set_cookie)
        assert match, f"no session cookie in {set_cookie!r}"
        return match.group(1)

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def login(self):
        """Run the full login flow; return (cookie_header, csrf)."""
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        anon_cookie = self.cookie_from(headers)
        csrf = self.csrf_from(body)
        status, headers, _ = self.request(
            "POST", "/login",
            body={"token": TOKEN, "csrf_token": csrf},
            headers={"Cookie": anon_cookie},
        )
        self.assertEqual(status, 303)
        cookie = self.cookie_from(headers)
        status, _, body = self.request(
            "GET", "/", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        return cookie, self.csrf_from(body)


class WebAuthTests(WebTestBase):
    def test_short_or_missing_token_refused(self):
        for bad in (None, "", "short", "x" * 15):
            with self.assertRaises(AuthError):
                web.make_server(self.service, "127.0.0.1", 0, bad)

    def test_sixteen_char_token_accepted(self):
        server = web.make_server(self.service, "127.0.0.1", 0, "x" * 16)
        server.server_close()

    def test_unauthenticated_get_redirects_to_login(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/login")
        self.assertNotIn(TOKEN, body)

    def test_unauthenticated_post_refused(self):
        status, _, _ = self.request(
            "POST", "/bookings/book",
            body={"customer_id": self.customer.id},
        )
        self.assertEqual(status, 401)
        self.assertEqual(self.store.list_bookings(), [])

    def test_token_in_query_does_not_authenticate(self):
        status, headers, body = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/login")
        self.assertNotIn(TOKEN, body)

    def test_bearer_dashboard_and_security_headers(self):
        status, headers, body = self.request(
            "GET", "/", headers=self.bearer()
        )
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)
        self.assertNotIn(TOKEN, body)
        csp = headers["content-security-policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertIn("style-src 'unsafe-inline'", csp)
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")

    def test_bad_bearer_refused(self):
        status, _, _ = self.request(
            "GET", "/",
            headers={"Authorization": "Bearer wrong-token-0123456789"},
        )
        self.assertEqual(status, 401)

    def test_forged_session_cookie_redirects(self):
        status, headers, _ = self.request(
            "GET", "/",
            headers={"Cookie": "bd_session=" + "A" * 43},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/login")

    def test_login_page_cookie_attributes(self):
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        set_cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertIn('name="token"', body)
        self.assertNotIn(TOKEN, body)

    def test_login_wrong_token(self):
        _, headers, body = self.request("GET", "/login")
        cookie = self.cookie_from(headers)
        status, _, body = self.request(
            "POST", "/login",
            body={"token": "wrong-token-0123456789",
                  "csrf_token": self.csrf_from(body)},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 401)
        self.assertIn("Invalid access token", body)

    def test_login_requires_csrf(self):
        _, headers, _ = self.request("GET", "/login")
        cookie = self.cookie_from(headers)
        status, _, _ = self.request(
            "POST", "/login", body={"token": TOKEN},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 403)

    def test_login_flow_rotates_session(self):
        _, headers, body = self.request("GET", "/login")
        anon_cookie = self.cookie_from(headers)
        status, headers, _ = self.request(
            "POST", "/login",
            body={"token": TOKEN, "csrf_token": self.csrf_from(body)},
            headers={"Cookie": anon_cookie},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        session_cookie = self.cookie_from(headers)
        self.assertNotEqual(session_cookie, anon_cookie)
        # The pre-login id no longer authenticates; the new one does.
        status, _, _ = self.request(
            "GET", "/", headers={"Cookie": anon_cookie}
        )
        self.assertEqual(status, 303)
        status, _, body = self.request(
            "GET", "/", headers={"Cookie": session_cookie}
        )
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)

    def test_logout_requires_csrf_and_ends_session(self):
        cookie, csrf = self.login()
        status, _, _ = self.request(
            "POST", "/logout", body={}, headers={"Cookie": cookie}
        )
        self.assertEqual(status, 403)
        status, headers, _ = self.request(
            "POST", "/logout", body={"csrf_token": csrf},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/login")
        self.assertIn("Max-Age=0", headers["set-cookie"])
        status, _, _ = self.request(
            "GET", "/", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 303)


class WebSecurityTests(WebTestBase):
    def _booking_form(self, csrf=None):
        form = {
            "customer_id": str(self.customer.id),
            "service_id": str(self.offering.id),
            "resource_id": str(self.resource.id),
            "date": DAY,
            "start_time": "09:00",
            "notes": "",
        }
        if csrf is not None:
            form["csrf_token"] = csrf
        return form

    def test_csrf_required_on_booking_post(self):
        cookie, csrf = self.login()
        status, _, _ = self.request(
            "POST", "/bookings/book", body=self._booking_form(),
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "POST", "/bookings/book", body=self._booking_form("0" * 64),
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.store.list_bookings(), [])
        status, _, _ = self.request(
            "POST", "/bookings/book", body=self._booking_form(csrf),
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        self.assertEqual(len(self.store.list_bookings()), 1)

    def test_bearer_post_also_requires_csrf(self):
        status, _, body = self.request(
            "GET", "/customers", headers=self.bearer()
        )
        self.assertEqual(status, 200)
        csrf = self.csrf_from(body)
        status, _, _ = self.request(
            "POST", "/customers/create",
            body={"name": "Carol Example"},
            headers=self.bearer(),
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "POST", "/customers/create",
            body={"name": "Carol Example", "csrf_token": csrf},
            headers=self.bearer(),
        )
        self.assertEqual(status, 303)
        names = [c.name for c in self.store.list_customers()]
        self.assertIn("Carol Example", names)

    def test_host_allowlist_blocks_rebinding(self):
        status, _, _ = self.request(
            "GET", "/",
            headers={**self.bearer(), "Host": "evil.example.com"},
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "GET", "/",
            headers={**self.bearer(), "Host": "localhost"},
        )
        self.assertEqual(status, 200)

    def test_custom_allowed_hosts(self):
        server = web.make_server(
            self.service, "127.0.0.1", 0, TOKEN,
            allowed_hosts=["bookdesk.example.test"],
        )
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def get(host):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/", headers={
                    "Authorization": f"Bearer {TOKEN}", "Host": host,
                })
                response = conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        self.assertEqual(get("bookdesk.example.test"), 200)
        self.assertEqual(get("127.0.0.1"), 403)

    def test_body_cap(self):
        cookie, csrf = self.login()
        raw = urlencode({"csrf_token": csrf, "name": "x"}).encode()
        raw += b"&pad=" + b"A" * (web.MAX_BODY_BYTES + 1)
        status, _, body = self.request(
            "POST", "/customers/create", raw=raw,
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 413)
        self.assertNotIn("Traceback", body)

    def test_only_get_and_post(self):
        for method in ("PUT", "PATCH", "DELETE", "OPTIONS"):
            status, headers, _ = self.request(
                method, "/", headers=self.bearer()
            )
            self.assertEqual(status, 405, method)
            self.assertEqual(headers["allow"], "GET, POST")

    def test_wrong_content_type_refused(self):
        cookie, csrf = self.login()
        status, _, _ = self.request(
            "POST", "/customers/create",
            raw=b'{"name": "Carol Example"}',
            headers={"Cookie": cookie,
                     "Content-Type": "application/json"},
        )
        self.assertEqual(status, 415)

    def test_xss_escaping(self):
        payload = '<script>alert("xss")</script>'
        self.service.create_customer(payload)
        self.service.book(
            self.store.list_customers()[-1].id, self.offering.id,
            self.resource.id, DAY, 540,
        )
        for path in ("/customers", f"/bookings?date={DAY}"):
            status, _, body = self.request(
                "GET", path, headers=self.bearer()
            )
            self.assertEqual(status, 200)
            self.assertNotIn(payload, body)
            self.assertIn("&lt;script&gt;", body)


class WebActionTests(WebTestBase):
    def test_all_pages_render(self):
        for path in ("/", f"/bookings?date={DAY}", "/customers",
                     "/services", "/resources", "/waitlist", "/reports",
                     "/logout"):
            status, _, body = self.request(
                "GET", path, headers=self.bearer()
            )
            self.assertEqual(status, 200, path)
            self.assertNotIn(TOKEN, body)
        status, headers, _ = self.request(
            "GET", "/login", headers=self.bearer()
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")

    def test_booking_via_post_and_listing(self):
        cookie, csrf = self.login()
        status, headers, _ = self.request(
            "POST", "/bookings/book",
            body={
                "customer_id": str(self.customer.id),
                "service_id": str(self.offering.id),
                "resource_id": str(self.resource.id),
                "date": DAY,
                "start_time": "10:00",
                "notes": "First visit",
                "csrf_token": csrf,
            },
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        self.assertIn(f"date={DAY}", headers["location"])
        bookings = self.store.list_bookings(date=DAY)
        self.assertEqual(len(bookings), 1)
        self.assertEqual(bookings[0].start_minute, 600)
        self.assertEqual(bookings[0].price_cents, 5000)
        status, _, body = self.request(
            "GET", f"/bookings?date={DAY}", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertIn("Alice Example", body)
        self.assertIn("10:00", body)

    def test_booking_conflict_is_plain_409(self):
        self.service.book(self.customer.id, self.offering.id,
                          self.resource.id, DAY, 540)
        cookie, csrf = self.login()
        status, _, body = self.request(
            "POST", "/bookings/book",
            body={
                "customer_id": str(self.other_customer.id),
                "service_id": str(self.offering.id),
                "resource_id": str(self.resource.id),
                "date": DAY,
                "start_time": "09:30",
                "csrf_token": csrf,
            },
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 409)
        self.assertNotIn("Traceback", body)
        self.assertEqual(len(self.store.list_bookings()), 1)

    def test_invalid_booking_fields_are_plain_400(self):
        cookie, csrf = self.login()
        status, _, body = self.request(
            "POST", "/bookings/book",
            body={
                "customer_id": "not-a-number",
                "service_id": str(self.offering.id),
                "resource_id": str(self.resource.id),
                "date": "04/01/2027",
                "start_time": "25:99",
                "csrf_token": csrf,
            },
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)

    def test_cancel_complete_no_show_actions(self):
        cookie, csrf = self.login()
        to_cancel = self.service.book(
            self.customer.id, self.offering.id, self.resource.id, DAY, 540)
        to_complete = self.service.book(
            self.customer.id, self.offering.id, self.resource.id, DAY, 660)
        to_no_show = self.service.book(
            self.other_customer.id, self.offering.id, self.resource.id,
            DAY, 780)
        for path, booking in (
            ("/bookings/cancel", to_cancel),
            ("/bookings/complete", to_complete),
            ("/bookings/no-show", to_no_show),
        ):
            status, _, _ = self.request(
                "POST", path,
                body={"booking_id": str(booking.id), "csrf_token": csrf},
                headers={"Cookie": cookie},
            )
            self.assertEqual(status, 303, path)
        self.assertEqual(
            self.store.get_booking(to_cancel.id).status, "cancelled")
        self.assertEqual(
            self.store.get_booking(to_complete.id).status, "completed")
        self.assertEqual(
            self.store.get_booking(to_no_show.id).status, "no_show")
        fees = [e for e in self.store.list_ledger()
                if e.kind == "no_show_fee"]
        self.assertEqual(len(fees), 1)
        self.assertEqual(fees[0].amount_cents, 1000)  # booking deposit

    def test_waitlist_join_and_cancel(self):
        cookie, csrf = self.login()
        status, _, _ = self.request(
            "POST", "/waitlist/join",
            body={
                "customer_id": str(self.customer.id),
                "service_id": str(self.offering.id),
                "resource_id": "",
                "date": DAY,
                "earliest_time": "09:00",
                "latest_time": "12:00",
                "csrf_token": csrf,
            },
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        entries = self.store.list_waitlist()
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0].resource_id)
        status, _, body = self.request(
            "GET", "/waitlist", headers={"Cookie": cookie}
        )
        self.assertIn("Alice Example", body)
        status, _, _ = self.request(
            "POST", "/waitlist/cancel",
            body={"entry_id": str(entries[0].id), "csrf_token": csrf},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            self.store.get_waitlist(entries[0].id).status, "cancelled")

    def test_create_customer_service_resource(self):
        cookie, csrf = self.login()
        posts = [
            ("/customers/create",
             {"name": "Carol Example", "email": "carol@example.com",
              "phone": "555-0111", "notes": ""}),
            ("/services/create",
             {"name": "Massage", "duration_minutes": "90",
              "price_cents": "12000", "buffer_minutes": "15",
              "deposit_cents": "2000"}),
            ("/resources/create", {"name": "Room 1", "kind": "room"}),
        ]
        for path, form in posts:
            form["csrf_token"] = csrf
            status, _, _ = self.request(
                "POST", path, body=form, headers={"Cookie": cookie}
            )
            self.assertEqual(status, 303, path)
        self.assertIn("Carol Example",
                      [c.name for c in self.store.list_customers()])
        massage = [s for s in self.store.list_services()
                   if s.name == "Massage"][0]
        self.assertEqual(
            (massage.duration_minutes, massage.price_cents,
             massage.buffer_minutes, massage.deposit_cents),
            (90, 12000, 15, 2000),
        )
        room = [r for r in self.store.list_resources()
                if r.name == "Room 1"][0]
        self.assertEqual(room.kind, "room")

    def test_reports_and_bad_params(self):
        status, _, body = self.request(
            "GET", f"/reports?from={DAY}&to={DAY}", headers=self.bearer()
        )
        self.assertEqual(status, 200)
        self.assertIn("Utilization", body)
        self.assertIn("Sam Example", body)
        status, _, _ = self.request(
            "GET", "/reports?from=2027-02-01&to=2027-01-01",
            headers=self.bearer(),
        )
        self.assertEqual(status, 400)
        status, _, _ = self.request(
            "GET", "/bookings?date=not-a-date", headers=self.bearer()
        )
        self.assertEqual(status, 400)

    def test_unknown_page_and_action_404(self):
        status, _, _ = self.request(
            "GET", "/nope", headers=self.bearer()
        )
        self.assertEqual(status, 404)
        _, _, body = self.request("GET", "/", headers=self.bearer())
        status, _, _ = self.request(
            "POST", "/nope",
            body={"csrf_token": self.csrf_from(body)},
            headers=self.bearer(),
        )
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
