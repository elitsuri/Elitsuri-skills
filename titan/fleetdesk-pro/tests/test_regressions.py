"""Regression tests for the QA / independent-review findings.

Each test names the finding it pins down: CSV history restore,
non-loopback serve fail-closed, login throttling, derived session
cookies, plan_due near year 2100, CLI traceback handling, expired
licence assignment, backdated fuel efficiency, token charset,
0600 export/database files, Markdown autolink/entity escaping,
Server-header leak, huge-int validation, and the CLI dashboard
money labels.  All data is fictional.
"""

import http.client
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from fleetdesk import io_csv, web
from fleetdesk.cli import main
from fleetdesk.domain import Vehicle, add_days, format_cents, format_litres
from fleetdesk.errors import StateError, ValidationError
from fleetdesk.reports import escape_md
from fleetdesk.services import FleetDeskService
from fleetdesk.store import Store

TOKEN = "regression-token-0123456789"


def make_service():
    store = Store(":memory:")
    return store, FleetDeskService(store)


def add_vehicle(service, plate="DEMO-101", **overrides):
    fields = {
        "plate": plate, "make": "DemoMake", "model": "Van",
        "year": 2022, "fuel_type": "diesel", "odometer_km": 0,
    }
    fields.update(overrides)
    return service.create_vehicle(**fields)


class CliCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "fleet.db")

    def run_cli(self, *args, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err), \
                mock.patch.dict(os.environ, env or {}, clear=True):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# Finding 1: CSV restore loses history
# ---------------------------------------------------------------------------

