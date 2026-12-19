"""Regression tests for the QA / independent-review findings.

Each test class names the finding it pins down.  Behaviour contracts:
empty optional text round-trips through CSV/snapshot; voiding reverses
package/product sales; imports enforce domain invariants atomically;
gift-card redemptions are not cash revenue; the web layer cannot be
smuggled past and never 500s on odd tokens; formula injection is
neutralised even after leading whitespace; times are local; extreme
inputs fail as ValidationError, not tracebacks.
"""
import http.client
import io
import json
import os
import socket
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from salondesk import io_csv, reports  # noqa: E402
from salondesk.cli import main as cli_main  # noqa: E402
from salondesk.domain import parse_datetime  # noqa: E402
from salondesk.errors import ConflictError, SalonError, ValidationError  # noqa: E402
from salondesk.services import SalonService  # noqa: E402
from salondesk.store import Store  # noqa: E402
from salondesk.web import make_server  # noqa: E402

IMPORT_ORDER = [
    "clients", "stylists", "services", "stations", "products",
    "packages", "appointments", "charges", "payments",
    "stock_movements", "waitlist", "gift_cards", "expenses",
]


def run_cli(db, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(["--db", str(db), *argv])
    return code, out.getvalue(), err.getvalue()


class CsvEmptyOptionalRoundTripTests(unittest.TestCase):
    """Finding 1: export -> import broke on empty optional text."""

    def build_source(self):
        store = Store()
        svc = SalonService(store)
        client = svc.add_client("Empty Optionals")  # no phone/email/notes
        stylist = svc.add_stylist("Stylist One")
        service = svc.add_service("Cut", 30, 5000)  # category ''
        station = svc.add_station("Chair 1")
        product = svc.add_product("SKU-1", "Gel", stock=4, price_cents=1000)
        svc.buy_package(client, "Pack", 3, 9000)  # expires_on None
        appt = svc.book_appointment(client, stylist, service, station,
                                    "2027-01-05T10:00")  # notes ''
        charge = svc.complete_appointment(appt)
        svc.record_payment(charge, 1000)
        svc.sell_product(client, product, qty=1)
        svc.add_waitlist(client, service, "2027-01-06")  # notes ''
        svc.issue_gift_card("GIFT-1", 5000)  # client_id None
        svc.add_expense("Supplies", 2000)  # category ''
        return store

    def assert_csv_round_trip(self, source):
        texts = {t: io_csv.export_csv(source, t) for t in io_csv.TABLES}
        target = Store()
        try:
            for table in IMPORT_ORDER:
                io_csv.import_csv(target, table, texts[table])
            for table in io_csv.TABLES:
                self.assertEqual(io_csv.export_csv(target, table),
                                 texts[table], table)
        finally:
            target.close()

    def test_every_table_with_empty_optional_fields_round_trips(self):
        source = self.build_source()
        try:
            self.assert_csv_round_trip(source)
            snapshot = io_csv.export_snapshot(source)
            target = Store()
            try:
                io_csv.import_snapshot(target, snapshot)
                self.assertEqual(io_csv.export_snapshot(target), snapshot)
            finally:
                target.close()
        finally:
            source.close()

    def test_demo_data_export_import_round_trips(self):
        source = Store()
        try:
            SalonService(source).seed_demo()
            self.assert_csv_round_trip(source)
        finally:
            source.close()

    def test_empty_cell_becomes_empty_string_not_null(self):
        store = Store()
        try:
            io_csv.import_csv(
                store, "clients",
                "id,name,phone,email,notes,birthday,active,created_at\n"
                "1,Solo,,,,,1,2026-01-01T09:00:00\n")
            row = store.conn.execute(
                "SELECT phone, email, notes, birthday FROM clients").fetchone()
            self.assertEqual(tuple(row), ("", "", "", None))
            io_csv.import_csv(store, "services",
                              "id,name,duration_min,price_cents,category,active\n"
                              "1,Cut,30,5000,,1\n")
            category = store.conn.execute(
                "SELECT category FROM services").fetchone()[0]
            self.assertEqual(category, "")
        finally:
            store.close()


class VoidReversalTests(unittest.TestCase):
    """Finding 2: voiding gave away packages/products and commission."""

    def setUp(self):
        self.store = Store()
        self.svc = SalonService(self.store)
        self.client = self.svc.add_client("Client One")
        self.stylist = self.svc.add_stylist("Stylist One", commission_bp=3000)
        self.service = self.svc.add_service("Cut", 30, 10000)
        self.station = self.svc.add_station("Chair 1")

    def tearDown(self):
        self.store.close()

    def test_void_package_charge_deactivates_package(self):
        result = self.svc.buy_package(self.client, "Pack", 5, 40000)
        self.svc.void_charge(result["charge_id"])
        package = self.svc.list_packages()[0]
        self.assertEqual(package["active"], 0)
        appt = self.svc.book_appointment(
            self.client, self.stylist, self.service, self.station,
            "2027-01-05T10:00")
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt, package_id=result["package_id"])

    def test_void_package_charge_blocked_after_session_used(self):
        result = self.svc.buy_package(self.client, "Pack", 5, 40000)
        appt = self.svc.book_appointment(
            self.client, self.stylist, self.service, self.station,
            "2027-01-05T10:00")
        self.svc.complete_appointment(appt, package_id=result["package_id"])
        with self.assertRaises(ConflictError):
            self.svc.void_charge(result["charge_id"])
        self.assertEqual(self.svc.get_charge(result["charge_id"])["status"],
                         "open")
        self.assertEqual(self.svc.list_packages()[0]["active"], 1)

    def test_void_product_sale_restores_stock_and_logs_movement(self):
        product = self.svc.add_product("SKU-9", "Oil", stock=5,
                                       price_cents=2000)
        charge = self.svc.sell_product(self.client, product, qty=2)
        self.assertEqual(self.svc.list_products()[0]["stock"], 3)
        self.svc.void_charge(charge)
        self.assertEqual(self.svc.list_products()[0]["stock"], 5)
        reasons = [r[0] for r in self.store.conn.execute(
            "SELECT reason FROM stock_movements ORDER BY id")]
        self.assertIn(f"void of charge {charge}", reasons)

    def test_void_appointment_charge_removes_commission(self):
        appt = self.svc.book_appointment(
            self.client, self.stylist, self.service, self.station,
            "2027-01-05T10:00")
        charge = self.svc.complete_appointment(appt)
        before = reports.stylist_commissions(self.store)[0]
        self.assertEqual(before["commission_cents"], 3000)
        self.svc.void_charge(charge)
        after = reports.stylist_commissions(self.store)[0]
        self.assertEqual(after["completed_appointments"], 0)
        self.assertEqual(after["service_revenue_cents"], 0)
        self.assertEqual(after["commission_cents"], 0)

    def test_migration_adds_linkage_columns_to_existing_database(self):
        with TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            import sqlite3
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE charges (id INTEGER PRIMARY KEY, "
                "client_id INTEGER, appointment_id INTEGER, "
                "description TEXT, subtotal_cents INTEGER, "
                "discount_cents INTEGER DEFAULT 0, vat_cents INTEGER "
                "DEFAULT 0, total_cents INTEGER, paid_cents INTEGER "
                "DEFAULT 0, status TEXT DEFAULT 'open', due_on TEXT, "
                "created_at TEXT)")
            conn.commit()
            conn.close()
            store = Store(path)
            try:
                columns = [r[1] for r in store.conn.execute(
                    "PRAGMA table_info(charges)")]
                for column in ("package_id", "product_id", "qty"):
                    self.assertIn(column, columns)
                svc = SalonService(store)
                client = svc.add_client("Client One")
                result = svc.buy_package(client, "Pack", 2, 10000)
                svc.void_charge(result["charge_id"])
                self.assertEqual(svc.list_packages()[0]["active"], 0)
                # Migration is idempotent.
                store._create_schema()
            finally:
                store.close()


