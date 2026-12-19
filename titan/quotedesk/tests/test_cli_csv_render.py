import contextlib
import io
import os
import tempfile
import unittest
from datetime import date

from quotedesk.cli import main
from quotedesk.io_csv import (export_catalog_csv, export_quotes_csv,
                              import_catalog_csv, import_quotes_csv)
from quotedesk.pdf import quote_pdf_bytes, text_pdf_bytes
from quotedesk.render import logo_data_uri, render_quote_html
from quotedesk.services import QuoteService
from quotedesk.store import Store

TODAY = date(2026, 12, 19)


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "q.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()


class CliTests(CliTestCase):
    def test_init(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("initialized", out)

    def test_seed_and_dashboard(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("הצעות מחיר: 5", out)

    def test_profile_set_show(self):
        self.run_cli("profile", "set", "--business-name", "Or Electric",
                     "--dealer-number", "512345678")
        _, out, _ = self.run_cli("profile", "show")
        self.assertIn("Or Electric", out)

    def test_catalog_add_list(self):
        self.run_cli("catalog", "add", "Visit", "350", "--unit", "visit")
        _, out, _ = self.run_cli("catalog", "list")
        self.assertIn("Visit", out)
        self.assertIn("350.00", out)

    def test_catalog_update_delete(self):
        self.run_cli("catalog", "add", "Visit", "350")
        code, _, _ = self.run_cli("catalog", "update", "1",
                                  "--unit-price", "400")
        self.assertEqual(code, 0)
        _, out, _ = self.run_cli("catalog", "list")
        self.assertIn("400.00", out)
        self.run_cli("catalog", "delete", "1")
        _, out, _ = self.run_cli("catalog", "list")
        self.assertNotIn("Visit", out)

    def test_quote_create_free_text(self):
        code, out, _ = self.run_cli(
            "quote", "create", "--client", "Dana",
            "--item", "Job|2|500|unit", "--issue-date", "2026-12-19")
        self.assertEqual(code, 0)
        self.assertIn("QD-2026-0001", out)
        self.assertIn("1,180.00", out)
        self.assertIn("אינו חשבונית מס", out)

    def test_quote_create_from_catalog_and_discount(self):
        self.run_cli("catalog", "add", "Visit", "1000")
        code, out, _ = self.run_cli(
            "quote", "create", "--client", "Dana", "--catalog-item", "1:1",
            "--discount-percent", "10", "--sent")
        self.assertEqual(code, 0)
        self.assertIn("1,062.00", out)

    def test_quote_create_no_items_fails(self):
        code, _, err = self.run_cli("quote", "create", "--client", "Dana")
        self.assertEqual(code, 1)
        self.assertIn("error", err)

    def test_quote_create_bad_item_spec_fails(self):
        code, _, _ = self.run_cli("quote", "create", "--client", "Dana",
                                  "--item", "only-a-name")
        self.assertEqual(code, 1)

    def test_quote_list_show_status(self):
        self.run_cli("quote", "create", "--client", "Dana",
                     "--item", "Job|1|100", "--sent")
        _, out, _ = self.run_cli("quote", "list", "--status", "sent")
        self.assertIn("Dana", out)
        code, out, _ = self.run_cli("quote", "status", "QD-2026-0001",
                                    "approved")
        self.assertEqual(code, 0)
        self.assertIn("אושרה", out)

    def test_quote_illegal_status_fails(self):
        self.run_cli("quote", "create", "--client", "Dana",
                     "--item", "Job|1|100")
        code, _, err = self.run_cli("quote", "status", "1", "approved")
        self.assertEqual(code, 1)

    def test_quote_duplicate_delete(self):
        self.run_cli("quote", "create", "--client", "Dana",
                     "--item", "Job|1|100")
        code, out, _ = self.run_cli("quote", "duplicate", "1")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("quote", "delete", "1")
        self.assertIn("deleted", out)

    def test_quote_print_html(self):
        self.run_cli("seed-demo")
        path = os.path.join(self.tmp.name, "q.html")
        code, _, _ = self.run_cli("quote", "print", "1", "--out", path)
        self.assertEqual(code, 0)
        with open(path, encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("הצעת מחיר", html)
        self.assertIn('dir="rtl"', html)

    def test_quote_pdf(self):
        self.run_cli("seed-demo")
        path = os.path.join(self.tmp.name, "q.pdf")
        code, _, _ = self.run_cli("quote", "pdf", "1", "--out", path)
        self.assertEqual(code, 0)
        with open(path, "rb") as fh:
            self.assertTrue(fh.read().startswith(b"%PDF-"))

    def test_due_reminders_cli(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("due-reminders", "--days", "7")
        self.assertEqual(code, 0)
        self.assertIn("ממתינה", out)

    def test_report_cli(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("report")
        self.assertEqual(code, 0)
        self.assertIn("הצעות", out)

    def test_export_import_catalog_cli(self):
        self.run_cli("catalog", "add", "Visit", "350")
        path = os.path.join(self.tmp.name, "cat.csv")
        self.run_cli("export", "catalog", "--out", path)
        db2 = os.path.join(self.tmp.name, "q2.db")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--db", db2, "import", "catalog", path])
        self.assertEqual(code, 0)
        self.assertIn("created 1", out.getvalue())

    def test_export_quotes_stdout(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("export", "quotes")
        self.assertEqual(code, 0)
        self.assertIn("grand_total", out)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = QuoteService(self.store)

    def tearDown(self):
        self.store.close()

    def test_catalog_roundtrip(self):
        self.svc.add_catalog_item("ביקור", "350", category="חשמל", unit="ביקור")
        text = export_catalog_csv(self.store.list_catalog())
        store2 = Store(":memory:")
        result = import_catalog_csv(QuoteService(store2), text)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(store2.list_catalog()[0]["name"], "ביקור")
        store2.close()

    def test_catalog_export_has_bom(self):
        self.assertTrue(export_catalog_csv([]).startswith("\ufeff"))

    def test_catalog_import_bad_row_reported(self):
        text = "name,unit_price\nGood,100\nBad,-5\n"
        result = import_catalog_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(len(result["errors"]), 1)

    def test_catalog_import_missing_column(self):
        with self.assertRaises(Exception):
            import_catalog_csv(self.svc, "name\nX\n")

    def test_quotes_export_rows(self):
        self.svc.create_quote(client_name="Dana", issue_date=TODAY,
                              items=[{"description": "Job", "quantity": 1,
                                      "unit_price": "100"}])
        text = export_quotes_csv(self.store.list_quotes())
        self.assertIn("QD-2026-0001", text)
        self.assertIn("118.00", text)

    def test_quotes_import_grouped_by_ref(self):
        text = ("ref,client_name,description,quantity,unit_price\n"
                "A,Dana,Job one,1,100\n"
                "A,Dana,Job two,2,50\n"
                "B,Other,Job,1,200\n")
        result = import_quotes_csv(self.svc, text)
        self.assertEqual(len(result["created"]), 2)
        quote = self.store.get_quote(result["created"][0])
        self.assertEqual(len(quote["items"]), 2)
        self.assertEqual(str(quote["subtotal"]), "200.00")

    def test_quotes_import_bad_group_reported(self):
        text = "ref,client_name,description,unit_price\nA,,Job,100\n"
        result = import_quotes_csv(self.svc, text)
        self.assertEqual(result["created"], [])
        self.assertEqual(len(result["errors"]), 1)


class RenderPdfTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = QuoteService(self.store)
        self.svc.set_profile(business_name="Or <script> Electric",
                             dealer_number="512345678")
        self.quote = self.svc.create_quote(
            client_name="Dana <b>Levi</b>", issue_date=TODAY,
            items=[{"description": "Job & parts", "quantity": 2,
                    "unit_price": "500"}],
            discount_percent=10, payment_terms="Net 30", notes="Note")

    def tearDown(self):
        self.store.close()

    def test_html_is_rtl_hebrew_quote_not_invoice(self):
        html = render_quote_html(self.svc.profile(), self.quote)
        self.assertIn('dir="rtl"', html)
        self.assertIn("הצעת מחיר", html)
        self.assertIn("אינו חשבונית מס", html)

    def test_html_escapes_user_data(self):
        html = render_quote_html(self.svc.profile(), self.quote)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("Job &amp; parts", html)

    def test_html_shows_totals(self):
        html = render_quote_html(self.svc.profile(), self.quote)
        self.assertIn("1,000.00", html)   # subtotal
        self.assertIn("162.00", html)     # VAT after 10% discount
        self.assertIn("1,062.00", html)   # total

    def test_html_shows_number_and_validity(self):
        html = render_quote_html(self.svc.profile(), self.quote)
        self.assertIn("QD-2026-0001", html)
        self.assertIn("2027-01-18", html)

    def test_logo_missing_returns_empty(self):
        self.assertEqual(logo_data_uri("/no/such/logo.png"), "")
        self.assertEqual(logo_data_uri(""), "")

    def test_logo_svg_not_embedded(self):
        with tempfile.NamedTemporaryFile(suffix=".svg", delete=False) as fh:
            fh.write(b"<svg/>")
            path = fh.name
        try:
            self.assertEqual(logo_data_uri(path), "")
        finally:
            os.unlink(path)

    def test_logo_png_embedded(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            fh.write(b"\x89PNG\r\n\x1a\nfake")
            path = fh.name
        try:
            self.assertTrue(logo_data_uri(path).startswith(
                "data:image/png;base64,"))
        finally:
            os.unlink(path)

    def test_pdf_header_and_eof(self):
        data = quote_pdf_bytes(self.svc.profile(), self.quote)
        self.assertTrue(data.startswith(b"%PDF-1.4"))
        self.assertTrue(data.rstrip().endswith(b"%%EOF"))

    def test_pdf_states_not_tax_invoice(self):
        data = quote_pdf_bytes(self.svc.profile(), self.quote)
        self.assertIn(b"NOT A TAX INVOICE", data)
        self.assertIn(b"1062.00", data)

    def test_pdf_multipage(self):
        data = text_pdf_bytes([f"line {i}" for i in range(120)])
        self.assertIn(b"/Count 3", data)

    def test_pdf_escapes_parentheses(self):
        data = text_pdf_bytes(["a (b) c"])
        self.assertIn(br"a \(b\) c", data)


if __name__ == "__main__":
    unittest.main()
