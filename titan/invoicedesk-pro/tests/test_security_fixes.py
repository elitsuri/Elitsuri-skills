"""Regression tests for the QA / independent-review NO-GO findings.

Each test names the finding it pins down.  Money expectations are
hand-checked; web tests run the real HTTP server on loopback.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import os
import re
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from invoicedesk.cli import main
from invoicedesk.domain import Client, Document, LineInput
from invoicedesk.errors import (
    InvalidTransitionError,
    NotFoundError,
    ValidationError,
)
from invoicedesk.io_csv import (
    MAX_CSV_BYTES,
    export_clients,
    import_clients,
    import_items,
)
from invoicedesk.services import MAX_LINES_PER_DOCUMENT, InvoiceService
from invoicedesk.store import Store
from invoicedesk.web import make_server

TOKEN = "test-token-0123456789abcdef"
TODAY = "2026-06-15"
CLIENT_HEADER = "name,email,phone,address,tax_id,payment_terms_days,notes"
ITEM_HEADER = "sku,name,unit_price_cents,tax_bps,active"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def line(cents=10000, description="Work"):
    return LineInput(description=description, quantity=1,
                     unit_price_cents=cents)


class ServiceFixTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "test.db")
        self.store = Store.open(self.db_path)
        self.addCleanup(self.store.close)
        self.service = InvoiceService(self.store)
        self.client = self.store.add_client(
            Client(id=None, name="Acme Example", payment_terms_days=14)
        )

    def issued_invoice(self, cents=10000):
        doc = self.service.create_document(
            "invoice", self.client.id, [line(cents)]
        )
        return self.service.issue_invoice(doc.id, TODAY)

    def credit(self, invoice, cents):
        return self.service.create_document(
            "credit_note", self.client.id, [line(cents)],
            source_document_id=invoice.id,
        )

    # Finding 1: credit cap must include payments.
    def test_credit_cap_includes_payments(self):
        invoice = self.issued_invoice(10000)
        self.service.record_payment(invoice.id, 9000, "card", TODAY)
        # Balance is 1000; a 5000 credit used to slip under the
        # gross-only cap and drive the balance to -4000.
        too_big = self.credit(invoice, 5000)
        with self.assertRaises(ValidationError):
            self.service.issue_credit_note(too_big.id, TODAY)
        exact = self.credit(invoice, 1000)
        self.service.issue_credit_note(exact.id, TODAY)
        summary = self.service.summary(invoice.id, TODAY)
        self.assertEqual(summary.balance_cents, 0)
        self.assertEqual(summary.derived_status, "paid")

    # Finding 2: a zero-gross issued credit still blocks voiding.
    def test_zero_gross_credit_blocks_void(self):
        invoice = self.issued_invoice(10000)
        zero = self.credit(invoice, 0)
        self.service.issue_credit_note(zero.id, TODAY)
        with self.assertRaises(InvalidTransitionError):
            self.service.void_document(invoice.id)
        # Voiding the credit first frees the invoice again.
        self.service.void_document(zero.id)
        self.assertEqual(
            self.service.void_document(invoice.id).status, "void"
        )

    # Finding 12: line cap on create/update/template; targeted credits.
    def test_line_cap(self):
        many = [line(100) for _ in range(MAX_LINES_PER_DOCUMENT + 1)]
        with self.assertRaises(ValidationError):
            self.service.create_document("invoice", self.client.id, many)
        with self.assertRaises(ValidationError):
            self.service.create_template(
                self.client.id, "T", "monthly", TODAY, many
            )
        doc = self.service.create_document(
            "invoice", self.client.id,
            [line(100) for _ in range(MAX_LINES_PER_DOCUMENT)],
        )
        with self.assertRaises(ValidationError):
            self.service.update_draft(doc.id, lines=many)
        summary = self.service.summary(doc.id, TODAY)
        self.assertEqual(summary.gross_cents, MAX_LINES_PER_DOCUMENT * 100)

    def test_summary_credited_is_per_source_invoice(self):
        first = self.issued_invoice(10000)
        second = self.issued_invoice(10000)
        self.service.issue_credit_note(self.credit(first, 3000).id, TODAY)
        self.service.issue_credit_note(self.credit(second, 7000).id, TODAY)
        self.assertEqual(
            self.service.summary(first.id, TODAY).credited_cents, 3000
        )
        self.assertEqual(
            self.service.summary(second.id, TODAY).credited_cents, 7000
        )
        self.assertEqual(
            self.store.issued_credit_gross_cents(first.id), 3000
        )
        credits = self.store.credit_notes_for_source(
            first.id, status="issued"
        )
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0].source_document_id, first.id)

    # Finding 15: lifecycle transitions reject zero-line documents.
    def test_zero_line_documents_cannot_send_or_issue(self):
        quote = self.store.add_document(
            Document(kind="quote", client_id=self.client.id), []
        )
        with self.assertRaises(InvalidTransitionError):
            self.service.send_quote(quote.id, TODAY)
        invoice = self.store.add_document(
            Document(kind="invoice", client_id=self.client.id), []
        )
        with self.assertRaises(InvalidTransitionError):
            self.service.issue_invoice(invoice.id, TODAY)
        source = self.issued_invoice(10000)
        credit = self.store.add_document(
            Document(
                kind="credit_note", client_id=self.client.id,
                source_document_id=source.id,
            ),
            [],
        )
        with self.assertRaises(InvalidTransitionError):
            self.service.issue_credit_note(credit.id, TODAY)

    # QA observation (a): conversion does not anchor dates.
    def test_converted_draft_dates_computed_at_issue(self):
        quote = self.service.create_document(
            "quote", self.client.id, [line(10000)]
        )
        self.service.send_quote(quote.id, TODAY)
        self.service.accept_quote(quote.id)
        draft = self.service.convert_quote(quote.id, TODAY)
        self.assertEqual(draft.issue_date, "")
        self.assertEqual(draft.due_date, "")
        issued = self.service.issue_invoice(draft.id, "2026-07-01")
        self.assertEqual(issued.issue_date, "2026-07-01")
        # Client terms are 14 days: 2026-07-01 + 14 = 2026-07-15.
        self.assertEqual(issued.due_date, "2026-07-15")

    # Finding 10 (store/service side): huge and unhashable arguments.
    def test_huge_ids_are_not_found_not_overflow(self):
        huge = 10**30
        for call in (
            lambda: self.store.get_client(huge),
            lambda: self.store.get_document(huge),
            lambda: self.store.get_item(huge),
            lambda: self.store.get_template(huge),
            lambda: self.store.delete_client(huge),
            lambda: self.store.delete_payment(huge),
            lambda: self.store.list_documents(client_id=huge),
            lambda: self.store.credit_notes_for_source(huge),
            lambda: self.store.issued_credit_gross_cents(huge),
            lambda: self.service.summary(huge, TODAY),
            lambda: self.store.get_client(0),
            lambda: self.store.get_client(-5),
        ):
            with self.assertRaises(NotFoundError):
                call()

    def test_unhashable_kind_and_frequency_are_validation_errors(self):
        for call in (
            lambda: self.store.list_documents(kind=["invoice"]),
            lambda: self.store.list_documents(status={"draft": 1}),
            lambda: self.store.allocate_number(["invoice"], 2026),
            lambda: self.store.audit(["clients"], 1, "insert"),
            lambda: self.service.create_document(
                ["invoice"], self.client.id, [line()]
            ),
            lambda: self.service.create_template(
                self.client.id, "T", ["monthly"], TODAY, [line()]
            ),
        ):
            with self.assertRaises(ValidationError):
                call()

    # Finding 14: allocate_number writes an audit row.
    def test_allocate_number_audits(self):
        self.assertEqual(
            self.store.allocate_number("invoice", 2026), "INV-2026-0001"
        )
        conn = sqlite3.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT record_id, action FROM audit_log"
                " WHERE table_name = 'sequences'"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [(1, "allocate")])

    # Finding 15: database file is owner-only where supported.
    @unittest.skipUnless(os.name == "posix", "POSIX modes only")
    def test_database_file_chmod_0600(self):
        path = Path(self._tmp.name) / "loose.db"
        path.touch()
        os.chmod(path, 0o644)
        store = Store(str(path))
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
        finally:
            store.close()
        self.assertEqual(mode, 0o600)


class CsvFixTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(str(Path(self._tmp.name) / "test.db"))
        self.addCleanup(self.store.close)

    # Finding 7: >4300-digit numbers are row errors, not aborts.
    def test_huge_digit_field_is_row_error_good_rows_import(self):
        huge = "9" * 5000
        text = (
            ITEM_HEADER + "\n"
            f"BAD-1,Broken,{huge},0,true\n"
            "GOOD-1,Widget,1999,0,true\n"
        )
        result = import_items(self.store, text)
        self.assertEqual(result.imported, 1)
        self.assertEqual(len(result.errors), 1)
        self.assertTrue(result.errors[0].startswith("Row 2:"), result.errors)
        self.assertEqual(
            [item.sku for item in self.store.list_items()], ["GOOD-1"]
        )
        text = (
            CLIENT_HEADER + "\n"
            f"Broken Co,,,,,{huge},\n"
            "Good Co,,,,,30,\n"
        )
        result = import_clients(self.store, text)
        self.assertEqual(result.imported, 1)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(
            [c.name for c in self.store.list_clients()], ["Good Co"]
        )

    # Finding 13: a value starting with '= keeps its quote.
    def test_quote_formula_value_round_trips(self):
        for name in ("'=SUM(A1)", "=SUM(A1)", "''=SUM(A1)", "'@handle"):
            with self.subTest(name=name):
                store = Store(":memory:")
                self.addCleanup(store.close)
                store.add_client(Client(id=None, name=name))
                exported = export_clients(store)
                fresh = Store(":memory:")
                self.addCleanup(fresh.close)
                result = import_clients(fresh, exported)
                self.assertEqual(result.errors, [])
                self.assertEqual(fresh.list_clients()[0].name, name)


class CliFixTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.db = str(self.dir / "test.db")

    def run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    # Finding 8: --db must not hijack another option's value.
    def test_db_option_does_not_hijack_name_value(self):
        evil = self.dir / "evil.db"
        code, _out, err = self.run_main(
            ["--db", self.db, "client", "add", "--name", "--db", str(evil)]
        )
        self.assertEqual(code, 2, err)
        self.assertFalse(evil.exists())
        # The = form carries the literal value into the right database.
        code, out, err = self.run_main(
            ["--db", self.db, "client", "add", "--name=--db"]
        )
        self.assertEqual(code, 0, err)
        code, out, err = self.run_main(["--db", self.db, "client", "list"])
        self.assertEqual(code, 0, err)
        self.assertIn("--db", out)
        # --db after the subcommand still works.
        other = str(self.dir / "other.db")
        code, _out, err = self.run_main(["init", "--db", other])
        self.assertEqual(code, 0, err)
        self.assertTrue(Path(other).exists())

    def test_double_dash_ends_option_parsing(self):
        csv_path = self.dir / "-clients.csv"
        csv_path.write_text(
            CLIENT_HEADER + "\nDash Co,,,,,30,\n", encoding="utf-8"
        )
        cwd = os.getcwd()
        os.chdir(self.dir)
        try:
            code, out, err = self.run_main(
                ["--db", self.db, "import", "clients", "--", "-clients.csv"]
            )
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0, err)
        self.assertIn("imported: 1", out)

    # Finding 9 + QA (b): bounded import read; partial import exits 1.
    def test_import_oversized_file_rejected(self):
        big = self.dir / "big.csv"
        big.write_bytes(
            (CLIENT_HEADER + "\n").encode() + b"A" * MAX_CSV_BYTES
        )
        code, _out, err = self.run_main(
            ["--db", self.db, "import", "clients", str(big)]
        )
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)

    def test_import_stdin_read_is_bounded(self):
        reads = []

        class FakeBuffer:
            def read(self, size=-1):
                reads.append(size)
                return b"x" * size

        class FakeStdin:
            buffer = FakeBuffer()

        with mock.patch.object(sys, "stdin", FakeStdin()):
            code, _out, err = self.run_main(
                ["--db", self.db, "import", "clients", "-"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(reads, [MAX_CSV_BYTES + 1])

    def test_partial_import_exit_code_1_good_rows_import(self):
        path = self.dir / "clients.csv"
        path.write_text(
            CLIENT_HEADER + "\n"
            "Good Co,,,,,30,\n"
            "Bad Co,,,,,abc,\n",
            encoding="utf-8",
        )
        code, out, err = self.run_main(
            ["--db", self.db, "import", "clients", str(path)]
        )
        self.assertEqual(code, 1)
        self.assertIn("imported: 1", out)
        self.assertIn("Row 3", err)

    # Finding 14: quote expire is exposed in the CLI.
    def test_quote_expire_command(self):
        store = Store(self.db)
        service = InvoiceService(store)
        client = store.add_client(Client(id=None, name="Acme Example"))
        quote = service.create_document(
            "quote", client.id, [line()], valid_until="2020-01-01"
        )
        service.send_quote(quote.id, "2019-12-01")
        store.close()
        code, out, err = self.run_main(["--db", self.db, "quote", "expire"])
        self.assertEqual(code, 0, err)
        self.assertIn("expired_count: 1", out)
        store = Store(self.db)
        try:
            self.assertEqual(store.get_document(quote.id).status, "expired")
        finally:
            store.close()


class WebFixTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(str(Path(self._tmp.name) / "test.db"))
        self.addCleanup(self.store.close)
        self._servers = []

    def start(self, host="127.0.0.1", **kwargs):
        server = make_server(self.store, host, 0, TOKEN, **kwargs)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        thread.start()
        self._servers.append((server, thread))
        self.addCleanup(self._stop, server, thread)
        return server, server.server_address[1]

    @staticmethod
    def _stop(server, thread):
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def request(self, port, method, path, body=None, headers=None,
                cookie=None, host="127.0.0.1"):
        conn = http.client.HTTPConnection(host, port, timeout=10)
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
        result = response.status, dict(response.getheaders()), data
        conn.close()
        return result

    def login(self, port):
        _s, headers, body = self.request(port, "GET", "/login")
        anon = headers.get("Set-Cookie", "").split(";")[0]
        csrf = CSRF_RE.search(body).group(1)
        status, headers, _b = self.request(
            port, "POST", "/login",
            {"token": TOKEN, "csrf_token": csrf}, cookie=anon,
        )
        self.assertEqual(status, 303)
        return headers.get("Set-Cookie", "").split(";")[0]

    def raw(self, port, payload: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(payload)
            sock.settimeout(3)
            data = b""
            try:
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                self.fail("connection was not closed by the server")
            return data

    # Finding 3: failed Bearer tokens are throttled per IP.
    def test_bearer_failures_throttled(self):
        _server, port = self.start()
        bad = {"Authorization": "Bearer wrong-token-value-123"}
        status, _h, _b = self.request(port, "GET", "/", headers=bad)
        self.assertEqual(status, 401)
        status, headers, _b = self.request(port, "GET", "/", headers=bad)
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", headers)
        # Even the correct token waits out the delay...
        status, _h, _b = self.request(
            port, "GET", "/", headers={"Authorization": f"Bearer {TOKEN}"}
        )
        self.assertEqual(status, 429)
        # ...but the login form (separate bucket) still works.
        cookie = self.login(port)
        status, _h, _b = self.request(port, "GET", "/", cookie=cookie)
        self.assertEqual(status, 200)

    def test_credential_check_and_record_is_atomic(self):
        server, _port = self.start()
        for verify in (server.verify_login, server.verify_bearer):
            outcomes = []
            barrier = threading.Barrier(10)

            def guess():
                barrier.wait(timeout=5)
                outcomes.append(verify("10.0.0.9", "wrong-token-value")[0])

            threads = [threading.Thread(target=guess) for _ in range(10)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            # Exactly one guess is compared; the rest are throttled.
            self.assertEqual(outcomes.count("bad"), 1, outcomes)
            self.assertEqual(outcomes.count("throttled"), 9, outcomes)

    # Finding 4: unread body must not desync the connection.
    def test_put_with_embedded_request_body_single_response(self):
        _server, port = self.start()
        embedded = (
            b"GET /login HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        )
        payload = (
            b"PUT / HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Length: " + str(len(embedded)).encode() + b"\r\n"
            b"\r\n" + embedded
        )
        data = self.raw(port, payload)
        self.assertEqual(data.count(b"HTTP/1.1"), 1, data)
        self.assertIn(b"405", data.split(b"\r\n")[0])
        self.assertIn(b"connection: close", data.lower())

    def test_bad_host_with_embedded_body_single_response(self):
        _server, port = self.start()
        embedded = b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        payload = (
            b"POST /clients HTTP/1.1\r\nHost: evil.example.com\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Length: " + str(len(embedded)).encode() + b"\r\n"
            b"\r\n" + embedded
        )
        data = self.raw(port, payload)
        self.assertEqual(data.count(b"HTTP/1.1"), 1, data)
        self.assertIn(b"403", data.split(b"\r\n")[0])
        self.assertIn(b"connection: close", data.lower())

    # Finding 5: slowloris connections are dropped by the read timeout.
    def test_partial_headers_connection_dropped(self):
        _server, port = self.start(request_timeout=0.3)
        started = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            sock.settimeout(3)
            data = b""
            try:
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                self.fail("stalled connection was not dropped")
        self.assertLess(time.monotonic() - started, 3)
        self.assertNotIn(b"200", data)

    # Finding 6: anonymous flood cannot evict authenticated sessions.
    def test_anonymous_flood_keeps_authenticated_session(self):
        server, port = self.start(
            max_anonymous_sessions=3, max_authenticated_sessions=2
        )
        cookie = self.login(port)
        for _ in range(10):
            status, _h, _b = self.request(port, "GET", "/login")
            self.assertEqual(status, 200)
        status, _h, _b = self.request(port, "GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        anonymous = [s for s in server.sessions.values()
                     if not s.authenticated]
        authenticated = [s for s in server.sessions.values()
                         if s.authenticated]
        self.assertLessEqual(len(anonymous), 3)
        self.assertEqual(len(authenticated), 1)

    # Finding 10 (web side): absurd ids are 404, never 500.
    def test_huge_document_id_in_path_is_404(self):
        _server, port = self.start()
        auth = {"Authorization": f"Bearer {TOKEN}"}
        for path in (
            "/documents/" + "9" * 5000,
            "/documents/99999999999999999999",
            "/documents/0",
        ):
            status, _h, _b = self.request(port, "GET", path, headers=auth)
            self.assertEqual(status, 404, path[:40])

    def test_huge_form_integer_is_400(self):
        _server, port = self.start()
        cookie = self.login(port)
        _s, _h, body = self.request(port, "GET", "/", cookie=cookie)
        csrf = CSRF_RE.search(body).group(1)
        status, _h, _b = self.request(
            port, "POST", "/clients",
            {
                "name": "Acme", "csrf_token": csrf,
                "payment_terms_days": "9" * 5000,
            },
            cookie=cookie,
        )
        self.assertEqual(status, 400)

    # Finding 11: IPv6 loopback binding.
    def test_ipv6_loopback_bind(self):
        try:
            _server, port = self.start(host="::1")
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        status, _h, body = self.request(port, "GET", "/login", host="::1")
        self.assertEqual(status, 200)
        self.assertIn("Sign in", body)

    # Finding 15: send_error carries security headers; Secure opt-in.
    def test_malformed_request_gets_security_headers(self):
        _server, port = self.start()
        data = self.raw(port, b"GARBAGE\r\n\r\n")
        self.assertIn(b"400", data.split(b"\r\n")[0])
        self.assertIn(b"content-security-policy: default-src 'self'",
                      data.lower())
        self.assertIn(b"x-content-type-options: nosniff", data.lower())
        self.assertIn(b"connection: close", data.lower())

    def test_secure_cookie_only_when_enabled(self):
        _server, port = self.start()
        _s, headers, _b = self.request(port, "GET", "/login")
        self.assertNotIn("Secure", headers.get("Set-Cookie", ""))
        _server, port = self.start(secure_cookies=True)
        _s, headers, _b = self.request(port, "GET", "/login")
        self.assertIn("; Secure", headers.get("Set-Cookie", ""))


if __name__ == "__main__":
    unittest.main()
