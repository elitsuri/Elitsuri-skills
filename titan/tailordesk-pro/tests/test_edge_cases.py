"""Edge cases: timezones, hostile input, rounding, CLI extras."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone

from helpers import ConflictError, TailorTestCase, ValidationError
from tailordesk import TailorService, domain as d
from tailordesk.cli import main
from tailordesk.web import render_clients, render_reports


class StoreEdgeTests(unittest.TestCase):
    def test_missing_directory_rejected(self):
        with self.assertRaises(ValidationError):
            TailorService("/nonexistent-dir-xyz/test.db")

    def test_file_database_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.db")
            service = TailorService(path)
            service.add_client("Persisted")
            service.close()
            again = TailorService(path)
            try:
                self.assertEqual(len(again.list_clients()), 1)
            finally:
                again.close()


class TimezoneTests(TailorTestCase):
    def test_studio_timezone_today(self):
        # 2026-02-02 23:30 UTC is already 2026-02-03 in Jerusalem.
        self._now = datetime(2026, 2, 2, 23, 30,
                             tzinfo=timezone.utc)
        self.svc.update_settings(timezone="Asia/Jerusalem")
        self.assertEqual(self.svc.today().isoformat(), "2026-02-03")

    def test_naive_fitting_read_as_studio_time(self):
        self.svc.update_settings(timezone="Europe/London")
        job = self.make_job()
        fitting = self.svc.schedule_fitting(
            job["id"], "2026-06-01T10:00:00",
            "2026-06-01T10:30:00", tailor_id=self.tailor["id"])
        # London in June is BST (UTC+1): stored as 09:00 UTC.
        self.assertIn("T09:00:00", fitting["starts_at"])


class HostileInputTests(TailorTestCase):
    def test_bool_money_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("rent", True)

    def test_huge_money_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("rent", 10 ** 20)

    def test_float_measurement_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_measurement_profile(self.client["id"],
                                             waist_mm=800.5)

    def test_long_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("x" * 500)

    def test_negative_quantity_line_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_job(lines=[{"description": "X",
                                  "quantity": -1,
                                  "unit_cents": 100}])

    def test_invoice_discount_across_lines(self):
        job = self.make_job(
            lines=[{"description": "A", "quantity": 1,
                    "unit_cents": 1000},
                   {"description": "B", "quantity": 1,
                    "unit_cents": 1000}],
            discount_cents=1500)
        invoice = self.svc.invoice_for_job(job["id"])
        self.assertEqual(invoice["total_cents"], 500)

    def test_payroll_hourly_rounding(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(
            job["id"], self.tailor["id"], piece_cents=0)
        # 0.01h at 4500c/h = 45c exactly; 0.03h = 135c.
        self.svc.complete_assignment(assignment["id"],
                                     hours_x100=3)
        rows = self.svc.payroll()
        self.assertEqual(rows[0]["hourly_cents"], 135)

    def test_rush_percent_custom_setting(self):
        self.svc.update_settings(rush_percent="10",
                                 express_percent="100")
        job = self.make_job(rush_tier="express")
        self.assertEqual(job["total_cents"], 3600)

    def test_storage_settings_custom(self):
        self.svc.update_settings(storage_grace_days="0",
                                 storage_fee_cents_per_day="250")
        job = self.ready_job()
        result = self.svc.assess_storage_fees(
            job["id"], as_of="2026-02-06")
        self.assertEqual(result["assessed_cents"], 1000)

    def test_deposit_percent_setting(self):
        self.svc.update_settings(deposit_percent="30")
        job = self.make_job()
        self.assertEqual(job["deposit_due_cents"], 540)

    def test_job_without_promised_not_overdue(self):
        self.make_job(promised_on="")
        self.assertEqual(self.svc.overdue_jobs(), [])

    def test_second_job_after_pickup_same_garment(self):
        garment = self.make_garment()
        job = self.make_job(garment=garment)
        self.svc.add_payment(job["id"], job["total_cents"])
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "ready", "picked-up")
        second = self.make_job(garment=garment)
        self.assertEqual(second["status"], "intake")

    def test_fitting_without_tailor_room_only(self):
        job = self.make_job()
        fitting = self.svc.schedule_fitting(
            job["id"], "2026-02-05T10:00:00",
            "2026-02-05T10:30:00", room="Room 1")
        self.assertIsNone(fitting["tailor_id"])
        with self.assertRaises(ConflictError):
            self.svc.schedule_fitting(
                job["id"], "2026-02-05T10:15:00",
                "2026-02-05T10:45:00", room="Room 1")

    def test_claim_zero_settle_needs_reject(self):
        garment = self.make_garment()
        claim = self.svc.open_claim(garment["id"], 5000)
        with self.assertRaises(ValidationError):
            self.svc.update_claim(claim["id"], status="settled")


class CliExtraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_measure_cli(self):
        self.cli("demo")
        code, out, _ = self.cli("measure-add", "1", "--waist",
                                "740", "--chest", "900")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["version"], 2)
        code, out, _ = self.cli("measure-latest", "1")
        self.assertEqual(json.loads(out)["waist_mm"], 740)

    def test_item_cli_flow(self):
        code, out, _ = self.cli(
            "item-add", "FAB-1", "Wool", "--category", "fabric",
            "--unit", "metre", "--quantity", "12.5",
            "--reorder", "3", "--cost", "42.00")
        self.assertEqual(code, 0, out)
        item_id = json.loads(out)["id"]
        code, out, _ = self.cli("item-consume", str(item_id), "2.5")
        self.assertEqual(
            json.loads(out)["balance_after_milli"], 10000)
        code, _, err = self.cli("item-consume", str(item_id), "99")
        self.assertEqual(code, 1)
        self.assertIn("STOCK", err)

    def test_claim_cli_flow(self):
        self.cli("demo")
        code, out, _ = self.cli("claim-open", "1", "50.00",
                                "--type", "stain")
        self.assertEqual(code, 0)
        claim_id = json.loads(out)["id"]
        code, out, _ = self.cli("claim-settle", str(claim_id),
                                "40.00", "--record-payment")
        self.assertEqual(json.loads(out)["status"], "settled")

    def test_invoice_cli_line_parse(self):
        self.cli("client-add", "Ada")
        code, out, _ = self.cli(
            "invoice-create", "1", "--line", "Hem:2:18.00",
            "--line", "Buttons:4:2.50")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["total_cents"], 4600)

    def test_invoice_cli_bad_line(self):
        self.cli("client-add", "Ada")
        code, _, err = self.cli("invoice-create", "1", "--line",
                                "nonsense")
        self.assertEqual(code, 1)
        self.assertIn("CLI", err)

    def test_fitting_cli_conflict(self):
        self.cli("demo")
        code, _, err = self.cli(
            "fitting-schedule", "1", "2099-01-01T10:00:00",
            "2099-01-01T10:30:00", "--tailor", "1")
        self.assertEqual(code, 0, err)
        code, _, err = self.cli(
            "fitting-schedule", "2", "2099-01-01T10:15:00",
            "2099-01-01T10:45:00", "--tailor", "1")
        self.assertEqual(code, 1)
        self.assertIn("DOUBLE_BOOKED", err)

    def test_report_variants(self):
        self.cli("demo")
        for name in ("pipeline", "overdue", "revenue-month",
                     "revenue-alteration", "workload", "balances",
                     "expenses", "profit", "turnaround", "on-time"):
            code, out, err = self.cli("report", name)
            self.assertEqual(code, 0, f"{name}: {err}")
            json.loads(out)

    def test_unpaid_pickup_cli_guard(self):
        self.cli("demo")
        # Job 1 is sewing; walk to ready then try pickup unpaid.
        for stage in ("fitting", "qc", "ready"):
            self.cli("job-status", "1", stage)
        code, _, err = self.cli("job-status", "1", "picked-up")
        self.assertEqual(code, 1)
        self.assertIn("UNPAID_PICKUP", err)


class WebExtraTests(TailorTestCase):
    def test_clients_page(self):
        self.make_job()
        html = render_clients(self.svc)
        self.assertIn("Measurement version", html)

    def test_reports_page(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 1800)
        html = render_reports(self.svc)
        self.assertIn("Revenue by month", html)
        self.assertIn("On-time", html)

    def test_domain_constants(self):
        self.assertIn("picked-up", d.JOB_STATUSES)
        self.assertEqual(d.RUSH_PERCENTS["express"], 50)


if __name__ == "__main__":
    unittest.main()