class CsvRestoreTests(unittest.TestCase):
    def test_export_fresh_import_reproduces_history_exactly(self):
        store, service = make_service()
        store2, service2 = make_service()
        self.addCleanup(store.close)
        self.addCleanup(store2.close)
        vehicle = add_vehicle(service, odometer_km=10000)
        driver = service.create_driver(
            "Demo Driver", licence_expiry="2030-01-01")
        # Assignments, plans and expenses exist in the source but are
        # outside CSV scope and must not appear after restore.
        service.assign(vehicle.id, driver.id, "2026-01-01",
                       odometer_start_km=10000)
        service.create_plan(vehicle.id, "Oil change", interval_km=10000,
                            last_done_date="2026-01-01", last_done_km=10000)
        service.record_expense(vehicle.id, "2026-01-02", "insurance", 50000)
        # Interleaved fuel/maintenance history below the final reading.
        service.record_fuel(vehicle.id, "2026-01-05", 10500, 40000, 6000,
                            driver_id=driver.id, full_tank=True,
                            notes="first full")
        service.record_maintenance(vehicle.id, "2026-01-08", 10800,
                                   "Oil change", 15000,
                                   vendor="Demo Garage")
        service.record_fuel(vehicle.id, "2026-01-12", 11200, 10000, 1500)
        service.record_maintenance(vehicle.id, "2026-01-15", 11500,
                                   "Brake pads", 20000)
        service.record_fuel(vehicle.id, "2026-01-20", 12000, 30000, 4500,
                            full_tank=True)
        # Final odometer beyond the last history row (e.g. assignment).
        store.advance_odometer(vehicle.id, 12500)

        exports = {
            "vehicles": io_csv.export_vehicles_csv(store),
            "drivers": io_csv.export_drivers_csv(store),
            "fuel": io_csv.export_fuel_csv(store),
            "maintenance": io_csv.export_maintenance_csv(store),
        }
        results = [
            io_csv.import_vehicles_csv(service2, exports["vehicles"]),
            io_csv.import_drivers_csv(service2, exports["drivers"]),
            io_csv.import_fuel_csv(service2, exports["fuel"]),
            io_csv.import_maintenance_csv(service2, exports["maintenance"]),
        ]
        self.assertEqual(
            results, [{"imported": n, "errors": []} for n in (1, 1, 3, 2)])

        restored = store2.get_vehicle_by_plate("DEMO-101")
        self.assertEqual(restored.odometer_km, 12500)
        self.assertEqual(
            [(f.date, f.odometer_km, f.volume_ml, f.cost_cents,
              f.full_tank, f.notes) for f in store2.list_fuel()],
            [(f.date, f.odometer_km, f.volume_ml, f.cost_cents,
              f.full_tank, f.notes) for f in store.list_fuel()])
        self.assertEqual(
            [(m.date, m.odometer_km, m.kind, m.cost_cents, m.vendor)
             for m in store2.list_maintenance()],
            [(m.date, m.odometer_km, m.kind, m.cost_cents, m.vendor)
             for m in store.list_maintenance()])
        # Totals and efficiency reproduce exactly (expenses excluded:
        # they are not in CSV scope).
        before = service.vehicle_costs(vehicle.id)
        after = service2.vehicle_costs(restored.id)
        self.assertEqual(after["fuel_cents"], before["fuel_cents"])
        self.assertEqual(
            after["maintenance_cents"], before["maintenance_cents"])
        self.assertEqual(after["distance_km"], before["distance_km"])
        eff_before = service.fuel_efficiency(vehicle.id)
        eff_after = service2.fuel_efficiency(restored.id)
        for key in ("fills", "distance_km", "volume_ml", "ml_per_100km",
                    "cost_cents"):
            self.assertEqual(eff_after[key], eff_before[key], key)
        # Out-of-scope records are absent, links are not carried.
        self.assertEqual(store2.list_assignments(), [])
        self.assertEqual(store2.list_plans(), [])
        self.assertEqual(store2.list_expenses(), [])
        self.assertTrue(
            all(f.driver_id is None for f in store2.list_fuel()))
        self.assertTrue(
            all(m.plan_id is None for m in store2.list_maintenance()))

    def test_shuffled_history_rows_import_in_odometer_order(self):
        store, service = make_service()
        self.addCleanup(store.close)
        add_vehicle(service, odometer_km=20000)
        text = (",".join(io_csv.FUEL_HEADER) + "\n"
                "DEMO-101,2026-01-20,20000,30000,4500,true,\n"
                "DEMO-101,2026-01-05,19000,40000,6000,true,\n"
                "DEMO-101,2026-01-12,19500,10000,1500,false,\n")
        result = io_csv.import_fuel_csv(service, text)
        self.assertEqual(result, {"imported": 3, "errors": []})
        self.assertEqual(
            store.get_vehicle_by_plate("DEMO-101").odometer_km, 20000)

    def test_maintenance_after_fuel_below_final_odometer(self):
        store, service = make_service()
        self.addCleanup(store.close)
        add_vehicle(service, odometer_km=20000)
        fuel = (",".join(io_csv.FUEL_HEADER) + "\n"
                "DEMO-101,2026-01-05,19000,40000,6000,true,\n"
                "DEMO-101,2026-01-20,20000,30000,4500,true,\n")
        maintenance = (",".join(io_csv.MAINTENANCE_HEADER) + "\n"
                       "DEMO-101,2026-01-10,19500,Oil change,15000,,\n")
        self.assertEqual(io_csv.import_fuel_csv(service, fuel)["errors"], [])
        result = io_csv.import_maintenance_csv(service, maintenance)
        self.assertEqual(result, {"imported": 1, "errors": []})
        self.assertEqual(
            store.get_vehicle_by_plate("DEMO-101").odometer_km, 20000)

    def test_existing_history_keeps_strict_monotonicity(self):
        store, service = make_service()
        self.addCleanup(store.close)
        vehicle = add_vehicle(service, odometer_km=5000)
        service.record_fuel(vehicle.id, "2026-01-01", 6000, 40000, 6000,
                            full_tank=True)
        text = (",".join(io_csv.FUEL_HEADER) + "\n"
                "DEMO-101,2026-01-02,5500,10000,1500,false,\n"
                "DEMO-101,2026-01-03,7000,10000,1500,false,\n")
        result = io_csv.import_fuel_csv(service, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2])
        self.assertIn("below", result["errors"][0]["error"])
        self.assertEqual(
            store.get_vehicle_by_plate("DEMO-101").odometer_km, 7000)
        self.assertEqual(len(store.list_fuel()), 2)

    def test_failed_rows_still_restore_odometer(self):
        store, service = make_service()
        self.addCleanup(store.close)
        add_vehicle(service, odometer_km=20000)
        # Kind over the 60-char domain limit fails in the service
        # layer after reconciliation lowered the odometer.
        text = (",".join(io_csv.MAINTENANCE_HEADER) + "\n"
                f"DEMO-101,2026-01-05,19000,{'x' * 61},100,,\n"
                "DEMO-101,2026-01-10,19500,Oil change,15000,,\n")
        result = io_csv.import_maintenance_csv(service, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2])
        self.assertEqual(
            store.get_vehicle_by_plate("DEMO-101").odometer_km, 20000)


