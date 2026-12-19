"""Tests for fleetdesk.io_csv and fleetdesk.web.

CSV tests run against the real Store/FleetDeskService so import is
proven to go through the service layer (uniqueness, monotonic
odometer).  Web tests make real HTTP requests against a server bound
to an ephemeral port.  All data is fictional.
"""

import csv
import http.client
import io
import json
import os
import threading
import unittest
import urllib.parse
from unittest import mock

from fleetdesk import io_csv, web
from fleetdesk.errors import ValidationError
from fleetdesk.services import FleetDeskService
from fleetdesk.store import Store

TOKEN = "test-token-0123456789abcdef"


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


def parse_csv(text):
    return list(csv.reader(io.StringIO(text, newline="")))


# ---------------------------------------------------------------------------
# CSV export headers / shape
# ---------------------------------------------------------------------------

class CsvHeaderTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()

    def tearDown(self):
        self.store.close()

    def test_vehicles_header_exact(self):
        self.assertEqual(
            io_csv.export_vehicles_csv(self.store),
            "plate,make,model,year,fuel_type,status,odometer_km,"
            "purchase_date,purchase_cents,notes\n",
        )

    def test_drivers_header_exact(self):
        self.assertEqual(
            io_csv.export_drivers_csv(self.store),
            "name,licence_number,licence_category,licence_expiry,"
            "email,phone,active,notes\n",
        )

    def test_fuel_header_exact(self):
        self.assertEqual(
            io_csv.export_fuel_csv(self.store),
            "plate,date,odometer_km,volume_ml,cost_cents,full_tank,notes\n",
        )

    def test_maintenance_header_exact(self):
        self.assertEqual(
            io_csv.export_maintenance_csv(self.store),
            "plate,date,odometer_km,kind,cost_cents,vendor,notes\n",
        )

    def test_export_orders_by_id(self):
        add_vehicle(self.service, "DEMO-102")
        add_vehicle(self.service, "DEMO-101")
        rows = parse_csv(io_csv.export_vehicles_csv(self.store))
        self.assertEqual([r[0] for r in rows[1:]], ["DEMO-102", "DEMO-101"])


# ---------------------------------------------------------------------------
# CSV round trips
# ---------------------------------------------------------------------------

class CsvRoundTripTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()
        self.store2, self.service2 = make_service()

    def tearDown(self):
        self.store.close()
        self.store2.close()

    def test_vehicle_round_trip_with_status_and_notes(self):
        vehicle = add_vehicle(
            self.service, odometer_km=12345, purchase_date="2022-03-04",
            purchase_cents=2500000, notes='comma, quote "x"\nsecond line',
        )
        self.store.set_vehicle_status(vehicle.id, "retired")
        text = io_csv.export_vehicles_csv(self.store)
        result = io_csv.import_vehicles_csv(self.service2, text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        got = self.store2.get_vehicle_by_plate("DEMO-101")
        self.assertEqual(got.status, "retired")
        self.assertEqual(got.odometer_km, 12345)
        self.assertEqual(got.purchase_date, "2022-03-04")
        self.assertEqual(got.purchase_cents, 2500000)
        self.assertEqual(got.notes, 'comma, quote "x"\nsecond line')
        self.assertEqual(got.fuel_type, "diesel")

    def test_driver_round_trip_inactive(self):
        driver = self.service.create_driver(
            "Demo Driver", licence_number="LIC-1", licence_category="B",
            licence_expiry="2030-01-01", email="demo@example.com",
            phone="+1 (555) 010-0", notes="fictional",
        )
        self.store.set_driver_active(driver.id, False)
        result = io_csv.import_drivers_csv(
            self.service2, io_csv.export_drivers_csv(self.store))
        self.assertEqual(result, {"imported": 1, "errors": []})
        got = self.store2.list_drivers()[0]
        self.assertFalse(got.active)
        self.assertEqual(got.licence_number, "LIC-1")
        self.assertEqual(got.email, "demo@example.com")
        self.assertEqual(got.notes, "fictional")

    def test_fuel_round_trip_by_plate(self):
        vehicle = add_vehicle(self.service)
        self.service.record_fuel(vehicle.id, "2026-01-01", 1000, 40000,
                                 6000, full_tank=True, notes="first")
        self.service.record_fuel(vehicle.id, "2026-01-10", 1500, 30000,
                                 4500, full_tank=False)
        add_vehicle(self.service2)
        result = io_csv.import_fuel_csv(
            self.service2, io_csv.export_fuel_csv(self.store))
        self.assertEqual(result, {"imported": 2, "errors": []})
        logs = self.store2.list_fuel()
        self.assertEqual(
            [(f.date, f.odometer_km, f.volume_ml, f.cost_cents,
              f.full_tank, f.notes) for f in logs],
            [("2026-01-01", 1000, 40000, 6000, True, "first"),
             ("2026-01-10", 1500, 30000, 4500, False, "")],
        )
        self.assertEqual(
            self.store2.get_vehicle_by_plate("DEMO-101").odometer_km, 1500)

    def test_maintenance_round_trip_by_plate(self):
        vehicle = add_vehicle(self.service)
        self.service.record_maintenance(
            vehicle.id, "2026-02-01", 2000, "oil change", 15000,
            vendor="Demo Garage", notes="filter too")
        add_vehicle(self.service2)
        result = io_csv.import_maintenance_csv(
            self.service2, io_csv.export_maintenance_csv(self.store))
        self.assertEqual(result, {"imported": 1, "errors": []})
        record = self.store2.list_maintenance()[0]
        self.assertEqual(
            (record.date, record.odometer_km, record.kind,
             record.cost_cents, record.vendor, record.notes),
            ("2026-02-01", 2000, "oil change", 15000,
             "Demo Garage", "filter too"),
        )


# ---------------------------------------------------------------------------
# CSV formula-injection guard
# ---------------------------------------------------------------------------

class CsvFormulaGuardTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()
        self.store2, self.service2 = make_service()

    def tearDown(self):
        self.store.close()
        self.store2.close()

    def _round_trip_notes(self, notes):
        add_vehicle(self.service, notes=notes)
        text = io_csv.export_vehicles_csv(self.store)
        result = io_csv.import_vehicles_csv(self.service2, text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        got = self.store2.get_vehicle_by_plate("DEMO-101")
        self.assertEqual(got.notes, notes)
        return parse_csv(text)[1][-1]

    def test_equals_formula_guarded_and_round_trips(self):
        cell = self._round_trip_notes("=2+2")
        self.assertEqual(cell, "'=2+2")

    def test_plus_minus_at_formulas_guarded(self):
        for prefix in ("+", "-", "@"):
            with self.subTest(prefix=prefix):
                store, service = make_service()
                store2, service2 = make_service()
                try:
                    add_vehicle(service, notes=f"{prefix}cmd")
                    text = io_csv.export_vehicles_csv(store)
                    self.assertEqual(parse_csv(text)[1][-1],
                                     f"'{prefix}cmd")
                    io_csv.import_vehicles_csv(service2, text)
                    self.assertEqual(
                        store2.get_vehicle_by_plate("DEMO-101").notes,
                        f"{prefix}cmd")
                finally:
                    store.close()
                    store2.close()

    def test_quoted_formula_round_trips_exactly(self):
        cell = self._round_trip_notes("'=2+2")
        self.assertEqual(cell, "''=2+2")

    def test_double_quoted_formula_round_trips_exactly(self):
        cell = self._round_trip_notes("''=2+2")
        self.assertEqual(cell, "'''=2+2")

    def test_tab_and_cr_start_cells_guarded(self):
        # Stored notes are stripped by the domain layer, so a leading
        # tab/CR cannot survive creation; the guard pair itself must
        # still neutralise and exactly restore such cells.
        for value in ("\t=2+2", "\r=2+2", "\tcmd", "'\tcmd"):
            with self.subTest(value=value):
                guarded = io_csv._guard(value)
                self.assertTrue(guarded.startswith("'"))
                self.assertEqual(io_csv._unguard(guarded), value)

    def test_plain_quote_note_not_stripped(self):
        cell = self._round_trip_notes("'hello")
        self.assertEqual(cell, "'hello")

    def test_plain_note_not_guarded(self):
        cell = self._round_trip_notes("hello = world")
        self.assertEqual(cell, "hello = world")

    def test_driver_name_formula_guarded(self):
        self.service.create_driver("=Demo")
        text = io_csv.export_drivers_csv(self.store)
        self.assertEqual(parse_csv(text)[1][0], "'=Demo")
        result = io_csv.import_drivers_csv(self.service2, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(self.store2.list_drivers()[0].name, "=Demo")


# ---------------------------------------------------------------------------
# CSV import validation / bounds / row errors
# ---------------------------------------------------------------------------

class CsvImportValidationTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()

    def tearDown(self):
        self.store.close()

    def test_bad_header_raises_and_imports_nothing(self):
        with self.assertRaises(ValidationError):
            io_csv.import_vehicles_csv(
                self.service, "plate,make\nDEMO-101,DemoMake\n")
        self.assertEqual(self.store.list_vehicles(), [])

    def test_empty_input_raises(self):
        with self.assertRaises(ValidationError):
            io_csv.import_drivers_csv(self.service, "")

    def test_non_text_input_raises(self):
        with self.assertRaises(ValidationError):
            io_csv.import_fuel_csv(self.service, b"plate,date\n")

    def test_over_5mb_raises(self):
        big = "x" * (io_csv.MAX_IMPORT_BYTES + 1)
        with self.assertRaises(ValidationError):
            io_csv.import_drivers_csv(self.service, big)

    def test_over_10000_rows_raises_and_imports_nothing(self):
        header = ",".join(io_csv.DRIVER_HEADER)
        rows = [f"Driver {i},,,,,,true," for i in range(10001)]
        with self.assertRaises(ValidationError):
            io_csv.import_drivers_csv(
                self.service, header + "\n" + "\n".join(rows) + "\n")
        self.assertEqual(self.store.list_drivers(), [])

    def test_row_errors_collected_good_rows_import(self):
        text = (
            ",".join(io_csv.VEHICLE_HEADER) + "\n"
            "DEMO-101,DemoMake,Van,2022,diesel,active,0,,0,\n"
            "DEMO-102,DemoMake,Van,notayear,diesel,active,0,,0,\n"
            "DEMO-103,DemoMake,Van,2023,petrol,active,0,,0,\n"
        )
        result = io_csv.import_vehicles_csv(self.service, text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 3)
        self.assertIn("year", result["errors"][0]["error"])
        self.assertEqual(len(self.store.list_vehicles()), 2)

    def test_wrong_column_count_is_row_error(self):
        text = (",".join(io_csv.DRIVER_HEADER) + "\n"
                "OnlyName,LIC-1\n"
                "Demo Driver,,,,,,true,\n")
        result = io_csv.import_drivers_csv(self.service, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"][0]["row"], 2)
        self.assertIn("columns", result["errors"][0]["error"])

    def test_duplicate_plate_is_row_error(self):
        add_vehicle(self.service)
        text = (",".join(io_csv.VEHICLE_HEADER) + "\n"
                "demo-101,DemoMake,Van,2022,diesel,active,0,,0,\n")
        result = io_csv.import_vehicles_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_float_year_rejected(self):
        text = (",".join(io_csv.VEHICLE_HEADER) + "\n"
                "DEMO-101,DemoMake,Van,2022.0,diesel,active,0,,0,\n")
        result = io_csv.import_vehicles_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("year", result["errors"][0]["error"])

    def test_invalid_fuel_type_row_error(self):
        text = (",".join(io_csv.VEHICLE_HEADER) + "\n"
                "DEMO-101,DemoMake,Van,2022,steam,active,0,,0,\n")
        result = io_csv.import_vehicles_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("fuel_type", result["errors"][0]["error"])

    def test_invalid_status_row_error(self):
        text = (",".join(io_csv.VEHICLE_HEADER) + "\n"
                "DEMO-101,DemoMake,Van,2022,diesel,broken,0,,0,\n")
        result = io_csv.import_vehicles_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("status", result["errors"][0]["error"])

    def test_bool_variants_for_driver_active(self):
        header = ",".join(io_csv.DRIVER_HEADER)
        rows = [f"Driver {i},,,,,,{value},"
                for i, value in enumerate(["yes", "no", "1", "0", "TRUE"])]
        result = io_csv.import_drivers_csv(
            self.service, header + "\n" + "\n".join(rows) + "\n")
        self.assertEqual(result, {"imported": 5, "errors": []})
        self.assertEqual([d.active for d in self.store.list_drivers()],
                         [True, False, True, False, True])

    def test_invalid_bool_row_error(self):
        text = (",".join(io_csv.DRIVER_HEADER) + "\n"
                "Demo Driver,,,,,,maybe,\n")
        result = io_csv.import_drivers_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("active", result["errors"][0]["error"])

    def test_fuel_unknown_plate_row_error(self):
        text = (",".join(io_csv.FUEL_HEADER) + "\n"
                "NOPE-1,2026-01-01,1000,40000,6000,true,\n")
        result = io_csv.import_fuel_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_fuel_import_sorts_rows_by_odometer(self):
        # History import is a restore: rows are applied in odometer
        # order per vehicle, so a file whose rows are out of order
        # still imports completely (strict monotonicity against a
        # vehicle that already has fuel history is covered in
        # test_regressions.py).
        add_vehicle(self.service, odometer_km=5000)
        text = (",".join(io_csv.FUEL_HEADER) + "\n"
                "DEMO-101,2026-01-01,6000,40000,6000,true,\n"
                "DEMO-101,2026-01-02,5500,40000,6000,true,\n")
        result = io_csv.import_fuel_csv(self.service, text)
        self.assertEqual(result, {"imported": 2, "errors": []})
        self.assertEqual(
            self.store.get_vehicle_by_plate("DEMO-101").odometer_km, 6000)

    def test_maintenance_unknown_plate_row_error(self):
        text = (",".join(io_csv.MAINTENANCE_HEADER) + "\n"
                "NOPE-1,2026-01-01,1000,oil,100,,\n")
        result = io_csv.import_maintenance_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_bom_tolerated(self):
        text = ("\ufeff" + ",".join(io_csv.DRIVER_HEADER) + "\n"
                "Demo Driver,,,,,,true,\n")
        result = io_csv.import_drivers_csv(self.service, text)
        self.assertEqual(result["imported"], 1)

    def test_blank_lines_skipped(self):
        text = (",".join(io_csv.DRIVER_HEADER) + "\n\n"
                "Demo Driver,,,,,,true,\n\n")
        result = io_csv.import_drivers_csv(self.service, text)
        self.assertEqual(result, {"imported": 1, "errors": []})

    def test_oversized_cell_row_error(self):
        text = (",".join(io_csv.DRIVER_HEADER) + "\n"
                "Demo Driver,,,,,,true," + "x" * 1001 + "\n")
        result = io_csv.import_drivers_csv(self.service, text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("characters", result["errors"][0]["error"])

    def test_empty_optional_vehicle_fields_default(self):
        text = (",".join(io_csv.VEHICLE_HEADER) + "\n"
                "DEMO-101,DemoMake,Van,2022,,,,,,\n")
        result = io_csv.import_vehicles_csv(self.service, text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        vehicle = self.store.get_vehicle_by_plate("DEMO-101")
        self.assertEqual(
            (vehicle.fuel_type, vehicle.status, vehicle.odometer_km,
             vehicle.purchase_cents),
            ("petrol", "active", 0, 0))

    def test_quoted_commas_and_quotes_import(self):
        text = (",".join(io_csv.DRIVER_HEADER) + "\n"
                '"Driver, Demo",,,,,,true,"said ""hi"""\n')
        result = io_csv.import_drivers_csv(self.service, text)
        self.assertEqual(result["imported"], 1)
        driver = self.store.list_drivers()[0]
        self.assertEqual(driver.name, "Driver, Demo")
        self.assertEqual(driver.notes, 'said "hi"')


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------

class WebTestBase(unittest.TestCase):
    def setUp(self):
        self.store, self.service = make_service()
        self.vehicle = add_vehicle(self.service, odometer_km=1000)
        self.server = web.make_server(
            self.service, host="127.0.0.1", port=0, token=TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True)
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

    def bearer(self, extra=None):
        headers = {"Authorization": f"Bearer {TOKEN}"}
        headers.update(extra or {})
        return headers

    def login_cookie_and_csrf(self):
        status, headers, data = self.request(
            "POST", "/login", body={"token": TOKEN})
        self.assertEqual(status, 200)
        cookie = headers["set-cookie"].split(";")[0]
        csrf = json.loads(data)["csrf_token"]
        return cookie, csrf


class WebAuthTests(WebTestBase):
    def test_root_unauthenticated_is_401_login_page(self):
        status, headers, data = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assertIn(b'action="/login"', data)
        self.assertEqual(headers["x-content-type-options"], "nosniff")

    def test_root_with_bearer_ok(self):
        status, headers, data = self.request(
            "GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn(b"FleetDesk Pro", data)
        self.assertIn(b"DEMO-101", data)
        self.assertIn("text/html", headers["content-type"])

    def test_token_in_query_never_accepted(self):
        status, _, _ = self.request("GET", f"/?token={TOKEN}")
        self.assertEqual(status, 401)
        status, _, _ = self.request("GET", f"/api/dashboard?token={TOKEN}")
        self.assertEqual(status, 401)

    def test_api_unauthenticated_401_json(self):
        status, headers, data = self.request("GET", "/api/dashboard")
        self.assertEqual(status, 401)
        self.assertIn("error", json.loads(data))
        self.assertEqual(headers["www-authenticate"], "Bearer")

    def test_wrong_bearer_401(self):
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Authorization": "Bearer wrong-token"})
        self.assertEqual(status, 401)

    def test_malformed_auth_scheme_401(self):
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Authorization": f"Token {TOKEN}"})
        self.assertEqual(status, 401)

    def test_wrong_cookie_401(self):
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Cookie": "fleetdesk_token=wrong"})
        self.assertEqual(status, 401)

    def test_login_json_wrong_token_401(self):
        status, _, data = self.request(
            "POST", "/login", body={"token": "wrong"})
        self.assertEqual(status, 401)
        self.assertIn("error", json.loads(data))

    def test_login_json_ok_sets_cookie_and_csrf(self):
        status, headers, data = self.request(
            "POST", "/login", body={"token": TOKEN})
        self.assertEqual(status, 200)
        payload = json.loads(data)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["csrf_token"], web.csrf_token_for(TOKEN))
        self.assertEqual(headers["x-csrf-token"], payload["csrf_token"])
        cookie = headers["set-cookie"]
        # The cookie carries a derived, expiring session value,
        # never the raw master token.
        self.assertIn("fleetdesk_token=v1.", cookie)
        self.assertNotIn(TOKEN, cookie)
        self.assertIn("Max-Age=43200", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        # The cookie alone now authenticates.
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual(status, 200)

    def test_login_form_ok_redirects_with_cookie(self):
        status, headers, _ = self.request(
            "POST", "/login",
            raw=urllib.parse.urlencode({"token": TOKEN}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        self.assertIn("fleetdesk_token=", headers["set-cookie"])

    def test_login_form_wrong_token_401_html(self):
        status, _, data = self.request(
            "POST", "/login",
            raw=urllib.parse.urlencode({"token": "wrong"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 401)
        self.assertIn(b"Invalid token", data)

    def test_login_unknown_json_field_400(self):
        status, _, _ = self.request(
            "POST", "/login", body={"token": TOKEN, "extra": 1})
        self.assertEqual(status, 400)

    def test_generated_token_when_none(self):
        store, service = make_service()
        server = web.make_server(service, host="127.0.0.1", port=0,
                                 token=None)
        try:
            self.assertIsInstance(server.token, str)
            self.assertGreaterEqual(len(server.token), 32)
            thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05),
                                      daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection(
                    "127.0.0.1", server.server_address[1], timeout=10)
                conn.request("GET", "/api/dashboard", headers={
                    "Authorization": f"Bearer {server.token}"})
                response = conn.getresponse()
                response.read()
                self.assertEqual(response.status, 200)
                conn.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        finally:
            server.server_close()
            store.close()

    def test_invalid_token_arguments_raise(self):
        for bad in ("", "has space", 123, b"bytes"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    web.make_server(self.service, port=0, token=bad)

    def test_invalid_port_raises(self):
        for bad in (-1, 65536, True, "8765"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    web.make_server(self.service, port=bad, token=TOKEN)

    def test_csrf_token_for_is_stable_and_token_bound(self):
        self.assertEqual(web.csrf_token_for(TOKEN),
                         web.csrf_token_for(TOKEN))
        self.assertNotEqual(web.csrf_token_for(TOKEN),
                            web.csrf_token_for(TOKEN + "x"))
        self.assertNotIn(TOKEN, web.csrf_token_for(TOKEN))


class WebHostAndHeaderTests(WebTestBase):
    def test_bad_host_rejected_even_with_bearer(self):
        status, _, data = self.request(
            "GET", "/api/dashboard",
            headers=self.bearer({"Host": "evil.example.com"}))
        self.assertEqual(status, 403)
        self.assertIn("error", json.loads(data))

    def test_bad_host_login_rejected(self):
        status, _, _ = self.request(
            "POST", "/login", body={"token": TOKEN},
            headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)

    def test_localhost_host_allowed(self):
        status, _, _ = self.request(
            "GET", "/api/dashboard",
            headers=self.bearer({"Host": f"localhost:{self.port}"}))
        self.assertEqual(status, 200)

    def test_allow_any_host_env_override(self):
        with mock.patch.dict(os.environ,
                             {"FLEETDESK_ALLOW_ANY_HOST": "1"}):
            status, _, _ = self.request(
                "GET", "/api/dashboard",
                headers=self.bearer({"Host": "fleet.example.com"}))
        self.assertEqual(status, 200)

    def test_security_headers_on_success_and_error(self):
        for path, headers in (("/api/dashboard", self.bearer()),
                              ("/api/dashboard", {})):
            status, response_headers, _ = self.request(
                "GET", path, headers=headers)
            self.assertEqual(response_headers["x-content-type-options"],
                             "nosniff")
            self.assertEqual(response_headers["cache-control"], "no-store")
            self.assertEqual(
                response_headers["content-security-policy"],
                "default-src 'none'; style-src 'unsafe-inline'; "
                "form-action 'self'")


class WebGetRouteTests(WebTestBase):
    def test_dashboard_json(self):
        status, headers, data = self.request(
            "GET", "/api/dashboard?today=2026-01-15",
            headers=self.bearer())
        self.assertEqual(status, 200)
        payload = json.loads(data)
        self.assertEqual(payload["today"], "2026-01-15")
        self.assertEqual(payload["counts"]["vehicles"], 1)
        self.assertIn("application/json", headers["content-type"])

    def test_dashboard_bad_today_400(self):
        for bad in ("15-01-2026", "2026-02-30", "2026-1-5"):
            with self.subTest(bad=bad):
                status, _, _ = self.request(
                    "GET", f"/api/dashboard?today={bad}",
                    headers=self.bearer())
                self.assertEqual(status, 400)

    def test_vehicles_list_json(self):
        status, _, data = self.request(
            "GET", "/api/vehicles", headers=self.bearer())
        self.assertEqual(status, 200)
        vehicles = json.loads(data)["vehicles"]
        self.assertEqual(len(vehicles), 1)
        self.assertEqual(vehicles[0]["plate"], "DEMO-101")
        self.assertEqual(vehicles[0]["odometer_km"], 1000)

    def test_due_json_with_overdue_plan(self):
        self.service.create_plan(
            self.vehicle.id, "oil change", interval_days=30,
            last_done_date="2025-01-01")
        status, _, data = self.request(
            "GET", "/api/due?today=2026-01-15", headers=self.bearer())
        self.assertEqual(status, 200)
        payload = json.loads(data)
        self.assertEqual(payload["today"], "2026-01-15")
        self.assertEqual(len(payload["due"]), 1)
        self.assertEqual(payload["due"][0]["status"], "overdue")
        self.assertEqual(payload["due"][0]["plate"], "DEMO-101")

    def test_due_report_markdown(self):
        self.service.create_plan(
            self.vehicle.id, "oil change", interval_days=30,
            last_done_date="2025-01-01")
        status, headers, data = self.request(
            "GET", "/reports/due.md?today=2026-01-15",
            headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", headers["content-type"])
        self.assertIn(b"DEMO-101", data)

    def test_due_report_unauthenticated_401(self):
        status, _, _ = self.request("GET", "/reports/due.md")
        self.assertEqual(status, 401)

    def test_unknown_route_authenticated_404(self):
        status, _, data = self.request(
            "GET", "/api/nope", headers=self.bearer())
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(data))

    def test_unknown_route_unauthenticated_401(self):
        status, _, _ = self.request("GET", "/api/nope")
        self.assertEqual(status, 401)

    def test_method_not_allowed(self):
        status, headers, _ = self.request(
            "DELETE", "/api/vehicles", headers=self.bearer())
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "GET")

    def test_get_login_is_405(self):
        status, headers, _ = self.request("GET", "/login")
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "POST")

    def test_dashboard_html_escapes_vehicle_text(self):
        add_vehicle(self.service, "DEMO-102",
                    make="<script>alert(1)</script>",
                    notes='"><img src=x>')
        status, _, data = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script>alert(1)</script>", data)
        self.assertIn(b"&lt;script&gt;", data)
        self.assertNotIn(b'"><img', data)


class WebPostRouteTests(WebTestBase):
    def test_create_vehicle_201(self):
        status, _, data = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "DemoMake",
                  "model": "Truck", "year": 2023, "fuel_type": "petrol",
                  "odometer_km": 500},
            headers=self.bearer())
        self.assertEqual(status, 201)
        payload = json.loads(data)
        self.assertEqual(payload["plate"], "DEMO-202")
        self.assertEqual(payload["status"], "active")
        self.assertEqual(len(self.store.list_vehicles()), 2)

    def test_create_vehicle_with_status(self):
        status, _, data = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "DemoMake",
                  "model": "Truck", "year": 2023, "status": "maintenance"},
            headers=self.bearer())
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(data)["status"], "maintenance")

    def test_create_vehicle_duplicate_plate_409(self):
        status, _, data = self.request(
            "POST", "/api/vehicles",
            body={"plate": "demo-101", "make": "DemoMake",
                  "model": "Van", "year": 2022},
            headers=self.bearer())
        self.assertEqual(status, 409)
        self.assertIn("error", json.loads(data))

    def test_create_vehicle_year_string_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "M", "model": "V",
                  "year": "2023"},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_create_vehicle_year_bool_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "M", "model": "V",
                  "year": True},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_create_vehicle_unknown_field_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "M", "model": "V",
                  "year": 2023, "colour": "red"},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_create_vehicle_missing_field_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "M", "year": 2023},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_malformed_json_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles", raw=b"{not json",
            headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(status, 400)

    def test_non_object_json_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles", raw=b"[1, 2]",
            headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(status, 400)

    def test_duplicate_json_keys_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            raw=b'{"plate": "DEMO-202", "plate": "DEMO-203"}',
            headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(status, 400)

    def test_nan_json_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            raw=b'{"plate": "DEMO-202", "year": NaN}',
            headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(status, 400)

    def test_oversized_body_400(self):
        big = json.dumps({"plate": "DEMO-202", "make": "M",
                          "model": "V", "year": 2023,
                          "notes": "x" * (web.MAX_BODY_BYTES + 1)})
        status, _, _ = self.request(
            "POST", "/api/vehicles", raw=big.encode(),
            headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(status, 400)
        self.assertEqual(len(self.store.list_vehicles()), 1)

    def test_wrong_content_type_400(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles", raw=b"plate=DEMO-202",
            headers=self.bearer(
                {"Content-Type": "application/x-www-form-urlencoded"}))
        self.assertEqual(status, 400)

    def test_record_fuel_by_plate_201_advances_odometer(self):
        status, _, data = self.request(
            "POST", "/api/fuel",
            body={"plate": "DEMO-101", "date": "2026-01-01",
                  "odometer_km": 1500, "volume_ml": 40000,
                  "cost_cents": 6000, "full_tank": True},
            headers=self.bearer())
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(data)["vehicle_id"], self.vehicle.id)
        self.assertEqual(self.store.get_vehicle(self.vehicle.id).odometer_km,
                         1500)

    def test_record_fuel_by_vehicle_id_201(self):
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"vehicle_id": self.vehicle.id, "date": "2026-01-01",
                  "odometer_km": 1500, "volume_ml": 40000,
                  "cost_cents": 6000},
            headers=self.bearer())
        self.assertEqual(status, 201)

    def test_record_fuel_unknown_plate_404(self):
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"plate": "NOPE-1", "date": "2026-01-01",
                  "odometer_km": 1500, "volume_ml": 40000,
                  "cost_cents": 6000},
            headers=self.bearer())
        self.assertEqual(status, 404)

    def test_record_fuel_unknown_vehicle_id_404(self):
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"vehicle_id": 9999, "date": "2026-01-01",
                  "odometer_km": 1500, "volume_ml": 40000,
                  "cost_cents": 6000},
            headers=self.bearer())
        self.assertEqual(status, 404)

    def test_record_fuel_below_odometer_409(self):
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"plate": "DEMO-101", "date": "2026-01-01",
                  "odometer_km": 500, "volume_ml": 40000,
                  "cost_cents": 6000},
            headers=self.bearer())
        self.assertEqual(status, 409)

    def test_record_fuel_missing_vehicle_reference_400(self):
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"date": "2026-01-01", "odometer_km": 1500,
                  "volume_ml": 40000, "cost_cents": 6000},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_record_fuel_plate_id_mismatch_400(self):
        other = add_vehicle(self.service, "DEMO-102")
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"vehicle_id": other.id, "plate": "DEMO-101",
                  "date": "2026-01-01", "odometer_km": 1500,
                  "volume_ml": 40000, "cost_cents": 6000},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_record_fuel_full_tank_string_400(self):
        status, _, _ = self.request(
            "POST", "/api/fuel",
            body={"plate": "DEMO-101", "date": "2026-01-01",
                  "odometer_km": 1500, "volume_ml": 40000,
                  "cost_cents": 6000, "full_tank": "yes"},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_record_maintenance_201(self):
        status, _, data = self.request(
            "POST", "/api/maintenance",
            body={"plate": "DEMO-101", "date": "2026-01-02",
                  "odometer_km": 2000, "kind": "oil change",
                  "cost_cents": 15000, "vendor": "Demo Garage"},
            headers=self.bearer())
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(data)["kind"], "oil change")

    def test_record_expense_201(self):
        status, _, data = self.request(
            "POST", "/api/expenses",
            body={"vehicle_id": self.vehicle.id, "date": "2026-01-03",
                  "category": "insurance", "amount_cents": 120000},
            headers=self.bearer())
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(data)["category"], "insurance")

    def test_record_expense_bad_category_400(self):
        status, _, _ = self.request(
            "POST", "/api/expenses",
            body={"vehicle_id": self.vehicle.id, "date": "2026-01-03",
                  "category": "snacks", "amount_cents": 100},
            headers=self.bearer())
        self.assertEqual(status, 400)

    def test_post_unauthenticated_401(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles",
            body={"plate": "DEMO-202", "make": "M", "model": "V",
                  "year": 2023})
        self.assertEqual(status, 401)


