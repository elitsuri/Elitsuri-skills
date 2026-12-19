"""CLI integration tests for FleetDesk Pro.

Every test drives ``fleetdesk.cli.main`` against a throwaway SQLite
database in a temporary directory, capturing stdout/stderr.  All data
is fictional.
"""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from fleetdesk.cli import main


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "fleet.db")

    def run_cli(self, *args, stdin_text=None):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO(stdin_text) if stdin_text is not None else None
        patches = [mock.patch("sys.stdout", out), mock.patch("sys.stderr", err)]
        if stdin is not None:
            patches.append(mock.patch("sys.stdin", stdin))
        for patch in patches:
            patch.start()
        try:
            code = main(["--db", self.db, *args])
        finally:
            for patch in reversed(patches):
                patch.stop()
        return code, out.getvalue(), err.getvalue()

    def add_vehicle(self, plate="DEMO-101", odometer="0", **extra):
        args = [
            "vehicle-add", "--plate", plate, "--make", "Demo Motors",
            "--model", "Cargo Van", "--year", "2021",
            "--odometer-km", odometer,
        ]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return out

    def add_driver(self, name="Demo Driver One", **extra):
        args = ["driver-add", "--name", name]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return out


class TestInitAndDemo(CliTestCase):
    def test_init_creates_database_and_shows_counts(self):
        code, out, err = self.run_cli("init")
        self.assertEqual(code, 0, err)
        self.assertIn("Initialized", out)
        self.assertIn("vehicles: 0", out)
        self.assertTrue(os.path.exists(self.db))

    def test_init_is_idempotent(self):
        self.assertEqual(self.run_cli("init")[0], 0)
        self.assertEqual(self.run_cli("init")[0], 0)

    def test_demo_seeds_labelled_data(self):
        code, out, err = self.run_cli("demo")
        self.assertEqual(code, 0, err)
        self.assertIn("fictional demo", out)
        code, out, err = self.run_cli("vehicle-list")
        self.assertEqual(code, 0, err)
        self.assertIn("DEMO-", out)

    def test_demo_second_run_does_not_reseed(self):
        self.assertEqual(self.run_cli("demo")[0], 0)
        code, out, err = self.run_cli("demo")
        self.assertEqual(code, 0, err)
        self.assertIn("not seeded", out)

    def test_demo_refuses_when_vehicles_exist(self):
        self.add_vehicle()
        code, out, err = self.run_cli("demo")
        self.assertEqual(code, 0, err)
        self.assertIn("not seeded", out)


