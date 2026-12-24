"""Assignments, shifts, payroll, reports, CSV, backup/restore."""
import copy

from helpers import FrameTestCase
from framedesk.io_csv import (backup, escape_cell, export_csv,
                              import_csv, restore)


class AssignmentShiftPayrollTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_assign_and_finish_piece_pay(self):
        member = self.staff(piece_rate_bps=500)
        job = self.job(items=self.items)
        assignment = self.service.assign_job(
            job["id"], member["id"], stage="cutting")
        self.service.start_assignment(
            assignment["id"], at="2026-01-05T09:00:00+00:00")
        finished = self.service.finish_assignment(
            assignment["id"], at="2026-01-05T10:30:00+00:00")
        self.assertEqual(finished["minutes"], 90)
        # 5% of 18646 = 932.3 -> 932
        self.assertEqual(finished["piece_cents"], 932)

    def test_rework_assignment_no_piece_pay(self):
        member = self.staff()
        job = self.job(items=self.items)
        assignment = self.service.assign_job(
            job["id"], member["id"], stage="joining",
            rework=True)
        self.service.start_assignment(assignment["id"])
        finished = self.service.finish_assignment(assignment["id"])
        self.assertEqual(finished["piece_cents"], 0)

    def test_finish_before_start_rejected(self):
        member = self.staff()
        job = self.job(items=self.items)
        assignment = self.service.assign_job(job["id"],
                                             member["id"])
        self.assertFails(self.service.finish_assignment,
                         assignment["id"])

    def test_bench_board(self):
        member = self.staff()
        job = self.job(items=self.items)
        self.service.assign_job(job["id"], member["id"])
        board = self.service.bench_board()
        self.assertEqual(len(board[member["id"]]), 1)

    def test_shift_overlap_rejected(self):
        member = self.staff()
        self.service.add_shift(member["id"],
                               "2026-01-05T09:00:00",
                               "2026-01-05T17:00:00")
        self.assertFails(self.service.add_shift, member["id"],
                         "2026-01-05T16:00:00",
                         "2026-01-05T18:00:00")

    def test_shift_rate_snapshot(self):
        member = self.staff(hourly_rate_cents=3000)
        shift = self.service.add_shift(member["id"],
                                       "2026-01-05T09:00:00",
                                       "2026-01-05T17:00:00")
        self.service.update_staff(member["id"],
                                  hourly_rate_cents=9000)
        payroll = self.service.payroll(member["id"])
        self.assertEqual(
            payroll["by_currency"]["USD"]["hourly_cents"],
            8 * 3000)
        self.assertEqual(shift["minutes"], 480)

    def test_payroll_combines_components(self):
        member = self.staff(hourly_rate_cents=3000,
                            piece_rate_bps=500,
                            commission_bps=200)
        self.service.add_shift(member["id"],
                               "2026-01-05T09:00:00",
                               "2026-01-05T13:00:00")
        job = self.job(items=self.items)
        assignment = self.service.assign_job(job["id"],
                                             member["id"])
        self.service.start_assignment(assignment["id"])
        self.service.finish_assignment(assignment["id"])
        self.service.add_payment(10000, job_id=job["id"],
                                 staff_id=member["id"])
        payroll = self.service.payroll(member["id"])
        entry = payroll["by_currency"]["USD"]
        self.assertEqual(entry["hourly_cents"], 12000)
        self.assertEqual(entry["piece_cents"], 932)
        self.assertEqual(entry["commission_cents"], 200)
        self.assertEqual(entry["total_cents"],
                         12000 + 932 + 200)

    def test_payroll_date_range(self):
        member = self.staff()
        self.service.add_shift(member["id"],
                               "2026-01-05T09:00:00",
                               "2026-01-05T17:00:00")
        payroll = self.service.payroll(
            member["id"], date_from="2026-02-01")
        self.assertEqual(payroll["by_currency"], {})


class ReportTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_summary_counts(self):
        self.ready_job(items=self.items)
        summary = self.reports.summary()
        self.assertEqual(summary["jobs_active"], 1)
        self.assertEqual(summary["customers"], 1)

    def test_revenue_groups_currency(self):
        job = self.job(items=self.items)
        self.service.add_payment(5000, job_id=job["id"])
        revenue = self.reports.revenue()
        self.assertEqual(
            revenue["by_currency"]["USD"]["payments_cents"], 5000)

    def test_revenue_excludes_gift_card_redemption(self):
        card = self.service.issue_gift_card(10000)
        job = self.job(items=self.items)
        self.service.add_payment(4000, job_id=job["id"],
                                 method="gift_card",
                                 gift_card_id=card["id"])
        revenue = self.reports.revenue()
        entry = revenue["by_currency"]["USD"]
        self.assertEqual(entry["gift_card_sales_cents"], 10000)
        self.assertEqual(entry["payments_cents"], 0)

    def test_wip_overdue(self):
        job = self.job(items=self.items,
                       promised_on="2026-01-06")
        self.clock.advance(days=5)
        wip = self.reports.wip_report()
        self.assertEqual(wip["overdue"], 1)
        self.assertEqual(wip["jobs"][0]["ticket_number"],
                         job["ticket_number"])

    def test_materials_report_waste(self):
        self.ready_job(items=self.items)
        report = self.reports.materials_report()
        self.assertEqual(
            report["by_material"]["moulding"]["waste_mm"], 226)
        self.assertEqual(
            report["by_material"]["mat_board"]["sheets"], 1)

    def test_inventory_value_at_cost(self):
        report = self.reports.inventory_report()
        self.assertGreater(report["stock_value_at_cost_cents"], 0)

    def test_qc_report(self):
        self.ready_job(items=self.items)
        report = self.reports.qc_report()
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["pass_rate_bps"], 10000)

    def test_artwork_report_declared_value(self):
        self.job(items=self.items)
        report = self.reports.artwork_report()
        self.assertEqual(
            report["declared_value_in_studio_by_currency"]["USD"],
            80000)

    def test_expenses_report(self):
        self.service.add_expense("materials", "Mat board", 12000)
        self.service.add_expense("rent", "Workshop", 90000)
        report = self.reports.expenses_report()
        self.assertEqual(report["total_by_currency"]["USD"],
                         102000)

    def test_end_of_day(self):
        job = self.job(items=self.items)
        self.service.add_payment(5000, job_id=job["id"])
        report = self.reports.end_of_day("2026-01-05")
        self.assertEqual(
            report["by_currency"]["USD"]["payments_cents"], 5000)

    def test_unknown_report_rejected(self):
        self.assertFails(self.reports.report, "astrology")

    def test_report_dispatch(self):
        self.assertIn("by_currency",
                      self.reports.report("revenue"))


class CsvTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_export_customers(self):
        self.customer(name="Ada")
        text = export_csv(self.service, "customers")
        self.assertIn("Ada", text)
        self.assertTrue(text.startswith("id,name,"))

    def test_export_formula_injection_escaped(self):
        self.customer(name="=SUM(A1:A9)")
        text = export_csv(self.service, "customers")
        self.assertIn("'=SUM(A1:A9)", text)

    def test_escape_cell_variants(self):
        for raw in ("=x", "+x", "-x", "@x", "\tx", "  =x"):
            self.assertTrue(escape_cell(raw).startswith("'"))
        self.assertEqual(escape_cell("plain"), "plain")
        self.assertEqual(escape_cell(42), "42")

    def test_import_customers(self):
        text = ("name,phone,email,credit_limit_cents\n"
                "Ada,555-0101,ada@example.com,100000\n"
                "Bob,555-0102,bob@example.com,0\n")
        result = import_csv(self.service, "customers", text)
        self.assertEqual(result["imported"], 2)

    def test_import_all_or_nothing(self):
        text = ("name,phone,email\n"
                "Ada,555-0101,ada@example.com\n"
                "Bob,555-0102,not-an-email\n")
        self.assertFails(import_csv, self.service, "customers",
                         text)
        self.assertEqual(self.service.list_customers(), [])

    def test_import_unknown_column_rejected(self):
        self.assertFails(
            import_csv, self.service, "customers",
            "name,phone,surprise\nAda,555-0101,x\n")

    def test_import_inventory_moulding(self):
        text = ("sku,name,category,unit,price_basis,quantity,"
                "retail_price_cents,profile_width_mm\n"
                "MOULD-WAL-25,Walnut moulding,moulding,mm,"
                "per_meter,30000,2200,25\n")
        result = import_csv(self.service, "inventory", text)
        self.assertEqual(result["imported"], 1)
        item = self.service.get_inventory_by_sku("MOULD-WAL-25")
        self.assertEqual(item["quantity"], 30000)

    def test_import_artworks(self):
        customer = self.customer()
        text = ("customer_id,title,medium,width_mm,height_mm,"
                "declared_value_cents\n"
                f"{customer['id']},Seascape,oil,600,450,120000\n")
        result = import_csv(self.service, "artworks", text)
        self.assertEqual(result["imported"], 1)

    def test_export_import_round_trip(self):
        self.customer(name="Ada")
        text = export_csv(self.service, "customers")
        from framedesk.services import FrameService
        other = FrameService(":memory:", clock=self.clock)
        try:
            result = import_csv(other, "customers", text)
            self.assertEqual(result["imported"], 1)
        finally:
            other.close()

    def test_import_empty_rejected(self):
        self.assertFails(import_csv, self.service, "customers",
                         "")

    def test_export_unknown_kind_rejected(self):
        self.assertFails(export_csv, self.service, "secrets")


class BackupTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()
        self.ready = self.ready_job(items=self.items)
        self.service.issue_invoice(job_id=self.ready["id"])
        self.service.issue_gift_card(10000)

    def test_backup_restore_round_trip(self):
        data = backup(self.service)
        result = restore(self.service, copy.deepcopy(data))
        self.assertEqual(result["restored"]["jobs"], 1)
        self.assertEqual(len(self.service.list_jobs()), 1)

    def test_restore_into_fresh_database(self):
        from framedesk.services import FrameService
        data = backup(self.service)
        other = FrameService(":memory:", clock=self.clock)
        try:
            restore(other, copy.deepcopy(data))
            self.assertEqual(len(other.list_jobs()), 1)
            self.assertEqual(
                other.list_jobs()[0]["ticket_number"],
                "FRM-000001")
        finally:
            other.close()

    def test_foreign_backup_rejected(self):
        data = backup(self.service)
        data["app"] = "some-other-app"
        self.assertFails(restore, self.service, data)

    def test_unknown_field_rejected(self):
        data = backup(self.service)
        data["surprise"] = 1
        self.assertFails(restore, self.service, data)

    def test_bool_as_int_rejected(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["total_cents"] = True
        self.assertFails(restore, self.service, data)

    def test_float_money_rejected(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["total_cents"] = 18646.0
        self.assertFails(restore, self.service, data)

    def test_nan_rejected(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["total_cents"] = float("nan")
        self.assertFails(restore, self.service, data)

    def test_negative_money_rejected(self):
        data = backup(self.service)
        data["tables"]["customers"][0][
            "credit_limit_cents"] = -5
        self.assertFails(restore, self.service, data)

    def test_dangling_reference_rejected(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["customer_id"] = 9999
        self.assertFails(restore, self.service, data)

    def test_duplicate_ticket_rejected(self):
        data = backup(self.service)
        duplicate = copy.deepcopy(data["tables"]["jobs"][0])
        duplicate["id"] = 999
        data["tables"]["jobs"].append(duplicate)
        self.assertFails(restore, self.service, data)

    def test_tampered_job_total_rejected(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["total_cents"] += 1
        self.assertFails(restore, self.service, data)

    def test_tampered_gift_balance_rejected(self):
        data = backup(self.service)
        data["tables"]["gift_cards"][0]["balance_cents"] += 1
        self.assertFails(restore, self.service, data)

    def test_tampered_stock_rejected(self):
        data = backup(self.service)
        data["tables"]["inventory_items"][0]["quantity"] += 1
        self.assertFails(restore, self.service, data)

    def test_unknown_enum_rejected(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["status"] = "flying"
        self.assertFails(restore, self.service, data)

    def test_missing_table_rejected(self):
        data = backup(self.service)
        del data["tables"]["claims"]
        self.assertFails(restore, self.service, data)

    def test_invoice_number_never_reissued_after_restore(self):
        data = backup(self.service)
        # Issue a second invoice elsewhere, then restore the older
        # backup: the next number must still move forward.
        customer = self.customer()
        art = self.artwork(customer["id"])
        job2 = self.job(customer, art, items=self.items)
        second = self.service.issue_invoice(job_id=job2["id"])
        self.assertEqual(second["number"], "INV-000002")
        restore(self.service, copy.deepcopy(data))
        customer = self.customer()
        art = self.artwork(customer["id"])
        job3 = self.job(customer, art, items=self.items)
        third = self.service.issue_invoice(job_id=job3["id"])
        self.assertEqual(third["number"], "INV-000003")

    def test_failed_restore_leaves_data_intact(self):
        data = backup(self.service)
        data["tables"]["jobs"][0]["total_cents"] += 1
        self.assertFails(restore, self.service, data)
        self.assertEqual(len(self.service.list_jobs()), 1)
