"""Regression tests for the independent-review security fixes.

Each class maps to one review finding (Markdown injection, login
throttling/thread cap, CSV import memory, waitlist promotion
performance, ledger integrity, date-range top, huge CLI integers,
web robustness, CSV/Unicode guards, cookie/Docker/CI).  All data is
fictional.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode

from bookdesk import cli as cli_module
from bookdesk import io_csv, reports, web
from bookdesk.domain import Customer
from bookdesk.errors import StateError, ValidationError
from bookdesk.services import BookDeskService
from bookdesk.store import Store

MON = "2026-12-21"  # Monday
TOKEN = "test-token-0123456789abcdef"
REPO_ROOT = Path(__file__).resolve().parent.parent


class ServiceCase(unittest.TestCase):
    """60-min service (buffer 15, deposit 1000, price 5000), one staff
    resource working Mon-Fri 09:00-17:00, three customers."""

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.svc = BookDeskService(self.store)
        self.alice = self.svc.create_customer("Alice Example")
        self.bob = self.svc.create_customer("Bob Example")
        self.cara = self.svc.create_customer("Cara Example")
        self.cut = self.svc.create_service(
            "Haircut", 60, 5000, buffer_minutes=15, deposit_cents=1000
        )
        self.staff = self.svc.create_resource("Stylist One")
        for weekday in range(5):
            self.svc.set_hours(self.staff.id, weekday, 540, 1020)

    def add_room(self):
        room = self.svc.create_resource("Room One", kind="room")
        for weekday in range(5):
            self.svc.set_hours(room.id, weekday, 540, 1020)
        return room

    def book(self, customer=None, start=540, date=MON, resource=None):
        return self.svc.book(
            (customer or self.alice).id, self.cut.id,
            (resource or self.staff).id, date, start,
        )


class CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "bookdesk-test.db")

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli_module.main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def assert_ok(self, *args):
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, f"{args} failed: {err}\n{out}")
        self.assertNotIn("Traceback", err)
        return out

    def assert_error(self, *args):
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 2, f"{args} should fail, got {code}: {out}")
        self.assertTrue(err.startswith("Error:"), err)
        self.assertNotIn("Traceback", err)
        return err


# ---------------------------------------------------------------------------
# Finding 1: Markdown injection
# ---------------------------------------------------------------------------

class MarkdownInjectionTests(ServiceCase):
    PAYLOAD = (
        "Bob [click](https://evil.example) "
        "![x](https://evil.example/t.png) "
        "<img src=x onerror=alert(2)>"
    )

    def test_escape_md_neutralises_link_image_and_html(self):
        escaped = reports.escape_md(self.PAYLOAD)
        self.assertIn(r"\[click\]\(https://evil.example\)", escaped)
        self.assertIn(r"\!\[x\]\(https://evil.example/t.png\)", escaped)
        self.assertIn(r"\<img src=x onerror=alert\(2\)\>", escaped)
        self.assertNotIn("[click](", escaped)
        self.assertNotIn("![x](", escaped)
        # No unescaped "<img" (the escaped form is "\<img").
        self.assertIsNone(re.search(r"(?<!\\)<img", escaped))

    def test_escape_md_escapes_emphasis_markers(self):
        self.assertEqual(
            reports.escape_md("a*b_c~d[e]f(g)h<i>j"),
            r"a\*b\_c\~d\[e\]f\(g\)h\<i\>j",
        )

    def test_day_schedule_cannot_render_user_link(self):
        customer = self.svc.create_customer(self.PAYLOAD)
        self.book(customer=customer)
        text = reports.day_schedule_md(self.svc, MON)
        self.assertNotIn("[click](", text)
        self.assertIsNone(re.search(r"(?<!\\)<img", text))
        self.assertIn(r"\[click\]", text)


# ---------------------------------------------------------------------------
# Finding 9 (domain part): C1 controls and bidi/format characters
# ---------------------------------------------------------------------------

class DomainUnicodeTests(unittest.TestCase):
    def test_c1_controls_rejected_in_name_and_notes(self):
        for char in ("\u0080", "\u0085", "\u009f"):
            with self.subTest(char=repr(char)):
                with self.assertRaises(ValidationError):
                    Customer(None, f"Al{char}ice")
                with self.assertRaises(ValidationError):
                    Customer(None, "Alice", notes=f"note{char}here")

    def test_bidi_and_format_chars_rejected(self):
        bad = (
            "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
            "\u2066", "\u2067", "\u2068", "\u2069",
            "\u200e", "\u200f", "\ufeff",
        )
        for char in bad:
            with self.subTest(char=repr(char)):
                with self.assertRaises(ValidationError):
                    Customer(None, f"Al{char}ice")
                with self.assertRaises(ValidationError):
                    Customer(None, "Alice", notes=f"a{char}b")

    def test_ordinary_unicode_name_still_accepted(self):
        customer = Customer(None, "Renée Example")
        self.assertEqual(customer.name, "Renée Example")


# ---------------------------------------------------------------------------
# Findings 3 + 9: CSV streaming, truncation, formula guard
# ---------------------------------------------------------------------------

class CsvGuardTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_pipe_and_percent_cells_guarded_and_round_trip(self):
        names = ["|cmd", "%cmd", "'|cmd", "''%cmd", "Plain Example"]
        for name in names:
            self.store.add_customer(name)
        text = io_csv.export_customers(self.store)
        self.assertIn("'|cmd", text)
        self.assertIn("'%cmd", text)
        other = Store(":memory:")
        self.addCleanup(other.close)
        imported, errors = io_csv.import_customers(other, text)
        self.assertEqual((imported, errors), (len(names), []))
        self.assertEqual(
            sorted(c.name for c in other.list_customers()), sorted(names)
        )

    def test_header_echo_is_truncated(self):
        text = "x" * 5000 + "\nAlice,,,\n"
        with self.assertRaises(ValidationError) as caught:
            io_csv.import_customers(self.store, text)
        message = str(caught.exception)
        self.assertLess(len(message), 400)
        self.assertIn("(truncated)", message)
        self.assertEqual(self.store.list_customers(), [])

    def test_value_echoes_are_truncated_in_row_errors(self):
        text = (
            "name,duration_minutes,price_cents,buffer_minutes,"
            "deposit_cents,active\n"
            f"Cut,{'9' * 900},5000,0,0,{'y' * 900}\n"
        )
        imported, errors = io_csv.import_services(self.store, text)
        self.assertEqual(imported, 0)
        self.assertEqual(len(errors), 1)
        self.assertLess(len(errors[0]), 400)
        self.assertIn("(truncated)", errors[0])


class CsvStreamingTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    @staticmethod
    def _customers_csv(rows):
        lines = ["name,email,phone,notes"]
        lines += [f"Customer {i},,," for i in range(rows)]
        return "\n".join(lines) + "\n"

    def test_5001_rows_aborts_and_imports_nothing(self):
        with self.assertRaises(ValidationError) as caught:
            io_csv.import_customers(self.store, self._customers_csv(5001))
        self.assertIn("5000", str(caught.exception))
        self.assertEqual(self.store.list_customers(), [])

    def test_read_rows_keeps_at_most_5000(self):
        rows = io_csv._read_rows(
            self._customers_csv(5000), io_csv.CUSTOMER_HEADER, "customers"
        )
        self.assertEqual(len(rows), 5000)
        with self.assertRaises(ValidationError):
            io_csv._read_rows(
                self._customers_csv(20000),
                io_csv.CUSTOMER_HEADER, "customers",
            )


class CliImportCapTests(CliCase):
    def test_import_file_over_cap_fails_cleanly(self):
        path = Path(self._tmp.name) / "big.csv"
        path.write_text(
            "name,email,phone,notes\n" + "Alice Example,,,\n" * 50,
            encoding="utf-8",
        )
        with mock.patch.object(cli_module, "_MAX_IMPORT_CHARS", 100):
            err = self.assert_error("import", "customers", str(path))
        self.assertIn("too large", err)

    def test_import_stdin_over_cap_fails_cleanly(self):
        payload = "name,email,phone,notes\n" + "Alice Example,,,\n" * 50
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli_module, "_MAX_IMPORT_CHARS", 100), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli_module.main(
                ["--db", self.db, "import", "customers", "-"]
            )
        self.assertEqual(code, 2)
        self.assertIn("too large", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


# ---------------------------------------------------------------------------
# Finding 4: waitlist promotion performance and correctness
# ---------------------------------------------------------------------------

class WaitlistPromotionTests(ServiceCase):
    def test_200_infeasible_entries_cancel_is_fast(self):
        freed = self.book(start=540)
        # A block over the whole day makes every entry infeasible.
        self.svc.add_block(self.staff.id, MON, 540, 1020, reason="Closed")
        for _ in range(200):
            self.svc.join_waitlist(self.bob.id, self.cut.id, MON, 540, 720)
        started = time.perf_counter()
        _cancelled, promoted = self.svc.cancel(freed.id)
        elapsed = time.perf_counter() - started
        self.assertIsNone(promoted)
        # Generous bound: the old per-minute SQL scan took far longer;
        # the in-memory scan is milliseconds even on a slow machine.
        self.assertLess(elapsed, 0.5)
        waiting = self.store.list_waitlist(date=MON, status="waiting")
        self.assertEqual(len(waiting), 200)

    def test_fifo_skips_customer_conflict(self):
        room = self.add_room()
        freed = self.book(start=540)
        self.book(customer=self.bob, start=540, resource=room)
        # Bob's window only overlaps his own confirmed booking.
        self.svc.join_waitlist(self.bob.id, self.cut.id, MON, 540, 570)
        self.svc.join_waitlist(self.cara.id, self.cut.id, MON, 540, 720)
        _cancelled, promoted = self.svc.cancel(freed.id)
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.customer_id, self.cara.id)
        self.assertEqual(promoted.start_minute, 540)

    def test_promotion_jumps_to_buffer_edge(self):
        freed = self.book(start=540)
        # Occupies 660..735 including its buffer.
        self.book(customer=self.bob, start=660)
        self.svc.join_waitlist(self.cara.id, self.cut.id, MON, 600, 800)
        _cancelled, promoted = self.svc.cancel(freed.id)
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.start_minute, 735)


# ---------------------------------------------------------------------------
# Finding 5: ledger integrity
# ---------------------------------------------------------------------------

class LedgerIntegrityTests(ServiceCase):
    def test_deposit_cumulative_cap(self):
        booking = self.book()
        self.svc.record_deposit(booking.id, 400)
        self.svc.record_deposit(booking.id, 600)
        with self.assertRaises(ValidationError):
            self.svc.record_deposit(booking.id, 1)

    def test_deposit_single_over_snapshot_rejected(self):
        booking = self.book()
        with self.assertRaises(ValidationError):
            self.svc.record_deposit(booking.id, 1001)
        self.assertEqual(self.store.list_ledger(), [])

    def test_refund_without_receipt_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_refund(self.alice.id, 1)

    def test_refund_capped_at_received_minus_refunded(self):
        self.svc.record_payment(self.alice.id, 3000)
        self.svc.record_refund(self.alice.id, 3000)
        with self.assertRaises(ValidationError):
            self.svc.record_refund(self.alice.id, 1)

    def test_deposit_refund_default_after_cancel(self):
        booking = self.book()
        self.svc.record_deposit(booking.id, 400)
        self.svc.cancel(booking.id)
        entry = self.svc.record_deposit_refund(booking.id)
        self.assertEqual(
            (entry.kind, entry.amount_cents), ("deposit_refunded", 400)
        )
        with self.assertRaises(ValidationError):
            self.svc.record_deposit_refund(booking.id)  # nothing left

    def test_deposit_refund_explicit_partial_and_over(self):
        booking = self.book()
        self.svc.record_deposit(booking.id)  # 1000
        self.svc.cancel(booking.id)
        with self.assertRaises(ValidationError):
            self.svc.record_deposit_refund(booking.id, 1001)
        entry = self.svc.record_deposit_refund(booking.id, 250)
        self.assertEqual(entry.amount_cents, 250)
        entry = self.svc.record_deposit_refund(booking.id)
        self.assertEqual(entry.amount_cents, 750)

    def test_deposit_refund_state_rules(self):
        confirmed = self.book(start=540)
        self.svc.record_deposit(confirmed.id)
        with self.assertRaises(StateError):
            self.svc.record_deposit_refund(confirmed.id)
        missed = self.book(customer=self.bob, start=660)
        self.svc.record_deposit(missed.id)
        self.svc.no_show(missed.id)
        with self.assertRaises(StateError):
            self.svc.record_deposit_refund(missed.id)
        done = self.book(customer=self.cara, start=780)
        self.svc.record_deposit(done.id)
        self.svc.complete(done.id)
        entry = self.svc.record_deposit_refund(done.id)
        self.assertEqual(entry.amount_cents, 1000)

    def test_deposit_refund_global_refundable_cap(self):
        booking = self.book()
        self.svc.record_deposit(booking.id)  # 1000 received
        self.svc.cancel(booking.id)
        self.svc.record_refund(self.alice.id, 600)  # generic refund
        with self.assertRaises(ValidationError):
            self.svc.record_deposit_refund(booking.id)  # wants 1000
        entry = self.svc.record_deposit_refund(booking.id, 400)
        self.assertEqual(entry.amount_cents, 400)
        with self.assertRaises(ValidationError):
            self.svc.record_refund(self.alice.id, 1)

    def test_no_show_fee_capped_at_price(self):
        booking = self.book()
        with self.assertRaises(ValidationError):
            self.svc.no_show(booking.id, fee_cents=5001)
        self.assertEqual(
            self.store.get_booking(booking.id).status, "confirmed"
        )
        self.assertEqual(self.store.list_ledger(), [])
        self.svc.no_show(booking.id, fee_cents=5000)  # exactly price: ok
        fees = [e.amount_cents for e in self.store.list_ledger()]
        self.assertEqual(fees, [5000])


class CliDepositRefundTests(CliCase):
    def test_deposit_refund_command_flow(self):
        self.assert_ok("customer", "add", "--name", "Alice Example")
        self.assert_ok(
            "service", "add", "--name", "Haircut",
            "--duration-minutes", "60", "--price-cents", "5000",
            "--deposit-cents", "1000",
        )
        self.assert_ok("resource", "add", "--name", "Chair One",
                       "--kind", "room")
        self.assert_ok(
            "hours", "set", "--resource", "1", "--weekday", "mon",
            "--start", "09:00", "--end", "17:00",
        )
        self.assert_ok(
            "book", "--customer", "1", "--service", "1",
            "--resource", "1", "--date", MON, "--start", "09:00",
        )
        self.assert_ok("deposit", "1")
        # Still confirmed: deposit refund must be refused.
        self.assert_error("deposit-refund", "1")
        self.assert_ok("cancel", "1")
        err = self.assert_error(
            "deposit-refund", "1", "--amount-cents", "1001"
        )
        self.assertIn("exceeds", err)
        out = self.assert_ok("deposit-refund", "1")
        self.assertIn("1000 cents", out)
        balance = self.assert_ok("balance", "1")
        self.assertIn("0 cents", balance)


# ---------------------------------------------------------------------------
# Finding 6: dashboard / seed_demo at the top of the date range
# ---------------------------------------------------------------------------

class DateRangeTopTests(ServiceCase):
    def test_dashboard_at_2100_12_31(self):
        # 2100-12-31 is a Friday; staff hours cover Mon-Fri.
        self.book(date="2100-12-31")
        data = self.svc.dashboard("2100-12-31")
        self.assertEqual(data["bookings_today"], 1)
        self.assertEqual(data["upcoming_7d"], 1)

    def test_dashboard_window_clamped_near_top(self):
        self.book(date="2100-12-31")
        data = self.svc.dashboard("2100-12-28")
        self.assertEqual(data["upcoming_7d"], 1)

    def test_seed_demo_at_2100_12_31(self):
        result = self.svc.seed_demo("2100-12-31")
        self.assertTrue(result["seeded"])
        self.assertEqual(result["bookings"], 3)
        again = self.svc.seed_demo("2100-12-31")
        self.assertFalse(again["seeded"])
        # Dashboard over the seeded top-of-range data also works.
        self.assertEqual(
            self.svc.dashboard("2100-12-31")["bookings"], 3
        )


# ---------------------------------------------------------------------------
# Finding 7: huge CLI weekday / integer inputs
# ---------------------------------------------------------------------------

class CliHugeInputTests(CliCase):
    def test_huge_weekday_is_clean_error(self):
        err = self.assert_error(
            "hours", "set", "--resource", "1",
            "--weekday", "9" * 5000,
            "--start", "09:00", "--end", "17:00",
        )
        self.assertLess(len(err), 500)
        self.assertIn("(truncated)", err)

    def test_huge_integer_argument_is_clean_error(self):
        err = self.assert_error("balance", "9" * 5000)
        self.assertLess(len(err), 500)
        self.assertIn("(truncated)", err)

    def test_parse_helpers_length_check_before_int(self):
        with self.assertRaises(ValidationError):
            cli_module.parse_weekday("9" * 5000)
        with self.assertRaises(Exception) as caught:
            cli_module._int_arg("-" + "9" * 5000)
        self.assertLess(len(str(caught.exception)), 300)
        self.assertEqual(cli_module.parse_weekday("mon"), 0)
        self.assertEqual(cli_module._int_arg("-42"), -42)


# ---------------------------------------------------------------------------
# Finding 9 (CLI part): list output cannot be line-forged
# ---------------------------------------------------------------------------

class CliLineForgeTests(CliCase):
    def test_block_reason_newline_is_escaped_in_list(self):
        self.assert_ok("resource", "add", "--name", "Chair One",
                       "--kind", "room")
        reason = "Lunch\nBooking 999: forged line"
        out = self.assert_ok(
            "block", "add", "--resource", "1", "--date", MON,
            "--start", "12:00", "--end", "13:00", "--reason", reason,
        )
        self.assertIn(r"Lunch\nBooking 999: forged line", out)
        listing = self.assert_ok("block", "list")
        self.assertEqual(len(listing.strip().splitlines()), 1)
        self.assertNotIn("\nBooking 999", listing)


# ---------------------------------------------------------------------------
# Findings 2, 8, 10: web throttling, thread cap, robustness, cookies
# ---------------------------------------------------------------------------

class WebCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.service = BookDeskService(self.store)
        self.service.create_customer("Alice Example")

    def start(self, **kwargs):
        server = web.make_server(
            self.service, "127.0.0.1", 0, TOKEN, **kwargs
        )
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02),
            daemon=True,
        )
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, server.server_address[1]

    @staticmethod
    def request(port, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        all_headers = dict(headers or {})
        payload = None
        if body is not None:
            payload = urlencode(body).encode("utf-8")
            all_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded"
            )
        try:
            conn.request(method, path, body=payload, headers=all_headers)
            response = conn.getresponse()
            text = response.read().decode("utf-8", "replace")
            response_headers = {
                key.lower(): value
                for key, value in response.getheaders()
            }
            return response.status, response_headers, text
        finally:
            conn.close()

    @staticmethod
    def raw_request(port, payload: bytes):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        raw = b"".join(chunks).decode("utf-8", "replace")
        head, _, body = raw.partition("\r\n\r\n")
        lines = head.split("\r\n")
        status = int(lines[0].split()[1])
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        return status, headers, body

    def login_page(self, port):
        status, headers, body = self.request(port, "GET", "/login")
        self.assertEqual(status, 200)
        cookie = re.match(
            r"(bd_session=[A-Za-z0-9_-]+)", headers["set-cookie"]
        ).group(1)
        csrf = re.search(
            r'name="csrf_token" value="([0-9a-f]+)"', body
        ).group(1)
        return cookie, csrf, headers


class LoginThrottleTests(WebCase):
    def test_delay_sequence_budget_cap_and_reset(self):
        server = web.make_server(
            self.service, "127.0.0.1", 0, TOKEN,
            login_max_failures=5,
            login_delay_base_seconds=0.1,
            login_delay_max_seconds=0.25,
        )
        self.addCleanup(server.server_close)
        ip = "192.0.2.10"
        self.assertEqual(server.auth_failure_delay(ip), 0.0)
        for _ in range(4):
            server.record_auth_failure(ip)
        self.assertEqual(server.auth_failure_delay(ip), 0.0)
        server.record_auth_failure(ip)  # 5th failure: budget spent
        self.assertAlmostEqual(server.auth_failure_delay(ip), 0.1)
        server.record_auth_failure(ip)
        self.assertAlmostEqual(server.auth_failure_delay(ip), 0.2)
        for _ in range(10):
            server.record_auth_failure(ip)
        self.assertAlmostEqual(server.auth_failure_delay(ip), 0.25)
        server.reset_auth_failures(ip)
        self.assertEqual(server.auth_failure_delay(ip), 0.0)

    def test_failed_logins_throttled_then_success_resets(self):
        server, port = self.start(
            login_max_failures=2,
            login_delay_base_seconds=0.2,
            login_delay_max_seconds=0.2,
        )
        cookie, csrf, _ = self.login_page(port)
        form = {"token": "wrong-token-0123456789", "csrf_token": csrf}
        for _ in range(2):
            status, _, _ = self.request(
                port, "POST", "/login", body=form,
                headers={"Cookie": cookie},
            )
            self.assertEqual(status, 401)
        started = time.perf_counter()
        status, _, _ = self.request(
            port, "POST", "/login", body=form,
            headers={"Cookie": cookie},
        )
        elapsed = time.perf_counter() - started
        self.assertEqual(status, 401)
        self.assertGreaterEqual(elapsed, 0.15)  # throttling delay
        status, _, _ = self.request(
            port, "POST", "/login",
            body={"token": TOKEN, "csrf_token": csrf},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        self.assertEqual(server.login_failures, {})

    def test_failed_bearer_counts_and_success_resets(self):
        server, port = self.start(
            login_max_failures=1,
            login_delay_base_seconds=0.01,
            login_delay_max_seconds=0.01,
        )
        status, _, _ = self.request(
            port, "GET", "/",
            headers={"Authorization": "Bearer wrong-token-012345"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(len(server.login_failures), 1)
        status, _, _ = self.request(
            port, "GET", "/",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(server.login_failures, {})

    def test_invalid_throttle_options_rejected(self):
        for kwargs in (
            {"max_handler_threads": 0},
            {"max_handler_threads": True},
            {"login_max_failures": 0},
            {"login_delay_base_seconds": 3.0,
             "login_delay_max_seconds": 1.0},
            {"secure_cookies": "yes"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    web.make_server(
                        self.service, "127.0.0.1", 0, TOKEN, **kwargs
                    )


class ThreadCapTests(WebCase):
    def test_excess_connection_gets_503_with_security_headers(self):
        _server, port = self.start(
            max_handler_threads=1, handler_wait_seconds=0.05
        )
        # Occupy the single handler with a partial request.
        blocker = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(blocker.close)
        blocker.sendall(
            b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        )
        time.sleep(0.3)  # let the handler thread take the semaphore
        status, headers, _body = self.request(port, "GET", "/login")
        self.assertEqual(status, 503)
        self.assertIn("default-src 'none'",
                      headers["content-security-policy"])
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertIn("retry-after", headers)
        blocker.close()
        # The slot frees up and normal service resumes.
        deadline = time.monotonic() + 3
        while True:
            status, _, _ = self.request(port, "GET", "/login")
            if status == 200 or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        self.assertEqual(status, 200)


class WebRobustnessTests(WebCase):
    def test_too_many_query_fields_is_400_not_500(self):
        _server, port = self.start()
        query = "&".join(f"f{i}=1" for i in range(51))
        status, headers, body = self.request(
            port, "GET", f"/?{query}",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        self.assertEqual(status, 400)
        self.assertIn("content-security-policy", headers)
        self.assertNotIn("Traceback", body)

    def test_unknown_method_gets_security_headers_no_version(self):
        _server, port = self.start()
        status, headers, body = self.raw_request(
            port,
            b"BREW / HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Connection: close\r\n\r\n",
        )
        self.assertEqual(status, 501)
        self.assertIn("default-src 'none'",
                      headers["content-security-policy"])
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["server"], "BookDeskPro")
        self.assertNotIn("Python", body)
        self.assertNotIn("BREW", body)

    def test_content_length_underscore_rejected(self):
        _server, port = self.start()
        status, _, _ = self.raw_request(
            port,
            b"POST /login HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Length: 1_0\r\nConnection: close\r\n\r\n"
            b"token=abcd",
        )
        self.assertEqual(status, 400)

    def test_content_length_duplicate_rejected(self):
        _server, port = self.start()
        status, _, _ = self.raw_request(
            port,
            b"POST /login HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Content-Length: 10\r\nContent-Length: 10\r\n"
            b"Connection: close\r\n\r\n"
            b"token=abcd",
        )
        self.assertEqual(status, 400)

    def test_content_length_signed_forms_rejected(self):
        _server, port = self.start()
        for value in (b"+10", b"-10", b"10.0", b" 1 0"):
            with self.subTest(value=value):
                status, _, _ = self.raw_request(
                    port,
                    b"POST /login HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Content-Type: application/x-www-form-urlencoded\r\n"
                    b"Content-Length: " + value + b"\r\n"
                    b"Connection: close\r\n\r\n"
                    b"token=abcd",
                )
                self.assertEqual(status, 400)


class CookieTests(WebCase):
    def test_cookie_max_age_and_no_secure_by_default(self):
        _server, port = self.start()
        _cookie, _csrf, headers = self.login_page(port)
        set_cookie = headers["set-cookie"]
        self.assertIn(f"Max-Age={web.SESSION_TTL_SECONDS}", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertNotIn("Secure", set_cookie)

    def test_secure_cookies_flag_adds_secure_attribute(self):
        _server, port = self.start(secure_cookies=True)
        cookie, csrf, headers = self.login_page(port)
        self.assertIn("Secure", headers["set-cookie"])
        status, headers, _ = self.request(
            port, "POST", "/login",
            body={"token": TOKEN, "csrf_token": csrf},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 303)
        self.assertIn("Secure", headers["set-cookie"])
        self.assertIn(f"Max-Age={web.SESSION_TTL_SECONDS}",
                      headers["set-cookie"])


# ---------------------------------------------------------------------------
# Finding 10: CLI serve merging, .dockerignore, CI
# ---------------------------------------------------------------------------

class ServeOptionsTests(unittest.TestCase):
    def _run_serve(self, argv):
        captured = {}

        class FakeServer:
            def serve_forever(self):
                captured["served"] = True

            def server_close(self):
                captured["closed"] = True

        def fake_make_server(service, host, port, token, **kwargs):
            captured.update(host=host, port=port, **kwargs)
            return FakeServer()

        args = cli_module.build_parser().parse_args(argv)
        ctx = SimpleNamespace(service=object())
        with mock.patch.dict(
            os.environ, {"BOOKDESK_TOKEN": TOKEN}
        ), mock.patch.object(web, "make_server", fake_make_server), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli_module.cmd_serve(ctx, args)
        self.assertEqual(code, 0)
        self.assertTrue(captured["served"])
        return captured

    def test_allowed_host_merging_keeps_loopback_not_wildcard(self):
        captured = self._run_serve([
            "serve", "--host", "0.0.0.0",
            "--allowed-host", "bookings.example.com",
            "--secure-cookies",
        ])
        hosts = captured["allowed_hosts"]
        for expected in ("localhost", "127.0.0.1", "::1",
                         "bookings.example.com"):
            self.assertIn(expected, hosts)
        self.assertNotIn("0.0.0.0", hosts)
        self.assertTrue(captured["secure_cookies"])

    def test_concrete_bind_host_is_allowed(self):
        captured = self._run_serve(["serve", "--host", "192.0.2.20"])
        self.assertIn("192.0.2.20", captured["allowed_hosts"])
        self.assertIn("::1", captured["allowed_hosts"])
        self.assertFalse(captured["secure_cookies"])

    def test_dockerignore_covers_secrets_and_data(self):
        text = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
        for pattern in ("*.db", ".env", "__pycache__", ".git"):
            self.assertIn(pattern, text)

    def test_ci_checkout_does_not_persist_credentials(self):
        text = (
            REPO_ROOT / ".github" / "workflows" / "ci.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("persist-credentials: false", text)


if __name__ == "__main__":
    unittest.main()