class TestVehicles(CliTestCase):
    def test_vehicle_add_and_list(self):
        out = self.add_vehicle()
        self.assertIn("DEMO-101", out)
        code, out, err = self.run_cli("vehicle-list")
        self.assertEqual(code, 0, err)
        self.assertIn("Demo Motors", out)
        self.assertIn("[active]", out)

    def test_vehicle_plate_stored_uppercase(self):
        out = self.add_vehicle(plate="demo-777")
        self.assertIn("DEMO-777", out)

    def test_vehicle_list_empty(self):
        code, out, err = self.run_cli("vehicle-list")
        self.assertEqual(code, 0, err)
        self.assertIn("No vehicles.", out)

    def test_vehicle_duplicate_plate_rejected(self):
        self.add_vehicle()
        code, out, err = self.run_cli(
            "vehicle-add", "--plate", "demo-101", "--make", "X",
            "--model", "Y", "--year", "2020",
        )
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_vehicle_invalid_year_rejected(self):
        code, out, err = self.run_cli(
            "vehicle-add", "--plate", "DEMO-1", "--make", "X",
            "--model", "Y", "--year", "1800",
        )
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_vehicle_status_change_and_filter(self):
        self.add_vehicle()
        code, out, err = self.run_cli("vehicle-status", "1", "maintenance")
        self.assertEqual(code, 0, err)
        self.assertIn("[maintenance]", out)
        code, out, err = self.run_cli("vehicle-list", "--status", "active")
        self.assertEqual(code, 0, err)
        self.assertIn("No vehicles.", out)
        code, out, err = self.run_cli(
            "vehicle-list", "--status", "maintenance")
        self.assertIn("DEMO-101", out)

    def test_vehicle_status_unknown_id(self):
        code, out, err = self.run_cli("vehicle-status", "999", "retired")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_vehicle_status_invalid_choice(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli("vehicle-status", "1", "broken")
        self.assertEqual(ctx.exception.code, 2)


class TestDrivers(CliTestCase):
    def test_driver_add_and_list(self):
        out = self.add_driver(
            licence_number="DEMO-LIC-001", licence_category="B",
            licence_expiry="2027-05-31",
        )
        self.assertIn("Demo Driver One", out)
        code, out, err = self.run_cli("driver-list")
        self.assertEqual(code, 0, err)
        self.assertIn("2027-05-31", out)

    def test_driver_list_empty(self):
        code, out, err = self.run_cli("driver-list")
        self.assertEqual(code, 0, err)
        self.assertIn("No drivers.", out)

    def test_driver_invalid_email_rejected(self):
        code, out, err = self.run_cli(
            "driver-add", "--name", "Demo", "--email", "not-an-email")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_driver_active_only_filter(self):
        self.add_driver()
        code, out, err = self.run_cli("driver-list", "--active-only")
        self.assertEqual(code, 0, err)
        self.assertIn("Demo Driver One", out)


class TestAssignments(CliTestCase):
    def setUp(self):
        super().setUp()
        self.add_vehicle()
        self.add_driver()

    def assign(self, start="2026-01-05", **extra):
        args = [
            "assign", "--vehicle-id", "1", "--driver-id", "1",
            "--start-date", start,
        ]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        return self.run_cli(*args)

    def test_assign_open_ended(self):
        code, out, err = self.assign()
        self.assertEqual(code, 0, err)
        self.assertIn("Assignment #1", out)
        self.assertIn("open", out)

    def test_assign_overlap_rejected(self):
        self.assertEqual(self.assign()[0], 0)
        code, out, err = self.assign(start="2026-02-01")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_assign_unknown_vehicle(self):
        code, out, err = self.run_cli(
            "assign", "--vehicle-id", "999", "--driver-id", "1",
            "--start-date", "2026-01-05")
        self.assertEqual(code, 2)

    def test_unassign_closes_assignment(self):
        self.assertEqual(self.assign(odometer_start_km="100")[0], 0)
        code, out, err = self.run_cli(
            "unassign", "1", "--end-date", "2026-01-20",
            "--odometer-end-km", "450")
        self.assertEqual(code, 0, err)
        self.assertIn("closed", out)

    def test_unassign_twice_rejected(self):
        self.assertEqual(self.assign()[0], 0)
        self.assertEqual(self.run_cli(
            "unassign", "1", "--end-date", "2026-01-20",
            "--odometer-end-km", "10")[0], 0)
        code, out, err = self.run_cli(
            "unassign", "1", "--end-date", "2026-01-21",
            "--odometer-end-km", "20")
        self.assertEqual(code, 2)

    def test_reassign_after_unassign(self):
        self.assertEqual(self.assign()[0], 0)
        self.assertEqual(self.run_cli(
            "unassign", "1", "--end-date", "2026-01-20",
            "--odometer-end-km", "10")[0], 0)
        code, out, err = self.assign(
            start="2026-01-21", odometer_start_km="10")
        self.assertEqual(code, 0, err)

    def test_assign_below_odometer_rejected(self):
        self.add_vehicle(plate="DEMO-202", odometer="5000")
        code, out, err = self.run_cli(
            "assign", "--vehicle-id", "2", "--driver-id", "1",
            "--start-date", "2026-01-05", "--odometer-start-km", "100")
        self.assertEqual(code, 2)


class TestPlansAndDue(CliTestCase):
    def setUp(self):
        super().setUp()
        self.add_vehicle()

    def add_plan(self, **extra):
        args = [
            "plan-add", "--vehicle-id", "1", "--kind", "Oil change",
        ]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        return self.run_cli(*args)

    def test_plan_add_and_list(self):
        code, out, err = self.add_plan(interval_km="10000",
                                       interval_days="365")
        self.assertEqual(code, 0, err)
        self.assertIn("Oil change", out)
        code, out, err = self.run_cli("plan-list")
        self.assertEqual(code, 0, err)
        self.assertIn("every 10000 km", out)

    def test_plan_without_interval_rejected(self):
        code, out, err = self.add_plan()
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_plan_list_empty(self):
        code, out, err = self.run_cli("plan-list")
        self.assertEqual(code, 0, err)
        self.assertIn("No maintenance plans.", out)

    def test_due_overdue_by_days(self):
        self.assertEqual(self.add_plan(
            interval_days="30", last_done_date="2026-01-01")[0], 0)
        code, out, err = self.run_cli("due", "--today", "2026-03-01")
        self.assertEqual(code, 0, err)
        self.assertIn("[overdue]", out)
        self.assertIn("DEMO-101", out)

    def test_due_ok_when_recent(self):
        self.assertEqual(self.add_plan(
            interval_days="365", last_done_date="2026-01-01")[0], 0)
        code, out, err = self.run_cli("due", "--today", "2026-01-10")
        self.assertEqual(code, 0, err)
        self.assertIn("[ok]", out)

    def test_due_empty(self):
        code, out, err = self.run_cli("due", "--today", "2026-01-10")
        self.assertEqual(code, 0, err)
        self.assertIn("No active maintenance plans.", out)

    def test_due_invalid_today(self):
        code, out, err = self.run_cli("due", "--today", "2026-13-40")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)