# ---------------------------------------------------------------------------
# Findings 2, 4, 9: serve fail-closed, port/token validation
# ---------------------------------------------------------------------------

class ServeValidationTests(CliCase):
    def _fake_server(self):
        server = mock.Mock()
        server.server_address = ("127.0.0.1", 8765)
        return server

    def test_non_loopback_without_env_token_fails_closed(self):
        with mock.patch("fleetdesk.web.make_server") as make:
            code, out, err = self.run_cli("serve", "--host", "0.0.0.0")
        self.assertEqual(code, 2)
        self.assertIn("FLEETDESK_TOKEN", err)
        self.assertNotIn("Traceback", err)
        make.assert_not_called()
        self.assertFalse(os.path.exists(self.db))

    def test_non_loopback_hostname_without_token_fails_closed(self):
        with mock.patch("fleetdesk.web.make_server") as make:
            code, out, err = self.run_cli(
                "serve", "--host", "fleet.example.com")
        self.assertEqual(code, 2)
        make.assert_not_called()

    def test_non_loopback_with_env_token_serves(self):
        server = self._fake_server()
        with mock.patch("fleetdesk.web.make_server",
                        return_value=server) as make:
            code, out, err = self.run_cli(
                "serve", "--host", "0.0.0.0",
                env={"FLEETDESK_TOKEN": TOKEN})
        self.assertEqual(code, 0, err)
        self.assertEqual(make.call_args.kwargs["host"], "0.0.0.0")
        self.assertEqual(make.call_args.kwargs["token"], TOKEN)

    def test_loopback_variants_may_generate_token(self):
        for host in ("127.0.0.1", "127.0.0.2", "localhost", "::1"):
            with self.subTest(host=host):
                server = self._fake_server()
                with mock.patch("fleetdesk.web.make_server",
                                return_value=server):
                    code, out, err = self.run_cli("serve", "--host", host)
                self.assertEqual(code, 0, err)
                self.assertIn("Generated access token", err)

    def test_invalid_serve_port_exit_2(self):
        for port in ("0", "65536", "-1"):
            with self.subTest(port=port):
                with mock.patch("fleetdesk.web.make_server") as make:
                    code, out, err = self.run_cli(
                        "serve", "--port", port,
                        env={"FLEETDESK_TOKEN": TOKEN})
                self.assertEqual(code, 2)
                self.assertIn("Error:", err)
                self.assertNotIn("Traceback", err)
                make.assert_not_called()

    def test_invalid_env_token_exit_2(self):
        for token in ("short", "has space in this token",
                      "bad;token-value-123456", "x" * 513):
            with self.subTest(token=token[:12]):
                with mock.patch("fleetdesk.web.make_server") as make:
                    code, out, err = self.run_cli(
                        "serve", env={"FLEETDESK_TOKEN": token})
                self.assertEqual(code, 2)
                self.assertIn("Error:", err)
                self.assertNotIn("Traceback", err)
                make.assert_not_called()

    def test_is_loopback_host(self):
        for host in ("127.0.0.1", "127.1.2.3", "localhost",
                     "LOCALHOST.", "::1", "[::1]"):
            self.assertTrue(web.is_loopback_host(host), host)
        for host in ("0.0.0.0", "::", "192.168.1.10", "example.com",
                     "", None, 123):
            self.assertFalse(web.is_loopback_host(host), repr(host))

    def test_make_server_non_loopback_without_token_raises(self):
        store, service = make_service()
        self.addCleanup(store.close)
        with self.assertRaises(ValueError):
            web.make_server(service, host="0.0.0.0", port=0, token=None)

    def test_token_charset_and_min_length(self):
        self.assertEqual(web.validate_token("Abc-123._~xyz-456789"),
                         "Abc-123._~xyz-456789")
        for bad in ("short", "a" * 15, "has space in this token",
                    "semi;colon-token-1234", "slash/token-1234567",
                    "quote'token-12345678", "", None, 123):
            with self.subTest(bad=repr(bad)[:20]):
                with self.assertRaises(ValueError):
                    web.validate_token(bad)


