"""CLI tests for PropertyDesk Pro (Builder D).

Every test drives ``propertydesk.cli.main(argv)`` against a temporary
database and asserts exit codes plus stdout/stderr content. Domain
errors must exit 1 with an ``error: `` prefix and no traceback;
argparse usage errors exit 2 (SystemExit); success exits 0.
"""

from __future__ import annotations

import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "src"))

from propertydesk.cli import build_parser, main  # noqa: E402


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "test.db")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual(code, 0, f"{argv} -> {code}: {err}")
        return out

    def fails(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual(code, 1, f"{argv} -> {code}: {out} {err}")
        self.assertTrue(err.startswith("error: "), err)
        self.assertNotIn("Traceback", err)
        return err

    def seed_portfolio(self):
        """One property, two units, two tenants; returns nothing."""
        self.ok("property-add", "--name", "Maple Court",
                "--address", "1 Example Street", "--city", "Example City",
                "--kind", "residential", "--created-on", "2026-01-01")
        self.ok("unit-add", "--property-id", "1", "--label", "1A",
                "--bedrooms", "2", "--bathrooms", "1", "--area-sqm", "70",
                "--monthly-rent-cents", "120000")
        self.ok("unit-add", "--property-id", "1", "--label", "1B",
                "--bedrooms", "1", "--bathrooms", "1", "--area-sqm", "50",
                "--monthly-rent-cents", "100000")
        self.ok("tenant-add", "--name", "Example Tenant",
                "--email", "tenant@example.invalid")
        self.ok("tenant-add", "--name", "Second Tenant")

    def seed_lease(self, **overrides):
        args = {
            "--unit-id": "1", "--tenant-id": "1",
            "--start-on": "2026-01-01", "--end-on": "2026-12-31",
            "--monthly-rent-cents": "120000",
            "--deposit-cents": "240000", "--rent-due-day": "1",
        }
        args.update(overrides)
        flat = ["lease-add"]
        for key, value in args.items():
            if value is not None:
                flat += [key, value]
        return self.ok(*flat)


class TestInitDemoDashboard(CliTestCase):
    def test_init_creates_database_and_shows_counts(self):
        out = self.ok("init")
        self.assertIn("Initialized PropertyDesk database", out)
        self.assertIn("properties=0", out)
        self.assertTrue(Path(self.db).exists())

    def test_init_is_idempotent(self):
        self.ok("init")
        self.ok("demo")
        out = self.ok("init")
        self.assertIn("properties=2", out)

    def test_demo_seeds_labelled_data(self):
        out = self.ok("demo")
        self.assertIn("DEMO", out)
        self.assertIn("properties=2", out)
        self.assertIn("units=4", out)
        listing = self.ok("property-list")
        self.assertIn("DEMO Maple Court", listing)

    def test_demo_refuses_second_run(self):
        self.ok("demo")
        self.fails("demo")

    def test_demo_refuses_over_existing_data(self):
        self.seed_portfolio()
        self.fails("demo")

    def test_dashboard_on_demo(self):
        self.ok("demo")
        out = self.ok("dashboard", "--as-of", "2026-04-15")
        self.assertIn("arrears_count=1", out)
        self.assertIn("arrears_total_cents=120000", out)
        self.assertIn("contracted_monthly_rent_cents=420000", out)
        self.assertIn("deposits_held_cents=740000", out)
        self.assertIn("open_maintenance_count=1", out)
        self.assertIn("urgent_maintenance_count=1", out)

    def test_dashboard_empty_database(self):
        out = self.ok("dashboard", "--as-of", "2026-04-15")
        self.assertIn("arrears_count=0", out)

    def test_dashboard_rejects_bad_as_of(self):
        self.fails("dashboard", "--as-of", "2026-02-30")
        self.fails("dashboard", "--as-of", "not-a-date")


class TestPropertiesUnitsTenants(CliTestCase):
    def test_property_add_and_list(self):
        out = self.ok("property-add", "--name", "Maple Court",
                      "--address", "1 Example Street",
                      "--city", "Example City", "--kind", "mixed",
                      "--created-on", "2026-01-01")
        self.assertIn("id=1", out)
        self.assertIn("kind=mixed", out)
        self.assertIn("Maple Court", self.ok("property-list"))
        self.assertIn("No properties.",
                      self.ok("property-list", "--status", "archived"))

    def test_property_add_defaults_created_on(self):
        out = self.ok("property-add", "--name", "P", "--address", "A",
                      "--city", "C")
        self.assertIn("kind=residential", out)
        self.assertIn("created_on=", out)

    def test_property_add_rejects_blank_name(self):
        self.fails("property-add", "--name", "  ", "--address", "A",
                   "--city", "C")

    def test_unit_add_money_formatted_and_raw(self):
        self.seed_portfolio()
        out = self.ok("unit-list", "--property-id", "1")
        self.assertIn("monthly_rent=1200.00", out)
        self.assertIn("monthly_rent_cents=120000", out)
        self.assertIn("status=vacant", out)

    def test_unit_add_rent_cents_alias(self):
        self.ok("property-add", "--name", "P", "--address", "A",
                "--city", "C")
        out = self.ok("unit-add", "--property-id", "1", "--label", "9",
                      "--rent-cents", "50000")
        self.assertIn("monthly_rent_cents=50000", out)

    def test_unit_label_unique_per_property(self):
        self.seed_portfolio()
        self.fails("unit-add", "--property-id", "1", "--label", "1A",
                   "--monthly-rent-cents", "1")

    def test_unit_add_unknown_property_fails(self):
        self.fails("unit-add", "--property-id", "99", "--label", "1A",
                   "--monthly-rent-cents", "100")

    def test_unit_add_negative_rent_fails(self):
        self.seed_portfolio()
        self.fails("unit-add", "--property-id", "1", "--label", "2A",
                   "--monthly-rent-cents", "-5")

    def test_unit_list_status_filter(self):
        self.seed_portfolio()
        self.assertIn("No units.",
                      self.ok("unit-list", "--status", "occupied"))
        self.assertIn("label=1A",
                      self.ok("unit-list", "--status", "vacant"))

    def test_tenant_add_and_list(self):
        out = self.ok("tenant-add", "--name", "Example Tenant",
                      "--email", "tenant@example.invalid",
                      "--phone", "+1 (555) 010-2030")
        self.assertIn("id=1", out)
        self.assertIn("status=active", out)
        self.assertIn("Example Tenant", self.ok("tenant-list"))

    def test_tenant_add_rejects_bad_email(self):
        self.fails("tenant-add", "--name", "T", "--email", "not-an-email")

    def test_tenant_add_rejects_bad_phone(self):
        self.fails("tenant-add", "--name", "T", "--phone", "call-me!")

    def test_stored_text_cannot_forge_lines(self):
        out = self.ok("property-add", "--name", "A\\B", "--address", "X",
                      "--city", "C")
        self.assertIn("A\\\\B", out)
        self.assertEqual(out.count("\n"), 1)

    def test_control_characters_rejected(self):
        self.fails("tenant-add", "--name", "Bad\nName")


class TestLeasesPayments(CliTestCase):
    def test_lease_add_activates_and_occupies_unit(self):
        self.seed_portfolio()
        out = self.seed_lease()
        self.assertIn("status=active", out)
        self.assertIn("deposit=2400.00", out)
        units = self.ok("unit-list", "--status", "occupied")
        self.assertIn("label=1A", units)

    def test_overlapping_active_lease_refused(self):
        self.seed_portfolio()
        self.seed_lease()
        self.fails("lease-add", "--unit-id", "1", "--tenant-id", "2",
                   "--start-on", "2026-06-01", "--end-on", "2027-05-31",
                   "--monthly-rent-cents", "120000")

    def test_draft_lease_skips_overlap_then_activation_conflicts(self):
        self.seed_portfolio()
        self.seed_lease()
        out = self.ok("lease-add", "--unit-id", "1", "--tenant-id", "2",
                      "--start-on", "2026-06-01", "--end-on", "2027-05-31",
                      "--monthly-rent-cents", "120000", "--draft")
        self.assertIn("status=draft", out)
        self.fails("lease-activate", "2")

    def test_lease_end_frees_unit(self):
        self.seed_portfolio()
        self.seed_lease()
        out = self.ok("lease-end", "1")
        self.assertIn("status=ended", out)
        self.assertIn("label=1A",
                      self.ok("unit-list", "--status", "vacant"))

    def test_lease_end_terminated(self):
        self.seed_portfolio()
        self.seed_lease()
        out = self.ok("lease-end", "1", "--terminated")
        self.assertIn("status=terminated", out)

    def test_lease_list_filters(self):
        self.seed_portfolio()
        self.seed_lease()
        self.assertIn("id=1", self.ok("lease-list", "--status", "active"))
        self.assertIn("No leases.",
                      self.ok("lease-list", "--status", "draft"))
        self.assertIn("id=1", self.ok("lease-list", "--tenant-id", "1"))

    def test_lease_add_end_before_start_fails(self):
        self.seed_portfolio()
        self.fails("lease-add", "--unit-id", "1", "--tenant-id", "1",
                   "--start-on", "2026-12-31", "--end-on", "2026-01-01",
                   "--monthly-rent-cents", "120000")

    def test_lease_add_rent_due_day_bounds(self):
        self.seed_portfolio()
        self.fails("lease-add", "--unit-id", "1", "--tenant-id", "1",
                   "--start-on", "2026-01-01", "--end-on", "2026-12-31",
                   "--monthly-rent-cents", "120000",
                   "--rent-due-day", "29")

    def test_payment_add_defaults_period_to_paid_month(self):
        self.seed_portfolio()
        self.seed_lease()
        out = self.ok("payment-add", "--lease-id", "1",
                      "--amount-cents", "120000",
                      "--paid-on", "2026-01-03", "--method", "bank",
                      "--reference", "January rent")
        self.assertIn("period=2026-01", out)
        self.assertIn("amount=1200.00", out)

    def test_payment_explicit_period_and_list_filter(self):
        self.seed_portfolio()
        self.seed_lease()
        self.ok("payment-add", "--lease-id", "1",
                "--amount-cents", "120000", "--paid-on", "2025-12-28",
                "--period", "2026-01")
        self.assertIn("period=2026-01",
                      self.ok("payment-list", "--period", "2026-01"))
        self.assertIn("No payments.",
                      self.ok("payment-list", "--period", "2026-02"))

    def test_payment_period_outside_lease_fails(self):
        self.seed_portfolio()
        self.seed_lease()
        self.fails("payment-add", "--lease-id", "1",
                   "--amount-cents", "120000", "--paid-on", "2027-01-05",
                   "--period", "2027-01")

    def test_payment_on_draft_lease_fails(self):
        self.seed_portfolio()
        self.ok("lease-add", "--unit-id", "1", "--tenant-id", "1",
                "--start-on", "2026-01-01", "--end-on", "2026-12-31",
                "--monthly-rent-cents", "120000", "--draft")
        self.fails("payment-add", "--lease-id", "1",
                   "--amount-cents", "120000", "--paid-on", "2026-01-01")

    def test_payment_zero_amount_fails(self):
        self.seed_portfolio()
        self.seed_lease()
        self.fails("payment-add", "--lease-id", "1",
                   "--amount-cents", "0", "--paid-on", "2026-01-01")

    def test_balance_and_arrears(self):
        self.seed_portfolio()
        self.seed_lease()
        self.ok("payment-add", "--lease-id", "1",
                "--amount-cents", "120000", "--paid-on", "2026-01-01")
        out = self.ok("balance", "--lease-id", "1",
                      "--as-of", "2026-02-15")
        self.assertIn("expected_cents=240000", out)
        self.assertIn("paid_cents=120000", out)
        self.assertIn("arrears_cents=120000", out)
        arrears = self.ok("arrears", "--as-of", "2026-02-15")
        self.assertIn("Example Tenant", arrears)
        self.assertIn("arrears=1200.00", arrears)

    def test_no_arrears_when_paid_up(self):
        self.seed_portfolio()
        self.seed_lease()
        self.ok("payment-add", "--lease-id", "1",
                "--amount-cents", "240000", "--paid-on", "2026-01-01",
                "--period", "2026-01")
        self.assertIn("No arrears.",
                      self.ok("arrears", "--as-of", "2026-02-15"))

    def test_balance_unknown_lease_fails(self):
        self.fails("balance", "--lease-id", "42", "--as-of", "2026-01-01")

    def test_expiring_window(self):
        self.seed_portfolio()
        self.seed_lease(**{"--end-on": "2026-03-31"})
        out = self.ok("expiring", "--as-of", "2026-02-15",
                      "--within-days", "60")
        self.assertIn("lease_id=1", out)
        self.assertIn("No leases expiring",
                      self.ok("expiring", "--as-of", "2026-01-01",
                              "--within-days", "30"))

    def test_vacancy(self):
        self.seed_portfolio()
        self.seed_lease()
        out = self.ok("vacancy")
        self.assertIn("total_units=2", out)
        self.assertIn("vacant_units=1", out)
        self.assertIn("vacancy_rate_pct=50.0", out)
        self.assertIn("potential_monthly_rent_cents=220000", out)
        self.assertIn("contracted_monthly_rent_cents=120000", out)

    def test_vacancy_empty(self):
        out = self.ok("vacancy")
        self.assertIn("total_units=0", out)
        self.assertIn("vacancy_rate_pct=0.0", out)


class TestMaintenanceExpenses(CliTestCase):
    def test_maintenance_add_list_resolve(self):
        self.seed_portfolio()
        out = self.ok("maintenance-add", "--unit-id", "1",
                      "--title", "Leaking tap", "--priority", "urgent",
                      "--reported-on", "2026-04-10")
        self.assertIn("status=open", out)
        self.assertIn("Leaking tap", self.ok("maintenance-list", "--open"))
        resolved = self.ok("maintenance-resolve", "1",
                           "--resolved-on", "2026-04-12",
                           "--cost-cents", "15000",
                           "--vendor", "Example Plumbing")
        self.assertIn("status=resolved", resolved)
        self.assertIn("cost=150.00", resolved)
        self.assertIn("No maintenance requests.",
                      self.ok("maintenance-list", "--open"))

    def test_maintenance_open_urgent_first(self):
        self.seed_portfolio()
        self.ok("maintenance-add", "--unit-id", "1", "--title", "Low one",
                "--priority", "low", "--reported-on", "2026-04-01")
        self.ok("maintenance-add", "--unit-id", "1", "--title", "Urgent one",
                "--priority", "urgent", "--reported-on", "2026-04-10")
        out = self.ok("maintenance-list", "--open")
        self.assertLess(out.index("Urgent one"), out.index("Low one"))

    def test_maintenance_resolve_twice_fails(self):
        self.seed_portfolio()
        self.ok("maintenance-add", "--unit-id", "1", "--title", "Tap",
                "--reported-on", "2026-04-10")
        self.ok("maintenance-resolve", "1", "--resolved-on", "2026-04-12")
        self.fails("maintenance-resolve", "1",
                   "--resolved-on", "2026-04-13")

    def test_maintenance_resolve_before_reported_fails(self):
        self.seed_portfolio()
        self.ok("maintenance-add", "--unit-id", "1", "--title", "Tap",
                "--reported-on", "2026-04-10")
        self.fails("maintenance-resolve", "1",
                   "--resolved-on", "2026-04-01")

    def test_expense_add_and_pnl(self):
        self.seed_portfolio()
        self.seed_lease()
        self.ok("payment-add", "--lease-id", "1",
                "--amount-cents", "120000", "--paid-on", "2026-01-01")
        out = self.ok("expense-add", "--property-id", "1",
                      "--category", "insurance",
                      "--amount-cents", "60000",
                      "--incurred-on", "2026-01-10",
                      "--vendor", "Example Insurer")
        self.assertIn("category=insurance", out)
        pnl = self.ok("pnl", "--property-id", "1",
                      "--from", "2026-01", "--to", "2026-01")
        self.assertIn("rent_collected_cents=120000", pnl)
        self.assertIn("expenses_cents=60000", pnl)
        self.assertIn("net_cents=60000", pnl)

    def test_expense_unit_must_belong_to_property(self):
        self.seed_portfolio()
        self.ok("property-add", "--name", "Other", "--address", "2 St",
                "--city", "Example City")
        self.fails("expense-add", "--property-id", "2", "--unit-id", "1",
                   "--category", "repairs", "--amount-cents", "100",
                   "--incurred-on", "2026-01-10")

    def test_pnl_rejects_bad_period(self):
        self.seed_portfolio()
        self.fails("pnl", "--property-id", "1",
                   "--from", "2026-13", "--to", "2026-12")


class TestReports(CliTestCase):
    def test_each_report_kind_prints_markdown(self):
        self.ok("demo")
        for kind in ("dashboard", "arrears", "expiring", "vacancy",
                     "maintenance"):
            out = self.ok("report", kind, "--as-of", "2026-04-15")
            self.assertIn("#", out, kind)

    def test_arrears_report_shows_demo_arrears(self):
        self.ok("demo")
        out = self.ok("report", "arrears", "--as-of", "2026-04-15")
        self.assertIn("1200.00", out)
        self.assertIn("DEMO", out)


class TestCsv(CliTestCase):
    def test_export_to_stdout_has_exact_header(self):
        self.seed_portfolio()
        out = self.ok("export", "properties")
        self.assertTrue(out.startswith(
            "id,name,address,city,kind,status,created_on"), out)
        self.assertIn("Maple Court", out)

    def test_export_out_file_owner_only(self):
        self.seed_portfolio()
        target = str(Path(self._tmp.name) / "tenants.csv")
        out = self.ok("export", "tenants", "--out", target)
        self.assertIn("Exported tenants", out)
        self.assertIn("Example Tenant", Path(target).read_text())
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(target).st_mode)
            self.assertEqual(mode, 0o600)

    def test_import_tenants_round_trip(self):
        self.seed_portfolio()
        exported = self.ok("export", "tenants")
        source = Path(self._tmp.name) / "in.csv"
        source.write_text(exported)
        other = str(Path(self._tmp.name) / "other.db")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", other, "import", "tenants", str(source)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("imported=2", out.getvalue())

    def test_import_row_errors_exit_1_but_valid_rows_import(self):
        source = Path(self._tmp.name) / "tenants.csv"
        source.write_text(
            "id,name,email,phone,status\n"
            "1,Good Tenant,good@example.invalid,,active\n"
            "2,Bad Tenant,not-an-email,,active\n")
        code, out, err = self.run_cli("import", "tenants", str(source))
        self.assertEqual(code, 1)
        self.assertIn("imported=1", out)
        self.assertIn("error: row", err)
        self.assertIn("Good Tenant", self.ok("tenant-list"))

    def test_import_bad_header_fails(self):
        source = Path(self._tmp.name) / "bad.csv"
        source.write_text("name,email\nX,x@example.invalid\n")
        self.fails("import", "tenants", str(source))

    def test_import_missing_file_fails_cleanly(self):
        self.fails("import", "tenants",
                   str(Path(self._tmp.name) / "nope.csv"))

    def test_import_from_stdin(self):
        text = ("id,name,email,phone,status\n"
                "1,Stdin Tenant,stdin@example.invalid,,active\n")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(text)), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", self.db, "import", "tenants", "-"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("Stdin Tenant", self.ok("tenant-list"))

    def test_export_units_and_payments_headers(self):
        self.seed_portfolio()
        self.seed_lease()
        self.ok("payment-add", "--lease-id", "1",
                "--amount-cents", "120000", "--paid-on", "2026-01-01")
        self.assertTrue(self.ok("export", "units").startswith(
            "id,property_id,label,bedrooms,bathrooms,area_sqm,"
            "monthly_rent_cents,status"))
        self.assertTrue(self.ok("export", "payments").startswith(
            "id,lease_id,amount_cents,paid_on,period,method,reference"))


