import copy
import json
import unittest

from helpers import (advance_to_ready, advance_to_studio, make_job,
                     make_service, pay_in_full, seed_catalog,
                     seed_piece, seed_customer, seed_inventory,
                     seed_staff)
from jeweldesk import Reports
from jeweldesk.errors import ConflictError, ValidationError
from jeweldesk.io_csv import (backup, backup_json, escape_cell,
                              export_csv, import_csv, restore,
                              validate_backup)


class AssignmentShiftPayrollTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        self.master, self.tech, self.counter = seed_staff(self.svc)

    def test_assign_start_finish(self):
        # Piece pay requires bench-stage work (review M5).
        advance_to_studio(self.svc, self.job["id"])
        assignment = self.svc.assign_job(self.job["id"],
                                         self.tech["id"],
                                         stage="design")
        self.assertEqual(assignment["piece_rate_bps"], 2500)
        self.svc.start_assignment(assignment["id"],
                                  at="2026-03-02T07:00:00Z")
        done = self.svc.finish_assignment(
            assignment["id"], at="2026-03-02T09:30:00Z")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["minutes"], 150)

    def test_duplicate_open_assignment_conflicts(self):
        self.svc.assign_job(self.job["id"], self.tech["id"],
                            stage="casting")
        with self.assertRaises(ConflictError):
            self.svc.assign_job(self.job["id"], self.tech["id"],
                                stage="casting")

    def test_bad_stage_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.assign_job(self.job["id"], self.tech["id"],
                                stage="vibes")

    def test_finish_before_start_rejected(self):
        advance_to_studio(self.svc, self.job["id"])
        assignment = self.svc.assign_job(self.job["id"],
                                         self.tech["id"])
        self.svc.start_assignment(assignment["id"],
                                  at="2026-03-02T09:00:00Z")
        with self.assertRaises(ValidationError):
            self.svc.finish_assignment(assignment["id"],
                                       at="2026-03-02T08:00:00Z")

    def test_cancel_done_assignment_blocked(self):
        advance_to_studio(self.svc, self.job["id"])
        assignment = self.svc.assign_job(self.job["id"],
                                         self.tech["id"])
        self.svc.start_assignment(assignment["id"])
        self.svc.finish_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_assignment(assignment["id"])

    def test_bench_board(self):
        self.svc.assign_job(self.job["id"], self.tech["id"],
                            stage="soldering")
        board = self.svc.bench_board()
        self.assertIn(self.tech["id"], board)
        self.assertEqual(len(board[self.tech["id"]]), 1)

    def test_shift_rate_snapshot(self):
        shift = self.svc.add_shift(self.tech["id"],
                                   "2026-03-02T09:00:00Z",
                                   "2026-03-02T17:00:00Z")
        self.assertEqual(shift["minutes"], 480)
        self.assertEqual(shift["hourly_rate_cents"], 3200)
        self.svc.update_staff(self.tech["id"],
                              hourly_rate_cents=9999)
        stored = self.svc.list_shifts(self.tech["id"])[0]
        self.assertEqual(stored["hourly_rate_cents"], 3200)

    def test_overlapping_shift_conflicts(self):
        self.svc.add_shift(self.tech["id"], "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")
        with self.assertRaises(ConflictError):
            self.svc.add_shift(self.tech["id"],
                               "2026-03-02T16:00:00Z",
                               "2026-03-02T18:00:00Z")

    def test_shift_end_before_start_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.tech["id"],
                               "2026-03-02T17:00:00Z",
                               "2026-03-02T09:00:00Z")

    def test_payroll_hourly_piece_commission(self):
        # 8h at 3200 = 25600 hourly.
        self.svc.add_shift(self.tech["id"], "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")
        # Piece: 2500 bps of 85000 job = 21250. Bench-stage
        # work only (review M5).
        advance_to_studio(self.svc, self.job["id"])
        assignment = self.svc.assign_job(self.job["id"],
                                         self.tech["id"],
                                         stage="engraving")
        self.svc.start_assignment(assignment["id"],
                                  at="2026-03-02T06:00:00Z")
        self.svc.finish_assignment(assignment["id"],
                                   at="2026-03-02T09:00:00Z")
        # Commission: 400 bps of a 10000 payment = 400.
        self.svc.add_payment(10000, job_id=self.job["id"],
                             staff_id=self.tech["id"])
        payroll = self.svc.payroll(self.tech["id"])
        usd = payroll["by_currency"]["USD"]
        self.assertEqual(usd["hourly_cents"], 25600)
        self.assertEqual(usd["piece_cents"], 21250)
        self.assertEqual(usd["commission_cents"], 400)
        self.assertEqual(usd["total_cents"], 47250)

    def test_payroll_date_range(self):
        self.svc.add_shift(self.tech["id"], "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")
        payroll = self.svc.payroll(self.tech["id"],
                                   date_from="2026-04-01",
                                   date_to="2026-04-30")
        self.assertEqual(payroll["by_currency"], {})

    def test_payroll_bad_range_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.payroll(self.tech["id"], date_from="2026-04-30",
                             date_to="2026-04-01")

    def test_delete_shift(self):
        shift = self.svc.add_shift(self.tech["id"],
                                   "2026-03-02T09:00:00Z",
                                   "2026-03-02T17:00:00Z")
        self.svc.delete_shift(shift["id"])
        self.assertEqual(self.svc.list_shifts(self.tech["id"]), [])


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_and_list_expense(self):
        expense = self.svc.add_expense("materials", "Gold wire",
                                       14000)
        self.assertEqual(expense["spent_on"], "2026-03-02")
        self.assertEqual(len(self.svc.list_expenses()), 1)
        self.assertEqual(len(self.svc.list_expenses("materials")), 1)
        self.assertEqual(len(self.svc.list_expenses("rent")), 0)

    def test_future_expense_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("materials", "X", 100,
                                 spent_on="2027-01-01")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("yachts", "X", 100)

    def test_delete_expense(self):
        expense = self.svc.add_expense("rent", "Studio", 90000)
        self.svc.delete_expense(expense["id"])
        self.assertEqual(self.svc.list_expenses(), [])
        with self.assertRaises(ConflictError):
            self.svc.delete_expense(expense["id"])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        seed_staff(self.svc)
        seed_inventory(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        self.reports = Reports(self.svc)

    def test_summary(self):
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_active"], 1)
        self.assertEqual(summary["receivable_by_currency"],
                         {"USD": 85000})
        self.assertEqual(summary["low_stock_items"], 1)

    def test_revenue_grouped_by_currency(self):
        self.svc.add_payment(10000, job_id=self.job["id"])
        eur_piece = seed_piece(self.svc, self.customer["id"],
                               piece_type="necklace", currency="EUR")
        eur_job = make_job(self.svc, self.customer["id"],
                           eur_piece["id"], currency="EUR")
        self.svc.add_payment(5000, job_id=eur_job["id"])
        revenue = self.reports.revenue()
        self.assertEqual(
            revenue["by_currency"]["USD"]["payments_cents"], 10000)
        self.assertEqual(
            revenue["by_currency"]["EUR"]["payments_cents"], 5000)

    def test_revenue_net_of_refunds_and_expenses(self):
        payment = self.svc.add_payment(10000, job_id=self.job["id"])
        self.svc.refund_payment(payment["id"], 3000)
        self.svc.add_expense("materials", "Springs", 2000)
        revenue = self.reports.revenue()
        self.assertEqual(
            revenue["by_currency"]["USD"]["net_cents"], 5000)

    def test_jobs_report_aging_and_overdue(self):
        piece = seed_piece(self.svc, self.customer["id"],
                           piece_type="necklace")
        make_job(self.svc, self.customer["id"], piece["id"],
                 promised_on="2026-03-05")
        self.svc.clock.advance_days(40)
        report = self.reports.jobs_report()
        self.assertEqual(report["aging"]["31_90"], 2)
        self.assertEqual(len(report["overdue"]), 1)

    def test_inventory_report_value(self):
        report = self.reports.inventory_report()
        # 24*1400 + 40*900 + 3*2600 + 12*1800 = 99000
        self.assertEqual(report["cost_value_cents"], 99000)
        self.assertIn("metal_wire", report["by_category"])

    def test_piece_report(self):
        report = self.reports.piece_report()
        self.assertEqual(report["by_type"]["ring"], 1)
        self.assertEqual(
            report["in_studio_declared_value_by_currency"],
            {"USD": 1200000})

    def test_technician_report(self):
        report = self.reports.technician_report()
        self.assertEqual(len(report["technicians"]), 3)

    def test_gift_cards_report_liability(self):
        self.svc.issue_gift_card(10000)
        self.svc.issue_gift_card(5000, currency="EUR")
        report = self.reports.gift_cards_report()
        self.assertEqual(report["liability_by_currency"],
                         {"USD": 10000, "EUR": 5000})

    def test_claims_and_invoices_reports(self):
        self.svc.issue_invoice(job_id=self.job["id"])
        claim = self.svc.add_claim(self.job["id"], 10000)
        self.svc.approve_claim(claim["id"], 8000)
        self.assertEqual(
            self.reports.invoices_report()
            ["gross_by_currency"]["USD"], 85000)
        self.assertEqual(
            self.reports.claims_report()
            ["approved_by_currency"]["USD"], 8000)

    def test_unclaimed_and_qc_reports(self):
        advance_to_studio(self.svc, self.job["id"])
        report = self.reports.qc_report()
        self.assertEqual(len(report["in_quality_check"]), 1)
        self.assertEqual(self.reports.unclaimed_report()["count"], 0)

    def test_end_of_day(self):
        self.svc.add_payment(10000, job_id=self.job["id"])
        report = self.reports.end_of_day("2026-03-02")
        self.assertEqual(report["jobs_intake"], 1)
        self.assertEqual(
            report["by_currency"]["USD"]["payments_cents"], 10000)

    def test_unknown_report_rejected(self):
        with self.assertRaises(ValidationError):
            self.reports.report("astrology")

    def test_report_dispatch(self):
        self.assertIn("jobs_active", self.reports.report("summary"))


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        seed_customer(self.svc)

    def test_export_customers(self):
        text = export_csv(self.svc, "customers")
        self.assertIn("Eleanor Hart", text)
        self.assertTrue(text.startswith("id,name,phone"))

    def test_export_unknown_kind_rejected(self):
        with self.assertRaises(ValidationError):
            export_csv(self.svc, "secrets")

    def test_formula_injection_escaped(self):
        self.svc.add_customer("=2+5", phone="555-7777")
        text = export_csv(self.svc, "customers")
        self.assertIn("'=2+5", text)
        self.assertEqual(escape_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(escape_cell("plain"), "plain")

    def test_import_customers(self):
        text = ("name,phone,email,source,credit_limit_cents\n"
                "Marcus Webb,555-0163,marcus@example.com,walk_in,0\n"
                "June Park,555-0180,june@example.com,referral,5000\n")
        result = import_csv(self.svc, "customers", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(len(self.svc.list_customers()), 3)

    def test_import_bad_row_rolls_back_all(self):
        text = ("name,phone,email\n"
                "Good One,555-0163,good@example.com\n"
                "Bad One,555-0180,not-an-email\n")
        with self.assertRaises(ValidationError):
            import_csv(self.svc, "customers", text)
        self.assertEqual(len(self.svc.list_customers()), 1)

    def test_import_inventory_and_pieces(self):
        result = import_csv(
            self.svc, "inventory",
            "sku,name,category,quantity,reorder_level,cost_cents,"
            "retail_price_cents\nAU18-20,Gold wire 20mm,metal_wire,"
            "10,2,1500,3400\n")
        self.assertEqual(result["imported"], 1)
        customer_id = self.svc.list_customers()[0]["id"]
        result = import_csv(
            self.svc, "pieces",
            "customer_id,piece_type,brand,hallmark_year,"
            "declared_value_cents\n"
            f"{customer_id},earrings,Atelier,1920,85000\n")
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(self.svc.list_pieces()), 1)

    def test_import_unknown_kind_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.svc, "jobs", "a,b\n1,2\n")

    def test_import_empty_rejected(self):
        with self.assertRaises(ValidationError):
            import_csv(self.svc, "customers", "   ")


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        self.svc.issue_invoice(job_id=self.job["id"])

    def test_backup_round_trip(self):
        data = backup(self.svc)
        other = make_service()
        result = restore(other, copy.deepcopy(data))
        self.assertTrue(result["restored"])
        self.assertEqual(len(other.list_customers()), 1)
        self.assertEqual(other.get_job(1)["ticket_number"],
                         "JOB-000001")
        self.assertEqual(other.settings()["currency"], "USD")

    def test_backup_json_round_trip(self):
        other = make_service()
        restore(other, backup_json(self.svc))
        self.assertEqual(len(other.list_jobs()), 1)

    def test_foreign_backup_rejected(self):
        data = backup(self.svc)
        data["app"] = "keydesk-pro"
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_unknown_top_level_field_rejected(self):
        data = backup(self.svc)
        data["surprise"] = True
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_unknown_row_field_rejected(self):
        data = backup(self.svc)
        data["tables"]["customers"][0]["nickname"] = "El"
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_missing_row_field_rejected(self):
        data = backup(self.svc)
        del data["tables"]["customers"][0]["email"]
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_bool_as_int_rejected(self):
        data = backup(self.svc)
        data["tables"]["customers"][0]["credit_limit_cents"] = True
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_float_money_rejected(self):
        data = backup(self.svc)
        data["tables"]["jobs"][0]["total_cents"] = 850.0
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_dangling_reference_rejected(self):
        data = backup(self.svc)
        data["tables"]["jobs"][0]["piece_id"] = 999
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_duplicate_invoice_number_rejected(self):
        data = backup(self.svc)
        duplicate = copy.deepcopy(data["tables"]["invoices"][0])
        duplicate["id"] = 99
        data["tables"]["invoices"].append(duplicate)
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_negative_money_rejected(self):
        data = backup(self.svc)
        data["tables"]["payments"].append({
            "id": 50, "kind": "payment", "job_id": 1,
            "retail_sale_id": 0, "customer_id": 1,
            "gift_card_id": 0, "amount_cents": -100,
            "method": "cash", "currency": "USD", "staff_id": 0,
            "reference": "", "idempotency_key": "",
            "commission_bps": 0, "created_at": "2026-03-02"})
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_bad_enum_in_backup_rejected(self):
        data = backup(self.svc)
        data["tables"]["jobs"][0]["status"] = "in_the_post"
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_invoice_numbers_never_reused_after_restore(self):
        old_backup = backup(self.svc)  # contains INV-000001
        # Issue and void a second invoice after the backup.
        piece2 = seed_piece(self.svc, self.customer["id"],
                            piece_type="necklace")
        job2 = make_job(self.svc, self.customer["id"], piece2["id"])
        invoice2 = self.svc.issue_invoice(job_id=job2["id"])
        self.assertEqual(invoice2["number"], "INV-000002")
        # Restore the older backup: INV-000002 must stay retired.
        restore(self.svc, copy.deepcopy(old_backup))
        piece3 = seed_piece(self.svc, self.customer["id"],
                            piece_type="bracelet")
        job3 = make_job(self.svc, self.customer["id"], piece3["id"])
        invoice3 = self.svc.issue_invoice(job_id=job3["id"])
        self.assertEqual(invoice3["number"], "INV-000003")

    def test_corrupt_json_rejected(self):
        with self.assertRaises(ValidationError):
            restore(self.svc, "{not json")


if __name__ == "__main__":
    unittest.main()