# ---------------------------------------------------------------------------
# Findings 2 (throttling), 5 (session cookie), 13 (Server header)
# ---------------------------------------------------------------------------

class WebCase(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()
        add_vehicle(self.service, odometer_km=1000)
        self.server = web.make_server(
            self.service, host="127.0.0.1", port=0, token=TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = dict(headers or {})
        payload = raw
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            all_headers.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=payload, headers=all_headers)
            response = conn.getresponse()
            data = response.read()
            response_headers = {}
            for name, value in response.getheaders():
                response_headers.setdefault(name.lower(), value)
            return response.status, response_headers, data
        finally:
            conn.close()

    def login(self, token=TOKEN):
        return self.request("POST", "/login", body={"token": token})


class LoginThrottleTests(WebCase):
    def test_lockout_after_five_failures_blocks_correct_token(self):
        for _ in range(5):
            status, _, _ = self.login("wrong-token-value-0000")
            self.assertEqual(status, 401)
        status, headers, data = self.login()
        self.assertEqual(status, 429)
        self.assertIn("retry-after", headers)
        self.assertGreaterEqual(int(headers["retry-after"]), 1)
        self.assertIn("error", json.loads(data))

    def test_success_resets_failure_counter(self):
        for _ in range(4):
            self.assertEqual(self.login("wrong-token-value-0000")[0], 401)
        self.assertEqual(self.login()[0], 200)
        for _ in range(4):
            self.assertEqual(self.login("wrong-token-value-0000")[0], 401)
        self.assertEqual(self.login()[0], 200)

    def test_throttle_is_bounded_and_lockout_expires(self):
        throttle = web._LoginThrottle(
            max_failures=2, lockout_seconds=60, max_entries=3)
        for i in range(20):
            throttle.record_failure(f"10.0.0.{i}", now=1000.0)
        self.assertLessEqual(len(throttle._entries), 3)
        throttle.record_failure("10.0.0.99", now=1000.0)
        throttle.record_failure("10.0.0.99", now=1000.0)
        self.assertGreater(throttle.retry_after("10.0.0.99", now=1030.0), 0)
        self.assertEqual(throttle.retry_after("10.0.0.99", now=1061.0), 0)
        # After serving the lockout one failure does not re-lock.
        throttle.record_failure("10.0.0.99", now=1061.0)
        self.assertEqual(throttle.retry_after("10.0.0.99", now=1061.0), 0)


class SessionCookieTests(WebCase):
    def _cookie(self):
        status, headers, data = self.login()
        self.assertEqual(status, 200)
        return headers["set-cookie"], json.loads(data)["csrf_token"]

    def test_cookie_is_derived_session_not_master_token(self):
        cookie, csrf = self._cookie()
        self.assertNotIn(TOKEN, cookie)
        self.assertIn("fleetdesk_token=v1.", cookie)
        self.assertIn("Max-Age=43200", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        pair = cookie.split(";")[0]
        status, _, _ = self.request(
            "GET", "/api/dashboard", headers={"Cookie": pair})
        self.assertEqual(status, 200)
        # CSRF still works for the cookie session.
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "DemoMake",
                  "model": "Truck", "year": 2023},
            headers={"Cookie": pair, "X-CSRF-Token": csrf})
        self.assertEqual(status, 201)

    def test_raw_master_token_cookie_rejected_bearer_still_works(self):
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Cookie": f"fleetdesk_token={TOKEN}"})
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)

    def test_expired_and_tampered_sessions_rejected(self):
        expired = web._session_value(TOKEN, int(time.time()) - 10)
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Cookie": f"fleetdesk_token={expired}"})
        self.assertEqual(status, 401)
        cookie, _csrf = self._cookie()
        pair = cookie.split(";")[0]
        value = pair.partition("=")[2]
        tampered = value[:-1] + ("0" if value[-1] != "0" else "1")
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Cookie": f"fleetdesk_token={tampered}"})
        self.assertEqual(status, 401)
        # Extending the expiry breaks the signature.
        parts = value.split(".")
        forged = f"v1.{int(parts[1]) + 999999}.{parts[2]}"
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Cookie": f"fleetdesk_token={forged}"})
        self.assertEqual(status, 401)

    def test_secure_flag_only_when_env_set(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            cookie, _ = self._cookie()
        self.assertNotIn("Secure", cookie)
        with mock.patch.dict(
                os.environ, {"FLEETDESK_COOKIE_SECURE": "1"}, clear=True):
            cookie, _ = self._cookie()
        self.assertIn("; Secure", cookie)

    def test_logout_clears_browser_cookie_only(self):
        cookie, csrf = self._cookie()
        pair = cookie.split(";")[0]
        status, headers, _ = self.request(
            "POST", "/logout",
            raw=urllib.parse.urlencode({"csrf_token": csrf}).encode(),
            headers={"Cookie": pair,
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertIn("Max-Age=0", headers["set-cookie"])
        # Documented limitation: the stateless session value itself
        # remains valid until expiry; logout only clears the cookie.
        status, _, _ = self.request(
            "GET", "/api/dashboard", headers={"Cookie": pair})
        self.assertEqual(status, 200)

    def test_server_header_leaks_no_version(self):
        status, headers, _ = self.request("GET", "/api/dashboard")
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("server", "").strip(), "")
        self.assertNotIn("Python", headers.get("server", ""))


# ---------------------------------------------------------------------------
# Finding 3: plan_due near year 2100
# ---------------------------------------------------------------------------

class PlanDue2100Tests(unittest.TestCase):
    def test_due_date_after_2100_computed_not_crash(self):
        store, service = make_service()
        self.addCleanup(store.close)
        vehicle = add_vehicle(service, year=2100,
                              purchase_date="2100-01-01")
        plan = service.create_plan(
            vehicle.id, "Oil change", interval_days=365,
            last_done_date="2100-06-01")
        result = service.plan_due(
            store.get_plan(plan.id), store.get_vehicle(vehicle.id),
            "2100-06-02")
        self.assertEqual(result["due_date"], "2101-06-01")
        self.assertEqual(result["days_left"], 364)
        self.assertEqual(result["status"], "ok")
        rows = service.due_report("2100-06-02")
        self.assertEqual(rows[0]["due_date"], "2101-06-01")
        dashboard = service.dashboard("2100-06-02")
        self.assertEqual(dashboard["overdue_plans"], 0)

    def test_due_date_just_past_2100(self):
        store, service = make_service()
        self.addCleanup(store.close)
        vehicle = add_vehicle(service, year=2100)
        plan = service.create_plan(
            vehicle.id, "Inspection", interval_days=1,
            last_done_date="2100-12-31")
        result = service.plan_due(
            store.get_plan(plan.id), store.get_vehicle(vehicle.id),
            "2100-12-31")
        self.assertEqual(result["due_date"], "2101-01-01")
        self.assertEqual(result["days_left"], 1)
        self.assertEqual(result["status"], "due_soon")


# ---------------------------------------------------------------------------
# Finding 4: CLI tracebacks
# ---------------------------------------------------------------------------

class CliErrorTests(CliCase):
    def test_import_invalid_utf8_exit_2_no_traceback(self):
        path = os.path.join(self._tmp.name, "bad.csv")
        with open(path, "wb") as handle:
            handle.write(b"plate,make\n\xff\xfe\x00bad\n")
        code, out, err = self.run_cli("import", "vehicles", path)
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)
        self.assertIn("UTF-8", err)
        self.assertNotIn("Traceback", err)

    def test_dashboard_money_labels_not_cents(self):
        self.assertEqual(self.run_cli(
            "vehicle-add", "--plate", "DEMO-101", "--make", "DemoMake",
            "--model", "Van", "--year", "2022")[0], 0)
        self.assertEqual(self.run_cli(
            "fuel-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "100", "--volume-ml", "10000",
            "--cost-cents", "12750")[0], 0)
        code, out, err = self.run_cli("dashboard", "--today", "2026-01-15")
        self.assertEqual(code, 0, err)
        self.assertIn("total_fuel: 127.50", out)
        self.assertIn("total_maintenance: 0.00", out)
        self.assertIn("total_expenses: 0.00", out)
        self.assertNotIn("total_fuel_cents: 127.50", out)


# ---------------------------------------------------------------------------
# Finding 6: expired licence assignment
# ---------------------------------------------------------------------------

class LicenceAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()
        self.addCleanup(self.store.close)
        self.vehicle = add_vehicle(self.service)

    def _driver(self, expiry):
        return self.service.create_driver(
            "Demo Driver", licence_expiry=expiry)

    def test_licence_expired_before_start_rejected(self):
        driver = self._driver("2026-01-01")
        with self.assertRaises(StateError) as ctx:
            self.service.assign(self.vehicle.id, driver.id, "2026-02-01")
        self.assertIn("licence expired", str(ctx.exception))
        self.assertEqual(self.store.list_assignments(), [])

    def test_licence_expiring_before_end_rejected(self):
        driver = self._driver("2026-03-01")
        with self.assertRaises(StateError) as ctx:
            self.service.assign(self.vehicle.id, driver.id, "2026-02-01",
                                end_date="2026-04-01")
        self.assertIn("licence expires", str(ctx.exception))
        self.assertEqual(self.store.list_assignments(), [])

    def test_licence_valid_on_start_and_end_dates_allowed(self):
        driver = self._driver("2026-02-01")
        assignment = self.service.assign(
            self.vehicle.id, driver.id, "2026-02-01",
            end_date="2026-02-01")
        self.assertEqual(assignment.start_date, "2026-02-01")

    def test_no_expiry_and_open_ended_after_start_allowed(self):
        driver = self._driver("")
        self.service.assign(self.vehicle.id, driver.id, "2026-02-01")
        # Open-ended: checked against the start date only, even if
        # the licence expires while the assignment runs (licence
        # alerts watch that case).
        vehicle2 = add_vehicle(self.service, plate="DEMO-202")
        driver2 = self._driver("2026-03-01")
        assignment = self.service.assign(
            vehicle2.id, driver2.id, "2026-02-01")
        self.assertEqual(assignment.end_date, "")


# ---------------------------------------------------------------------------
# Finding 8: fuel efficiency with backdated fills
# ---------------------------------------------------------------------------

class FuelEfficiencyBackdatedTests(unittest.TestCase):
    def test_backdated_full_tanks_no_negative_distance(self):
        store, service = make_service()
        self.addCleanup(store.close)
        vehicle = add_vehicle(service)
        # Recorded in odometer order, but the second fill is
        # backdated before the first: date order would invert the
        # window and give distance -1000.
        service.record_fuel(vehicle.id, "2026-03-01", 10000, 40000, 6000,
                            full_tank=True)
        service.record_fuel(vehicle.id, "2026-01-01", 11000, 35000, 5250,
                            full_tank=True)
        result = service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["distance_km"], 1000)
        self.assertEqual(result["volume_ml"], 35000)
        self.assertEqual(result["ml_per_100km"], 3500)

    def test_zero_distance_ml_per_100km_none(self):
        store, service = make_service()
        self.addCleanup(store.close)
        vehicle = add_vehicle(service)
        service.record_fuel(vehicle.id, "2026-01-01", 10000, 40000, 6000,
                            full_tank=True)
        service.record_fuel(vehicle.id, "2026-01-02", 10000, 5000, 750,
                            full_tank=True)
        result = service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["distance_km"], 0)
        self.assertIsNone(result["ml_per_100km"])