class TestRecords(CliTestCase):
    def setUp(self):
        super().setUp()
        self.add_vehicle(odometer="10000")

    def test_maintenance_add(self):
        code, out, err = self.run_cli(
            "maintenance-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "10100", "--kind", "Oil change",
            "--cost-cents", "12900", "--vendor", "Example Garage")
        self.assertEqual(code, 0, err)
        self.assertIn("129.00", out)

    def test_maintenance_below_odometer_rejected(self):
        code, out, err = self.run_cli(
            "maintenance-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "9000", "--kind", "Oil change",
            "--cost-cents", "12900")
        self.assertEqual(code, 2)

    def test_maintenance_with_plan(self):
        self.assertEqual(self.run_cli(
            "plan-add", "--vehicle-id", "1", "--kind", "Oil change",
            "--interval-km", "10000")[0], 0)
        code, out, err = self.run_cli(
            "maintenance-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "10100", "--kind", "Oil change",
            "--cost-cents", "12900", "--plan-id", "1")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("plan-list")
        self.assertIn("2026-01-10", out)

    def test_fuel_add_full_tank(self):
        code, out, err = self.run_cli(
            "fuel-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "10200", "--volume-ml", "47500",
            "--cost-cents", "8075", "--full-tank")
        self.assertEqual(code, 0, err)
        self.assertIn("47.5 litres", out)
        self.assertIn("full tank", out)

    def test_fuel_zero_volume_rejected(self):
        code, out, err = self.run_cli(
            "fuel-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "10200", "--volume-ml", "0",
            "--cost-cents", "8075")
        self.assertEqual(code, 2)

    def test_fuel_advances_odometer(self):
        self.assertEqual(self.run_cli(
            "fuel-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--odometer-km", "10500", "--volume-ml", "10000",
            "--cost-cents", "1700")[0], 0)
        code, out, err = self.run_cli("vehicle-list")
        self.assertIn("odometer 10500 km", out)

    def test_expense_add(self):
        code, out, err = self.run_cli(
            "expense-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--category", "insurance", "--amount-cents", "64000")
        self.assertEqual(code, 0, err)
        self.assertIn("640.00", out)

    def test_expense_invalid_category(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli(
                "expense-add", "--vehicle-id", "1", "--date", "2026-01-10",
                "--category", "snacks", "--amount-cents", "100")
        self.assertEqual(ctx.exception.code, 2)

    def test_expense_zero_amount_rejected(self):
        code, out, err = self.run_cli(
            "expense-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--category", "toll", "--amount-cents", "0")
        self.assertEqual(code, 2)


class TestLicencesDashboardReports(CliTestCase):
    def test_licences_alert_within_window(self):
        self.add_driver(licence_expiry="2026-01-20")
        code, out, err = self.run_cli("licences", "--today", "2026-01-01")
        self.assertEqual(code, 0, err)
        self.assertIn("Demo Driver One", out)
        self.assertIn("19 days left", out)

    def test_licences_expired(self):
        self.add_driver(licence_expiry="2025-12-01")
        code, out, err = self.run_cli("licences", "--today", "2026-01-01")
        self.assertEqual(code, 0, err)
        self.assertIn("expired", out)

    def test_licences_none_in_window(self):
        self.add_driver(licence_expiry="2030-01-01")
        code, out, err = self.run_cli("licences", "--today", "2026-01-01")
        self.assertEqual(code, 0, err)
        self.assertIn("No licence expiries", out)

    def test_dashboard_counts_and_totals(self):
        self.add_vehicle()
        self.add_driver()
        self.assertEqual(self.run_cli(
            "expense-add", "--vehicle-id", "1", "--date", "2026-01-10",
            "--category", "tax", "--amount-cents", "25000")[0], 0)
        code, out, err = self.run_cli("dashboard", "--today", "2026-01-15")
        self.assertEqual(code, 0, err)
        self.assertIn("vehicles: 1", out)
        self.assertIn("drivers: 1", out)
        self.assertIn("250.00", out)

    def test_report_dashboard_markdown(self):
        self.add_vehicle()
        code, out, err = self.run_cli(
            "report", "dashboard", "--today", "2026-01-15")
        self.assertEqual(code, 0, err)
        self.assertIn("#", out)

    def test_report_due_markdown(self):
        code, out, err = self.run_cli("report", "due", "--today", "2026-01-15")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.strip())

    def test_report_costs_markdown(self):
        self.add_vehicle()
        code, out, err = self.run_cli("report", "costs")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.strip())

    def test_report_licences_markdown(self):
        code, out, err = self.run_cli(
            "report", "licences", "--today", "2026-01-15")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.strip())

    def test_report_vehicle_markdown(self):
        self.add_vehicle()
        code, out, err = self.run_cli(
            "report", "vehicle", "--vehicle-id", "1",
            "--today", "2026-01-15")
        self.assertEqual(code, 0, err)
        self.assertIn("DEMO-101", out)

    def test_report_vehicle_requires_id(self):
        code, out, err = self.run_cli("report", "vehicle")
        self.assertEqual(code, 2)
        self.assertIn("--vehicle-id", err)

    def test_report_vehicle_unknown_id(self):
        code, out, err = self.run_cli(
            "report", "vehicle", "--vehicle-id", "999")
        self.assertEqual(code, 2)


