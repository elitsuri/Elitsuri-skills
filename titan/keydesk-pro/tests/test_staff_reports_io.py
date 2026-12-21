import json
import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from keydesk import ConflictError, Reports, ValidationError
from keydesk import io_csv


class AssignmentShiftPayrollTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.master, self.smith, self.counter = seed_staff(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"], quantity=10)  # 9000

    def test_assignment_lifecycle_and_minutes(self):
        a = self.s.assign_job(self.job["id"], self.smith["id"],
                              stage="key_cutting")
        self.assertEqual(a["piece_rate_bps"], 2500)  # snapshot
        with self.assertRaises(ConflictError):
            self.s.assign_job(self.job["id"], self.smith["id"],
                              stage="key_cutting")
        self.s.start_assignment(a["id"], at="2026-03-02T09:00:00Z")
        done = self.s.finish_assignment(
            a["id"], at="2026-03-02T10:30:00Z")
        self.assertEqual(done["minutes"], 90)
        with self.assertRaises(ConflictError):
            self.s.finish_assignment(a["id"])

    def test_assignment_finish_before_start(self):
        a = self.s.assign_job(self.job["id"], self.smith["id"])
        self.s.start_assignment(a["id"], at="2026-03-02T10:00:00Z")
        with self.assertRaises(ValidationError):
            self.s.finish_assignment(a["id"],
                                     at="2026-03-02T09:00:00Z")

    def test_shift_overlap_and_length(self):
        shift = self.s.add_shift(self.smith["id"],
                                 "2026-03-02T08:00:00Z",
                                 "2026-03-02T16:00:00Z")
        self.assertEqual(shift["minutes"], 480)
        self.assertEqual(shift["hourly_rate_cents"], 3200)
        with self.assertRaises(ConflictError):
            self.s.add_shift(self.smith["id"],
                             "2026-03-02T15:00:00Z",
                             "2026-03-02T17:00:00Z")
        with self.assertRaises(ValidationError):
            self.s.add_shift(self.smith["id"],
                             "2026-03-03T00:00:00Z",
                             "2026-03-04T01:00:00Z")  # > 24h
        with self.assertRaises(ValidationError):
            self.s.add_shift(self.smith["id"],
                             "2026-03-03T10:00:00Z",
                             "2026-03-03T09:00:00Z")

    def test_payroll_hourly_piece_commission(self):
        self.s.add_shift(self.smith["id"], "2026-03-02T08:00:00Z",
                         "2026-03-02T16:00:00Z")  # 8h x 3200
        a = self.s.assign_job(self.job["id"], self.smith["id"],
                              stage="key_cutting")
        self.s.start_assignment(a["id"], at="2026-03-02T09:00:00Z")
        self.s.finish_assignment(a["id"], at="2026-03-02T10:00:00Z")
        self.s.add_payment(9000, job_id=self.job["id"],
                           staff_id=self.smith["id"])
        payroll = self.s.payroll(self.smith["id"])
        self.assertEqual(payroll["hourly_cents"], 25600)
        self.assertEqual(payroll["piece_by_currency"]["USD"],
                         2250)  # 25% of 9000
        self.assertEqual(payroll["commission_by_currency"]["USD"],
                         360)  # 4% of 9000
        self.assertEqual(payroll["total_by_currency"]["USD"],
                         25600 + 2250 + 360)

    def test_payroll_rate_snapshot_survives_raise(self):
        self.s.add_shift(self.smith["id"], "2026-03-02T08:00:00Z",
                         "2026-03-02T09:00:00Z")
        self.s.update_staff(self.smith["id"], hourly_rate_cents=9999)
        payroll = self.s.payroll(self.smith["id"])
        self.assertEqual(payroll["hourly_cents"], 3200)

    def test_payroll_commission_net_of_refunds(self):
        payment = self.s.add_payment(9000, job_id=self.job["id"],
                                     staff_id=self.smith["id"])
        self.s.refund_payment(payment["id"], 4000)
        payroll = self.s.payroll(self.smith["id"])
        self.assertEqual(payroll["collected_by_currency"]["USD"],
                         5000)

    def test_payroll_date_range(self):
        self.s.add_shift(self.smith["id"], "2026-03-02T08:00:00Z",
                         "2026-03-02T09:00:00Z")
        payroll = self.s.payroll(self.smith["id"],
                                 date_from="2026-03-03")
        self.assertEqual(payroll["shifts"], 0)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_inventory(self.s)
        self.master, self.smith, self.counter = seed_staff(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])
        self.reports = Reports(self.s)

    def test_summary(self):
        summary = self.reports.summary()
        self.assertEqual(summary["open_jobs"], 1)
        self.assertEqual(summary["customers"], 1)
        self.assertEqual(
            summary["outstanding_by_currency"]["USD"], 1800)
        self.assertGreaterEqual(summary["low_stock_items"], 1)

    def test_revenue_grouped_by_currency_never_mixed(self):
        pay_in_full(self.s, self.job["id"])
        eur_job = make_job(self.s, self.c["id"], currency="EUR")
        pay_in_full(self.s, eur_job["id"])
        revenue = self.reports.revenue()
        self.assertEqual(revenue["collected_by_currency"],
                         {"USD": 1800, "EUR": 1800})
        self.assertEqual(revenue["net_by_currency"]["EUR"], 1800)

    def test_all_reports_run(self):
        pay_in_full(self.s, self.job["id"])
        self.s.issue_invoice(job_id=self.job["id"])
        self.s.issue_gift_card(5000)
        self.s.add_expense("fuel", "Van fuel", 6000)
        for name in Reports.REPORT_NAMES:
            result = self.reports.report(name)
            self.assertIsInstance(result, dict, name)

    def test_unknown_report(self):
        with self.assertRaises(ValidationError):
            self.reports.report("astrology")

    def test_end_of_day_reconciliation(self):
        self.s.collect_deposit(self.job["id"])  # 900 cash in
        card = self.s.issue_gift_card(5000)  # 5000 cash in
        self.s.add_expense("blanks", "Blanks", 1000)
        eod = self.reports.end_of_day("2026-03-02")
        self.assertEqual(eod["drawer_in_by_currency"]["USD"], 5900)
        self.assertEqual(eod["drawer_out_by_currency"]["USD"], 1000)
        self.assertEqual(
            eod["expected_drawer_by_currency"]["USD"], 4900)
        self.assertEqual(eod["jobs_intake"], 1)

    def test_callout_report_id_counts(self):
        self.s.create_job(self.c["id"], "callout",
                          [{"service_code": "LOCKOUT-HOME"}],
                          site_address="1 Main",
                          callout_reason="locked_out_home",
                          after_hours=True)
        report = self.reports.callouts()
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["id_unverified_open"], 1)
        self.assertEqual(report["after_hours"], 1)

    def test_master_key_report(self):
        system = self.s.add_master_system("SYS-1", "Tower", levels=4)
        self.s.issue_key(system["id"], "grand_master", "Manager")
        key = self.s.issue_key(system["id"], "change", "Unit 1")
        self.s.report_key_lost(key["id"])
        report = self.reports.master_key_report()
        self.assertEqual(report["keys_issued"], 1)
        self.assertEqual(report["keys_lost"], 1)
        self.assertEqual(len(report["lost_keys"]), 1)

    def test_unclaimed_report(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.clock.advance_days(20)
        report = self.reports.unclaimed_report()
        self.assertEqual(report["waiting"], 1)
        self.assertTrue(report["jobs"][0]["past_free_storage"])


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)

    def test_export_customers(self):
        text = io_csv.export_csv(self.s, "customers")
        self.assertIn("Emma Wilson", text)
        self.assertTrue(text.startswith("id,name,phone"))

    def test_formula_injection_escaped(self):
        self.s.add_customer("=2+5+cmd", phone="555-3131")
        self.s.add_customer("@SUM(A1)", phone="555-3232")
        text = io_csv.export_csv(self.s, "customers")
        self.assertIn("'=2+5+cmd", text)
        self.assertIn("'@SUM(A1)", text)
        self.assertEqual(io_csv.escape_cell("-1+1"), "'-1+1")
        self.assertEqual(io_csv.escape_cell("normal"), "normal")

    def test_all_exports(self):
        for kind in io_csv.EXPORTS:
            self.assertIn(",", io_csv.export_csv(self.s, kind))

    def test_import_customers_idempotent_skip(self):
        text = ("name,phone,email\n"
                "New Person,555-4001,new@example.com\n"
                "Emma Again,555-0201,other@example.com\n")
        result = io_csv.import_csv(self.s, "customers", text)
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["skipped"], 1)
        again = io_csv.import_csv(self.s, "customers", text)
        self.assertEqual(again["created"], 0)

    def test_import_inventory_and_services(self):
        result = io_csv.import_csv(
            self.s, "inventory",
            "sku,name,category,keyway_profile,quantity\n"
            "BLANK-Y1,Yale blank,key_blank,yale_y1,50\n")
        self.assertEqual(result["created"], 1)
        self.assertEqual(
            self.s.get_inventory_by_sku("BLANK-Y1")["quantity"], 50)
        result = io_csv.import_csv(
            self.s, "services",
            "code,name,category,unit,price_cents\n"
            "KEY-PADLOCK,Padlock key,key_cutting,key,700\n")
        self.assertEqual(result["created"], 1)

    def test_import_bad_row_rolls_back(self):
        text = ("name,phone,email\n"
                "Good,555-4002,good@example.com\n"
                "Bad,,not-an-email\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.s, "customers", text)
        names = [c["name"] for c in self.s.list_customers()]
        self.assertNotIn("Good", names)

    def test_import_unknown_kind(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.s, "jobs", "a,b\n1,2\n")


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_inventory(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])
        pay_in_full(self.s, self.job["id"])
        self.s.issue_invoice(job_id=self.job["id"])
        self.card = self.s.issue_gift_card(5000)

    def test_round_trip(self):
        data = io_csv.backup(self.s)
        other = make_service()
        io_csv.restore(other, json.loads(json.dumps(data)))
        self.assertEqual(len(other.list_jobs()), 1)
        self.assertEqual(other.job_detail(1)["paid_cents"], 1800)
        self.assertEqual(other.get_gift_card(1)["balance_cents"],
                         5000)

    def test_restore_never_reissues_numbers(self):
        data = io_csv.backup(self.s)  # ticket J-000001, INV-000001
        # Advance the live shop, then restore the older backup.
        make_job(self.s, self.c["id"])
        job3 = make_job(self.s, self.c["id"])
        self.s.issue_invoice(job_id=job3["id"])
        io_csv.restore(self.s, data)
        new_job = make_job(self.s, self.c["id"])
        self.assertEqual(new_job["ticket_number"], "J-000004")
        invoice = self.s.issue_invoice(job_id=new_job["id"])
        self.assertEqual(invoice["number"], "INV-000003")
        card = self.s.issue_gift_card(100)
        self.assertEqual(card["code"], "GC-000002")

    def test_tampered_total_rejected(self):
        data = io_csv.backup(self.s)
        data["tables"]["jobs"][0]["total_cents"] += 100
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_tampered_gift_balance_rejected(self):
        data = io_csv.backup(self.s)
        data["tables"]["gift_cards"][0]["balance_cents"] += 100
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_tampered_reference_rejected(self):
        data = io_csv.backup(self.s)
        data["tables"]["payments"][0]["job_id"] = 999
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_wrong_format_and_version(self):
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), {"format": "other"})
        data = io_csv.backup(self.s)
        data["version"] = 99
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_missing_table_rejected(self):
        data = io_csv.backup(self.s)
        del data["tables"]["claims"]
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_negative_money_rejected(self):
        data = io_csv.backup(self.s)
        data["tables"]["payments"][0]["amount_cents"] = -5
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), data)

    def test_failed_restore_changes_nothing(self):
        data = io_csv.backup(self.s)
        data["tables"]["jobs"][0]["total_cents"] += 1
        with self.assertRaises(ValidationError):
            io_csv.restore(self.s, data)
        self.assertEqual(len(self.s.list_jobs()), 1)
        self.assertEqual(self.s.job_detail(1)["total_cents"], 1800)

    def test_demo_seed_idempotent(self):
        import os
        path = os.path.join(os.path.dirname(__file__), "..",
                            "examples", "demo-data.json")
        with open(path, encoding="utf-8") as handle:
            demo = json.load(handle)
        fresh = make_service()
        first = fresh.seed_demo(demo)
        self.assertGreater(first["seeded"]["jobs"], 0)
        second = fresh.seed_demo(demo)
        self.assertTrue(second["already_present"])
        self.assertEqual(len(fresh.list_jobs()),
                         first["seeded"]["jobs"])


if __name__ == "__main__":
    unittest.main()