class WebCsrfTests(WebTestBase):
    def _vehicle_body(self, plate="DEMO-202"):
        return {"plate": plate, "make": "DemoMake", "model": "Truck",
                "year": 2023}

    def test_cookie_post_without_csrf_403(self):
        cookie, _csrf = self.login_cookie_and_csrf()
        status, _, data = self.request(
            "POST", "/api/vehicles", body=self._vehicle_body(),
            headers={"Cookie": cookie})
        self.assertEqual(status, 403)
        self.assertIn("CSRF", json.loads(data)["error"])
        self.assertEqual(len(self.store.list_vehicles()), 1)

    def test_cookie_post_wrong_csrf_403(self):
        cookie, _csrf = self.login_cookie_and_csrf()
        status, _, _ = self.request(
            "POST", "/api/vehicles", body=self._vehicle_body(),
            headers={"Cookie": cookie, "X-CSRF-Token": "wrong"})
        self.assertEqual(status, 403)

    def test_cookie_post_with_csrf_header_201(self):
        cookie, csrf = self.login_cookie_and_csrf()
        status, _, _ = self.request(
            "POST", "/api/vehicles", body=self._vehicle_body(),
            headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 201)

    def test_cookie_post_with_csrf_json_field_201(self):
        cookie, csrf = self.login_cookie_and_csrf()
        body = self._vehicle_body()
        body["csrf_token"] = csrf
        status, _, _ = self.request(
            "POST", "/api/vehicles", body=body,
            headers={"Cookie": cookie})
        self.assertEqual(status, 201)

    def test_bearer_post_exempt_from_csrf(self):
        status, _, _ = self.request(
            "POST", "/api/vehicles", body=self._vehicle_body(),
            headers=self.bearer())
        self.assertEqual(status, 201)

    def test_logout_cookie_without_csrf_403(self):
        cookie, _csrf = self.login_cookie_and_csrf()
        status, _, _ = self.request(
            "POST", "/logout", raw=b"",
            headers={"Cookie": cookie,
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)

    def test_logout_cookie_with_csrf_form_redirects_and_clears(self):
        cookie, csrf = self.login_cookie_and_csrf()
        status, headers, _ = self.request(
            "POST", "/logout",
            raw=urllib.parse.urlencode({"csrf_token": csrf}).encode(),
            headers={"Cookie": cookie,
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        self.assertIn("Max-Age=0", headers["set-cookie"])

    def test_logout_bearer_json_200(self):
        status, headers, data = self.request(
            "POST", "/logout", body={}, headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(data)["ok"])
        self.assertIn("Max-Age=0", headers["set-cookie"])

    def test_dashboard_html_has_logout_form_with_csrf_for_cookie(self):
        cookie, csrf = self.login_cookie_and_csrf()
        status, _, data = self.request(
            "GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn(b'action="/logout"', data)
        self.assertIn(csrf.encode(), data)


if __name__ == "__main__":
    unittest.main()
