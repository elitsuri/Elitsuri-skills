import unittest

from helpers import (MONDAY, add_booking, add_client, add_photographer,
                     make_service)
from photodesk.errors import ConflictError, ValidationError
from photodesk.reports import Reports


class GearTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)
        self.gear = self.svc.add_gear("Canon EOS R5", category="camera",
                                      serial="CR5-001",
                                      replacement_cents=389900)

    def test_reserve_and_checkout_return(self):
        link = self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        self.assertEqual(link["status"], "reserved")
        self.svc.checkout_gear(link["id"])
        returned = self.svc.return_gear(link["id"])
        self.assertEqual(returned["status"], "returned")
        self.assertEqual(returned["damage_fee_cents"], 0)

    def test_double_reserve_same_booking_rejected(self):
        self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        with self.assertRaises(ConflictError):
            self.svc.reserve_gear(self.booking["id"], self.gear["id"])

    def test_gear_conflict_overlapping_booking(self):
        self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        other_client = add_client(self.svc, "B", email="b@example.com")
        other_person = add_photographer(self.svc, "Jonas")
        other = add_booking(self.svc, other_client, other_person,
                            start="10:30")
        with self.assertRaises(ConflictError):
            self.svc.reserve_gear(other["id"], self.gear["id"])

    def test_gear_same_item_later_slot_ok(self):
        self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        other_client = add_client(self.svc, "B", email="b@example.com")
        other_person = add_photographer(self.svc, "Jonas")
        other = add_booking(self.svc, other_client, other_person,
                            start="13:00")
        link = self.svc.reserve_gear(other["id"], self.gear["id"])
        self.assertEqual(link["status"], "reserved")

    def test_maintenance_gear_blocked(self):
        gear = self.svc.add_gear("Old body", status="maintenance",
                                 maintenance_until="2027-02-01")
        with self.assertRaises(ConflictError):
            self.svc.reserve_gear(self.booking["id"], gear["id"])

    def test_maintenance_gear_after_until_ok(self):
        gear = self.svc.add_gear("Old body", status="maintenance",
                                 maintenance_until="2027-01-01")
        link = self.svc.reserve_gear(self.booking["id"], gear["id"])
        self.assertEqual(link["status"], "reserved")

    def test_maintenance_needs_until_date(self):
        with self.assertRaises(ValidationError):
            self.svc.add_gear("Old body", status="maintenance")

    def test_damaged_gear_blocked(self):
        gear = self.svc.add_gear("Broken lens", status="damaged")
        with self.assertRaises(ConflictError):
            self.svc.reserve_gear(self.booking["id"], gear["id"])

    def test_return_damaged_charges_fee_and_marks_gear(self):
        link = self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        self.svc.checkout_gear(link["id"])
        result = self.svc.return_gear(link["id"], condition="damaged",
                                      damage_fee_cents=25000)
        self.assertEqual(result["damage_fee_cents"], 25000)
        self.assertEqual(self.svc.get_gear(self.gear["id"])["status"],
                         "damaged")
        fees = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["kind"] == "fee"]
        self.assertEqual(fees[0]["amount_cents"], 25000)

    def test_return_lost_defaults_to_replacement(self):
        link = self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        self.svc.checkout_gear(link["id"])
        result = self.svc.return_gear(link["id"], condition="lost")
        self.assertEqual(result["damage_fee_cents"], 389900)

    def test_cancel_reservation_frees_gear(self):
        link = self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        self.svc.cancel_gear_reservation(link["id"])
        again = self.svc.reserve_gear(self.booking["id"],
                                      self.gear["id"])
        self.assertEqual(again["status"], "reserved")

    def test_cancel_booking_releases_gear(self):
        link = self.svc.reserve_gear(self.booking["id"], self.gear["id"])
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        rows = self.svc.list_booking_gear(booking_id=self.booking["id"])
        self.assertEqual(rows[0]["status"], "cancelled")
        self.assertEqual(rows[0]["id"], link["id"])

    def test_reserve_on_cancelled_rejected(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.reserve_gear(self.booking["id"], self.gear["id"])

    def test_gear_alerts_report(self):
        self.svc.add_gear("In service", status="maintenance",
                          maintenance_until="2026-12-25")
        alerts = Reports(self.svc).gear_alerts()
        self.assertEqual(len(alerts["alerts"]), 1)
        self.assertTrue(alerts["alerts"][0]["due_within_warn_days"])


class StaffAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=240000,
                                   duration_min=480, start="11:00")
        self.second = add_photographer(self.svc, "Jonas Weber")

    def test_assign_second_shooter_flat_fee(self):
        row = self.svc.assign_staff(self.booking["id"], self.second["id"],
                                    flat_fee_cents=35000)
        self.assertEqual(row["pay_cents"], 35000)
        self.assertEqual(row["hours_minutes"], 480)

    def test_assign_hourly_pay_rounds_half_up(self):
        row = self.svc.assign_staff(self.booking["id"], self.second["id"],
                                    hourly_rate_cents=5001,
                                    hours_minutes=90)
        self.assertEqual(row["pay_cents"], 7502)

    def test_assign_lead_photographer_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.assign_staff(self.booking["id"],
                                  self.booking["photographer_id"])

    def test_duplicate_assignment_rejected(self):
        self.svc.assign_staff(self.booking["id"], self.second["id"])
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(self.booking["id"], self.second["id"])

    def test_assignment_conflicts_with_own_booking(self):
        client = add_client(self.svc, "B", email="b@example.com")
        add_booking(self.svc, client, self.second, start="12:00")
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(self.booking["id"], self.second["id"])

    def test_assignment_conflicts_with_other_assignment(self):
        client = add_client(self.svc, "B", email="b@example.com")
        lead = add_photographer(self.svc, "Priya")
        other = add_booking(self.svc, client, lead, start="12:00")
        self.svc.assign_staff(other["id"], self.second["id"])
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(self.booking["id"], self.second["id"])

    def test_assignment_time_off_blocked(self):
        self.svc.add_time_off(self.second["id"], MONDAY, MONDAY)
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(self.booking["id"], self.second["id"])

    def test_assignment_on_cancelled_rejected(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(self.booking["id"], self.second["id"])

    def test_cancel_booking_cancels_assignments(self):
        row = self.svc.assign_staff(self.booking["id"],
                                    self.second["id"])
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        rows = self.svc.list_assignments(booking_id=self.booking["id"])
        self.assertEqual(rows[0]["status"], "cancelled")
        self.assertEqual(rows[0]["id"], row["id"])

    def test_update_assignment_status_and_fee(self):
        row = self.svc.assign_staff(self.booking["id"],
                                    self.second["id"],
                                    flat_fee_cents=30000)
        updated = self.svc.update_assignment(
            row["id"], status="confirmed", flat_fee_cents=32000)
        self.assertEqual(updated["pay_cents"], 32000)

    def test_paid_assignment_immutable(self):
        row = self.svc.assign_staff(self.booking["id"],
                                    self.second["id"],
                                    flat_fee_cents=30000)
        self.svc.update_assignment(row["id"], status="paid")
        with self.assertRaises(ConflictError):
            self.svc.update_assignment(row["id"], flat_fee_cents=1)
        with self.assertRaises(ConflictError):
            self.svc.delete_assignment(row["id"])

    def test_staff_payroll_buckets(self):
        row = self.svc.assign_staff(self.booking["id"],
                                    self.second["id"],
                                    flat_fee_cents=35000)
        payroll = self.svc.staff_payroll()
        self.assertEqual(payroll[0]["scheduled_cents"], 35000)
        self.svc.update_assignment(row["id"], status="completed")
        payroll = self.svc.staff_payroll()
        self.assertEqual(payroll[0]["owed_cents"], 35000)
        self.svc.update_assignment(row["id"], status="paid")
        payroll = self.svc.staff_payroll()
        self.assertEqual(payroll[0]["paid_cents"], 35000)

    def test_commission_payroll(self):
        lead_id = self.booking["photographer_id"]
        self.svc.update_photographer(lead_id, commission_bps=1000)
        for payment in self.svc.list_payments(
                booking_id=self.booking["id"]):
            self.svc.record_payment(payment["id"])
        self.svc.add_tip(self.booking["id"], 5000)
        payroll = self.svc.payroll()
        entry = [p for p in payroll
                 if p["photographer_id"] == lead_id][0]
        self.assertEqual(entry["commission_cents"], 24000)
        self.assertEqual(entry["tips_cents"], 5000)
        self.assertEqual(entry["total_due_cents"], 29000)

    def test_commission_refund_clawback(self):
        lead_id = self.booking["photographer_id"]
        self.svc.update_photographer(lead_id, commission_bps=1000)
        for payment in self.svc.list_payments(
                booking_id=self.booking["id"]):
            self.svc.record_payment(payment["id"])
        self.svc.add_refund(40000, booking_id=self.booking["id"])
        entry = self.svc.payroll()[0]
        self.assertEqual(entry["net_collected_cents"], 200000)
        self.assertEqual(entry["commission_cents"], 20000)


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_expense_with_vat_split(self):
        expense = self.svc.add_expense("lab", 12000, vat_bps=2000,
                                       vendor="ProLab")
        self.assertEqual(expense["net_cents"], 10000)
        self.assertEqual(expense["vat_cents"], 2000)

    def test_expense_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("yachts", 1000)

    def test_expense_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("lab", 0)

    def test_expense_linked_to_booking_currency(self):
        booking = add_booking(self.svc, price_cents=10000,
                              currency="EUR")
        expense = self.svc.add_expense("travel", 3200,
                                       booking_id=booking["id"])
        self.assertEqual(expense["currency"], "EUR")

    def test_expense_list_filters(self):
        self.svc.add_expense("lab", 1000, expense_date="2026-12-01")
        self.svc.add_expense("travel", 2000, expense_date="2026-12-10")
        self.assertEqual(len(self.svc.list_expenses(category="lab")), 1)
        self.assertEqual(len(self.svc.list_expenses(
            date_from="2026-12-05")), 1)

    def test_expense_update_and_delete(self):
        expense = self.svc.add_expense("lab", 1000)
        updated = self.svc.update_expense(expense["id"],
                                          amount_cents=1500)
        self.assertEqual(updated["amount_cents"], 1500)
        self.svc.delete_expense(expense["id"])
        self.assertEqual(self.svc.list_expenses(), [])

    def test_expenses_summary(self):
        self.svc.add_expense("lab", 1000, expense_date="2026-12-01")
        self.svc.add_expense("lab", 2000, expense_date="2026-12-02")
        self.svc.add_expense("travel", 500, expense_date="2026-11-02")
        summary = Reports(self.svc).expenses_summary()
        self.assertEqual(summary["by_currency"]["USD"], 3500)
        self.assertEqual(summary["expenses"], 3)
        lab = [r for r in summary["by_category"]
               if r["category"] == "lab"][0]
        self.assertEqual(lab["total_cents"], 3000)

    def test_profit_report(self):
        booking = add_booking(self.svc, price_cents=10000)
        for payment in self.svc.list_payments(
                booking_id=booking["id"]):
            self.svc.record_payment(payment["id"])
        self.svc.add_expense("lab", 2500)
        profit = Reports(self.svc).profit()
        self.assertEqual(profit[0]["net_collected_cents"], 10000)
        self.assertEqual(profit[0]["profit_cents"], 7500)


if __name__ == "__main__":
    unittest.main()
