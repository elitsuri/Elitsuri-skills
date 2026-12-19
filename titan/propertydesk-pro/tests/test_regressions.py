"""Regression tests for the independent-review fix round.

Each test class maps to a review finding (H1, M1-M5, L1-L6 in the
fixer brief): atomic lease activation across connections, lone
surrogates, web slow-loris limits, the documented example token,
CSV payment re-import duplicates, arrears outside the lease term,
huge-integer formatting, keep-alive body poisoning, draft-lease
ending, and the documentation/license items.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from propertydesk import io_csv, web
from propertydesk.domain import Tenant, format_cents, safe_repr, validate_text
from propertydesk.errors import (
    ConflictError,
    PropertyDeskError,
    StateError,
    ValidationError,
)
from propertydesk.reports import lease_report
from propertydesk.services import PropertyService
from propertydesk.store import Store

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "regression-test-token-0123456789"
SURROGATE = "\ud800"
HUGE = 10**5000


def make_service(directory, name="test.db"):
    path = os.path.join(directory, name)
    store = Store(path)
    return path, store, PropertyService(store)


def seed_unit_tenant(service, label="1A"):
    prop = service.create_property(
        "DEMO House", "1 Demo Street", "Demotown", "residential",
        created_on="2026-01-01",
    )
    unit = service.create_unit(
        prop.id, label, bedrooms=2, bathrooms=1, area_sqm=80,
        monthly_rent_cents=120000,
    )
    tenant = service.create_tenant("DEMO Tenant")
    return prop, unit, tenant


class TempDbTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path, self.store, self.service = make_service(self._tmp.name)
        self.addCleanup(self.store.close)


# ---------------------------------------------------------------------------
# H1: atomic check-then-write across connections
# ---------------------------------------------------------------------------

class TestAtomicity(TempDbTestCase):
    def _run_concurrently(self, functions):
        barrier = threading.Barrier(len(functions))
        results = [None] * len(functions)

        def run(index, fn):
            try:
                barrier.wait(timeout=10)
                results[index] = ("ok", fn())
            except BaseException as exc:  # captured, asserted below
                results[index] = ("error", exc)

        threads = [
            threading.Thread(target=run, args=(i, fn))
            for i, fn in enumerate(functions)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(t.is_alive() for t in threads))
        return results

    def test_concurrent_activation_exactly_one_wins(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        tenant2 = self.service.create_tenant("DEMO Tenant Two")
        draft1 = self.service.create_lease(
            unit.id, tenant.id, "2026-01-01", "2026-12-31", 120000,
            activate=False,
        )
        draft2 = self.service.create_lease(
            unit.id, tenant2.id, "2026-06-01", "2027-05-31", 120000,
            activate=False,
        )

        def activate(lease_id):
            # A separate Store (connection) per thread, same file:
            # atomicity must come from BEGIN IMMEDIATE, not a lock
            # shared inside one process object.
            store = Store(self.db_path)
            try:
                return PropertyService(store).activate_lease(lease_id)
            finally:
                store.close()

        results = self._run_concurrently(
            [lambda: activate(draft1.id), lambda: activate(draft2.id)]
        )
        outcomes = sorted(kind for kind, _value in results)
        self.assertEqual(outcomes, ["error", "ok"], results)
        error = next(v for kind, v in results if kind == "error")
        self.assertIsInstance(error, (ConflictError, StateError))
        active = self.store.list_leases(unit_id=unit.id, status="active")
        self.assertEqual(len(active), 1)
        self.assertEqual(self.store.get_unit(unit.id).status, "occupied")

    def test_concurrent_create_lease_exactly_one_wins(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        tenant2 = self.service.create_tenant("DEMO Tenant Two")

        def create(tenant_id):
            store = Store(self.db_path)
            try:
                return PropertyService(store).create_lease(
                    unit.id, tenant_id, "2026-01-01", "2026-12-31",
                    120000,
                )
            finally:
                store.close()

        results = self._run_concurrently(
            [lambda: create(tenant.id), lambda: create(tenant2.id)]
        )
        self.assertEqual(
            sorted(kind for kind, _v in results), ["error", "ok"], results
        )
        self.assertEqual(
            len(self.store.list_leases(unit_id=unit.id, status="active")), 1
        )
        # The loser left no partial lease behind.
        self.assertEqual(len(self.store.list_leases(unit_id=unit.id)), 1)

    def test_concurrent_maintenance_transition_exactly_one_wins(self):
        _prop, unit, _tenant = seed_unit_tenant(self.service)
        request = self.service.report_maintenance(
            unit.id, "DEMO leak", reported_on="2026-02-01"
        )

        def resolve():
            store = Store(self.db_path)
            try:
                return PropertyService(store).resolve_maintenance(
                    request.id, "2026-02-03", cost_cents=1000
                )
            finally:
                store.close()

        results = self._run_concurrently([resolve, resolve])
        self.assertEqual(
            sorted(kind for kind, _v in results), ["error", "ok"], results
        )
        self.assertEqual(
            self.store.get_maintenance(request.id).status, "resolved"
        )

    def test_transaction_rolls_back_and_nests(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():  # nested joins outer
                    self.service.create_property(
                        "DEMO House", "1 Demo Street", "Demotown",
                        "residential", created_on="2026-01-01",
                    )
                raise RuntimeError("boom")
        self.assertEqual(self.store.counts()["properties"], 0)

    def test_seed_demo_failure_leaves_no_partial_data(self):
        original = self.service.record_payment
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 3:
                raise StateError("simulated mid-seed failure")
            return original(*args, **kwargs)

        self.service.record_payment = flaky
        with self.assertRaises(StateError):
            self.service.seed_demo()
        self.assertTrue(
            all(count == 0 for count in self.store.counts().values()),
            self.store.counts(),
        )
        # And a clean retry seeds normally (no duplicates to trip on).
        self.service.record_payment = original
        self.service.seed_demo()
        self.assertEqual(self.store.counts()["properties"], 2)

    def test_csv_create_plus_status_is_atomic(self):
        text = (
            "id,name,email,phone,status\n"
            ",DEMO Archived,,,archived\n"
        )
        with mock.patch.object(
            self.store, "set_tenant_status",
            side_effect=ValidationError("simulated status failure"),
        ):
            result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        # No half-applied tenant left behind; retry cannot duplicate.
        self.assertEqual(self.store.list_tenants(), [])
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 1)
        tenants = self.store.list_tenants()
        self.assertEqual(len(tenants), 1)
        self.assertEqual(tenants[0].status, "archived")


# ---------------------------------------------------------------------------
# M1: lone surrogates
# ---------------------------------------------------------------------------

class TestSurrogates(TempDbTestCase):
    def test_domain_rejects_surrogates(self):
        with self.assertRaises(ValidationError):
            validate_text("bad " + SURROGATE, "name")
        with self.assertRaises(ValidationError):
            Tenant(id=0, name="bad " + SURROGATE, email="", phone="",
                   status="active")
        with self.assertRaises(ValidationError):
            self.service.create_tenant("bad " + SURROGATE)
        with self.assertRaises(ValidationError):
            self.service.create_tenant(
                "DEMO Tenant", email="a" + SURROGATE + "@example.com"
            )
        self.assertEqual(self.store.list_tenants(), [])

    def test_csv_surrogate_row_is_error_not_crash(self):
        text = (
            "id,name,email,phone,status\n"
            f",Bad {SURROGATE} Name,,,active\n"
            ",DEMO Good,,,active\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 2)
        result["errors"][0]["message"].encode("utf-8")  # encodable
        self.assertEqual(
            [t.name for t in self.store.list_tenants()], ["DEMO Good"]
        )

    def test_csv_surrogate_header_message_is_encodable(self):
        with self.assertRaises(ValidationError) as caught:
            io_csv.import_csv(
                self.service, "tenants", f"id,name{SURROGATE}\n"
            )
        str(caught.exception).encode("utf-8")


# ---------------------------------------------------------------------------
# M4: CSV payment re-import duplicates
# ---------------------------------------------------------------------------

class TestCsvPaymentDuplicates(TempDbTestCase):
    def setUp(self):
        super().setUp()
        _prop, unit, tenant = seed_unit_tenant(self.service)
        self.lease = self.service.create_lease(
            unit.id, tenant.id, "2026-01-01", "2026-12-31", 120000
        )
        self.header = (
            "id,lease_id,amount_cents,paid_on,period,method,reference\n"
        )

    def test_reimport_same_file_does_not_double_money(self):
        text = self.header + (
            f",{self.lease.id},120000,2026-01-01,2026-01,bank,rent\n"
        )
        first = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(first, {"imported": 1, "errors": []})
        second = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(len(second["errors"]), 1)
        self.assertIn("duplicate", second["errors"][0]["message"])
        self.assertEqual(len(self.store.list_payments()), 1)
        balance = self.service.lease_balance(self.lease.id, "2026-01-31")
        self.assertEqual(balance["paid_cents"], 120000)

    def test_duplicate_within_one_file_and_default_period(self):
        row = f",{self.lease.id},120000,2026-01-01,,bank,rent\n"
        result = io_csv.import_csv(
            self.service, "payments", self.header + row + row
        )
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_distinct_reference_still_imports(self):
        text = self.header + (
            f",{self.lease.id},120000,2026-01-01,2026-01,bank,rent\n"
            f",{self.lease.id},120000,2026-01-01,2026-01,bank,rent-2\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result, {"imported": 2, "errors": []})

    def test_export_reimport_into_same_db_is_all_duplicates(self):
        self.service.record_payment(
            self.lease.id, 120000, "2026-01-01", reference="rent"
        )
        exported = io_csv.export_csv(self.store, "payments")
        result = io_csv.import_csv(self.service, "payments", exported)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(len(self.store.list_payments()), 1)


# ---------------------------------------------------------------------------
# M5: schedule clamped into the term; full-month charging
# ---------------------------------------------------------------------------

class TestScheduleClamping(TempDbTestCase):
    def test_due_dates_clamped_into_term(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        lease = self.service.create_lease(
            unit.id, tenant.id, "2026-01-20", "2026-03-10", 120000,
            rent_due_day=1,
        )
        rows = self.service.rent_schedule(lease.id)
        self.assertEqual(
            [row["due_on"] for row in rows],
            ["2026-01-20", "2026-02-01", "2026-03-01"],
        )
        self.assertTrue(all(r["amount_cents"] == 120000 for r in rows))
        # Nothing due before the lease starts; full month on day one.
        self.assertEqual(
            self.service.lease_balance(lease.id, "2026-01-19")
            ["expected_cents"],
            0,
        )
        self.assertEqual(
            self.service.lease_balance(lease.id, "2026-01-20")
            ["arrears_cents"],
            120000,
        )
        self.assertEqual(self.service.arrears("2026-01-19"), [])

    def test_last_charge_not_due_after_end(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        lease = self.service.create_lease(
            unit.id, tenant.id, "2026-01-01", "2026-03-10", 120000,
            rent_due_day=28,
        )
        rows = self.service.rent_schedule(lease.id)
        self.assertEqual(rows[-1]["due_on"], "2026-03-10")
        self.assertTrue(
            all("2026-01-01" <= r["due_on"] <= "2026-03-10" for r in rows)
        )

    def test_ended_lease_accrues_to_contractual_end(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        lease = self.service.create_lease(
            unit.id, tenant.id, "2026-01-01", "2026-06-30", 120000
        )
        self.service.end_lease(lease.id)
        balance = self.service.lease_balance(lease.id, "2026-12-31")
        self.assertEqual(balance["expected_cents"], 6 * 120000)
        self.assertEqual(balance["arrears_cents"], 6 * 120000)

    def test_demo_arrears_unchanged(self):
        self.service.seed_demo()
        rows = self.service.arrears("2026-04-15")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["arrears_cents"], 120000)
        self.assertEqual(
            self.service.dashboard("2026-04-15")["arrears_total_cents"],
            120000,
        )


# ---------------------------------------------------------------------------
# L1: huge integers
# ---------------------------------------------------------------------------

class TestHugeInts(TempDbTestCase):
    def test_format_cents_bound(self):
        self.assertEqual(format_cents(10**18), "10000000000000000.00")
        with self.assertRaises(ValidationError):
            format_cents(HUGE)
        with self.assertRaises(ValidationError):
            format_cents(-HUGE)

    def test_services_and_reports_reject_huge_ints_cleanly(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        with self.assertRaises(ValidationError):
            self.service.create_lease(
                unit.id, tenant.id, "2026-01-01", "2026-12-31", HUGE
            )
        with self.assertRaises(ValidationError):
            self.service.activate_lease(HUGE)
        with self.assertRaises(ValidationError):
            self.service.expiring_leases("2026-01-01", within_days=HUGE)
        with self.assertRaises(ValidationError):
            lease_report(self.service, HUGE, "2026-01-01")
        self.assertIn("bits", safe_repr(HUGE))
        # The web display helper must not leak ValueError either.
        self.assertIsInstance(web._format_cents(HUGE), str)


# ---------------------------------------------------------------------------
# L3: ending a draft must not free a unit
# ---------------------------------------------------------------------------

class TestDraftEndKeepsUnit(TempDbTestCase):
    def test_ending_draft_does_not_free_occupied_unit(self):
        _prop, unit, tenant = seed_unit_tenant(self.service)
        active = self.service.create_lease(
            unit.id, tenant.id, "2026-01-01", "2026-12-31", 120000
        )
        tenant2 = self.service.create_tenant("DEMO Tenant Two")
        draft = self.service.create_lease(
            unit.id, tenant2.id, "2027-01-01", "2027-12-31", 120000,
            activate=False,
        )
        self.service.end_lease(draft.id)
        self.assertEqual(self.store.get_unit(unit.id).status, "occupied")
        self.assertEqual(self.service.vacancy()["occupied_units"], 1)
        # Ending the active lease still frees it.
        self.service.end_lease(active.id)
        self.assertEqual(self.store.get_unit(unit.id).status, "vacant")


# ---------------------------------------------------------------------------
# Web: M1 surrogates, M2 slow-loris, L2 keep-alive, H1 status atomicity
# ---------------------------------------------------------------------------

class WebRegressionTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "web.db")
        self.server = web.make_server(
            self.db_path, "127.0.0.1", 0, token=TOKEN
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01}, daemon=True,
        )
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=10)

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            payload = raw
            hdrs = dict(headers or {})
            if body is not None:
                payload = json.dumps(body)
                hdrs.setdefault("Content-Type", "application/json")
            conn.request(method, path, body=payload, headers=hdrs)
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def assert_security_headers(self, headers):
        lowered = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(
            lowered.get("content-security-policy"), "default-src 'self'"
        )
        self.assertEqual(lowered.get("x-content-type-options"), "nosniff")
        self.assertEqual(lowered.get("x-frame-options"), "DENY")
        self.assertEqual(lowered.get("referrer-policy"), "no-referrer")
        self.assertEqual(lowered.get("cache-control"), "no-store")

    # M1 -----------------------------------------------------------------
    def test_surrogate_json_is_400_not_500(self):
        raw = b'{"name": "bad \\ud800 name"}'
        status, headers, _data = self.request(
            "POST", "/api/tenants", raw=raw,
            headers={**self.bearer(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assert_security_headers(headers)
        status, _h, data = self.request(
            "GET", "/api/tenants", headers=self.bearer()
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["tenants"], [])

    def test_surrogate_login_token_and_field_name_are_400(self):
        for path, raw in (
            ("/login", b'{"token": "\\ud800"}'),
            ("/api/tenants", b'{"\\ud800": 1}'),
        ):
            status, _h, _d = self.request(
                "POST", path, raw=raw,
                headers={**self.bearer(),
                         "Content-Type": "application/json"},
            )
            self.assertEqual(status, 400, path)

    # H1 (web create-then-status) ---------------------------------------
    def test_invalid_status_creates_nothing_and_retry_is_clean(self):
        body = {
            "name": "DEMO House", "address": "1 Demo Street",
            "city": "Demotown", "kind": "residential",
            "status": "bogus",
        }
        status, _h, _d = self.request(
            "POST", "/api/properties", body=body, headers=self.bearer()
        )
        self.assertEqual(status, 400)
        body["status"] = "archived"
        status, _h, data = self.request(
            "POST", "/api/properties", body=body, headers=self.bearer()
        )
        self.assertEqual(status, 201, data)
        self.assertEqual(json.loads(data)["status"], "archived")
        status, _h, data = self.request(
            "GET", "/api/properties", headers=self.bearer()
        )
        self.assertEqual(len(json.loads(data)["properties"]), 1)

    # L2 -----------------------------------------------------------------
    def test_unconsumed_body_closes_connection_not_poison(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        # No auth: the server answers 401 without reading the body.
        conn.request(
            "POST", "/api/tenants", body='{"name": "DEMO Tenant"}',
            headers={"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 401)
        self.assert_security_headers(dict(response.getheaders()))
        self.assertEqual(
            (response.getheader("Connection") or "").lower(), "close"
        )
        # The same client object must get a clean, correct answer
        # next (http.client reopens after Connection: close); the
        # unread body must not be parsed as this request.
        conn.request("GET", "/api/tenants", headers=self.bearer())
        response = conn.getresponse()
        data = response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(data)["tenants"], [])

    def test_get_with_body_closes_and_next_request_is_clean(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request(
            "GET", "/api/tenants", body="x" * 64, headers=self.bearer()
        )
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(
            (response.getheader("Connection") or "").lower(), "close"
        )
        conn.request("GET", "/api/properties", headers=self.bearer())
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 200)

    def test_framework_errors_have_security_headers(self):
        status, headers, _d = self.request(
            "TRACE", "/api/tenants", body={"x": 1}, headers=self.bearer()
        )
        self.assertEqual(status, 501)
        self.assert_security_headers(headers)
        self.assertEqual(headers.get("Connection"), "close")
        # Malformed request line.
        with socket.create_connection(
            ("127.0.0.1", self.port), timeout=10
        ) as sock:
            sock.sendall(b"GARBAGE\r\n\r\n")
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        raw = b"".join(chunks).decode("latin-1")
        self.assertIn(" 400 ", raw.splitlines()[0])
        self.assertIn("Content-Security-Policy: default-src 'self'", raw)
        self.assertIn("X-Content-Type-Options: nosniff", raw)

    def test_expect_100_continue_has_security_headers(self):
        body = b'{"name": "DEMO Tenant"}'
        with socket.create_connection(
            ("127.0.0.1", self.port), timeout=10
        ) as sock:
            sock.sendall(
                b"POST /api/tenants HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Content-Type: application/json\r\n"
                b"Expect: 100-continue\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                b"Connection: close\r\n\r\n"
            )
            interim = b""
            while b"\r\n\r\n" not in interim:
                chunk = sock.recv(4096)
                self.assertTrue(chunk)
                interim += chunk
            self.assertIn(b"100 Continue", interim)
            self.assertIn(b"Content-Security-Policy:", interim)
            sock.sendall(body)
            rest = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                rest += chunk
        self.assertIn(b"201", rest.splitlines()[0])

    # M2 -----------------------------------------------------------------
    def test_handler_timeout_is_configured(self):
        self.assertGreater(web.HANDLER_TIMEOUT_SECONDS, 0)
        self.assertEqual(web._Handler.timeout, web.HANDLER_TIMEOUT_SECONDS)
        self.assertGreater(web.MAX_CONNECTIONS, 0)

    def test_slow_client_is_timed_out(self):
        original = web._Handler.timeout
        web._Handler.timeout = 0.3
        self.addCleanup(setattr, web._Handler, "timeout", original)
        with socket.create_connection(
            ("127.0.0.1", self.port), timeout=10
        ) as sock:
            # Partial request, then silence: the server must close.
            sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            sock.settimeout(10)
            started = time.monotonic()
            received = sock.recv(4096)
            elapsed = time.monotonic() - started
        self.assertEqual(received, b"")
        self.assertLess(elapsed, 5)

    def test_connection_cap_returns_503(self):
        with mock.patch.object(web, "MAX_CONNECTIONS", 2):
            server = web.make_server(
                os.path.join(self._tmp.name, "cap.db"),
                "127.0.0.1", 0, token=TOKEN,
            )
        port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.01}, daemon=True,
        )
        thread.start()
        holders = []
        try:
            for _ in range(2):
                sock = socket.create_connection(("127.0.0.1", port),
                                                timeout=10)
                sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n")
                holders.append(sock)
            # Wait until both slots are actually taken.
            deadline = time.monotonic() + 10
            while server._connection_slots._value > 0:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request("GET", "/api/tenants", headers=self.bearer())
                response = conn.getresponse()
                response.read()
                self.assertEqual(response.status, 503)
                self.assert_security_headers(dict(response.getheaders()))
            finally:
                conn.close()
        finally:
            for sock in holders:
                sock.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)


# ---------------------------------------------------------------------------
# M3 / L4 / L5 / L6: documentation and license
# ---------------------------------------------------------------------------

class TestDocsAndLicense(unittest.TestCase):
    def read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_no_valid_example_token_in_docs(self):
        for rel in ("README.md", "docs/USER_GUIDE.md", "Makefile",
                    "Dockerfile"):
            text = self.read(rel)
            values = re.findall(r"PROPERTYDESK_TOKEN=(\S+)", text)
            self.assertTrue(values, rel)
            for value in values:
                with self.assertRaises(
                    ValueError, msg=f"{rel} publishes a valid token"
                ):
                    web.validate_token(value.strip("'\""))
        for rel in ("README.md", "docs/USER_GUIDE.md"):
            self.assertIn("secrets.token_urlsafe", self.read(rel), rel)

    def test_license_file(self):
        text = self.read("LICENSE")
        self.assertIn("MIT License", text)
        self.assertIn("PropertyDesk Pro contributors", text)

    def test_reverse_proxy_and_backup_docs(self):
        for rel in ("docs/SECURITY.md", "docs/USER_GUIDE.md"):
            text = self.read(rel)
            self.assertIn("PROPERTYDESK_ALLOW_ANY_HOST=1", text, rel)
            self.assertIn("PROPERTYDESK_COOKIE_SECURE=1", text, rel)
        guide = self.read("docs/USER_GUIDE.md")
        self.assertIn(".db-wal", guide)
        self.assertIn("stop the web server", guide.lower())
        self.assertIn(".db-wal", self.read("docs/SECURITY.md"))

    def test_reimport_and_arrears_docs(self):
        for rel in ("README.md", "docs/USER_GUIDE.md"):
            text = " ".join(self.read(rel).split()).lower()
            self.assertIn("re-import", text, rel)
            self.assertIn("duplicate", text, rel)
            self.assertIn("not prorated", text, rel)
            self.assertIn("clamped into the lease term", text, rel)
        spec = self.read("docs/SPEC.md")
        self.assertIn("clamped into the lease term", spec)
        self.assertIn("accrue", spec)

    def test_scale_note_and_meeting_accuracy(self):
        self.assertIn("Scale note", self.read("README.md"))
        meeting = self.read("docs/MEETING.md")
        self.assertIn("QA pass (completed)", meeting)
        self.assertIn("Independent review (completed)", meeting)
        self.assertIn("NO-GO", meeting)
        self.assertIn("Fix round (completed after the review)", meeting)
        self.assertIn("358 tests", meeting)


if __name__ == "__main__":
    unittest.main()
