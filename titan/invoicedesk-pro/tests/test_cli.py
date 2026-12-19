"""CLI tests for InvoiceDesk Pro (SPEC section 9).

Every test runs ``invoicedesk.cli.main`` in-process against a temporary
database.  Money expectations are hand-checked:

* Consulting line: 2 x 10000c = 20000c; 10% discount (1000 bps) = 2000c;
  net 18000c; 20% tax (2000 bps) on net = 3600c; gross 21600c.
* Hosting line: 1 x 5000c, no discount, no tax; gross 5000c.
* Document totals: net 23000c, tax 3600c, gross 26600c (USD 266.00).
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from invoicedesk.cli import main

CONSULTING_LINE = "Consulting|2|10000|1000|2000"
HOSTING_LINE = "Hosting|1|5000"


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.db = str(self.dir / "test.db")

    def run_cli(self, *args: str, db: str | None = None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(["--db", db or self.db, *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_ok(self, *args: str, db: str | None = None) -> str:
        code, out, err = self.run_cli(*args, db=db)
        self.assertEqual(code, 0, "args=%r stderr=%r stdout=%r" % (args, err, out))
        self.assertNotIn("Traceback", err)
        return out

    def add_client(self, name: str = "Acme Example Ltd", **extra: str) -> int:
        args = ["client", "add", "--name", name]
        for key, value in extra.items():
            args += ["--" + key.replace("_", "-"), value]
        out = self.assert_ok(*args)
        match = re.search(r"Client (\d+) created", out)
        self.assertIsNotNone(match, out)
        return int(match.group(1))

    def create_invoice(self, client_id: int, *lines: str) -> int:
        args = ["invoice", "create", "--client-id", str(client_id)]
        for line in lines or (CONSULTING_LINE, HOSTING_LINE):
            args += ["--line", line]
        out = self.assert_ok(*args)
        match = re.search(r"Invoice (\d+) created", out)
        self.assertIsNotNone(match, out)
        return int(match.group(1))

    def issue_invoice(self, invoice_id: int) -> str:
        return self.assert_ok("invoice", "issue", str(invoice_id))


class TestInitSeedDashboard(CliTestCase):
    def test_init_creates_database_and_is_idempotent(self):
        out = self.assert_ok("init")
        self.assertIn("Initialized database", out)
        self.assertTrue(Path(self.db).exists())
        self.assert_ok("init")  # second run must also succeed

    def test_seed_demo_then_dashboard(self):
        out = self.assert_ok("seed-demo")
        self.assertIn("fictional", out.lower())
        dashboard = self.assert_ok("dashboard")
        for key in ("clients", "items", "open_quotes", "issued_invoices",
                    "outstanding_by_currency", "overdue_count",
                    "draft_count", "active_templates"):
            self.assertIn(key, dashboard)

    def test_seed_demo_is_idempotent(self):
        self.assert_ok("seed-demo")
        first = self.assert_ok("dashboard")
        self.assert_ok("seed-demo")
        second = self.assert_ok("dashboard")
        self.assertEqual(first, second)

    def test_dashboard_on_empty_database(self):
        self.assert_ok("init")
        out = self.assert_ok("dashboard")
        self.assertIn("clients: 0", out)

    def test_db_option_after_subcommand(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(["init", "--db", self.db])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertTrue(Path(self.db).exists())

    def test_help_exits_zero(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("invoicedesk", stdout.getvalue())

    def test_no_command_is_usage_error(self):
        code, _out, err = self.run_cli()
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: "), err)

    def test_unknown_command_is_usage_error(self):
        code, _out, err = self.run_cli("frobnicate")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: "), err)
        self.assertNotIn("Traceback", err)


class TestClientsAndItems(CliTestCase):
    def test_client_crud(self):
        client_id = self.add_client(email="billing@example.com",
                                    payment_terms_days="14")
        listing = self.assert_ok("client", "list")
        self.assertIn("Acme Example Ltd", listing)
        self.assertIn("billing@example.com", listing)
        shown = self.assert_ok("client", "show", str(client_id))
        self.assertIn("name: Acme Example Ltd", shown)
        self.assertIn("payment_terms_days: 14", shown)
        self.assert_ok("client", "delete", str(client_id))
        self.assertNotIn("Acme Example Ltd", self.assert_ok("client", "list"))

    def test_client_show_missing_is_domain_error(self):
        code, _out, err = self.run_cli("client", "show", "999")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)
        self.assertNotIn("Traceback", err)

    def test_client_bad_email_is_domain_error(self):
        code, _out, err = self.run_cli(
            "client", "add", "--name", "Bad Email Co",
            "--email", "not-an-email")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_client_delete_with_document_conflicts(self):
        client_id = self.add_client()
        self.create_invoice(client_id)
        code, _out, err = self.run_cli("client", "delete", str(client_id))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_item_crud_and_active_filter(self):
        out = self.assert_ok("item", "add", "--sku", "CONS-01",
                             "--name", "Consulting hour",
                             "--unit-price-cents", "10000",
                             "--tax-bps", "2000")
        item_id = int(re.search(r"Item (\d+) created", out).group(1))
        self.assert_ok("item", "add", "--sku", "OLD-01", "--name", "Retired",
                       "--unit-price-cents", "100", "--inactive")
        listing = self.assert_ok("item", "list")
        self.assertIn("CONS-01", listing)
        self.assertIn("OLD-01", listing)
        active = self.assert_ok("item", "list", "--active-only")
        self.assertIn("CONS-01", active)
        self.assertNotIn("OLD-01", active)
        self.assert_ok("item", "delete", str(item_id))
        self.assertNotIn("CONS-01", self.assert_ok("item", "list"))

    def test_item_duplicate_sku_is_domain_error(self):
        self.assert_ok("item", "add", "--sku", "DUP-01", "--name", "One",
                       "--unit-price-cents", "100")
        code, _out, err = self.run_cli(
            "item", "add", "--sku", "DUP-01", "--name", "Two",
            "--unit-price-cents", "200")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_item_bad_sku_is_domain_error(self):
        code, _out, err = self.run_cli(
            "item", "add", "--sku", "bad sku!", "--name", "Nope",
            "--unit-price-cents", "100")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)


class TestQuoteToPaidFlow(CliTestCase):
    def test_full_quote_invoice_payment_flow(self):
        client_id = self.add_client()
        out = self.assert_ok(
            "quote", "create", "--client-id", str(client_id),
            "--line", CONSULTING_LINE, "--line", HOSTING_LINE)
        quote_id = int(re.search(r"Quote (\d+) created", out).group(1))
        # Hand-checked totals: net 23000, tax 3600, gross 26600.
        self.assertIn("net_cents: 23000", out)
        self.assertIn("tax_cents: 3600", out)
        self.assertIn("gross_cents: 26600", out)
        self.assertIn("USD 266.00", out)

        out = self.assert_ok("quote", "send", str(quote_id))
        self.assertRegex(out, r"QTE-\d{4}-0001")
        self.assert_ok("quote", "accept", str(quote_id))

        out = self.assert_ok("quote", "convert", str(quote_id))
        invoice_id = int(
            re.search(r"draft invoice (\d+)", out).group(1))
        self.assertIn("gross_cents: 26600", out)

        out = self.issue_invoice(invoice_id)
        self.assertRegex(out, r"INV-\d{4}-0001")
        self.assertIn("status: issued", out)
        self.assertIn("balance_cents: 26600", out)

        out = self.assert_ok("pay", str(invoice_id),
                             "--amount-cents", "10000",
                             "--method", "bank_transfer",
                             "--reference", "REF-EXAMPLE-1")
        self.assertIn("paid_cents: 10000", out)
        self.assertIn("balance_cents: 16600", out)
        self.assertIn("status: partially_paid", out)

        out = self.assert_ok("pay", str(invoice_id),
                             "--amount-cents", "16600", "--method", "card")
        self.assertIn("balance_cents: 0", out)
        self.assertIn("status: paid", out)

        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("status: paid", shown)
        self.assertIn("paid_cents: 26600", shown)

        payments = self.assert_ok("payments", str(invoice_id))
        self.assertIn("total_paid_cents: 26600", payments)
        self.assertIn("REF-EXAMPLE-1", payments)

        listing = self.assert_ok("invoice", "list")
        self.assertIn("paid", listing)
        self.assertIn("gross_cents 26600", listing)

    def test_quote_reject_flow(self):
        client_id = self.add_client()
        out = self.assert_ok("quote", "create", "--client-id", str(client_id),
                             "--line", HOSTING_LINE)
        quote_id = int(re.search(r"Quote (\d+) created", out).group(1))
        self.assert_ok("quote", "send", str(quote_id))
        out = self.assert_ok("quote", "reject", str(quote_id))
        self.assertIn("rejected", out)

    def test_accept_draft_quote_is_invalid_transition(self):
        client_id = self.add_client()
        out = self.assert_ok("quote", "create", "--client-id", str(client_id),
                             "--line", HOSTING_LINE)
        quote_id = int(re.search(r"Quote (\d+) created", out).group(1))
        code, _out, err = self.run_cli("quote", "accept", str(quote_id))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_invoice_issue_twice_is_invalid_transition(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id)
        self.issue_invoice(invoice_id)
        code, _out, err = self.run_cli("invoice", "issue", str(invoice_id))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_overpayment_is_domain_error(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        self.issue_invoice(invoice_id)
        code, _out, err = self.run_cli(
            "pay", str(invoice_id), "--amount-cents", "5001")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("balance_cents: 5000", shown)

    def test_pay_draft_invoice_is_domain_error(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        code, _out, err = self.run_cli(
            "pay", str(invoice_id), "--amount-cents", "100")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_void_unpaid_invoice(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        self.issue_invoice(invoice_id)
        out = self.assert_ok("invoice", "void", str(invoice_id))
        self.assertIn("voided", out)
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("status: void", shown)

    def test_void_paid_invoice_is_invalid_transition(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        self.issue_invoice(invoice_id)
        self.assert_ok("pay", str(invoice_id), "--amount-cents", "5000")
        code, _out, err = self.run_cli("invoice", "void", str(invoice_id))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_invoice_for_missing_client_is_domain_error(self):
        code, _out, err = self.run_cli(
            "invoice", "create", "--client-id", "4242",
            "--line", HOSTING_LINE)
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)


class TestCreditNotes(CliTestCase):
    def test_credit_note_reduces_balance_and_void_restores(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id)  # gross 26600
        self.issue_invoice(invoice_id)

        # Credit the hosting line in full: 5000c.
        out = self.assert_ok(
            "credit", "create", "--client-id", str(client_id),
            "--source-document-id", str(invoice_id),
            "--line", "Hosting credit|1|5000")
        credit_id = int(re.search(r"Credit note (\d+) created", out).group(1))
        out = self.assert_ok("credit", "issue", str(credit_id))
        self.assertRegex(out, r"CRN-\d{4}-0001")

        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("credited_cents: 5000", shown)
        self.assertIn("balance_cents: 21600", shown)

        self.assert_ok("pay", str(invoice_id), "--amount-cents", "21600")
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("status: paid", shown)

    def test_void_credit_note_restores_balance(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        self.issue_invoice(invoice_id)
        out = self.assert_ok(
            "credit", "create", "--client-id", str(client_id),
            "--invoice-id", str(invoice_id),  # alias flag
            "--line", "Partial credit|1|2000")
        credit_id = int(re.search(r"Credit note (\d+) created", out).group(1))
        self.assert_ok("credit", "issue", str(credit_id))
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("balance_cents: 3000", shown)
        self.assert_ok("credit", "void", str(credit_id))
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("credited_cents: 0", shown)
        self.assertIn("balance_cents: 5000", shown)

    def test_credit_exceeding_invoice_is_domain_error(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        self.issue_invoice(invoice_id)
        out = self.assert_ok(
            "credit", "create", "--client-id", str(client_id),
            "--source-document-id", str(invoice_id),
            "--line", "Too much|1|5001")
        credit_id = int(re.search(r"Credit note (\d+) created", out).group(1))
        code, _out, err = self.run_cli("credit", "issue", str(credit_id))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)


class TestTemplates(CliTestCase):
    def test_template_create_list_generate(self):
        client_id = self.add_client()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        out = self.assert_ok(
            "template", "create", "--client-id", str(client_id),
            "--name", "Monthly hosting", "--frequency", "monthly",
            "--next-run", yesterday, "--line", HOSTING_LINE)
        self.assertIn("Template", out)
        listing = self.assert_ok("template", "list")
        self.assertIn("Monthly hosting", listing)

        out = self.assert_ok("template", "generate")
        self.assertIn("generated_count: 1", out)
        # Generation is idempotent: a second run creates nothing new.
        out = self.assert_ok("template", "generate")
        self.assertIn("generated_count: 0", out)
        invoices = self.assert_ok("invoice", "list")
        self.assertIn("gross_cents 5000", invoices)

    def test_template_bad_frequency_is_usage_error(self):
        client_id = self.add_client()
        code, _out, err = self.run_cli(
            "template", "create", "--client-id", str(client_id),
            "--name", "Bad", "--frequency", "daily",
            "--next-run", date.today().isoformat(),
            "--line", HOSTING_LINE)
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: "), err)


class TestReports(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client_id = self.add_client()
        self.invoice_id = self.create_invoice(self.client_id)
        self.issue_invoice(self.invoice_id)
        self.assert_ok("pay", str(self.invoice_id),
                       "--amount-cents", "10000")

    def test_report_dashboard(self):
        out = self.assert_ok("report", "dashboard")
        self.assertIn("#", out)  # Markdown heading

    def test_report_aging_and_dunning(self):
        for name in ("aging", "dunning"):
            with self.subTest(report=name):
                out = self.assert_ok("report", name)
                self.assertTrue(out.strip())

    def test_report_revenue_and_tax_current_year(self):
        year = str(date.today().year)
        for name in ("revenue", "tax"):
            with self.subTest(report=name):
                out = self.assert_ok("report", name, "--year", year)
                self.assertTrue(out.strip())

    def test_report_statement(self):
        out = self.assert_ok("report", "statement", str(self.client_id))
        self.assertIn("Acme Example Ltd", out)

    def test_report_document(self):
        out = self.assert_ok("report", "document", str(self.invoice_id))
        self.assertRegex(out, r"INV-\d{4}-0001")

    def test_report_statement_missing_client(self):
        code, _out, err = self.run_cli("report", "statement", "999")
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_report_escapes_markdown_in_client_name(self):
        client_id = self.add_client("[click](https://example.invalid)")
        out = self.assert_ok("report", "statement", str(client_id))
        self.assertNotIn("[click](https://example.invalid)", out)


class TestCsvRoundTrip(CliTestCase):
    def test_clients_export_import_round_trip(self):
        self.add_client("Round Trip Ltd", email="rt@example.com")
        exported = self.assert_ok("export", "clients")
        self.assertTrue(exported.startswith(
            "name,email,phone,address,tax_id,payment_terms_days,notes"))
        self.assertIn("Round Trip Ltd", exported)

        csv_path = self.dir / "clients.csv"
        self.assert_ok("export", "clients", "--output", str(csv_path))
        other_db = str(self.dir / "other.db")
        out = self.assert_ok("import", "clients", str(csv_path), db=other_db)
        self.assertIn("imported: 1", out)
        listing = self.assert_ok("client", "list", db=other_db)
        self.assertIn("Round Trip Ltd", listing)
        self.assertIn("rt@example.com", listing)

    def test_items_export_import_round_trip(self):
        self.assert_ok("item", "add", "--sku", "RT-01", "--name", "Widget",
                       "--unit-price-cents", "1234", "--tax-bps", "1000")
        exported = self.assert_ok("export", "items")
        self.assertTrue(exported.startswith(
            "sku,name,unit_price_cents,tax_bps,active"))
        csv_path = self.dir / "items.csv"
        csv_path.write_text(exported, encoding="utf-8")
        other_db = str(self.dir / "other.db")
        out = self.assert_ok("import", "items", str(csv_path), db=other_db)
        self.assertIn("imported: 1", out)
        self.assertIn("RT-01", self.assert_ok("item", "list", db=other_db))

    def test_export_invoices_csv(self):
        client_id = self.add_client()
        invoice_id = self.create_invoice(client_id, HOSTING_LINE)
        self.issue_invoice(invoice_id)
        exported = self.assert_ok("export", "invoices")
        self.assertRegex(exported, r"INV-\d{4}-0001")
        self.assertIn("5000", exported)

    def test_export_neutralizes_formula_injection(self):
        self.add_client("=2+5+cmd|' /C calc'!A0")
        exported = self.assert_ok("export", "clients")
        self.assertNotIn("\n=2+5", exported)
        self.assertIn("'=2+5", exported)

    def test_import_bad_rows_reported_good_rows_imported(self):
        csv_path = self.dir / "mixed.csv"
        csv_path.write_text(
            "name,email,phone,address,tax_id,payment_terms_days,notes\n"
            "Good Co,good@example.com,,,,30,\n"
            "Bad Co,not-an-email,,,,30,\n",
            encoding="utf-8")
        code, out, err = self.run_cli("import", "clients", str(csv_path))
        self.assertEqual(code, 1)
        self.assertIn("imported: 1", out)
        self.assertIn("Error: ", err)
        self.assertIn("Good Co", self.assert_ok("client", "list"))

    def test_import_wrong_header_is_domain_error(self):
        csv_path = self.dir / "wrong.csv"
        csv_path.write_text("foo,bar\n1,2\n", encoding="utf-8")
        code, _out, err = self.run_cli("import", "clients", str(csv_path))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_import_missing_file_is_usage_error(self):
        code, _out, err = self.run_cli(
            "import", "clients", str(self.dir / "nope.csv"))
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: "), err)
        self.assertNotIn("Traceback", err)


class TestLineParsing(CliTestCase):
    def test_bad_line_values_are_usage_errors(self):
        client_id = self.add_client()
        bad_lines = [
            "Only description",
            "Desc|1",
            "Desc|1|100|0|0|extra",
            "|1|100",
            "Desc|two|100",
            "Desc|1.5|100",
            "Desc|-1|100",
            "Desc|1|-100",
            "Desc||100",
            "Desc|1|",
            "Desc|+1|100",
        ]
        for bad in bad_lines:
            with self.subTest(line=bad):
                code, _out, err = self.run_cli(
                    "invoice", "create", "--client-id", str(client_id),
                    "--line", bad)
                self.assertEqual(code, 2, "line=%r err=%r" % (bad, err))
                self.assertTrue(err.startswith("Error: "), err)
                self.assertNotIn("Traceback", err)

    def test_line_range_errors_are_domain_errors(self):
        client_id = self.add_client()
        for bad in ("Desc|0|100", "Desc|1|100|10001", "Desc|1|100|0|10001"):
            with self.subTest(line=bad):
                code, _out, err = self.run_cli(
                    "invoice", "create", "--client-id", str(client_id),
                    "--line", bad)
                self.assertEqual(code, 1, "line=%r err=%r" % (bad, err))
                self.assertTrue(err.startswith("Error: "), err)

    def test_missing_line_is_usage_error(self):
        client_id = self.add_client()
        code, _out, err = self.run_cli(
            "invoice", "create", "--client-id", str(client_id))
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: "), err)

    def test_line_with_optional_fields_omitted(self):
        client_id = self.add_client()
        # 4-field form: discount given, tax defaults to 0.
        # 2 x 1000c = 2000c; 25% discount = 500c; net/gross 1500c.
        invoice_id = self.create_invoice(client_id, "Work|2|1000|2500")
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("net_cents: 1500", shown)
        self.assertIn("tax_cents: 0", shown)
        self.assertIn("gross_cents: 1500", shown)

    def test_half_up_rounding_per_line(self):
        client_id = self.add_client()
        # 1 x 333c, 50% tax: 333 * 5000 / 10000 = 166.5 -> 167 (half-up).
        invoice_id = self.create_invoice(client_id, "Odd|1|333|0|5000")
        shown = self.assert_ok("invoice", "show", str(invoice_id))
        self.assertIn("tax_cents: 167", shown)
        self.assertIn("gross_cents: 500", shown)


class TestServeGuard(CliTestCase):
    def test_serve_without_token_fails_cleanly(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, _out, err = self.run_cli("serve")
        self.assertEqual(code, 2)
        self.assertIn("INVOICEDESK_TOKEN", err)
        self.assertTrue(err.startswith("Error: "), err)
        self.assertNotIn("Traceback", err)

    def test_serve_with_short_token_fails_cleanly(self):
        with mock.patch.dict(os.environ, {"INVOICEDESK_TOKEN": "short"}):
            code, _out, err = self.run_cli("serve", "--port", "8765")
        self.assertEqual(code, 2)
        self.assertIn("INVOICEDESK_TOKEN", err)
        self.assertNotIn("Traceback", err)

    def test_serve_bad_port_is_usage_error(self):
        env = {"INVOICEDESK_TOKEN": "x" * 32}
        with mock.patch.dict(os.environ, env):
            code, _out, err = self.run_cli("serve", "--port", "99999")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Error: "), err)


if __name__ == "__main__":
    unittest.main()
