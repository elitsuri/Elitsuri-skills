"""CLI integration tests for BookDesk Pro.

Every test drives ``bookdesk.cli.main`` against a fresh temporary
database and asserts on exit codes and printed output.  All names and
data here are fictional test fixtures.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from bookdesk.cli import main

# A fixed future date; the weekday is computed, never assumed.
DAY = "2027-03-01"
WEEKDAY = str(date.fromisoformat(DAY).weekday())


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "bookdesk-test.db")

    def run_cli(self, *args: str, db: str | None = None):
        """Run main() with --db first; return (exit_code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", db or self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def assert_ok(self, *args: str, db: str | None = None) -> str:
        code, out, err = self.run_cli(*args, db=db)
        self.assertEqual(code, 0, f"{args} failed: {err}\n{out}")
        self.assertNotIn("Traceback", err)
        return out

    def assert_error(self, *args: str, db: str | None = None) -> str:
        code, out, err = self.run_cli(*args, db=db)
        self.assertEqual(code, 2, f"{args} should fail, got {code}: {out}")
        self.assertTrue(err.startswith("Error:"), err)
        self.assertNotIn("Traceback", err)
        return err

    @staticmethod
    def extract_id(pattern: str, text: str) -> int:
        match = re.search(pattern, text)
        assert match, f"no match for {pattern!r} in {text!r}"
        return int(match.group(1))

    def setup_business(self, *, deposit_cents: int = 1000,
                       buffer_minutes: int = 10) -> dict:
        """Customer, service, resource, and hours for DAY. Returns ids."""
        self.assert_ok("init")
        out = self.assert_ok(
            "customer", "add", "--name", "Demo Dana",
            "--email", "dana@example.invalid",
        )
        customer = self.extract_id(r"Customer (\d+):", out)
        out = self.assert_ok(
            "service", "add", "--name", "Demo Haircut",
            "--duration-minutes", "60", "--price-cents", "5000",
            "--buffer-minutes", str(buffer_minutes),
            "--deposit-cents", str(deposit_cents),
        )
        service = self.extract_id(r"Service (\d+):", out)
        out = self.assert_ok("resource", "add", "--name", "Demo Chair 1",
                             "--kind", "room")
        resource = self.extract_id(r"Resource (\d+):", out)
        self.assert_ok(
            "hours", "set", "--resource", str(resource),
            "--weekday", WEEKDAY, "--start", "09:00", "--end", "17:00",
        )
        return {"customer": customer, "service": service,
                "resource": resource}

    def add_customer(self, name: str) -> int:
        out = self.assert_ok("customer", "add", "--name", name)
        return self.extract_id(r"Customer (\d+):", out)

    def book(self, ids: dict, customer: int, start: str = "09:00") -> int:
        out = self.assert_ok(
            "book", "--customer", str(customer),
            "--service", str(ids["service"]),
            "--resource", str(ids["resource"]),
            "--date", DAY, "--start", start,
        )
        return self.extract_id(r"Booking (\d+):", out)


class TestInitAndSeed(CliTestCase):
    def test_init_creates_database_and_reports_counts(self):
        out = self.assert_ok("init")
        self.assertIn("Initialized", out)
        self.assertIn("customers: 0", out)
        self.assertTrue(Path(self.db).exists())

    def test_init_is_idempotent(self):
        self.assert_ok("init")
        out = self.assert_ok("init")
        self.assertIn("customers: 0", out)

    def test_seed_demo_creates_labelled_fictional_data(self):
        out = self.assert_ok("seed-demo", "--today", DAY)
        self.assertIn("demo", out.lower())
        customers = self.assert_ok("customer", "list")
        self.assertNotIn("No customers.", customers)

    def test_seed_demo_is_idempotent(self):
        self.assert_ok("seed-demo", "--today", DAY)
        first = self.assert_ok("customer", "list")
        out = self.assert_ok("seed-demo", "--today", DAY)
        self.assertIn("already", out.lower())
        second = self.assert_ok("customer", "list")
        self.assertEqual(first, second)

    def test_dashboard_after_seed(self):
        self.assert_ok("seed-demo", "--today", DAY)
        out = self.assert_ok("dashboard", "--today", DAY)
        self.assertTrue(out.strip())


class TestCatalogue(CliTestCase):
    def test_add_and_list_customer_service_resource(self):
        ids = self.setup_business()
        self.assertIn("Demo Dana", self.assert_ok("customer", "list"))
        services = self.assert_ok("service", "list")
        self.assertIn("Demo Haircut", services)
        self.assertIn("5000 cents", services)
        resources = self.assert_ok("resource", "list")
        self.assertIn("Demo Chair 1", resources)
        self.assertIn("room", resources)
        self.assertGreater(ids["customer"], 0)

    def test_empty_lists_are_friendly(self):
        self.assert_ok("init")
        self.assertIn("No customers.", self.assert_ok("customer", "list"))
        self.assertIn("No services.", self.assert_ok("service", "list"))
        self.assertIn("No resources.", self.assert_ok("resource", "list"))
        self.assertIn("No bookings.", self.assert_ok("bookings"))

    def test_hours_set_and_list_with_weekday_name(self):
        ids = self.setup_business()
        names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        out = self.assert_ok(
            "hours", "set", "--resource", str(ids["resource"]),
            "--weekday", names[int(WEEKDAY)],
            "--start", "08:30", "--end", "16:30",
        )
        self.assertIn("08:30-16:30", out)
        listing = self.assert_ok("hours", "list",
                                 "--resource", str(ids["resource"]))
        self.assertIn("08:30-16:30", listing)

    def test_invalid_customer_email_rejected(self):
        self.assert_ok("init")
        self.assert_error("customer", "add", "--name", "Demo X",
                          "--email", "not-an-email")

    def test_invalid_service_values_rejected(self):
        self.assert_ok("init")
        # Deposit above price, and a too-short duration.
        self.assert_error(
            "service", "add", "--name", "Demo Bad",
            "--duration-minutes", "60", "--price-cents", "1000",
            "--deposit-cents", "2000",
        )
        self.assert_error(
            "service", "add", "--name", "Demo Bad",
            "--duration-minutes", "1", "--price-cents", "1000",
        )


class TestSlotsAndBooking(CliTestCase):
    def test_slots_inside_working_hours(self):
        ids = self.setup_business()
        out = self.assert_ok("slots", "--service", str(ids["service"]),
                             "--date", DAY)
        self.assertIn(f"{DAY} 09:00-10:00", out)
        # 60 min + 10 min buffer must fit before 17:00 closing.
        self.assertNotIn("16:00-17:00", out)

    def test_book_and_list_bookings(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"])
        out = self.assert_ok("bookings", "--date", DAY)
        self.assertIn(f"Booking {booking}:", out)
        self.assertIn("[confirmed]", out)
        self.assertIn("Demo Dana", out)

    def test_conflicting_booking_exits_2_without_traceback(self):
        ids = self.setup_business()
        self.book(ids, ids["customer"], "09:00")
        other = self.add_customer("Demo Noam")
        err = self.assert_error(
            "book", "--customer", str(other),
            "--service", str(ids["service"]),
            "--resource", str(ids["resource"]),
            "--date", DAY, "--start", "09:30",
        )
        self.assertIn("Error:", err)

    def test_buffer_blocks_immediate_follow_up(self):
        ids = self.setup_business(buffer_minutes=10)
        self.book(ids, ids["customer"], "09:00")
        other = self.add_customer("Demo Noam")
        # Service ends 10:00 but the 10-minute buffer runs to 10:10.
        self.assert_error(
            "book", "--customer", str(other),
            "--service", str(ids["service"]),
            "--resource", str(ids["resource"]),
            "--date", DAY, "--start", "10:00",
        )
        self.book(ids, other, "10:10")

    def test_customer_cannot_double_book_themselves(self):
        ids = self.setup_business()
        out = self.assert_ok("resource", "add", "--name", "Demo Chair 2",
                             "--kind", "room")
        resource2 = self.extract_id(r"Resource (\d+):", out)
        self.assert_ok(
            "hours", "set", "--resource", str(resource2),
            "--weekday", WEEKDAY, "--start", "09:00", "--end", "17:00",
        )
        self.book(ids, ids["customer"], "09:00")
        self.assert_error(
            "book", "--customer", str(ids["customer"]),
            "--service", str(ids["service"]),
            "--resource", str(resource2),
            "--date", DAY, "--start", "09:30",
        )

    def test_booking_outside_hours_rejected(self):
        ids = self.setup_business()
        self.assert_error(
            "book", "--customer", str(ids["customer"]),
            "--service", str(ids["service"]),
            "--resource", str(ids["resource"]),
            "--date", DAY, "--start", "07:00",
        )

    def test_block_removes_slots_and_can_be_deleted(self):
        ids = self.setup_business()
        out = self.assert_ok(
            "block", "add", "--resource", str(ids["resource"]),
            "--date", DAY, "--start", "09:00", "--end", "12:00",
            "--reason", "Demo maintenance",
        )
        block = self.extract_id(r"Block (\d+):", out)
        slots = self.assert_ok("slots", "--service", str(ids["service"]),
                               "--date", DAY)
        self.assertNotIn("09:00-10:00", slots)
        self.assertIn("12:00-13:00", slots)
        self.assertIn("Demo maintenance", self.assert_ok("block", "list"))
        self.assert_ok("block", "delete", str(block))
        slots = self.assert_ok("slots", "--service", str(ids["service"]),
                               "--date", DAY)
        self.assertIn("09:00-10:00", slots)


class TestBookingLifecycle(CliTestCase):
    def test_cancel_promotes_waitlist(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"], "09:00")
        waiter = self.add_customer("Demo Waiting Wendy")
        out = self.assert_ok(
            "waitlist", "add", "--customer", str(waiter),
            "--service", str(ids["service"]), "--date", DAY,
            "--earliest", "09:00", "--latest", "11:00",
        )
        entry = self.extract_id(r"Waitlist entry (\d+):", out)
        out = self.assert_ok("cancel", str(booking))
        self.assertIn(f"Cancelled booking {booking}.", out)
        self.assertIn("Waitlist promotion", out)
        self.assertIn("Demo Waiting Wendy", out)
        listing = self.assert_ok("waitlist", "list", "--date", DAY)
        self.assertIn(f"Waitlist entry {entry}:", listing)
        self.assertIn("[booked]", listing)

    def test_cancel_twice_is_an_error(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"])
        self.assert_ok("cancel", str(booking))
        self.assert_error("cancel", str(booking))

    def test_complete_then_balance_and_payment(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"])
        out = self.assert_ok("complete", str(booking))
        self.assertIn(f"Completed booking {booking}.", out)
        balance = self.assert_ok("balance", str(ids["customer"]))
        self.assertIn("5000 cents", balance)
        self.assert_ok("pay", "--customer", str(ids["customer"]),
                       "--amount-cents", "5000",
                       "--booking", str(booking))
        balance = self.assert_ok("balance", str(ids["customer"]))
        self.assertIn("0 cents", balance)
        self.assertIn("settled", balance)

    def test_no_show_charges_deposit_as_fee_by_default(self):
        ids = self.setup_business(deposit_cents=1000)
        booking = self.book(ids, ids["customer"])
        out = self.assert_ok("no-show", str(booking))
        self.assertIn("no-show", out.lower())
        self.assertIn("1000 cents", out)
        balance = self.assert_ok("balance", str(ids["customer"]))
        self.assertIn("1000 cents", balance)

    def test_no_show_with_explicit_fee(self):
        ids = self.setup_business(deposit_cents=1000)
        booking = self.book(ids, ids["customer"])
        out = self.assert_ok("no-show", str(booking),
                             "--fee-cents", "2500")
        self.assertIn("2500 cents", out)
        balance = self.assert_ok("balance", str(ids["customer"]))
        self.assertIn("2500 cents", balance)

    def test_deposit_and_refund_move_balance(self):
        ids = self.setup_business(deposit_cents=1000)
        booking = self.book(ids, ids["customer"])
        out = self.assert_ok("deposit", str(booking))
        self.assertIn("1000 cents", out)
        balance = self.assert_ok("balance", str(ids["customer"]))
        self.assertIn("-1000 cents", balance)
        self.assert_ok("refund", "--customer", str(ids["customer"]),
                       "--amount-cents", "1000")
        balance = self.assert_ok("balance", str(ids["customer"]))
        self.assertIn("0 cents", balance)

    def test_reschedule_moves_booking(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"], "09:00")
        out = self.assert_ok("reschedule", str(booking),
                             "--date", DAY, "--start", "13:00")
        self.assertIn("13:00-14:00", out)
        listing = self.assert_ok("bookings", "--date", DAY)
        self.assertIn("13:00-14:00", listing)
        self.assertNotIn("09:00-10:00", listing)

    def test_failed_reschedule_keeps_original(self):
        ids = self.setup_business()
        first = self.book(ids, ids["customer"], "09:00")
        other = self.add_customer("Demo Noam")
        self.book(ids, other, "11:00")
        self.assert_error("reschedule", str(first),
                          "--date", DAY, "--start", "11:00")
        listing = self.assert_ok("bookings", "--date", DAY)
        self.assertIn("09:00-10:00", listing)

    def test_waitlist_add_list_cancel(self):
        ids = self.setup_business()
        out = self.assert_ok(
            "waitlist", "add", "--customer", str(ids["customer"]),
            "--service", str(ids["service"]), "--date", DAY,
            "--earliest", "10:00", "--latest", "12:00",
            "--resource", str(ids["resource"]),
        )
        entry = self.extract_id(r"Waitlist entry (\d+):", out)
        self.assertIn("[waiting]", self.assert_ok("waitlist", "list"))
        self.assert_ok("waitlist", "cancel", str(entry))
        listing = self.assert_ok("waitlist", "list")
        self.assertIn("[cancelled]", listing)

    def test_reminders_lists_confirmed_bookings(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"])
        out = self.assert_ok("reminders", "--date", DAY)
        self.assertIn(f"Booking {booking}:", out)


class TestReports(CliTestCase):
    def test_all_reports_render(self):
        ids = self.setup_business()
        booking = self.book(ids, ids["customer"])
        self.assert_ok("complete", str(booking))
        day = self.assert_ok("report", "day", "--date", DAY)
        self.assertIn("Demo Dana", day)
        utilization = self.assert_ok(
            "report", "utilization", "--from", DAY, "--to", DAY
        )
        self.assertIn("Demo Chair 1", utilization)
        statement = self.assert_ok(
            "report", "statement", "--customer", str(ids["customer"])
        )
        self.assertIn("Demo Dana", statement)
        waitlist = self.assert_ok("report", "waitlist")
        self.assertTrue(waitlist.strip())


class TestCsvInterchange(CliTestCase):
    def test_export_import_customers_round_trip(self):
        self.setup_business()
        export_path = str(Path(self._tmp.name) / "customers.csv")
        self.assert_ok("export", "customers", "--out", export_path)
        text = Path(export_path).read_text(encoding="utf-8")
        self.assertIn("Demo Dana", text)

        other_db = str(Path(self._tmp.name) / "other.db")
        self.assert_ok("init", db=other_db)
        out = self.assert_ok("import", "customers", export_path, db=other_db)
        self.assertIn("Imported 1 customers.", out)
        self.assertIn("Demo Dana",
                      self.assert_ok("customer", "list", db=other_db))

    def test_export_to_stdout_is_pure_csv(self):
        self.setup_business()
        out = self.assert_ok("export", "services")
        self.assertIn("Demo Haircut", out)
        self.assertNotIn("Exported", out)

    def test_import_bad_header_exits_2(self):
        self.assert_ok("init")
        bad = Path(self._tmp.name) / "bad.csv"
        bad.write_text("wrong,header\nDemo X,x\n", encoding="utf-8")
        self.assert_error("import", "customers", str(bad))

    def test_import_partial_rows_reports_errors_but_imports_good(self):
        self.setup_business()
        export_path = str(Path(self._tmp.name) / "customers.csv")
        self.assert_ok("export", "customers", "--out", export_path)
        lines = Path(export_path).read_text(encoding="utf-8").splitlines()
        # Append a malformed row (too few cells / bad email shape).
        lines.append("broken-row-without-commas")
        mixed = Path(self._tmp.name) / "mixed.csv"
        mixed.write_text("\n".join(lines) + "\n", encoding="utf-8")

        other_db = str(Path(self._tmp.name) / "other.db")
        self.assert_ok("init", db=other_db)
        code, out, err = self.run_cli(
            "import", "customers", str(mixed), db=other_db
        )
        self.assertEqual(code, 2, out + err)
        self.assertIn("Imported 1 customers.", out)
        self.assertIn("Row error:", err)
        self.assertIn("Demo Dana",
                      self.assert_ok("customer", "list", db=other_db))

    def test_import_missing_file_exits_2(self):
        self.assert_ok("init")
        self.assert_error(
            "import", "customers",
            str(Path(self._tmp.name) / "does-not-exist.csv"),
        )


class TestInputValidation(CliTestCase):
    def test_no_command_exits_2(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db])
        self.assertEqual(code, 2)

    def test_unknown_command_exits_2_without_traceback(self):
        self.assert_error("frobnicate")

    def test_help_exits_0(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("bookdesk", out.getvalue())

    def test_strict_time_format(self):
        ids = self.setup_business()
        for bad in ("9:00", "09:60", "25:00", "09:00:00", "24:00"):
            self.assert_error(
                "book", "--customer", str(ids["customer"]),
                "--service", str(ids["service"]),
                "--resource", str(ids["resource"]),
                "--date", DAY, "--start", bad,
            )

    def test_strict_date_format(self):
        ids = self.setup_business()
        for bad in ("01/03/2027", "2027-3-1", "2027-02-30", "1999-01-01"):
            self.assert_error(
                "slots", "--service", str(ids["service"]), "--date", bad,
            )

    def test_non_integer_cents_rejected(self):
        self.assert_ok("init")
        self.assert_error(
            "service", "add", "--name", "Demo Bad",
            "--duration-minutes", "60", "--price-cents", "49.99",
        )
        self.assert_error(
            "service", "add", "--name", "Demo Bad",
            "--duration-minutes", "60", "--price-cents", "5_000",
        )

    def test_unknown_ids_exit_2(self):
        self.setup_business()
        self.assert_error("balance", "9999")
        self.assert_error("cancel", "9999")
        self.assert_error("complete", "9999")

    def test_db_flag_after_subcommand(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["init", "--db", self.db])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("Initialized", out.getvalue())


class TestServe(CliTestCase):
    def test_serve_without_token_fails(self):
        self.assert_ok("init")
        with mock.patch.dict(os.environ, {}, clear=True):
            err = self.assert_error("serve")
        self.assertIn("BOOKDESK_TOKEN", err)

    def test_serve_with_short_token_fails(self):
        self.assert_ok("init")
        with mock.patch.dict(os.environ, {"BOOKDESK_TOKEN": "short"}):
            err = self.assert_error("serve")
        self.assertIn("BOOKDESK_TOKEN", err)

    def test_serve_token_is_not_a_cli_flag(self):
        # The token must never be accepted on the command line.
        self.assert_ok("init")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assert_error("serve", "--token", "x" * 32)


if __name__ == "__main__":
    unittest.main()