# ---------------------------------------------------------------------------
# Finding 10: 0600 export and database files
# ---------------------------------------------------------------------------

@unittest.skipUnless(os.name == "posix", "POSIX file modes only")
class FilePermissionTests(CliCase):
    def test_export_file_created_0600_and_existing_tightened(self):
        self.assertEqual(self.run_cli(
            "vehicle-add", "--plate", "DEMO-101", "--make", "DemoMake",
            "--model", "Van", "--year", "2022")[0], 0)
        path = os.path.join(self._tmp.name, "vehicles.csv")
        old_umask = os.umask(0o022)
        try:
            code, out, err = self.run_cli("export", "vehicles", path)
        finally:
            os.umask(old_umask)
        self.assertEqual(code, 0, err)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        os.chmod(path, 0o644)
        code, out, err = self.run_cli("export", "vehicles", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_database_precreated_0600_despite_umask(self):
        path = os.path.join(self._tmp.name, "new.db")
        old_umask = os.umask(0o022)
        try:
            store = Store(path)
            try:
                self.assertEqual(
                    stat.S_IMODE(os.stat(path).st_mode), 0o600)
            finally:
                store.close()
        finally:
            os.umask(old_umask)
        # An existing permissive database file is tightened on open.
        os.chmod(path, 0o644)
        store = Store(path)
        try:
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Finding 11: escape_md autolinks and entities
# ---------------------------------------------------------------------------

class EscapeMdTests(unittest.TestCase):
    def test_ampersand_and_entities_inert(self):
        self.assertEqual(escape_md("Fish & Chips"), "Fish \\& Chips")
        self.assertEqual(escape_md("&amp; &copy;"), "\\&amp; \\&copy;")

    def test_bare_url_does_not_autolink(self):
        self.assertEqual(
            escape_md("see https://example.com/x"),
            "see https\\://example.com/x")
        self.assertEqual(
            escape_md("see http://example.com"),
            "see http\\://example.com")

    def test_www_and_email_do_not_autolink(self):
        self.assertEqual(
            escape_md("www.example.com"), "www\\.example.com")
        self.assertEqual(
            escape_md("WWW.example.com"), "WWW\\.example.com")
        self.assertEqual(
            escape_md("driver@example.invalid"),
            "driver\\@example.invalid")


# ---------------------------------------------------------------------------
# Finding 13: huge-int domain helpers
# ---------------------------------------------------------------------------

class HugeIntTests(unittest.TestCase):
    HUGE = 10 ** 5000

    def test_format_helpers_reject_huge_ints_cleanly(self):
        with self.assertRaises(ValidationError):
            format_cents(self.HUGE)
        with self.assertRaises(ValidationError):
            format_litres(self.HUGE)
        with self.assertRaises(ValidationError):
            format_cents(-self.HUGE)

    def test_domain_validation_huge_int_no_raw_value_error(self):
        with self.assertRaises(ValidationError):
            Vehicle(id=None, plate="DEMO-1", make="A", model="B",
                    year=self.HUGE)
        with self.assertRaises(ValidationError):
            add_days("2026-01-01", self.HUGE)
        with self.assertRaises(ValidationError):
            Vehicle(id=self.HUGE, plate="DEMO-1", make="A", model="B",
                    year=2022)

    def test_service_and_store_huge_id_clean(self):
        store, service = make_service()
        self.addCleanup(store.close)
        with self.assertRaises(ValidationError):
            service.fuel_efficiency(self.HUGE)
        with self.assertRaises(ValidationError):
            store.get_vehicle(self.HUGE)
        with self.assertRaises(ValidationError):
            store.advance_odometer(1, self.HUGE)


if __name__ == "__main__":
    unittest.main()
