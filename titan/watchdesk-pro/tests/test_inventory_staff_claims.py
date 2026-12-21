import unittest

from helpers import (advance_to, make_job, make_service, pay_in_full,
                     seed_catalog, seed_customer, seed_inventory,
                     seed_staff)
from watchdesk import ConflictError, ValidationError


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.batteries, self.crystals, self.straps = \
            seed_inventory(self.svc)
    def test_opening_stock_logged(self):
        moves = self.svc.list_stock_moves(
            item_id=self.batteries["id"])
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["balance_after"], 40)
    def test_receive_stock(self):
        self.svc.receive_stock(self.crystals["id"], 10)
        self.assertEqual(
            self.svc.get_inventory_item(self.crystals["id"])
            ["quantity"], 13)
    def test_adjust_stock_damage(self):
        self.svc.adjust_stock(self.batteries["id"], -2,
                              reason="damage")
        self.assertEqual(
            self.svc.get_inventory_item(self.batteries["id"])
            ["quantity"], 38)
    def test_stock_never_negative(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.crystals["id"], -99)
    def test_consume_on_job(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        self.svc.advance_job(job["id"], "assessed")
        move = self.svc.consume_material(
            job["id"], self.batteries["id"], 1)
        self.assertEqual(move["reason"], "consume")
        self.assertEqual(move["balance_after"], 39)
    def test_consume_before_assessment_rejected(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        with self.assertRaises(ConflictError):
            self.svc.consume_material(job["id"],
                                      self.batteries["id"], 1)
    def test_low_stock(self):
        low = self.svc.low_stock_items()
        self.assertEqual([i["sku"] for i in low], ["CRY-30"])
    def test_duplicate_sku(self):
        with self.assertRaises(ConflictError):
            self.svc.add_inventory_item("BAT-377", "Again")
    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_inventory_item("X-1", "X",
                                        category="sole")
    def test_find_by_sku(self):
        self.assertEqual(
            self.svc.find_inventory_by_sku("bat-377")["sku"],
            "BAT-377")
    def test_update_reorder_level(self):
        updated = self.svc.update_inventory_item(
            self.batteries["id"], reorder_level=50)
        self.assertEqual(updated["reorder_level"], 50)
        self.assertIn("BAT-377",
                      [i["sku"] for i in
                       self.svc.low_stock_items()])
    def test_reserved_reasons_rejected_in_adjust(self):
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(self.batteries["id"], -1,
                                  reason="retail_sale")


class StaffPayrollTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.master, self.counter = seed_staff(self.svc)
    def test_add_staff_rates(self):
        self.assertEqual(self.master["hourly_rate_cents"], 4500)
        self.assertEqual(self.master["piece_rate_bps"], 2000)
    def test_bad_role(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", role="cobbler")
    def test_shift_recorded_with_snapshot(self):
        shift = self.svc.add_shift(
            self.master["id"], "2026-03-02T09:00:00",
            "2026-03-02T17:00:00")
        self.assertEqual(shift["minutes"], 480)
        self.assertEqual(shift["hourly_rate_cents"], 4500)
        self.svc.update_staff(self.master["id"],
                              hourly_rate_cents=9000)
        payroll = self.svc.payroll(staff_id=self.master["id"])
        bucket = payroll[0]["by_currency"][0]
        self.assertEqual(bucket["hourly_cents"], 36000)
    def test_shift_overlap_rejected(self):
        self.svc.add_shift(self.master["id"],
                           "2026-03-02T09:00:00",
                           "2026-03-02T17:00:00")
        with self.assertRaises(ConflictError):
            self.svc.add_shift(self.master["id"],
                               "2026-03-02T16:00:00",
                               "2026-03-02T18:00:00")
    def test_shift_over_24h_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.master["id"],
                               "2026-03-01T09:00:00",
                               "2026-03-02T10:00:00")
    def test_shift_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.master["id"],
                               "2026-03-02T17:00:00",
                               "2026-03-02T09:00:00")
    def test_future_shift_not_in_payroll(self):
        self.svc.add_shift(self.master["id"],
                           "2026-03-09T09:00:00",
                           "2026-03-09T17:00:00")
        payroll = self.svc.payroll(staff_id=self.master["id"])
        self.assertEqual(payroll[0]["by_currency"], [])
    def test_delete_shift_soft(self):
        shift = self.svc.add_shift(self.master["id"],
                                   "2026-03-02T09:00:00",
                                   "2026-03-02T17:00:00")
        self.svc.delete_shift(shift["id"])
        self.assertEqual(
            len(self.svc.list_shifts(
                staff_id=self.master["id"])), 0)
    def test_assignment_lifecycle_piece_pay(self):
        job = make_job(self.svc, self.customer["id"])
        assignment = self.svc.assign_staff(
            job["id"], self.master["id"], stage="overhaul")
        self.assertEqual(assignment["piece_rate_bps"], 2000)
        self.svc.start_assignment(
            assignment["id"], at="2026-03-02T09:00:00")
        done = self.svc.finish_assignment(
            assignment["id"], at="2026-03-02T11:00:00")
        self.assertEqual(done["minutes"], 120)
        payroll = self.svc.payroll(staff_id=self.master["id"])
        bucket = payroll[0]["by_currency"][0]
        self.assertEqual(bucket["piece_cents"], 5600)
        self.assertEqual(bucket["assignments_done"], 1)
    def test_finish_before_start_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        assignment = self.svc.assign_staff(
            job["id"], self.master["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"])
    def test_minutes_must_match_times(self):
        job = make_job(self.svc, self.customer["id"])
        assignment = self.svc.assign_staff(
            job["id"], self.master["id"])
        self.svc.start_assignment(
            assignment["id"], at="2026-03-02T09:00:00")
        with self.assertRaises(ValidationError):
            self.svc.finish_assignment(
                assignment["id"], at="2026-03-02T11:00:00",
                minutes=30)
    def test_commission_on_collections_net_refunds(self):
        job = make_job(self.svc, self.customer["id"])
        pay_in_full(self.svc, job["id"],
                    staff_id=self.master["id"])
        self.svc.add_refund(job["id"], 8000,
                            staff_id=self.master["id"])
        payroll = self.svc.payroll(staff_id=self.master["id"])
        bucket = payroll[0]["by_currency"][0]
        # 3% of (28000 - 8000)
        self.assertEqual(bucket["commission_cents"], 600)
    def test_deactivate_with_open_assignment(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.assign_staff(job["id"], self.master["id"])
        with self.assertRaises(ConflictError):
            self.svc.deactivate_staff(self.master["id"])
    def test_assignment_on_ready_job_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(job["id"], self.master["id"])


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])
    def test_claim_cap_multiple(self):
        # 10x the 28000 charge.
        self.assertEqual(
            self.svc.claim_cap_cents(
                self.svc.get_job(self.job["id"])), 280000)
    def test_claim_cap_insurance_higher(self):
        job = make_job(
            self.svc, self.customer["id"], code="BATTERY",
            item={"insurance_value_cents": 900000,
                  "acknowledged": True})
        self.assertEqual(
            self.svc.claim_cap_cents(self.svc.get_job(job["id"])),
            900000)
    def test_add_claim(self):
        claim = self.svc.add_claim(
            self.job["id"], "damage", "Scratched case back", 5000)
        self.assertEqual(claim["status"], "open")
    def test_claim_over_cap_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_claim(self.job["id"], "loss", "Lost",
                               280001)
    def test_aggregate_cap_no_splitting(self):
        self.svc.add_claim(self.job["id"], "damage", "A", 200000)
        with self.assertRaises(ValidationError):
            self.svc.add_claim(self.job["id"], "damage", "B",
                               100000)
    def test_claim_workflow_and_partial_pay(self):
        claim = self.svc.add_claim(
            self.job["id"], "damage", "Scratched", 10000)
        self.svc.set_claim_status(claim["id"], "investigating")
        approved = self.svc.set_claim_status(
            claim["id"], "approved", approved_cents=8000)
        self.assertEqual(approved["approved_cents"], 8000)
        self.svc.pay_claim(claim["id"], 3000)
        paid = self.svc.pay_claim(claim["id"])
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["paid_cents"], 8000)
        payouts = self.svc.list_payouts(kind="claim")
        self.assertEqual(
            sum(p["amount_cents"] for p in payouts), 8000)
    def test_pay_unapproved_rejected(self):
        claim = self.svc.add_claim(
            self.job["id"], "damage", "Scratched", 10000)
        with self.assertRaises(ConflictError):
            self.svc.pay_claim(claim["id"])
    def test_approved_zero_is_resolved(self):
        claim = self.svc.add_claim(
            self.job["id"], "damage", "Minor", 10000)
        approved = self.svc.set_claim_status(
            claim["id"], "approved", approved_cents=0)
        self.assertTrue(approved["resolved_on"])
    def test_claim_on_cancelled_rejected(self):
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_claim(self.job["id"], "damage", "X",
                               1000)
    def test_approve_over_claimed_rejected(self):
        claim = self.svc.add_claim(
            self.job["id"], "damage", "Scratched", 10000)
        with self.assertRaises(ValidationError):
            self.svc.set_claim_status(
                claim["id"], "approved", approved_cents=10001)


class UnclaimedStorageTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
        self.job = make_job(self.svc, self.customer["id"],
                            code="BATTERY")
        advance_to(self.svc, self.job["id"], "ready")
        pay_in_full(self.svc, self.job["id"])
    def test_no_fee_inside_free_window(self):
        self.svc.clock.advance_days(30)
        changed = self.svc.accrue_storage_fees()
        self.assertEqual(changed, [])
    def test_storage_fee_accrues(self):
        self.svc.clock.advance_days(40)
        changed = self.svc.accrue_storage_fees()
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["storage_fee_cents"], 1000)
        self.assertEqual(changed[0]["status"], "unclaimed")
        self.assertEqual(changed[0]["balance_cents"], 1000)
    def test_accrual_idempotent(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage_fees()
        self.assertEqual(self.svc.accrue_storage_fees(), [])
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["storage_fee_cents"], 1000)
    def test_accrual_never_future(self):
        with self.assertRaises(ValidationError):
            self.svc.accrue_storage_fees(as_of="2027-01-01")
    def test_unclaimed_listing(self):
        self.svc.clock.advance_days(45)
        rows = self.svc.unclaimed_jobs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_since_ready"], 45)
    def test_mark_unclaimed_too_early(self):
        with self.assertRaises(ConflictError):
            self.svc.mark_unclaimed(self.job["id"])
    def test_pickup_unclaimed_after_fee_paid(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage_fees()
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(self.job["id"])
        self.svc.add_payment(1000, job_id=self.job["id"])
        detail = self.svc.pickup_job(self.job["id"])
        self.assertEqual(detail["status"], "picked_up")
    def test_disposal_needs_period_and_warnings(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage_fees()
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(self.job["id"])
    def test_disposal_happy_path(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage_fees()
        self.svc.record_warning(self.job["id"], method="phone")
        self.svc.clock.advance_days(10)
        self.svc.record_warning(self.job["id"], method="letter")
        self.svc.clock.advance_days(140)
        detail = self.svc.dispose_unclaimed(self.job["id"])
        self.assertEqual(detail["status"], "disposed")
        self.assertEqual(detail["items"][0]["status"], "disposed")
    def test_disposal_warnings_same_day_rejected(self):
        self.svc.clock.advance_days(40)
        self.svc.accrue_storage_fees()
        self.svc.record_warning(self.job["id"])
        self.svc.record_warning(self.job["id"])
        self.svc.clock.advance_days(160)
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(self.job["id"])
    def test_warning_before_ready_rejected(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        with self.assertRaises(ConflictError):
            self.svc.record_warning(job["id"])
    def test_storage_policy_change_not_retroactive(self):
        self.svc.clock.advance_days(40)
        self.svc.update_settings(
            storage_fee_cents_per_day="200")
        detail = self.svc.job_detail(self.job["id"])
        # Assessed under old policy: 10 days x 100.
        self.assertEqual(detail["storage_fee_cents"], 1000)
        self.svc.clock.advance_days(10)
        self.svc.accrue_storage_fees()
        detail = self.svc.job_detail(self.job["id"])
        # 10 days assessed at the old rate (1000) plus 10 new
        # days at the new rate (2000): a rise never reprices days
        # already assessed, so the total is 3000, not 4000.
        self.assertEqual(detail["storage_fee_cents"], 3000)


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
    def test_add_and_list(self):
        self.svc.add_expense("rent", 120000,
                             description="March rent")
        self.assertEqual(len(self.svc.list_expenses()), 1)
    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("yachts", 1000)
    def test_future_expense_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("rent", 1000,
                                 spent_on="2026-04-01")
    def test_delete_soft(self):
        expense = self.svc.add_expense("rent", 1000)
        self.svc.delete_expense(expense["id"])
        self.assertEqual(len(self.svc.list_expenses()), 0)
        with self.assertRaises(ConflictError):
            self.svc.delete_expense(expense["id"])


if __name__ == "__main__":
    unittest.main()
