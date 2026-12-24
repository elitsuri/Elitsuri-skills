import unittest

from helpers import (advance_to_ready, advance_to_repair, make_job,
                     make_service, seed_bike, seed_catalog,
                     seed_customer, seed_parts, seed_staff)
from bikedesk import Reports
from bikedesk.errors import BikeDeskError


class PayrollBase(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        self.senior, self.mechanic, self.sales = seed_staff(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])


class AssignmentTests(PayrollBase):
    def test_assign_before_repair_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"], self.senior["id"],
                                   stage="drivetrain")

    def test_assign_after_ready_rejected(self):
        advance_to_ready(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"], self.senior["id"],
                                   stage="drivetrain")

    def test_assign_in_repair_snapshots_piece_rate(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="drivetrain")
        self.assertEqual(assignment["piece_rate_cents"], 2500)
        self.s.update_staff(self.senior["id"], piece_rate_cents=9999)
        stored = self.s.list_assignments(job_id=self.job["id"])[0]
        self.assertEqual(stored["piece_rate_cents"], 2500)

    def test_stage_pays_once_unless_rework(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.assign_mechanic(self.job["id"], self.senior["id"],
                               stage="brakes")
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"],
                                   self.mechanic["id"], stage="brakes")

    def test_rework_assignment_needs_rework_cycle(self):
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"], self.senior["id"],
                                   stage="brakes", is_rework=True)
        self.s.advance_job(self.job["id"], "quality_check")
        self.s.advance_job(self.job["id"], "in_repair")  # rework
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="brakes",
            is_rework=True)
        self.assertEqual(assignment["is_rework"], 1)

    def test_finish_assignment_late_after_ready(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        self.s.start_assignment(assignment["id"])
        self.s.advance_job(self.job["id"], "quality_check")
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      95)
        self.s.advance_job(self.job["id"], "ready")
        finished = self.s.finish_assignment(assignment["id"],
                                            minutes=60)
        self.assertEqual(finished["status"], "done")

    def test_cancel_done_assignment_rejected(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        self.s.finish_assignment(assignment["id"])
        with self.assertRaises(BikeDeskError):
            self.s.cancel_assignment(assignment["id"])


class ShiftTests(PayrollBase):
    def test_add_shift_snapshots_rate(self):
        shift = self.s.add_shift(self.senior["id"], "2026-03-02",
                                 540, 1020)
        self.assertEqual(shift["minutes"], 480)
        self.assertEqual(shift["hourly_rate_cents"], 3200)
        self.s.update_staff(self.senior["id"], hourly_rate_cents=9999)
        stored = self.s.list_shifts(staff_id=self.senior["id"])[0]
        self.assertEqual(stored["hourly_rate_cents"], 3200)

    def test_overlapping_shift_rejected(self):
        self.s.add_shift(self.senior["id"], "2026-03-02", 540, 1020)
        with self.assertRaises(BikeDeskError):
            self.s.add_shift(self.senior["id"], "2026-03-02", 1000,
                             1100)
        # Adjacent is fine; another person is fine.
        self.s.add_shift(self.senior["id"], "2026-03-02", 1020, 1080)
        self.s.add_shift(self.mechanic["id"], "2026-03-02", 540, 1020)

    def test_shift_end_before_start_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_shift(self.senior["id"], "2026-03-02", 1020,
                             540)


class PayrollTests(PayrollBase):
    def test_hourly_payroll(self):
        self.s.add_shift(self.senior["id"], "2026-03-02", 540, 1020)
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        self.assertEqual(rows[0]["hourly_cents"], 8 * 3200)

    def test_future_shift_earns_nothing(self):
        self.s.add_shift(self.senior["id"], "2026-03-10", 540, 1020)
        with self.assertRaises(BikeDeskError):
            self.s.payroll("2026-03-01", "2026-03-10")
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        self.assertEqual(rows, [])

    def test_piece_payroll(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        self.s.finish_assignment(assignment["id"], minutes=60)
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        self.assertEqual(rows[0]["piece_cents"], 2500)

    def test_commission_payroll(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              staff_id=self.sales["id"])
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        self.assertEqual(rows[0]["commission_cents"], 255)  # 3%

    def test_no_piece_plus_commission_double_count(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        self.s.finish_assignment(assignment["id"], minutes=60)
        balance = self.s.get_job(self.job["id"])["balance_cents"]
        self.s.record_payment("job", self.job["id"], balance,
                              staff_id=self.senior["id"])
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        senior = [r for r in rows
                  if r["staff_id"] == self.senior["id"]][0]
        self.assertEqual(senior["piece_cents"], 2500)
        self.assertEqual(senior["commission_cents"], 0)

    def test_commission_net_of_refunds(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              staff_id=self.sales["id"])
        self.s.refund("job", self.job["id"], 8500,
                      staff_id=self.sales["id"])
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        self.assertEqual(rows[0]["commission_cents"], 0)

    def test_payroll_grouped_by_currency(self):
        euro = self.s.add_staff("Euro Mech", currency="EUR",
                                hourly_rate_cents=3000)
        self.s.add_shift(self.senior["id"], "2026-03-02", 540, 600)
        self.s.add_shift(euro["id"], "2026-03-02", 540, 600)
        rows = self.s.payroll("2026-03-01", "2026-03-02")
        self.assertEqual({r["currency"] for r in rows},
                         {"USD", "EUR"})

    def test_payroll_period_validation(self):
        with self.assertRaises(BikeDeskError):
            self.s.payroll("2026-03-02", "2026-03-01")


class ExpenseTests(PayrollBase):
    def test_add_and_list_expense(self):
        expense = self.s.add_expense("parts", "Chain restock", 42000)
        self.assertEqual(expense["spent_on"], "2026-03-02")
        self.assertEqual(len(self.s.list_expenses()), 1)

    def test_future_expense_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_expense("parts", "Future", 100,
                               spent_on="2027-01-01")

    def test_bad_expense_category(self):
        with self.assertRaises(BikeDeskError):
            self.s.add_expense("travel", "Trip", 100)

    def test_delete_expense(self):
        expense = self.s.add_expense("rent", "March rent", 150000)
        self.s.delete_expense(expense["id"])
        self.assertEqual(self.s.list_expenses(), [])


class ReportTests(PayrollBase):
    def setUp(self):
        super().setUp()
        self.reports = Reports(self.s)

    def test_summary(self):
        summary = self.reports.summary()
        self.assertEqual(summary["customers"], 1)
        self.assertEqual(summary["jobs_open"], 1)
        self.assertEqual(summary["job_balances_by_currency"],
                         {"USD": 8500})

    def test_revenue_by_method_and_currency(self):
        self.s.record_payment("job", self.job["id"], 5000,
                              method="card")
        self.s.record_payment("job", self.job["id"], 3500,
                              method="cash")
        revenue = self.reports.revenue()
        self.assertEqual(revenue["totals_by_currency"], {"USD": 8500})
        methods = {r["method"]: r["net_cents"]
                   for r in revenue["by_method"]}
        self.assertEqual(methods, {"card": 5000, "cash": 3500})

    def test_revenue_excludes_settlements(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        self.s.settle_account(self.customer["id"], 8500)
        revenue = self.reports.revenue()
        self.assertEqual(revenue["totals_by_currency"], {"USD": 8500})

    def test_wip_overdue(self):
        bike = seed_bike(self.s, self.customer["id"], serial="WIP1")
        make_job(self.s, self.customer["id"], bike["id"],
                 promised_on="2026-03-03")
        self.s.clock.advance_days(5)
        wip = self.reports.wip_report()
        overdue = [r for r in wip if r["overdue"]]
        self.assertEqual(len(overdue), 1)

    def test_wip_future_as_of_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.reports.wip_report(as_of="2027-01-01")

    def test_service_mix(self):
        mix = self.reports.service_mix()
        self.assertEqual(mix[0]["kind"], "tune_up")
        self.assertEqual(mix[0]["total_cents"], 8500)

    def test_inventory_report_value(self):
        report = self.reports.inventory_report()
        self.assertIn("USD", report["value_by_currency"])
        self.assertGreater(
            report["value_by_currency"]["USD"]["cost_cents"], 0)

    def test_customer_balances_report(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        rows = self.reports.customer_balances()
        self.assertEqual(rows[0]["account_balance_cents"], 8500)

    def test_end_of_day(self):
        self.s.record_payment("job", self.job["id"], 8500)
        report = self.reports.end_of_day()
        self.assertEqual(report["payments"], 1)
        self.assertEqual(report["jobs_intake"], 1)

    def test_unknown_report_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.reports.report("everything")

    def test_all_named_reports_run(self):
        for name in ("summary", "revenue", "jobs", "wip",
                     "service-mix", "bikes", "inventory",
                     "technicians", "payroll", "gift-cards", "claims",
                     "unclaimed", "invoices", "customer-balances",
                     "expenses", "qc", "retail", "reminders",
                     "end-of-day"):
            self.assertIsNotNone(self.reports.report(name), name)

    def test_currencies_never_mixed_in_reports(self):
        euro_customer = seed_customer(
            self.s, name="Euro", phone="555-7777",
            email="euro@example.com", currency="EUR")
        euro_bike = seed_bike(self.s, euro_customer["id"],
                              serial="EUR9", currency="EUR")
        self.s.add_labor("EUR-TUNE", "Euro tune", flat_cents=7000,
                         currency="EUR")
        self.s.create_job(euro_customer["id"], euro_bike["id"],
                          "tune_up", [{"service_code": "EUR-TUNE"}],
                          currency="EUR")
        summary = self.reports.summary()
        self.assertEqual(summary["job_balances_by_currency"],
                         {"USD": 8500, "EUR": 7000})


if __name__ == "__main__":
    unittest.main()
