"""Inventory, assignments/payroll, expenses, damage claims."""
import unittest

from helpers import ConflictError, NotFoundError, TailorTestCase, ValidationError


class InventoryTests(TailorTestCase):
    def make_item(self, **overrides):
        values = dict(sku="FAB-WOOL", name="Wool suiting",
                      category="fabric", unit="metre",
                      quantity_milli=12500, reorder_milli=3000,
                      cost_cents=4200)
        values.update(overrides)
        return self.svc.add_item(**values)

    def test_add_item_opening_move(self):
        item = self.make_item()
        moves = self.svc.list_moves(item_id=item["id"])
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["kind"], "restock")
        self.assertEqual(moves[0]["balance_after_milli"], 12500)

    def test_duplicate_sku_rejected(self):
        self.make_item()
        with self.assertRaises(ConflictError):
            self.make_item(name="Again")

    def test_consume_stock(self):
        item = self.make_item()
        job = self.make_job()
        move = self.svc.consume_stock(item["id"], 1500,
                                      job_id=job["id"])
        self.assertEqual(move["quantity_milli"], -1500)
        self.assertEqual(move["balance_after_milli"], 11000)
        self.assertEqual(
            self.svc.get_item(item["id"])["quantity_milli"], 11000)

    def test_consume_more_than_stock_blocked(self):
        item = self.make_item()
        with self.assertRaises(ConflictError) as ctx:
            self.svc.consume_stock(item["id"], 99999)
        self.assertEqual(ctx.exception.code, "STOCK")

    def test_restock(self):
        item = self.make_item()
        self.svc.restock_item(item["id"], 2500)
        self.assertEqual(
            self.svc.get_item(item["id"])["quantity_milli"], 15000)

    def test_waste_move(self):
        item = self.make_item()
        self.svc.move_stock(item["id"], "waste", 500)
        self.assertEqual(
            self.svc.get_item(item["id"])["quantity_milli"], 12000)

    def test_adjustment_signed(self):
        item = self.make_item()
        self.svc.move_stock(item["id"], "adjustment", -500)
        self.assertEqual(
            self.svc.get_item(item["id"])["quantity_milli"], 12000)

    def test_adjustment_below_zero_blocked(self):
        item = self.make_item()
        with self.assertRaises(ConflictError):
            self.svc.move_stock(item["id"], "adjustment", -99999)

    def test_zero_move_rejected(self):
        item = self.make_item()
        with self.assertRaises(ValidationError):
            self.svc.move_stock(item["id"], "restock", 0)

    def test_low_stock_flag(self):
        self.make_item(sku="FAB-SILK", quantity_milli=2400,
                       reorder_milli=3000)
        rows = self.svc.low_stock_items()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sku"], "FAB-SILK")

    def test_low_stock_after_consumption(self):
        item = self.make_item()
        self.svc.consume_stock(item["id"], 10000)
        self.assertEqual(len(self.svc.low_stock_items()), 1)

    def test_no_reorder_no_alert(self):
        self.make_item(quantity_milli=0, reorder_milli=0)
        self.assertEqual(self.svc.low_stock_items(), [])

    def test_quantity_display(self):
        self.make_item()
        rows = self.svc.list_items()
        self.assertEqual(rows[0]["quantity"], "12.5")

    def test_update_item(self):
        item = self.make_item()
        updated = self.svc.update_item(item["id"],
                                       supplier="New Supplier")
        self.assertEqual(updated["supplier"], "New Supplier")

    def test_direct_quantity_edit_rejected(self):
        item = self.make_item()
        with self.assertRaises(ValidationError):
            self.svc.update_item(item["id"], quantity_milli=1)

    def test_delete_item_with_moves_blocked(self):
        item = self.make_item()
        with self.assertRaises(ConflictError):
            self.svc.delete_item(item["id"])

    def test_delete_item_no_moves(self):
        item = self.make_item(quantity_milli=0)
        self.svc.delete_item(item["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_item(item["id"])

    def test_deactivated_item_cannot_move(self):
        item = self.make_item()
        self.svc.deactivate_item(item["id"])
        with self.assertRaises(ConflictError):
            self.svc.restock_item(item["id"], 1000)

    def test_moves_by_job(self):
        item = self.make_item()
        job = self.make_job()
        self.svc.consume_stock(item["id"], 1000, job_id=job["id"])
        self.assertEqual(
            len(self.svc.list_moves(job_id=job["id"])), 1)


class AssignmentPayrollTests(TailorTestCase):
    def test_assign_piece_rate_default(self):
        job = self.make_job()  # total 1800, tailor 30%
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.assertEqual(assignment["piece_cents"], 540)

    def test_assign_explicit_piece(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(
            job["id"], self.tailor["id"], piece_cents=700)
        self.assertEqual(assignment["piece_cents"], 700)

    def test_duplicate_stage_blocked(self):
        job = self.make_job()
        self.svc.assign_tailor(job["id"], self.tailor["id"])
        with self.assertRaises(ConflictError):
            self.svc.assign_tailor(job["id"], self.tailor["id"])

    def test_same_tailor_other_stage_ok(self):
        job = self.make_job()
        self.svc.assign_tailor(job["id"], self.tailor["id"],
                               stage="cutting")
        second = self.svc.assign_tailor(job["id"],
                                        self.tailor["id"],
                                        stage="sewing")
        self.assertEqual(second["stage"], "sewing")

    def test_assign_cancelled_job_blocked(self):
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.assign_tailor(job["id"], self.tailor["id"])

    def test_complete_assignment(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        done = self.svc.complete_assignment(assignment["id"],
                                            hours_x100=250)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["completed_on"], "2026-02-02")

    def test_payroll_piece_and_hourly(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.complete_assignment(assignment["id"],
                                     hours_x100=200)
        rows = self.svc.payroll()
        self.assertEqual(len(rows), 1)
        # piece 540 + 2h * 4500 = 9540
        self.assertEqual(rows[0]["piece_cents"], 540)
        self.assertEqual(rows[0]["hourly_cents"], 9000)
        self.assertEqual(rows[0]["total_cents"], 9540)
        self.assertEqual(rows[0]["unpaid_cents"], 9540)

    def test_payroll_excludes_open(self):
        job = self.make_job()
        self.svc.assign_tailor(job["id"], self.tailor["id"])
        self.assertEqual(self.svc.payroll(), [])

    def test_payroll_excludes_cancelled_job(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.complete_assignment(assignment["id"])
        # Force-cancel is impossible from intake? It is allowed.
        self.svc.cancel_job(job["id"])
        self.assertEqual(self.svc.payroll(), [])

    def test_mark_payroll_paid(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.complete_assignment(assignment["id"])
        result = self.svc.mark_payroll_paid(self.tailor["id"])
        self.assertEqual(result["marked_paid"], 1)
        rows = self.svc.payroll(unpaid_only=True)
        self.assertEqual(rows, [])
        rows = self.svc.payroll()
        self.assertEqual(rows[0]["unpaid_cents"], 0)

    def test_paid_assignment_immutable(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.complete_assignment(assignment["id"])
        self.svc.mark_payroll_paid(self.tailor["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_assignment(assignment["id"],
                                       piece_cents=1)
        with self.assertRaises(ConflictError):
            self.svc.delete_assignment(assignment["id"])

    def test_delete_assignment(self):
        job = self.make_job()
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.delete_assignment(assignment["id"])
        self.assertEqual(self.svc.list_assignments(), [])

    def test_bad_stage_rejected(self):
        job = self.make_job()
        with self.assertRaises(ValidationError):
            self.svc.assign_tailor(job["id"], self.tailor["id"],
                                   stage="ready")


class ExpenseTests(TailorTestCase):
    def test_add_expense(self):
        expense = self.svc.add_expense("rent", 120000,
                                       description="Studio rent")
        self.assertEqual(expense["spent_on"], "2026-02-02")

    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("fun", 100)

    def test_zero_expense_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("rent", 0)

    def test_list_by_month(self):
        self.svc.add_expense("rent", 100, spent_on="2026-01-15")
        self.svc.add_expense("rent", 200, spent_on="2026-02-15")
        self.assertEqual(
            len(self.svc.list_expenses(month="2026-02")), 1)

    def test_update_expense(self):
        expense = self.svc.add_expense("rent", 100)
        updated = self.svc.update_expense(expense["id"],
                                          amount_cents=150)
        self.assertEqual(updated["amount_cents"], 150)

    def test_delete_expense(self):
        expense = self.svc.add_expense("rent", 100)
        self.svc.delete_expense(expense["id"])
        self.assertEqual(self.svc.list_expenses(), [])


class ClaimTests(TailorTestCase):
    def open_claim(self, **kwargs):
        garment = kwargs.pop("garment", None) or self.make_garment()
        return self.svc.open_claim(garment["id"], 5000, **kwargs)

    def test_open_claim(self):
        claim = self.open_claim(description="Scorch mark")
        self.assertEqual(claim["status"], "open")
        self.assertEqual(claim["client_id"], self.client["id"])

    def test_claim_job_garment_mismatch(self):
        garment = self.make_garment()
        other_garment = self.make_garment()
        job = self.make_job(garment=other_garment)
        with self.assertRaises(ConflictError):
            self.svc.open_claim(garment["id"], 5000,
                                job_id=job["id"])

    def test_settle_claim(self):
        claim = self.open_claim()
        settled = self.svc.settle_claim(claim["id"], 4000)
        self.assertEqual(settled["status"], "settled")
        self.assertEqual(settled["settled_cents"], 4000)
        self.assertEqual(settled["resolved_on"], "2026-02-02")

    def test_settle_over_claimed_blocked(self):
        claim = self.open_claim()
        with self.assertRaises(ValidationError):
            self.svc.settle_claim(claim["id"], 6000)

    def test_settle_records_payment_not_balance(self):
        garment = self.make_garment()
        job = self.make_job(garment=garment)
        self.svc.add_payment(job["id"], 1800)
        claim = self.svc.open_claim(garment["id"], 5000,
                                    job_id=job["id"])
        result = self.svc.settle_claim(claim["id"], 2000,
                                       record_payment=True)
        self.assertIsNotNone(result["payment"])
        # Settlement money out must not reduce the job balance.
        self.assertEqual(
            self.svc.job_detail(job["id"])["balance_cents"], 0)
        self.assertEqual(
            self.svc.job_detail(job["id"])["paid_cents"], 1800)

    def test_reject_claim(self):
        claim = self.open_claim()
        rejected = self.svc.update_claim(claim["id"],
                                         status="rejected")
        self.assertEqual(rejected["settled_cents"], 0)
        self.assertEqual(rejected["resolved_on"], "2026-02-02")

    def test_settled_claim_closed(self):
        claim = self.open_claim()
        self.svc.settle_claim(claim["id"], 1000)
        with self.assertRaises(ConflictError):
            self.svc.update_claim(claim["id"], status="open")

    def test_delete_settled_blocked(self):
        claim = self.open_claim()
        self.svc.settle_claim(claim["id"], 1000)
        with self.assertRaises(ConflictError):
            self.svc.delete_claim(claim["id"])

    def test_delete_open_claim(self):
        claim = self.open_claim()
        self.svc.delete_claim(claim["id"])
        self.assertEqual(self.svc.list_claims(), [])

    def test_list_claims_by_status(self):
        self.open_claim()
        self.assertEqual(len(self.svc.list_claims(status="open")), 1)
        self.assertEqual(
            len(self.svc.list_claims(status="settled")), 0)

    def test_under_review_flow(self):
        claim = self.open_claim()
        row = self.svc.update_claim(claim["id"],
                                    status="under-review")
        self.assertEqual(row["status"], "under-review")
        row = self.svc.update_claim(claim["id"], status="approved")
        self.assertEqual(row["status"], "approved")


if __name__ == "__main__":
    unittest.main()
