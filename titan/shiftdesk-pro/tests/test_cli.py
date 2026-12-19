"""CLI integration tests for ShiftDesk Pro.

These tests drive ``shiftdesk.cli.main`` in-process against a temporary
SQLite database, capturing stdout/stderr.  They cover the documented CLI
surface end to end: init/seed/dashboard, employee and template management,
availability, generate + auto-assign + reports, clean conflict errors
(exit 1, no traceback), CSV export/import round trips, strict input
validation, and the rule that ``serve`` refuses to start without a token
in the environment.

All people and figures below are fictional test fixtures.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiftdesk import cli


class CliTestCase(unittest.TestCase):
    """Base class: a fresh temp database plus a small CLI runner."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "test.db")

    def run_cli(self, *argv: str, db: str | None = None) -> tuple[int, str, str]:
        """Run the CLI, returning (exit_code, stdout, stderr)."""
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["--db", db or self.db, *argv])
        return code, stdout.getvalue(), stderr.getvalue()

    def run_ok(self, *argv: str, db: str | None = None) -> str:
        code, out, err = self.run_cli(*argv, db=db)
        self.assertEqual(code, 0, f"argv={argv} stderr={err!r} stdout={out!r}")
        self.assertNotIn("Traceback", err)
        return out

    def add_barista(self, name: str = "Test Barista") -> int:
        out = self.run_ok(
            "employee", "add", "--name", name, "--role", "barista",
            "--skills", "till;coffee", "--rate-cents", "2000",
            "--max-weekly-minutes", "2400",
        )
        match = re.search(r"id=(\d+)", out)
        self.assertIsNotNone(match, out)
        return int(match.group(1))

    def build_assigned_week(self) -> tuple[int, list[int]]:
        """One barista, Mon+Wed template, generated and auto-assigned.

        Returns (employee_id, shift_ids) for the week of 2027-01-04
        (a Monday) to 2027-01-10.
        """
        employee_id = self.add_barista()
        self.run_ok("availability", "set", "--employee", str(employee_id),
                    "--weekday", "mon,wed", "--start", "08:00", "--end", "17:00")
        self.run_ok("template", "add", "--name", "Morning bar",
                    "--weekday", "mon,wed", "--start", "09:00", "--end", "13:00",
                    "--role", "barista", "--skill", "till", "--headcount", "1")
        self.run_ok("generate", "--from", "2027-01-04", "--to", "2027-01-10")
        self.run_ok("auto-assign", "--from", "2027-01-04", "--to", "2027-01-10")
        out = self.run_ok("shifts", "list",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        shift_ids = [int(m) for m in re.findall(r"^id=(\d+)", out, re.MULTILINE)]
        self.assertEqual(len(shift_ids), 2, out)
        return employee_id, shift_ids


class TestInitSeedDashboard(CliTestCase):
    def test_init_seed_demo_dashboard(self) -> None:
        out = self.run_ok("init")
        self.assertIn("Initialized", out)
        self.assertTrue(Path(self.db).exists())

        out = self.run_ok("seed-demo")
        self.assertIn("Seeded", out)

        out = self.run_ok("dashboard")
        self.assertIn("dashboard", out.lower())
        self.assertIn("Active employees", out)

        out = self.run_ok("employee", "list")
        self.assertIn("Demo", out)  # fictional, clearly labelled seed data

    def test_seed_demo_is_idempotent(self) -> None:
        self.run_ok("seed-demo")
        first = self.run_ok("employee", "list")
        self.run_ok("seed-demo")  # second run must not duplicate or crash
        second = self.run_ok("employee", "list")
        self.assertEqual(first, second)


class TestEmployeeAndAvailability(CliTestCase):
    def test_employee_add_and_list(self) -> None:
        employee_id = self.add_barista()
        out = self.run_ok("employee", "list")
        self.assertIn(f"id={employee_id}", out)
        self.assertIn("Test Barista", out)
        self.assertIn("role=barista", out)
        self.assertIn("till", out)

    def test_availability_repeatable_and_additive(self) -> None:
        employee_id = self.add_barista()
        # Repeatable flag + comma list in one call...
        self.run_ok("availability", "set", "--employee", str(employee_id),
                    "--weekday", "mon", "--weekday", "wed,fri",
                    "--start", "08:00", "--end", "17:00")
        # ...and a second call adds a split-day window without wiping others.
        self.run_ok("availability", "set", "--employee", str(employee_id),
                    "--weekday", "0", "--start", "18:00", "--end", "20:00")
        out = self.run_ok("availability", "list",
                          "--employee", str(employee_id))
        self.assertEqual(out.count("employee_id="), 4, out)
        self.assertIn("18:00-20:00", out)

    def test_template_add_and_list(self) -> None:
        self.run_ok("template", "add", "--name", "Morning bar",
                    "--weekday", "mon", "--start", "09:00", "--end", "13:00",
                    "--role", "barista", "--skill", "till", "--headcount", "2")
        out = self.run_ok("template", "list")
        self.assertIn("Morning bar", out)
        self.assertIn("required_skill=till", out)
        self.assertIn("headcount=2", out)


class TestSchedulingFlow(CliTestCase):
    def test_generate_auto_assign_and_cost_report(self) -> None:
        employee_id, shift_ids = self.build_assigned_week()

        out = self.run_ok("shifts", "list",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        self.assertIn(f"assigned_employee_ids={employee_id}", out)

        # 2 shifts x 4h x $20.00/h = $160.00, no overtime.
        out = self.run_ok("report", "cost",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        self.assertIn("Labor cost", out)
        self.assertIn("$160.00", out)

        out = self.run_ok("report", "schedule", "--week", "2027-01-06")
        self.assertIn("Weekly schedule: 2027-01-04", out)
        self.assertIn("Test Barista", out)

        out = self.run_ok("report", "coverage", "--week", "2027-01-04")
        self.assertIn("Coverage", out)

        out = self.run_ok("report", "hours", "--week", "2027-01-04",
                          "--employee", str(employee_id))
        self.assertIn("8.00", out)

    def test_generate_is_idempotent_and_publish(self) -> None:
        self.build_assigned_week()
        out = self.run_ok("generate",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        self.assertIn("created: 0", out)
        out = self.run_ok("publish",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        self.assertIn("Published 2", out)
        out = self.run_ok("shifts", "list",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        self.assertIn("status=published", out)

    def test_assign_conflict_is_clean_error(self) -> None:
        employee_id, shift_ids = self.build_assigned_week()
        # The employee already holds this shift: a duplicate assignment is a
        # conflict and must fail cleanly (exit 1, "Error: ...", no traceback).
        code, out, err = self.run_cli(
            "assign", "--shift", str(shift_ids[0]),
            "--employee", str(employee_id))
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("Traceback", out)

    def test_unassign_confirm_decline(self) -> None:
        employee_id, shift_ids = self.build_assigned_week()
        out = self.run_ok("shifts", "list",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        assignment_ids = re.findall(r"assignment_ids=(\d+)", out)
        self.assertEqual(len(assignment_ids), 2, out)
        self.run_ok("confirm", "--assignment", assignment_ids[0])
        self.run_ok("unassign", "--assignment", assignment_ids[1])
        out = self.run_ok("shifts", "list",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        self.assertIn("assigned_employee_ids=-", out)


class TestSwapAndTimeOff(CliTestCase):
    def test_time_off_lifecycle(self) -> None:
        employee_id = self.add_barista()
        out = self.run_ok("time-off", "request", "--employee", str(employee_id),
                          "--from", "2027-02-01", "--to", "2027-02-03",
                          "--reason", "Fictional trip")
        match = re.search(r"id=(\d+)", out)
        self.assertIsNotNone(match, out)
        self.run_ok("time-off", "approve", "--time-off", match.group(1))
        out = self.run_ok("time-off", "list", "--employee", str(employee_id))
        self.assertIn("status=approved", out)

    def test_swap_request_and_reject(self) -> None:
        _employee_id, _shift_ids = self.build_assigned_week()
        out = self.run_ok("shifts", "list",
                          "--from", "2027-01-04", "--to", "2027-01-10")
        assignment_id = re.search(r"assignment_ids=(\d+)", out).group(1)
        out = self.run_ok("swap", "request", "--assignment", assignment_id)
        swap_id = re.search(r"id=(\d+)", out).group(1)
        out = self.run_ok("swap", "list")
        self.assertIn("status=pending", out)
        self.run_ok("swap", "reject", "--swap", swap_id)
        out = self.run_ok("swap", "list")
        self.assertIn("status=rejected", out)


class TestCsvRoundTrip(CliTestCase):
    def test_export_import_employees_roundtrip(self) -> None:
        self.add_barista()
        csv_path = str(Path(self._tmp.name) / "employees.csv")
        self.run_ok("export", "employees", "--out", csv_path)
        text = Path(csv_path).read_text(encoding="utf-8")
        self.assertIn("name,role,skills", text)
        self.assertIn("Test Barista", text)

        other_db = str(Path(self._tmp.name) / "other.db")
        out = self.run_ok("import", "employees", "--in", csv_path, db=other_db)
        self.assertIn("imported: 1", out)
        out = self.run_ok("employee", "list", db=other_db)
        self.assertIn("Test Barista", out)
        self.assertIn("role=barista", out)

    def test_export_to_stdout_and_import_templates(self) -> None:
        self.run_ok("template", "add", "--name", "Morning bar",
                    "--weekday", "tue", "--start", "09:00", "--end", "13:00",
                    "--role", "barista", "--skill", "till")
        out = self.run_ok("export", "templates")
        self.assertIn("weekday,start_min,end_min", out)
        csv_path = Path(self._tmp.name) / "templates.csv"
        csv_path.write_text(out, encoding="utf-8")

        other_db = str(Path(self._tmp.name) / "other.db")
        self.run_ok("import", "templates", "--in", str(csv_path), db=other_db)
        out = self.run_ok("template", "list", db=other_db)
        self.assertIn("Morning bar", out)
        self.assertIn("required_skill=till", out)

    def test_import_missing_file_is_clean_error(self) -> None:
        code, _out, err = self.run_cli(
            "import", "employees", "--in",
            str(Path(self._tmp.name) / "does-not-exist.csv"))
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)


class TestValidationAndServe(CliTestCase):
    def test_strict_time_and_date_validation(self) -> None:
        employee_id = self.add_barista()
        for argv in (
            ("availability", "set", "--employee", str(employee_id),
             "--weekday", "mon", "--start", "9am", "--end", "17:00"),
            ("availability", "set", "--employee", str(employee_id),
             "--weekday", "mon", "--start", "9:00", "--end", "17:00"),
            ("availability", "set", "--employee", str(employee_id),
             "--weekday", "mon", "--start", "17:00", "--end", "08:00"),
            ("generate", "--from", "2027-13-01", "--to", "2027-01-10"),
            ("generate", "--from", "2027-01-10", "--to", "2027-01-04"),
        ):
            code, _out, err = self.run_cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("Error:", err, argv)
            self.assertNotIn("Traceback", err, argv)

    def test_serve_without_token_refuses(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            code, _out, err = self.run_cli("serve", "--port", "8199")
        self.assertNotEqual(code, 0)
        self.assertIn("SHIFT_DESK_TOKEN", err)
        self.assertNotIn("Traceback", err)

    def test_serve_with_empty_token_refuses(self) -> None:
        with mock.patch.dict(os.environ, {"SHIFT_DESK_TOKEN": "  "}):
            code, _out, err = self.run_cli("serve", "--port", "8199")
        self.assertNotEqual(code, 0)
        self.assertIn("SHIFT_DESK_TOKEN", err)

    def test_no_command_prints_help_and_fails(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["--db", self.db])
        self.assertEqual(code, 2)
        self.assertIn("usage:", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