class ImportInvariantTests(unittest.TestCase):
    """Finding 3: imports bypassed domain invariants."""

    CASES = [
        ("charges",
         "client_id,description,subtotal_cents,discount_cents,vat_cents,"
         "total_cents,paid_cents,status\n1,X,1000,2000,0,0,0,open\n",
         "discount_cents"),
        ("charges",
         "client_id,description,subtotal_cents,discount_cents,vat_cents,"
         "total_cents,paid_cents,status\n1,X,1000,0,180,1180,9999,partial\n",
         "paid_cents"),
        ("charges",
         "client_id,description,subtotal_cents,discount_cents,vat_cents,"
         "total_cents,paid_cents,status\n1,X,1000,0,180,5000,0,open\n",
         "total_cents"),
        ("charges",
         "client_id,description,subtotal_cents,total_cents,status\n"
         "1,X,1000,1180,bogus\n", "status"),
        ("appointments",
         "client_id,stylist_id,service_id,station_id,start_at,end_at,"
         "duration_min,price_cents,status\n"
         "1,1,1,1,2027-01-05T10:00:00,2027-01-05T09:00:00,30,1000,scheduled\n",
         "end_at"),
        ("appointments",
         "client_id,stylist_id,service_id,station_id,start_at,end_at,"
         "duration_min,price_cents,status\n"
         "1,1,1,1,2027-01-05T10:00:00,2027-01-05T10:30:00,0,1000,scheduled\n",
         "duration_min"),
        ("appointments",
         "client_id,stylist_id,service_id,station_id,start_at,end_at,"
         "duration_min,price_cents,status\n"
         "1,1,1,1,2027-01-05T10:00:00,2027-01-05T10:30:00,30,1000,weird\n",
         "status"),
        ("stylists", "name,commission_bp\nSam,10001\n", "commission_bp"),
        ("products", "sku,name,stock\nSKU-1,Gel,-1\n", "stock"),
        ("products", "sku,name,price_cents\nSKU-1,Gel,-5\n", "price_cents"),
        ("gift_cards", "code,balance_cents,initial_cents\nG1,2000,1000\n",
         "balance_cents"),
        ("packages",
         "client_id,name,total_sessions,used_sessions,price_cents\n"
         "1,Pack,5,6,1000\n", "used_sessions"),
        ("clients", "name,active\nSam,2\n", "active"),
        ("clients", "name,birthday\nSam,2026-02-30\n", "birthday"),
        ("payments", "charge_id,amount_cents,method\n1,1000,bitcoin\n",
         "method"),
        ("expenses", "description,amount_cents,spent_on\nRent,-100,2026-01-01\n",
         "amount_cents"),
        ("expenses",
         "description,amount_cents,spent_on\nRent,1000000000001,2026-01-01\n",
         "amount_cents"),
        ("waitlist", "client_id,service_id,preferred_date,status\n"
         "1,1,2027-01-06,pending\n", "status"),
        ("services", "name,duration_min,price_cents\nCut,1441,1000\n",
         "duration_min"),
    ]

    def test_csv_invariant_violations_rejected_atomically(self):
        for table, text, field in self.CASES:
            with self.subTest(table=table, field=field):
                store = Store()
                try:
                    with self.assertRaises(ValidationError) as ctx:
                        io_csv.import_csv(store, table, text)
                    message = str(ctx.exception)
                    self.assertIn(table, message)
                    self.assertIn(field, message)
                    count = store.conn.execute(
                        f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    self.assertEqual(count, 0)
                finally:
                    store.close()

    def test_snapshot_invariant_violation_rejected_atomically(self):
        store = Store()
        try:
            SalonService(store).add_client("Existing Client")
            bad = json.dumps({
                "clients": [{"id": 1, "name": "New Client"}],
                "gift_cards": [{"id": 1, "code": "G1",
                                "balance_cents": 5000,
                                "initial_cents": 1000, "active": 1}],
            })
            with self.assertRaises(ValidationError) as ctx:
                io_csv.import_snapshot(store, bad)
            self.assertIn("gift_cards", str(ctx.exception))
            self.assertIn("balance_cents", str(ctx.exception))
            names = [r[0] for r in store.conn.execute(
                "SELECT name FROM clients")]
            self.assertEqual(names, ["Existing Client"])
        finally:
            store.close()


class GiftCardCashModelTests(unittest.TestCase):
    """Finding 4: gift cards double-counted; manual gift payments."""

    def test_manual_gift_card_payment_rejected(self):
        store = Store()
        try:
            svc = SalonService(store)
            client = svc.add_client("Client One")
            charge = svc.create_charge(client, "Cut", 10000)
            with self.assertRaises(ValidationError):
                svc.record_payment(charge, 11800, method="gift_card")
            self.assertEqual(svc.get_charge(charge)["paid_cents"], 0)
        finally:
            store.close()

    def test_guide_flow_cash_equals_real_cash_in(self):
        store = Store()
        try:
            svc = SalonService(store)
            buyer = svc.add_client("Buyer")
            client = svc.add_client("Client One")
            # User-guide sale flow: issue, zero-VAT charge, cash payment.
            svc.issue_gift_card("GIFT-200", 20000, client_id=buyer)
            sale = svc.create_charge(buyer, "Gift card GIFT-200", 20000,
                                     vat_bp=0)
            svc.record_payment(sale, 20000, method="cash")
            # Service charge 30000 net + 18% VAT = 35400 gross.
            charge = svc.create_charge(client, "Colour", 30000)
            svc.redeem_gift_card("GIFT-200", charge, 20000)
            svc.record_payment(charge, 15400, method="card")
            real_cash = 20000 + 15400
            self.assertEqual(reports.profit_summary(store)["payments_cents"],
                             real_cash)
            self.assertEqual(reports.dashboard(store)["revenue_today_cents"],
                             real_cash)
            monthly = reports.revenue_by_month(store)
            self.assertEqual(sum(r["payments_cents"] for r in monthly),
                             real_cash)
            statement = reports.client_statement(store, client)
            self.assertEqual(statement["balance_cents"], 0)
        finally:
            store.close()


class WebFixture(unittest.TestCase):
    TOKEN = "regression-token-0123456789"

    def setUp(self):
        self.store = Store()
        self.server = make_server(self.store, host="127.0.0.1", port=0,
                                  token=self.TOKEN)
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

    def auth(self):
        return {"Authorization": f"Bearer {self.TOKEN}"}

    def raw_exchange(self, payload: bytes, read_timeout=2.0) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(payload)
            sock.settimeout(read_timeout)
            chunks = []
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
            except (socket.timeout, TimeoutError):
                pass
            return b"".join(chunks)


class WebSmugglingTests(WebFixture):
    """Finding 5: double responses / request smuggling."""

    def test_unauthenticated_oversized_post_single_413(self):
        body = b"x" * (64 * 1024 + 1)
        payload = (b"POST /clients HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                   b"Content-Type: application/x-www-form-urlencoded\r\n"
                   b"Content-Length: " + str(len(body)).encode()
                   + b"\r\n\r\n" + body)
        response = self.raw_exchange(payload)
        self.assertEqual(response.count(b"HTTP/1.1 "), 1)
        self.assertIn(b" 413 ", response.split(b"\r\n", 1)[0] + b" ")
        self.assertIn(b"Connection: close", response)

    def test_get_body_is_not_interpreted_as_next_request(self):
        smuggled = b"GET /nope HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        first = (b"GET /clients HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                 b"Authorization: Bearer " + self.TOKEN.encode() + b"\r\n"
                 b"Content-Length: " + str(len(smuggled)).encode()
                 + b"\r\n\r\n" + smuggled)
        second = (b"GET /products HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                  b"Authorization: Bearer " + self.TOKEN.encode()
                  + b"\r\nConnection: close\r\n\r\n")
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(first)
            # Read exactly one response (headers + Content-Length body).
            buffer = b""
            while b"\r\n\r\n" not in buffer:
                buffer += sock.recv(65536)
            head, _, rest = buffer.partition(b"\r\n\r\n")
            length = int([line for line in head.split(b"\r\n")
                          if line.lower().startswith(b"content-length:")]
                         [0].split(b":", 1)[1])
            while len(rest) < length:
                rest += sock.recv(65536)
            self.assertIn(b" 200 ", head.split(b"\r\n", 1)[0] + b" ")
            sock.sendall(second)
            sock.settimeout(2)
            chunks = [rest[length:]]
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
            except (socket.timeout, TimeoutError):
                pass
            remainder = b"".join(chunks)
        # Exactly one more response, for /products (200), none for /nope.
        self.assertEqual(remainder.count(b"HTTP/1.1 "), 1)
        self.assertIn(b" 200 ", remainder.split(b"\r\n", 1)[0] + b" ")

    def test_transfer_encoding_rejected_and_closed(self):
        payload = (b"POST /clients HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                   b"Transfer-Encoding: chunked\r\n\r\n"
                   b"4\r\nWiki\r\n0\r\n\r\n"
                   b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        response = self.raw_exchange(payload)
        self.assertEqual(response.count(b"HTTP/1.1 "), 1)
        self.assertIn(b" 400 ", response.split(b"\r\n", 1)[0] + b" ")
        self.assertIn(b"Connection: close", response)

    def test_conflicting_content_length_rejected(self):
        payload = (b"POST /clients HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                   b"Content-Length: 4\r\nContent-Length: 9\r\n\r\nWiki")
        response = self.raw_exchange(payload)
        self.assertEqual(response.count(b"HTTP/1.1 "), 1)
        self.assertIn(b" 400 ", response.split(b"\r\n", 1)[0] + b" ")


class WebAuthTests(WebFixture):
    """Finding 6: web auth hardening."""

    def test_non_ascii_bearer_token_is_401_not_500(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer tökén-üñïçødé"})
        self.assertEqual(status, 401)

    def test_non_ascii_login_token_is_401_not_500(self):
        status, _, _ = self.request(
            "POST", "/login", body=urlencode({"token": "tökén-üñïçødé"}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 401)

    def test_non_ascii_csrf_is_403_not_500(self):
        status, _, _ = self.request(
            "POST", "/clients",
            body=urlencode({"name": "X", "csrf_token": "üñïçødé"}),
            headers={**self.auth(),
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)

    def test_short_supplied_token_refused(self):
        with self.assertRaises(ValidationError):
            make_server(Store(), host="127.0.0.1", port=0, token="short")
        with mock.patch.dict(os.environ, {"SALONDESK_TOKEN": "short"}):
            with self.assertRaises(ValidationError):
                make_server(Store(), host="127.0.0.1", port=0)

    def test_login_form_is_post_and_cookie_has_expiry(self):
        status, _, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn('method="post"', body)
        status, headers, _ = self.request(
            "POST", "/login", body=urlencode({"token": self.TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("Max-Age=", cookie)
        self.assertNotIn("Secure", cookie)  # plain HTTP loopback
        status, headers, _ = self.request(
            "POST", "/login", body=urlencode({"token": self.TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "X-Forwarded-Proto": "https"})
        self.assertIn("Secure", headers.get("Set-Cookie", ""))

    def test_repeated_failures_lock_out(self):
        for _ in range(20):
            status, _, _ = self.request(
                "POST", "/login", body=urlencode({"token": "wrong-token-xx"}),
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(status, 401)
        status, _, _ = self.request(
            "POST", "/login", body=urlencode({"token": self.TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 429)

    def test_500_does_not_render_exception_text(self):
        with mock.patch.object(
                SalonService, "list_clients",
                side_effect=RuntimeError("secret-internal-detail")):
            status, _, body = self.request("GET", "/clients",
                                           headers=self.auth())
        self.assertEqual(status, 500)
        self.assertNotIn("secret-internal-detail", body)


class FormulaInjectionTests(unittest.TestCase):
    """Finding 7: formula injection after leading whitespace."""

    def test_leading_whitespace_formula_protected_and_round_trips(self):
        store = Store()
        try:
            store.conn.execute(
                "INSERT INTO clients (name, notes) VALUES (?, ?)",
                (" =2+5", " @cmd"))
            store.conn.execute(
                "INSERT INTO clients (name, notes) VALUES (?, ?)",
                ("\t|pipe", "  -2+3"))
            store.conn.commit()
            text = io_csv.export_csv(store, "clients")
            self.assertIn("' =2+5", text)
            self.assertIn("' @cmd", text)
            self.assertIn("'\t|pipe", text)
            self.assertIn("'  -2+3", text)
            target = Store()
            try:
                io_csv.import_csv(target, "clients", text)
                rows = [tuple(r) for r in target.conn.execute(
                    "SELECT name, notes FROM clients ORDER BY id")]
                self.assertEqual(rows, [(" =2+5", " @cmd"),
                                        ("\t|pipe", "  -2+3")])
            finally:
                target.close()
        finally:
            store.close()


class TimezoneTests(unittest.TestCase):
    """Finding 8: UTC created_at vs local dates; offset shifting."""

    def test_created_at_defaults_use_localtime(self):
        store = Store()
        try:
            sql = " ".join(r[0] for r in store.conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table'"))
            self.assertIn("datetime('now','localtime')", sql)
            self.assertNotIn("datetime('now')", sql.replace(
                "datetime('now','localtime')", ""))
        finally:
            store.close()

    def test_payment_created_at_is_local_today(self):
        store = Store()
        try:
            svc = SalonService(store)
            client = svc.add_client("Client One")
            charge = svc.create_charge(client, "Cut", 10000)
            svc.record_payment(charge, 11800)
            created = store.conn.execute(
                "SELECT created_at FROM payments").fetchone()[0]
            self.assertEqual(created[:10], date.today().isoformat())
            self.assertEqual(
                reports.dashboard(store)["revenue_today_cents"], 11800)
        finally:
            store.close()

    def test_offset_input_converted_to_local_not_utc(self):
        expected = datetime(2026, 12, 20, 12, 0,
                            tzinfo=timezone(timedelta(hours=2))
                            ).astimezone().replace(tzinfo=None)
        self.assertEqual(parse_datetime("2026-12-20T12:00:00+02:00"),
                         expected)

    def test_booking_with_offset_stored_in_local_time(self):
        store = Store()
        try:
            svc = SalonService(store)
            client = svc.add_client("Client One")
            stylist = svc.add_stylist("Stylist One")
            service = svc.add_service("Cut", 30, 10000)
            station = svc.add_station("Chair 1")
            appt = svc.book_appointment(
                client, stylist, service, station,
                "2027-01-05T12:00:00+02:00")
            expected = datetime(2027, 1, 5, 12, 0,
                                tzinfo=timezone(timedelta(hours=2))
                                ).astimezone().replace(tzinfo=None)
            self.assertEqual(svc.get_appointment(appt)["start_at"],
                             expected.isoformat(timespec="seconds"))
        finally:
            store.close()


class ExtremeInputTests(unittest.TestCase):
    """Finding 9: extreme inputs crashed with raw tracebacks."""

    def test_csv_huge_integer_rejected(self):
        store = Store()
        try:
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "products",
                                  "sku,name,stock\nSKU-1,Gel," + "9" * 5000
                                  + "\n")
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "products",
                                  "sku,name,stock\nSKU-1,Gel,"
                                  "9999999999999999999\n")  # > int64
        finally:
            store.close()

    def test_snapshot_huge_integer_rejected(self):
        store = Store()
        try:
            bad = json.dumps({"products": [
                {"id": 1, "sku": "S", "name": "Gel",
                 "stock": 10**30}]})
            with self.assertRaises(ValidationError):
                io_csv.import_snapshot(store, bad)
        finally:
            store.close()

    def test_booking_at_end_of_time_rejected_cleanly(self):
        store = Store()
        try:
            svc = SalonService(store)
            client = svc.add_client("Client One")
            stylist = svc.add_stylist("Stylist One")
            service = svc.add_service("Cut", 45, 10000)
            station = svc.add_station("Chair 1")
            with self.assertRaises(ValidationError):
                svc.book_appointment(client, stylist, service, station,
                                     "9999-12-31T23:30")
        finally:
            store.close()

    def test_list_appointments_through_last_day(self):
        store = Store()
        try:
            svc = SalonService(store)
            self.assertEqual(
                svc.list_appointments(date_to="9999-12-31"), [])
        finally:
            store.close()

    def test_cli_import_refuses_oversized_file_before_reading(self):
        with TemporaryDirectory() as tmp:
            big = Path(tmp) / "big.csv"
            with open(big, "wb") as handle:
                handle.seek(20 * 1024 * 1024)
                handle.write(b"x")
            code, _out, err = run_cli(Path(tmp) / "t.db", "import",
                                      "clients", str(big))
            self.assertEqual(code, 1)
            self.assertIn("limit", err)


class QaMinorTests(unittest.TestCase):
    """QA minors D2/D3/D5, text validation, concurrency edges."""

    def test_cents_labels_show_integer_cents(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "t.db"
            run_cli(db, "add-client", "--name", "Client One")
            run_cli(db, "charge", "--client", "1", "--description", "Cut",
                    "--subtotal-cents", "8500")
            code, out, _ = run_cli(db, "charges")
            self.assertEqual(code, 0)
            self.assertIn("total_cents=10030 cents (100.30)", out)

    def test_no_show_and_import_output_labelled(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "t.db"
            run_cli(db, "demo")
            code, out, _ = run_cli(db, "no-show", "1", "--fee-cents", "2500")
            self.assertEqual(code, 0)
            self.assertIn("No-show fee charge", out)
            csv_file = Path(tmp) / "stations.csv"
            csv_file.write_text("name\nChair 9\n", encoding="utf-8")
            code, out, _ = run_cli(db, "import", "stations", str(csv_file))
            self.assertEqual(code, 0)
            self.assertIn("Rows imported: 1", out)

    def test_statement_void_charge_balance_is_zero(self):
        store = Store()
        try:
            svc = SalonService(store)
            client = svc.add_client("Client One")
            charge = svc.create_charge(client, "Cut", 10000)
            svc.void_charge(charge)
            statement = reports.client_statement(store, client)
            self.assertEqual(statement["charges"][0]["balance_cents"], 0)
            self.assertEqual(statement["balance_cents"], 0)
        finally:
            store.close()

    def test_text_length_and_control_characters_rejected(self):
        store = Store()
        try:
            svc = SalonService(store)
            with self.assertRaises(ValidationError):
                svc.add_client("x" * 201)
            with self.assertRaises(ValidationError):
                svc.add_client("Bad\x1b[31mName")
            with self.assertRaises(ValidationError):
                svc.add_client("Client One", notes="x" * 2001)
            with self.assertRaises(ValidationError):
                svc.add_client("Client One", email="a@b")
            self.assertTrue(svc.add_client("Client One",
                                           email="a@example.com"))
        finally:
            store.close()

    def test_nested_transaction_savepoint_rolls_back_inner_only(self):
        store = Store()
        try:
            with store.transaction():
                store.conn.execute(
                    "INSERT INTO stations (name) VALUES ('Outer')")
                with self.assertRaises(RuntimeError):
                    with store.transaction():
                        store.conn.execute(
                            "INSERT INTO stations (name) VALUES ('Inner')")
                        raise RuntimeError("boom")
            names = [r[0] for r in store.conn.execute(
                "SELECT name FROM stations")]
            self.assertEqual(names, ["Outer"])
        finally:
            store.close()

    def test_operational_error_wrapped_as_salon_error(self):
        store = Store()
        try:
            with self.assertRaises(SalonError):
                with store.transaction():
                    store.conn.execute("SELECT * FROM missing_table")
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