class TestServeGuards(CliTestCase):
    def test_serve_non_loopback_without_token_refused(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.fails("serve", "--host", "0.0.0.0", "--port", "8765")

    def test_serve_custom_token_env_name_checked(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            err = self.fails("serve", "--host", "0.0.0.0",
                             "--token-env", "MY_TOKEN")
            self.assertIn("MY_TOKEN", err)

    def test_serve_rejects_bad_token_env_name(self):
        self.fails("serve", "--token-env", "not a var!")

    def test_serve_rejects_bad_port(self):
        self.fails("serve", "--port", "0")
        self.fails("serve", "--port", "70000")

    def test_token_never_accepted_as_argument(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "serve", "--token", "secret"])
        self.assertEqual(ctx.exception.code, 2)


class TestArgparseContract(CliTestCase):
    def test_no_command_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db])
        self.assertEqual(ctx.exception.code, 2)

    def test_unknown_command_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "frobnicate"])
        self.assertEqual(ctx.exception.code, 2)

    def test_help_exits_zero_and_documents_cents(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("integer cents", out.getvalue())

    def test_serve_help_documents_token_env(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                main(["serve", "--help"])
        self.assertIn("PROPERTYDESK_TOKEN", out.getvalue())

    def test_non_integer_money_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "unit-add", "--property-id", "1",
                      "--label", "1A",
                      "--monthly-rent-cents", "1200.00"])
        self.assertEqual(ctx.exception.code, 2)

    def test_absurd_integer_is_usage_error_not_traceback(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "balance",
                      "--lease-id", "9" * 40])
        self.assertEqual(ctx.exception.code, 2)

    def test_bad_choice_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "property-add", "--name", "P",
                      "--address", "A", "--city", "C",
                      "--kind", "castle"])
        self.assertEqual(ctx.exception.code, 2)

    def test_parser_has_all_spec_subcommands(self):
        parser = build_parser()
        subparsers = [
            action for action in parser._actions
            if isinstance(action, type(parser._subparsers))
            or action.__class__.__name__ == "_SubParsersAction"
        ]
        names = set()
        for action in subparsers:
            names.update(action.choices)
        expected = {
            "init", "demo", "dashboard", "property-add", "property-list",
            "unit-add", "unit-list", "tenant-add", "tenant-list",
            "lease-add", "lease-list", "lease-activate", "lease-end",
            "payment-add", "payment-list", "balance", "arrears",
            "expiring", "vacancy", "maintenance-add", "maintenance-list",
            "maintenance-resolve", "expense-add", "pnl", "report",
            "export", "import", "serve",
        }
        self.assertTrue(expected.issubset(names),
                        f"missing: {expected - names}")


class TestPackageEntryPoints(CliTestCase):
    def test_package_version_and_exports(self):
        import propertydesk

        self.assertEqual(propertydesk.__version__, "1.0.0")
        self.assertTrue(hasattr(propertydesk, "PropertyService"))
        self.assertTrue(hasattr(propertydesk, "Lease"))

    def test_python_dash_m_entry_point(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        env = dict(os.environ, PYTHONPATH=src)
        proc = subprocess.run(
            [sys.executable, "-m", "propertydesk", "--db", self.db,
             "init"],
            capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Initialized PropertyDesk database", proc.stdout)

    def test_default_db_name(self):
        parser = build_parser()
        args = parser.parse_args(["init"])
        self.assertEqual(args.db, "propertydesk.db")


if __name__ == "__main__":
    unittest.main()
