"""Inventory, bench assignments, payroll, claims, expenses."""
import unittest

from shoedesk.errors import ConflictError, ValidationError

from helpers import advance_to, make_job, make_service, \
    seed_catalog, seed_customer, seed_inventory, seed_staff


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.soles, self.polish, self.laces = seed_inventory(
            self.svc)

    def test_opening_stock_move_recorded(self):
        moves = self.svc.list_stock_moves(item_id=self.soles["id"])
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["delta"], 10)
        self.assertEqual(moves[0]["balance_after"], 10)

    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_inventory_item("SOLE-42", "Again")

    def test_receive_and_adjust(self):
        self.svc.receive_stock(self.soles["id"], 5)
        self.assertEqual(self.svc.get_item(self.soles["id"])
                         ["quantity"], 15)
        result = self.svc.adjust_stock(self.soles["id"], -2,
                                       reason="damage")
        self.assertEqual(result["item"]["quantity"], 13)
        self.assertEqual(result["move"]["balance_after"], 13)

    def test_stock_never_negative(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.soles["id"], -11)

    def test_manual_reserved_reasons_rejected(self):
        for reason in ("consume", "retail_sale", "retail_return"):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    self.svc.adjust_stock(self.soles["id"], 1,
                                          reason=reason)

    def test_low_stock_alerts(self):
        low = self.svc.low_stock_items()
        self.assertEqual([i["sku"] for i in low], ["LACE-BRN"])
        self.svc.receive_stock(self.laces["id"], 10)
        self.assertEqual(self.svc.low_stock_items(), [])

    def test_consume_material_on_bench_job(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.consume_material(job["id"], self.soles["id"], 1)
        advance_to(self.svc, job["id"], "in_progress")
        result = self.svc.consume_material(job["id"],
                                           self.soles["id"], 1)
        self.assertEqual(result["item"]["quantity"], 9)
        moves = self.svc.list_stock_moves(job_id=job["id"])
        self.assertEqual(moves[0]["reason"], "consume")

    def test_consume_more_than_stock_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "assessed")
        with self.assertRaises(ConflictError):
            self.svc.consume_material(job["id"], self.soles["id"],
                                      99)

    def test_update_item(self):
        updated = self.svc.update_inventory_item(
            self.polish["id"], retail_price_cents=1100,
            reorder_level=8)
        self.assertEqual(updated["retail_price_cents"], 1100)


class AssignmentPayrollTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.cobbler, self.counter = seed_staff(self.svc)
        self.job = make_job(self.svc, self.customer["id"])

    def test_assign_and_finish_with_minutes(self):
        assignment = self.svc.assign_staff(
            self.job["id"], self.cobbler["id"], stage="resole")
        self.assertEqual(assignment["piece_base_cents"], 8000)
        self.svc.start_assignment(assignment["id"],
                                  at="2026-03-02T07:00:00Z")
        done = self.svc.finish_assignment(
            assignment["id"], at="2026-03-02T09:30:00Z")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["minutes"], 150)

    def test_duplicate_open_assignment_rejected(self):
        self.svc.assign_staff(self.job["id"], self.cobbler["id"],
                              stage="resole")
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(self.job["id"], self.cobbler["id"],
                                  stage="resole")
        # A different stage is fine.
        self.svc.assign_staff(self.job["id"], self.cobbler["id"],
                              stage="finishing")

    def test_assignment_state_machine(self):
        assignment = self.svc.assign_staff(
            self.job["id"], self.cobbler["id"], stage="resole")
        self.svc.cancel_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"])

    def test_deactivate_staff_with_open_assignment_blocked(self):
        self.svc.assign_staff(self.job["id"], self.cobbler["id"],
                              stage="resole")
        with self.assertRaises(ConflictError):
            self.svc.deactivate_staff(self.cobbler["id"])

    def test_payroll_hourly_piece_commission(self):
        self.svc.add_shift(self.cobbler["id"],
                           "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")
        assignment = self.svc.assign_staff(
            self.job["id"], self.cobbler["id"], stage="resole")
        self.svc.start_assignment(assignment["id"],
                                  at="2026-03-02T08:00:00Z")
        self.svc.finish_assignment(assignment["id"], minutes=120,
                                   at="2026-03-02T10:00:00Z")
        self.svc.add_payment(8000, job_id=self.job["id"],
                             staff_id=self.cobbler["id"])
        payroll = self.svc.payroll(staff_id=self.cobbler["id"])
        row = payroll["staff"][0]
        self.assertEqual(row["hourly_cents"], 8 * 3000)
        self.assertEqual(row["piece_cents"], 2000)  # 25% of 8000
        self.assertEqual(row["commission_cents"], 400)  # 5% of 8000
        self.assertEqual(row["total_cents"], 24000 + 2000 + 400)

    def test_payroll_commission_net_of_refunds(self):
        self.svc.add_payment(8000, job_id=self.job["id"],
                             staff_id=self.cobbler["id"])
        self.svc.add_refund(self.job["id"], 3000,
                            staff_id=self.cobbler["id"])
        row = self.svc.payroll(staff_id=self.cobbler["id"])["staff"][0]
        self.assertEqual(row["net_collected_cents"], 5000)
        self.assertEqual(row["commission_cents"], 250)

    def test_payroll_window_filters(self):
        self.svc.add_shift(self.cobbler["id"],
                           "2026-03-02T09:00:00Z",
                           "2026-03-02T17:00:00Z")
        row = self.svc.payroll(staff_id=self.cobbler["id"],
                               since="2026-03-03")["staff"][0]
        self.assertEqual(row["shifts"], 0)
        self.assertEqual(row["hourly_cents"], 0)

    def test_payroll_all_staff(self):
        payroll = self.svc.payroll()
        self.assertEqual(len(payroll["staff"]), 2)


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])

    def test_claim_workflow_and_partial_payment(self):
        claim = self.svc.add_claim(self.job["id"], "damage",
                                   "Scratched toe cap", 5000)
        self.assertEqual(claim["status"], "open")
        self.assertEqual(claim["cap_cents"], 80000)  # 10x 8000
        with self.assertRaises(ConflictError):
            self.svc.pay_claim(claim["id"])
        self.svc.set_claim_status(claim["id"], "investigating")
        approved = self.svc.set_claim_status(
            claim["id"], "approved", approved_cents=4000)
        self.assertEqual(approved["approved_cents"], 4000)
        partial = self.svc.pay_claim(claim["id"], 1500)
        self.assertEqual(partial["status"], "approved")
        self.assertEqual(partial["paid_cents"], 1500)
        done = self.svc.pay_claim(claim["id"])
        self.assertEqual(done["status"], "paid")
        self.assertEqual(done["paid_cents"], 4000)
        payouts = self.svc.list_payouts(kind="claim")
        self.assertEqual(sum(p["amount_cents"] for p in payouts),
                         4000)

    def test_approval_cannot_exceed_claimed(self):
        claim = self.svc.add_claim(self.job["id"], "loss", "Lost",
                                   1000)
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim["id"], "approved",
                                      approved_cents=1001)

    def test_aggregate_cap_across_claims(self):
        first = self.svc.add_claim(self.job["id"], "loss", "A",
                                   70000)
        self.svc.set_claim_status(first["id"], "approved",
                                  approved_cents=70000)
        second = self.svc.add_claim(self.job["id"], "damage", "B",
                                    20000)
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(second["id"], "approved",
                                      approved_cents=20000)
        approved = self.svc.set_claim_status(
            second["id"], "approved", approved_cents=10000)
        self.assertEqual(approved["approved_cents"], 10000)

    def test_cap_uses_declared_value_when_higher(self):
        job = make_job(self.svc, self.customer["id"],
                       item={"declared_value_cents": 50000})
        claim = self.svc.add_claim(job["id"], "loss", "Lost pair",
                                   90000)
        self.assertEqual(claim["cap_cents"], 500000)

    def test_rejected_claim_is_terminal(self):
        claim = self.svc.add_claim(self.job["id"], "delay", "Late",
                                   1000)
        self.svc.set_claim_status(claim["id"], "rejected")
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim["id"], "approved")

    def test_claim_item_must_belong_to_job(self):
        other = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_claim(self.job["id"], "damage", "x", 100,
                               item_id=other["items"][0]["id"])


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_list_delete(self):
        expense = self.svc.add_expense(
            "rent", 95000, description="Shop rent",
            vendor="Demo Properties")
        self.assertEqual(expense["spent_on"], "2026-03-02")
        self.assertEqual(len(self.svc.list_expenses()), 1)
        self.assertEqual(
            len(self.svc.list_expenses(category="rent")), 1)
        self.assertEqual(
            len(self.svc.list_expenses(category="tools")), 0)
        self.svc.delete_expense(expense["id"])
        self.assertEqual(self.svc.list_expenses(), [])

    def test_expense_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("yachts", 100)
        with self.assertRaises(ValidationError):
            self.svc.add_expense("rent", 0)
        with self.assertRaises(ValidationError):
            self.svc.add_expense("rent", 100,
                                 spent_on="2026-03-03")


if __name__ == "__main__":
    unittest.main()