class TestCsv(CliTestCase):
    def test_export_vehicles_to_stdout(self):
        self.add_vehicle()
        code, out, err = self.run_cli("export", "vehicles", "-")
        self.assertEqual(code, 0, err)
        self.assertIn("plate,make,model", out)
        self.assertIn("DEMO-101", out)

    def test_export_import_round_trip_file(self):
        self.add_vehicle()
        path = os.path.join(self._tmp.name, "vehicles.csv")
        code, out, err = self.run_cli("export", "vehicles", path)
        self.assertEqual(code, 0, err)
        self.assertIn("Exported vehicles", out)
        other = os.path.join(self._tmp.name, "other.db")
        out_io, err_io = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out_io), mock.patch("sys.stderr", err_io):
            code = main(["--db", other, "import", "vehicles", path])
        self.assertEqual(code, 0, err_io.getvalue())
        self.assertIn("Imported 1", out_io.getvalue())

    def test_import_drivers_from_stdin(self):
        text = (
            "name,licence_number,licence_category,licence_expiry,"
            "email,phone,active,notes\n"
            "Demo Driver One,DEMO-LIC-001,B,2027-05-31,,,1,\n"
        )
        code, out, err = self.run_cli(
            "import", "drivers", "-", stdin_text=text)
        self.assertEqual(code, 0, err)
        self.assertIn("Imported 1", out)

    def test_import_bad_row_reports_error_exit_2(self):
        text = (
            "plate,make,model,year,fuel_type,status,odometer_km,"
            "purchase_date,purchase_cents,notes\n"
            "DEMO-101,Demo Motors,Cargo Van,2021,diesel,active,0,,0,\n"
            "BAD PLATE!,Demo Motors,Cargo Van,2021,diesel,active,0,,0,\n"
        )
        code, out, err = self.run_cli(
            "import", "vehicles", "-", stdin_text=text)
        self.assertEqual(code, 2)
        self.assertIn("Imported 1", out)
        self.assertIn("Row", err)

    def test_import_missing_file(self):
        code, out, err = self.run_cli(
            "import", "vehicles",
            os.path.join(self._tmp.name, "nope.csv"))
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_export_to_missing_directory(self):
        code, out, err = self.run_cli(
            "export", "vehicles",
            os.path.join(self._tmp.name, "no-dir", "v.csv"))
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_export_fuel_and_maintenance_headers(self):
        self.add_vehicle()
        code, out, err = self.run_cli("export", "fuel", "-")
        self.assertEqual(code, 0, err)
        self.assertIn("plate,date,odometer_km,volume_ml", out)
        code, out, err = self.run_cli("export", "maintenance", "-")
        self.assertEqual(code, 0, err)
        self.assertIn("plate,date,odometer_km,kind", out)


