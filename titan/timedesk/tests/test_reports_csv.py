import unittest
from datetime import datetime, timezone
from decimal import Decimal

from timedesk.errors import NotFoundError, ValidationError
from timedesk.io_csv import export_csv, import_csv
from timedesk.reports import (
    monthly_report,
    render_report_html,
    render_report_pdf,
    render_report_text,
)
from timedesk.services import TimeDeskService
from timedesk.store import Store

UTC = timezone.utc
T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)


class ReportTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.service = TimeDeskService(self.store, clock=lambda: T0)
        self.client = self.service.add_client("Northwind Studio (demo)")
        self.project = self.service.add_project(
            self.client["id"], "Brand website", "280", 6)
        self.other = self.service.add_client("Levy Accounting (demo)")
        self.other_project = self.service.add_project(
            self.other["id"], "Bookkeeping", "320", 0)

    def tearDown(self):
        self.store.close()


class MonthlyReportTests(ReportTestCase):
    def test_empty_month_report_is_zero(self):
        report = monthly_report(self.service, self.client["id"], "2026-12")
        self.assertEqual(report["entry_count"], 0)
        self.assertEqual(report["subtotal"], Decimal("0.00"))
        self.assertEqual(report["vat"], Decimal("0.00"))
        self.assertEqual(report["total"], Decimal("0.00"))

    def test_vat_math_exact(self):
        # 95 min -> billed 96 min at 280 = 448.00; VAT 18% = 80.64
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=95, description="Layout")
        report = monthly_report(self.service, self.client["id"], "2026-12")
        self.assertEqual(report["subtotal"], Decimal("448.00"))
        self.assertEqual(report["vat"], Decimal("80.64"))
        self.assertEqual(report["total"], Decimal("528.64"))
        self.assertEqual(report["total_hours"], Decimal("1.60"))

    def test_vat_rounding_half_up(self):
        # Subtotal 213.33 -> VAT 38.3994 -> 38.40; total 251.73
        self.service.add_entry(self.other_project["id"], date="2026-12-19",
                               duration_minutes=40)
        report = monthly_report(self.service, self.other["id"], "2026-12")
        self.assertEqual(report["subtotal"], Decimal("213.33"))
        self.assertEqual(report["vat"], Decimal("38.40"))
        self.assertEqual(report["total"], Decimal("251.73"))

    def test_report_only_includes_that_client_and_month(self):
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=60)
        self.service.add_entry(self.project["id"], date="2026-11-19",
                               duration_minutes=60)
        self.service.add_entry(self.other_project["id"], date="2026-12-19",
                               duration_minutes=60)
        report = monthly_report(self.service, self.client["id"], "2026-12")
        self.assertEqual(report["entry_count"], 1)
        self.assertEqual(report["subtotal"], Decimal("280.00"))

    def test_non_billable_listed_but_not_in_totals(self):
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=60)
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               start_time="12:00", duration_minutes=30,
                               billable=False, description="Internal")
        report = monthly_report(self.service, self.client["id"], "2026-12")
        self.assertEqual(report["entry_count"], 2)
        self.assertEqual(report["non_billable_entry_count"], 1)
        self.assertEqual(report["subtotal"], Decimal("280.00"))
        self.assertEqual(report["non_billable_seconds"], 1800)

    def test_by_project_breakdown(self):
        second = self.service.add_project(self.client["id"], "Fixes", "250", 15)
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=60)
        self.service.add_entry(second["id"], date="2026-12-19",
                               start_time="12:00", duration_minutes=47)
        report = monthly_report(self.service, self.client["id"], "2026-12")
        self.assertEqual(len(report["by_project"]), 2)
        amounts = {b["project_name"]: b["amount"]
                   for b in report["by_project"]}
        self.assertEqual(amounts["Brand website"], Decimal("280.00"))
        self.assertEqual(amounts["Fixes"], Decimal("250.00"))  # 47->60 min

    def test_unbilled_amount_in_report(self):
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=60)
        self.service.add_entry(self.project["id"], date="2026-12-18",
                               duration_minutes=60, billed=True)
        report = monthly_report(self.service, self.client["id"], "2026-12")
        self.assertEqual(report["unbilled_amount"], Decimal("280.00"))

    def test_report_unknown_client_and_bad_month(self):
        with self.assertRaises(NotFoundError):
            monthly_report(self.service, 999, "2026-12")
        with self.assertRaises(ValidationError):
            monthly_report(self.service, self.client["id"], "2026-13")

    def test_text_report_contains_totals(self):
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=60, description="Layout")
        text = render_report_text(
            monthly_report(self.service, self.client["id"], "2026-12"))
        self.assertIn("Subtotal before VAT: ₪280.00", text)
        self.assertIn("VAT 18%: ₪50.40", text)
        self.assertIn("Total including VAT: ₪330.40", text)
        self.assertIn("Layout", text)

    def test_html_report_rtl_printable_and_escaped(self):
        evil = self.service.add_client("<script>alert(1)</script>")
        project = self.service.add_project(evil["id"], "P<1>", "100", 0)
        self.service.add_entry(project["id"], date="2026-12-19",
                               duration_minutes=60,
                               description="<b>bold</b>")
        html = render_report_html(
            monthly_report(self.service, evil["id"], "2026-12"))
        self.assertIn('dir="rtl"', html)
        self.assertIn("@media print", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("מע\"מ 18%", html)

    def test_pdf_report_is_valid_structure(self):
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=60, description="Layout")
        pdf = render_report_pdf(
            monthly_report(self.service, self.client["id"], "2026-12"))
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"%%EOF", pdf)
        self.assertIn(b"/Type /Catalog", pdf)
        self.assertIn(b"Total including VAT: ILS 330.40", pdf)

    def test_pdf_many_entries_multipage(self):
        for day in range(1, 29):
            self.service.add_entry(
                self.project["id"], date=f"2026-12-{day:02d}",
                duration_minutes=30, description=f"Day {day} work")
        pdf = render_report_pdf(
            monthly_report(self.service, self.client["id"], "2026-12"))
        self.assertIn(b"/Count 2", pdf)


