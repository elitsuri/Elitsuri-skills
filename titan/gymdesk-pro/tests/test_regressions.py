"""Regression tests for the independent-review fix round.

Each test names the finding it pins down:

- M1: huge Content-Length crashed the web handler unauthenticated
  (Python int-parsing digit limit).
- M2: duplicate Content-Length/Host/Authorization headers were
  silently first-wins.
- M3: no-show freed a seat without promoting the waitlist (newcomer
  queue-jump), and cancel-promotion ignored eligibility.
- L1: failed Bearer auth was not throttled like failed logins.
- L2: dashboard/expiring/inactive raised at boundary dates.
- L3: no archive path for existing member/plan/trainer.
- L5: trainer overlap ignored spill-over across midnight.
- L9: member_report ignored as_of for balances/check-ins.
- QA low: revenue CLI printed a Python dict repr for by_period.

All data is fictional.  Web tests use loopback ephemeral ports only.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import socket
import tempfile
import threading
import unittest

from gymdesk import reports, web
from gymdesk.cli import main as cli_main
from gymdesk.errors import ConflictError, NotFoundError, StateError
from gymdesk.services import GymService
from gymdesk.store import Store

TOKEN = "test-token-0123456789abcdef"


# ---------------------------------------------------------------------------
# Web regressions (M1, M2, L1)
# ---------------------------------------------------------------------------

class WebRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "gym.db")
        self.server = web.make_server(
            self.db_path, "127.0.0.1", 0, token=TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def raw(self, request: bytes) -> bytes:
        """Send raw bytes; read until the server closes."""
        with socket.create_connection(
                ("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(request)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=10)
        payload = None
        hdrs = dict(headers or {})
        if body is not None:
            payload = json.dumps(body)
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        response = conn.getresponse()
        data = response.read()
        response_headers = {
            k.lower(): v for k, v in response.getheaders()}
        conn.close()
        return response.status, response_headers, data

    def assert_server_alive(self) -> None:
        status, _h, _d = self.request(
            "GET", "/api/members",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)

    def assert_clean_rejection(self, response: bytes, status: bytes):
        head = response.split(b"\r\n\r\n")[0].lower()
        self.assertIn(status, head.split(b"\r\n")[0])
        self.assertIn(b"content-security-policy: default-src 'self'",
                      head)
        self.assertIn(b"x-content-type-options: nosniff", head)
        self.assertIn(b"x-frame-options: deny", head)
        self.assertIn(b"connection: close", head)

    # -- M1 ----------------------------------------------------------

    def test_m1_huge_content_length_unauthenticated_400(self) -> None:
        # 5000 digits: past Python's 4300-digit int-parsing limit.
        # Before the fix this crashed the handler thread (no
        # response at all) even without authentication.
        response = self.raw(
            b"POST /api/trainers HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + b"9" * 5000 + b"\r\n"
            b"\r\n")
        self.assert_clean_rejection(response, b"400")
        self.assertIn(b"invalid Content-Length", response)
        self.assert_server_alive()

    def test_m1_huge_content_length_authenticated_400(self) -> None:
        response = self.raw(
            b"POST /api/trainers HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + b"1" * 5000 + b"\r\n"
            b"\r\n")
        self.assert_clean_rejection(response, b"400")
        self.assertIn(b"invalid Content-Length", response)
        self.assert_server_alive()

    def test_m1_huge_zero_content_length_400(self) -> None:
        # Over-long even though numerically zero: digit count is
        # bounded before conversion, so this is malformed, not a
        # keep-alive hang or a crash in the unconsumed-body check.
        response = self.raw(
            b"GET /api/members HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Content-Length: " + b"0" * 5000 + b"\r\n"
            b"\r\n")
        self.assert_clean_rejection(response, b"400")
        self.assert_server_alive()

    def test_m1_expect_100_with_huge_length_gets_400_not_100(self):
        response = self.raw(
            b"POST /api/trainers HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Content-Type: application/json\r\n"
            b"Expect: 100-continue\r\n"
            b"Content-Length: " + b"9" * 5000 + b"\r\n"
            b"\r\n")
        self.assertNotIn(b"100", response.split(b"\r\n")[0])
        self.assert_clean_rejection(response, b"400")
        self.assert_server_alive()

    def test_m1_digit_bound_boundary(self) -> None:
        # 19 digits: over the bound -> invalid.  18 digits: parsed,
        # then rejected by the 1 MiB body bound instead.
        response = self.raw(
            b"POST /api/trainers HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + b"9" * 19 + b"\r\n\r\n")
        self.assert_clean_rejection(response, b"400")
        self.assertIn(b"invalid Content-Length", response)
        response = self.raw(
            b"POST /api/trainers HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + b"9" * 18 + b"\r\n\r\n")
        self.assert_clean_rejection(response, b"400")
        self.assertIn(b"exceeds", response)
        self.assert_server_alive()

    # -- M2 ----------------------------------------------------------

    def test_m2_duplicate_content_length_rejected(self) -> None:
        body = b'{"name": "DEMO Trainer"}'
        for lengths in ((len(body), len(body)), (0, len(body)),
                        (len(body), 0)):
            with self.subTest(lengths=lengths):
                response = self.raw(
                    b"POST /api/trainers HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: "
                    + str(lengths[0]).encode() + b"\r\n"
                    b"Content-Length: "
                    + str(lengths[1]).encode() + b"\r\n"
                    b"\r\n" + body)
                self.assert_clean_rejection(response, b"400")
                self.assertIn(b"duplicate Content-Length", response)
        self.assert_server_alive()

    def test_m2_duplicate_host_rejected_403(self) -> None:
        response = self.raw(
            b"GET /api/members HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Host: evil.example\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"\r\n")
        self.assert_clean_rejection(response, b"403")
        self.assertIn(b"duplicate Host", response)
        self.assert_server_alive()

    def test_m2_duplicate_authorization_rejected(self) -> None:
        # Even when one (or both) copies carry the correct token.
        for second in (TOKEN, "wrong-token-0123456789"):
            with self.subTest(second=second):
                response = self.raw(
                    b"GET /api/members HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                    b"Authorization: Bearer " + second.encode()
                    + b"\r\n\r\n")
                self.assert_clean_rejection(response, b"400")
                self.assertIn(b"duplicate Authorization", response)
        self.assert_server_alive()

    def test_m2_duplicate_headers_case_insensitive(self) -> None:
        response = self.raw(
            b"GET /api/members HTTP/1.1\r\n"
            b"host: 127.0.0.1\r\n"
            b"HOST: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"\r\n")
        self.assert_clean_rejection(response, b"403")
        self.assert_server_alive()

    # -- L1 ----------------------------------------------------------

    def test_l1_failed_bearer_throttled_like_login(self) -> None:
        wrong = {"Authorization": "Bearer wrong-token-0123456789"}
        right = {"Authorization": f"Bearer {TOKEN}"}
        # Log in first: the cookie must stay usable while the
        # Bearer table is locked (separate tables).
        status, headers, _d = self.request(
            "POST", "/login", body={"token": TOKEN}, headers={})
        self.assertEqual(status, 200)
        cookie = headers["set-cookie"].split(";")[0]

        # A success resets the failure counter.
        for _ in range(4):
            status, _h, _d = self.request(
                "GET", "/api/members", headers=wrong)
            self.assertEqual(status, 401)
        status, _h, _d = self.request(
            "GET", "/api/members", headers=right)
        self.assertEqual(status, 200)
        for _ in range(4):
            status, _h, _d = self.request(
                "GET", "/api/members", headers=wrong)
            self.assertEqual(status, 401)
        status, _h, _d = self.request(
            "GET", "/api/members", headers=right)
        self.assertEqual(status, 200)

        # Five failures lock the IP: even the correct token is 429.
        for _ in range(5):
            status, _h, _d = self.request(
                "GET", "/api/members", headers=wrong)
            self.assertEqual(status, 401)
        status, headers, data = self.request(
            "GET", "/api/members", headers=right)
        self.assertEqual(status, 429)
        self.assertIn("retry-after", headers)
        self.assertIn(b"error", data)
        # Cookie auth is a separate surface and still works.
        status, _h, _d = self.request(
            "GET", "/api/members", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        # And login (its own table) still accepts the token.
        status, _h, _d = self.request(
            "POST", "/login", body={"token": TOKEN}, headers={})
        self.assertEqual(status, 200)


# ---------------------------------------------------------------------------
# Service regressions (M3, L2, L3, L5, L9)
# ---------------------------------------------------------------------------

class ServiceRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "gym.db")
        self.store = Store(self.db_path)
        self.store.init_schema()
        self.addCleanup(self.store.close)
        self.svc = GymService(self.store)
        self._seq = 0

    def subscribed_member(self, start_on="2026-06-01",
                          duration_days=30):
        self._seq += 1
        member = self.svc.create_member(
            f"Member {self._seq}", joined_on="2026-01-05")
        plan = self.svc.create_plan(
            f"Plan {self._seq}", duration_days=duration_days,
            price_cents=19900)
        sub = self.svc.create_subscription(member.id, plan.id, start_on)
        return member, plan, sub

    def session(self, capacity=1, session_on="2026-06-16",
                start_time="07:00", duration_min=60, trainer=None):
        self._seq += 1
        if trainer is None:
            trainer = self.svc.create_trainer(f"Trainer {self._seq}")
        return self.svc.create_session(
            trainer.id, f"Class {self._seq}", session_on, start_time,
            duration_min=duration_min, capacity=capacity)

    def full_session_with_waitlist(self, waitlist_count=2):
        """Capacity-1 session: 1 booked + N waitlisted, all eligible."""
        session = self.session(capacity=1)
        booked_member, _, _ = self.subscribed_member()
        booked = self.svc.book_class(session.id, booked_member.id)
        waitlisted = []
        for _ in range(waitlist_count):
            member, _plan, sub = self.subscribed_member()
            booking = self.svc.book_class(session.id, member.id)
            self.assertEqual(booking.status, "waitlisted")
            waitlisted.append((member, sub, booking))
        return session, booked, waitlisted

    # -- M3 ----------------------------------------------------------

    def test_m3_no_show_promotes_eligible_waitlist(self) -> None:
        _session, booked, waitlisted = \
            self.full_session_with_waitlist(2)
        first, second = waitlisted[0][2], waitlisted[1][2]
        updated = self.svc.mark_attendance(booked.id, attended=False)
        self.assertEqual(updated.status, "no_show")
        self.assertEqual(
            self.store.get_booking(first.id).status, "booked")
        self.assertEqual(
            self.store.get_booking(second.id).status, "waitlisted")

    def test_m3_cancel_skips_ineligible_waitlist(self) -> None:
        invalidators = {
            "archived member": lambda m, s: self.svc.archive_member(m.id),
            "frozen subscription":
                lambda m, s: self.svc.freeze_subscription(s.id, 5),
            "cancelled subscription":
                lambda m, s: self.svc.cancel_subscription(s.id),
            # Expire only this member's subscription (the bulk
            # expire_subscriptions would expire everyone's).
            "expired subscription":
                lambda m, s: self.store.update_subscription(
                    s.id, status="expired"),
        }
        for label, invalidate in invalidators.items():
            with self.subTest(label=label):
                _session, booked, waitlisted = \
                    self.full_session_with_waitlist(2)
                bad_member, bad_sub, bad_booking = waitlisted[0]
                good_booking = waitlisted[1][2]
                invalidate(bad_member, bad_sub)
                self.svc.cancel_booking(booked.id)
                # Skipped, not cancelled; next eligible promoted.
                self.assertEqual(
                    self.store.get_booking(bad_booking.id).status,
                    "waitlisted")
                self.assertEqual(
                    self.store.get_booking(good_booking.id).status,
                    "booked")

    def test_m3_no_show_skips_ineligible_waitlist(self) -> None:
        _session, booked, waitlisted = \
            self.full_session_with_waitlist(2)
        bad_member, _sub, bad_booking = waitlisted[0]
        good_booking = waitlisted[1][2]
        self.svc.archive_member(bad_member.id)
        self.svc.mark_attendance(booked.id, attended=False)
        self.assertEqual(
            self.store.get_booking(bad_booking.id).status, "waitlisted")
        self.assertEqual(
            self.store.get_booking(good_booking.id).status, "booked")

    def test_m3_newcomer_cannot_queue_jump_eligible_waitlist(self):
        # Legacy state: a free seat plus an eligible waitlisted
        # booking (seat freed by a direct store write, bypassing
        # promotion).  The newcomer must not take the seat.
        session = self.session(capacity=2)
        m1, _, _ = self.subscribed_member()
        m2, _, _ = self.subscribed_member()
        m3, _, _ = self.subscribed_member()
        newcomer, _, _ = self.subscribed_member()
        self.svc.book_class(session.id, m1.id)
        b2 = self.svc.book_class(session.id, m2.id)
        waiting = self.svc.book_class(session.id, m3.id)
        self.assertEqual(waiting.status, "waitlisted")
        self.store.set_booking_status(b2.id, "cancelled")
        result = self.svc.book_class(session.id, newcomer.id)
        self.assertEqual(
            self.store.get_booking(waiting.id).status, "booked")
        self.assertEqual(result.status, "waitlisted")

    def test_m3_newcomer_takes_seat_when_waitlist_ineligible(self):
        session = self.session(capacity=1)
        m1, _, _ = self.subscribed_member()
        m2, _, _ = self.subscribed_member()
        newcomer, _, _ = self.subscribed_member()
        b1 = self.svc.book_class(session.id, m1.id)
        waiting = self.svc.book_class(session.id, m2.id)
        self.svc.archive_member(m2.id)  # waitlisted but ineligible
        self.store.set_booking_status(b1.id, "cancelled")
        result = self.svc.book_class(session.id, newcomer.id)
        self.assertEqual(result.status, "booked")
        self.assertEqual(
            self.store.get_booking(waiting.id).status, "waitlisted")

    def test_m3_promotion_fills_multiple_free_seats(self) -> None:
        session = self.session(capacity=2)
        members = [self.subscribed_member()[0] for _ in range(5)]
        bookings = [self.svc.book_class(session.id, m.id)
                    for m in members[:4]]
        # 2 booked, 2 waitlisted; free both seats behind the
        # service's back, then a newcomer triggers promotion.
        self.store.set_booking_status(bookings[0].id, "cancelled")
        self.store.set_booking_status(bookings[1].id, "cancelled")
        result = self.svc.book_class(session.id, members[4].id)
        self.assertEqual(
            self.store.get_booking(bookings[2].id).status, "booked")
        self.assertEqual(
            self.store.get_booking(bookings[3].id).status, "booked")
        self.assertEqual(result.status, "waitlisted")

    # -- L2 ----------------------------------------------------------

    def test_l2_boundary_dates_do_not_raise(self) -> None:
        # Subscription ending exactly on the last supported date.
        self.subscribed_member(start_on="2100-12-02", duration_days=30)
        rows = self.svc.expiring("2100-12-31", within_days=3650)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["end_on"], "2100-12-31")
        dash = self.svc.dashboard("2100-12-31")
        self.assertEqual(dash["as_of"], "2100-12-31")
        inactive = self.svc.inactive_members(
            "2100-12-31", days=3650)
        self.assertEqual(len(inactive), 1)

        # First supported date, long windows in both directions.
        self.subscribed_member(start_on="2000-01-01", duration_days=30)
        dash = self.svc.dashboard("2000-01-01")
        self.assertEqual(dash["as_of"], "2000-01-01")
        rows = self.svc.expiring("2000-01-01", within_days=3650)
        self.assertTrue(any(r["end_on"] == "2000-01-30" for r in rows))
        inactive = self.svc.inactive_members("2000-01-01", days=3650)
        self.assertTrue(
            any(r["end_on"] == "2000-01-30" for r in inactive))

        # Reports over the same boundary dates render cleanly.
        self.assertIn("2100-12-31",
                      reports.dashboard_report(self.svc, "2100-12-31"))
        self.assertIn("2000-01-01",
                      reports.inactive_report(
                          self.svc, "2000-01-01", days=3650))
        self.assertIn("2100-12-31",
                      reports.expiring_report(
                          self.svc, "2100-12-31", within_days=3650))

    # -- L3 ----------------------------------------------------------

    def test_l3_archive_service_methods(self) -> None:
        member, plan, sub = self.subscribed_member()
        trainer = self.svc.create_trainer("Coach")
        self.assertEqual(
            self.svc.archive_member(member.id).status, "archived")
        # Idempotent: archiving again is a safe no-op.
        self.assertEqual(
            self.svc.archive_member(member.id).status, "archived")
        self.assertEqual(
            self.svc.archive_plan(plan.id).status, "archived")
        self.assertEqual(
            self.svc.archive_trainer(trainer.id).status, "archived")
        for archive in (self.svc.archive_member, self.svc.archive_plan,
                        self.svc.archive_trainer):
            with self.assertRaises(NotFoundError):
                archive(9999)
        # Archived rows cannot start anything new.
        session = self.session()
        with self.assertRaises(StateError):
            self.svc.book_class(session.id, member.id)
        with self.assertRaises(StateError):
            self.svc.check_in(member.id, "2026-06-10")
        other, _p, _s = self.subscribed_member()
        with self.assertRaises(StateError):
            self.svc.create_subscription(other.id, plan.id,
                                         "2026-08-01")
        with self.assertRaises(StateError):
            self.svc.create_session(
                trainer.id, "Late", "2026-06-20", "07:00",
                duration_min=60, capacity=5)
        # History is untouched.
        self.assertEqual(
            self.store.get_subscription(sub.id).status, "active")
        self.assertEqual(
            [m.id for m in self.store.list_members(status="archived")],
            [member.id])

    # -- L5 ----------------------------------------------------------

    def test_l5_trainer_overlap_across_midnight(self) -> None:
        trainer = self.svc.create_trainer("Night Owl")
        # 23:30 + 60 min spills to 00:30 on 2026-06-17.
        self.session(trainer=trainer, session_on="2026-06-16",
                     start_time="23:30", duration_min=60)
        with self.assertRaises(ConflictError):
            self.session(trainer=trainer, session_on="2026-06-17",
                         start_time="00:15", duration_min=30)
        # Back-to-back at the spill end is fine.
        self.session(trainer=trainer, session_on="2026-06-17",
                     start_time="00:30", duration_min=30)

        # Reverse creation order: early session first, then the
        # previous evening's spill-over must still conflict.
        trainer2 = self.svc.create_trainer("Early Bird")
        self.session(trainer=trainer2, session_on="2026-06-17",
                     start_time="00:15", duration_min=30)
        with self.assertRaises(ConflictError):
            self.session(trainer=trainer2, session_on="2026-06-16",
                         start_time="23:30", duration_min=60)
        # Ending exactly at midnight does not overlap 00:00.
        trainer3 = self.svc.create_trainer("Midnight")
        self.session(trainer=trainer3, session_on="2026-06-16",
                     start_time="23:00", duration_min=60)
        self.session(trainer=trainer3, session_on="2026-06-17",
                     start_time="00:00", duration_min=30)

    # -- L9 ----------------------------------------------------------

    def test_l9_member_report_as_of_filters(self) -> None:
        member, _plan, sub = self.subscribed_member()
        # Paid after the report date; checked in after it too.
        self.svc.record_payment(sub.id, 19900, "2026-06-20")
        self.svc.check_in(member.id, "2026-06-10")
        self.svc.check_in(member.id, "2026-06-20")

        early = reports.member_report(self.svc, member.id,
                                      "2026-06-15")
        # Balance as of 06-15: nothing paid yet, full arrears.
        self.assertIn("199.00", early)
        self.assertIn("Total check-ins: 1", early)
        self.assertIn("Last check-in: 2026-06-10", early)

        late = reports.member_report(self.svc, member.id,
                                     "2026-06-30")
        self.assertIn("Total check-ins: 2", late)
        self.assertIn("Last check-in: 2026-06-20", late)

        # The service balance honours the same as_of filter, and
        # stays all-time by default.
        self.assertEqual(
            self.svc.subscription_balance(
                sub.id, as_of="2026-06-15")["paid_cents"], 0)
        self.assertEqual(
            self.svc.subscription_balance(sub.id)["paid_cents"], 19900)


# ---------------------------------------------------------------------------
# CLI regressions (L3, revenue formatting)
# ---------------------------------------------------------------------------

class CliRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "gym.db")

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli_main(["--db", self.db_path, *args])
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args) -> str:
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return out

    def test_l3_archive_cli_commands(self) -> None:
        self.ok("member-add", "--name", "Sam Member",
                "--joined-on", "2026-01-01")
        self.ok("plan-add", "--name", "Monthly",
                "--duration-days", "30", "--price-cents", "5000")
        self.ok("trainer-add", "--name", "Alex Coach")
        out = self.ok("member-archive", "--id", "1")
        self.assertIn("status=archived", out)
        out = self.ok("plan-archive", "--id", "1")
        self.assertIn("status=archived", out)
        out = self.ok("trainer-archive", "--id", "1")
        self.assertIn("status=archived", out)
        # Archived rows are visible through the status filters and
        # gone from the active lists.
        self.assertIn("Sam Member",
                      self.ok("member-list", "--status", "archived"))
        self.assertIn("No members.",
                      self.ok("member-list", "--status", "active"))
        self.assertIn("Monthly",
                      self.ok("plan-list", "--status", "archived"))
        self.assertIn("Alex Coach",
                      self.ok("trainer-list", "--status", "archived"))
        # Unknown ids are a clean domain error, exit 1.
        for command in ("member-archive", "plan-archive",
                        "trainer-archive"):
            code, _out, err = self.run_cli(command, "--id", "9999")
            self.assertEqual(code, 1)
            self.assertTrue(err.startswith("error: "), err)

    def test_revenue_cli_key_value_lines_no_dict_repr(self) -> None:
        self.ok("member-add", "--name", "Sam Member",
                "--joined-on", "2026-01-01")
        self.ok("plan-add", "--name", "Monthly",
                "--duration-days", "30", "--price-cents", "5000")
        self.ok("subscription-add", "--member-id", "1",
                "--plan-id", "1", "--start-on", "2026-01-01")
        self.ok("payment-add", "--subscription-id", "1",
                "--amount-cents", "5000", "--paid-on", "2026-01-10")
        out = self.ok("revenue", "--from", "2026-01", "--to", "2026-02")
        self.assertNotIn("{", out)
        self.assertNotIn("'", out)
        period_lines = [line for line in out.splitlines()
                        if line.startswith("period=")]
        self.assertEqual(len(period_lines), 2)
        self.assertIn("period=2026-01", period_lines[0])
        self.assertIn("collected=50.00", period_lines[0])
        self.assertIn("collected_cents=5000", period_lines[0])
        self.assertIn("payment_count=1", period_lines[0])
        self.assertIn("subscriptions_started=1", period_lines[0])
        self.assertIn("contracted_cents=5000", period_lines[0])
        self.assertIn("period=2026-02", period_lines[1])
        self.assertIn("collected_cents=0", period_lines[1])


if __name__ == "__main__":
    unittest.main()