class TestServeAndParsing(CliTestCase):
    def _fake_server(self):
        server = mock.Mock()
        server.server_address = ("127.0.0.1", 8765)
        return server

    def test_serve_generates_token_printed_once_to_stderr(self):
        server = self._fake_server()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("fleetdesk.web.make_server",
                           return_value=server) as make:
            code, out, err = self.run_cli("serve")
        self.assertEqual(code, 0, err)
        self.assertIn("Generated access token", err)
        token = make.call_args.kwargs["token"]
        self.assertTrue(token)
        self.assertIn(token, err)
        server.serve_forever.assert_called_once()

    def test_serve_uses_env_token_without_printing_it(self):
        server = self._fake_server()
        env = {"FLEETDESK_TOKEN": "test-token-value-123456"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("fleetdesk.web.make_server",
                           return_value=server) as make:
            code, out, err = self.run_cli(
                "serve", "--host", "127.0.0.1", "--port", "9000")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            make.call_args.kwargs["token"], "test-token-value-123456")
        self.assertEqual(make.call_args.kwargs["port"], 9000)
        self.assertNotIn("test-token-value-123456", err)
        self.assertNotIn("Generated access token", err)

    def test_help_exits_zero(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("fleetdesk", out.getvalue())

    def test_unknown_command_exits_two(self):
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "frobnicate"])
        self.assertEqual(ctx.exception.code, 2)

    def test_missing_required_argument_exits_two(self):
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "vehicle-add", "--plate", "X1"])
        self.assertEqual(ctx.exception.code, 2)

    def test_non_integer_argument_exits_two(self):
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "vehicle-add", "--plate", "X1",
                      "--make", "A", "--model", "B", "--year", "abc"])
        self.assertEqual(ctx.exception.code, 2)

    def test_package_exports(self):
        import fleetdesk

        for name in (
            "Vehicle", "Driver", "Assignment", "MaintenancePlan",
            "MaintenanceRecord", "FuelLog", "Expense", "FleetDeskError",
            "ValidationError", "NotFoundError", "ConflictError",
            "StateError", "AuthError", "FleetDeskService",
            "format_cents", "format_litres", "validate_date",
        ):
            self.assertTrue(hasattr(fleetdesk, name), name)
        self.assertEqual(fleetdesk.__version__, "1.0.0")


if __name__ == "__main__":
    unittest.main()