class CsvTests(ReportTestCase):
    def setUp(self):
        super().setUp()
        self.service.add_entry(self.project["id"], date="2026-12-19",
                               duration_minutes=95, description="Layout, v2")

    def test_export_clients_projects_entries_headers(self):
        self.assertTrue(export_csv(self.service, "clients")
                        .startswith("id,name,email"))
        self.assertIn("Brand website", export_csv(self.service, "projects"))
        entries = export_csv(self.service, "entries")
        self.assertIn('"Layout, v2"', entries)  # comma quoted

    def test_export_bad_kind(self):
        with self.assertRaises(ValidationError):
            export_csv(self.service, "invoices")

    def test_round_trip_entries_into_fresh_db(self):
        text = export_csv(self.service, "entries")
        store2 = Store(":memory:")
        service2 = TimeDeskService(store2, clock=lambda: T0)
        result = import_csv(service2, "entries", text)
        self.assertEqual(result["created"], 1)
        entries = service2.list_entries()
        self.assertEqual(entries[0]["amount"], Decimal("448.00"))
        self.assertEqual(entries[0]["client_name"], "Northwind Studio (demo)")
        store2.close()

    def test_reimport_is_idempotent(self):
        text = export_csv(self.service, "entries")
        result = import_csv(self.service, "entries", text)
        self.assertEqual(result, {"kind": "entries", "created": 0,
                                  "skipped": 1})

    def test_import_clients_skips_duplicates(self):
        text = export_csv(self.service, "clients")
        result = import_csv(self.service, "clients", text)
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["skipped"], 2)

    def test_import_projects_creates_missing_client(self):
        text = ("client_name,name,hourly_rate,rounding_minutes\n"
                "New Client,Site,300,6\n")
        result = import_csv(self.service, "projects", text)
        self.assertEqual(result["created"], 1)
        self.assertIsNotNone(self.store.find_client_by_name("New Client"))

    def test_import_entries_requires_rate_for_new_project(self):
        text = ("client_name,project_name,started_at,ended_at\n"
                "C,P,2026-12-19T09:00:00+00:00,2026-12-19T10:00:00+00:00\n")
        with self.assertRaises(ValidationError) as ctx:
            import_csv(self.service, "entries", text)
        self.assertIn("line 2", str(ctx.exception))

    def test_import_missing_column_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.service, "clients", "email\na@b.co\n")

    def test_import_empty_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.service, "clients", "   ")

    def test_import_bad_row_reports_line_number(self):
        text = "name,email\nGood Co,\nBad Co,not-an-email\n"
        with self.assertRaises(ValidationError) as ctx:
            import_csv(self.service, "clients", text)
        self.assertIn("line 3", str(ctx.exception))

    def test_import_preserves_snapshot_rate(self):
        # Entry billed at 280; project rate later 999 in target DB must
        # not change the imported amount.
        text = export_csv(self.service, "entries")
        self.service.update_project_rate(self.project["id"], "999")
        self.service.delete_entry(self.service.list_entries()[0]["id"])
        import_csv(self.service, "entries", text)
        entry = self.service.list_entries()[0]
        self.assertEqual(entry["hourly_rate"], Decimal("280.00"))
        self.assertEqual(entry["amount"], Decimal("448.00"))


if __name__ == "__main__":
    unittest.main()
