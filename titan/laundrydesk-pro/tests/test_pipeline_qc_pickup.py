"""Order pipeline state machine, QC rewash loop, pickup, unclaimed."""
from helpers import ConflictError, LaundryTestCase, ValidationError


class PipelineTests(LaundryTestCase):
    def test_advance_walks_each_stage(self):
        order = self.make_order()
        for stage in ("sorting", "cleaning", "pressing",
                      "quality-check"):
            order = self.svc.advance_order(order["id"])
            self.assertEqual(order["status"], stage)

    def test_no_stage_skipping(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"], to_status="cleaning")
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"], to_status="ready")

    def test_no_backward_advance(self):
        order = self.make_order()
        self.svc.advance_order(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"], to_status="intake")

    def test_advance_to_picked_up_blocked(self):
        order = self.make_ready_order()
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"], to_status="picked-up")

    def test_advance_from_ready_blocked(self):
        order = self.make_ready_order()
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"])

    def test_advance_cancelled_blocked(self):
        order = self.make_order()
        self.svc.cancel_order(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"])

    def test_cancel_at_intake_returns_garments(self):
        order = self.make_order()
        cancelled = self.svc.cancel_order(order["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["garments"][0]["status"], "returned")

    def test_cancel_at_sorting_ok(self):
        order = self.make_order()
        self.svc.advance_order(order["id"])
        self.assertEqual(self.svc.cancel_order(order["id"])["status"],
                         "cancelled")

    def test_cancel_after_cleaning_starts_blocked(self):
        order = self.make_order()
        self.advance_to(order["id"], "cleaning")
        with self.assertRaises(ConflictError):
            self.svc.cancel_order(order["id"])

    def test_ready_sets_ready_at_and_garment_status(self):
        order = self.make_ready_order()
        self.assertTrue(order["ready_at"])
        self.assertEqual(order["garments"][0]["status"], "ready")

    def test_overdue_detection(self):
        order = self.make_order()
        self.assertFalse(self.svc.get_order(order["id"])["is_overdue"])
        self.advance_clock(days=3)
        self.assertTrue(self.svc.get_order(order["id"])["is_overdue"])
        self.assertEqual(len(self.svc.list_orders(overdue_only=True)), 1)

    def test_ready_order_not_overdue(self):
        order = self.make_ready_order()
        self.advance_clock(days=10)
        self.assertFalse(self.svc.get_order(order["id"])["is_overdue"])

    def test_list_orders_by_status_and_customer(self):
        self.make_order()
        other = self.make_customer()
        self.make_order(customer=other)
        self.assertEqual(len(self.svc.list_orders(status="intake")), 2)
        self.assertEqual(
            len(self.svc.list_orders(customer_id=other["id"])), 1)
        with self.assertRaises(ValidationError):
            self.svc.list_orders(status="flying")


class QcTests(LaundryTestCase):
    def test_qc_only_in_quality_check(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.record_qc(order["id"], "pass")

    def test_qc_pass_moves_to_ready(self):
        order = self.make_order()
        self.advance_to(order["id"], "quality-check")
        result = self.svc.record_qc(order["id"], "pass",
                                    staff_id=self.presser["id"])
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["qc_passed"])

    def test_qc_fail_rewash_loop_free(self):
        order = self.make_order()
        self.advance_to(order["id"], "quality-check")
        result = self.svc.record_qc(order["id"], "fail",
                                    notes="Collar still marked")
        self.assertEqual(result["status"], "cleaning")
        self.assertEqual(result["rewash_count"], 1)
        self.assertEqual(result["total_cents"], 1300)
        self.assertEqual(result["garments"][0]["rewash_count"], 1)

    def test_rewash_then_pass(self):
        order = self.make_order()
        self.advance_to(order["id"], "quality-check")
        self.svc.record_qc(order["id"], "fail")
        self.advance_to(order["id"], "quality-check")
        result = self.svc.record_qc(order["id"], "pass")
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(self.svc.list_qc_records(order["id"])), 2)

    def test_advance_qc_to_ready_without_pass_blocked(self):
        order = self.make_order()
        self.advance_to(order["id"], "quality-check")
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"], to_status="ready")

    def test_advance_qc_to_cleaning_without_fail_blocked(self):
        order = self.make_order()
        self.advance_to(order["id"], "quality-check")
        with self.assertRaises(ConflictError):
            self.svc.advance_order(order["id"], to_status="cleaning")

    def test_qc_bad_result_rejected(self):
        order = self.make_order()
        self.advance_to(order["id"], "quality-check")
        with self.assertRaises(ValidationError):
            self.svc.record_qc(order["id"], "maybe")

    def test_qc_garment_from_other_order_rejected(self):
        order = self.make_order()
        other = self.make_order()
        self.advance_to(order["id"], "quality-check")
        with self.assertRaises(ValidationError):
            self.svc.record_qc(
                order["id"], "pass",
                garment_ids=[other["garments"][0]["id"]])


class PickupTests(LaundryTestCase):
    def test_pickup_before_ready_blocked(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.pickup_order(order["id"])

    def test_pickup_unpaid_blocked(self):
        order = self.make_ready_order()
        with self.assertRaises(ConflictError):
            self.svc.pickup_order(order["id"])

    def test_pickup_paid_completes_and_earns_loyalty(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        result = self.svc.pickup_order(order["id"])
        self.assertEqual(result["status"], "picked-up")
        self.assertEqual(result["garments"][0]["status"], "picked-up")
        # 1300 cents = 13 whole units -> 13 points
        self.assertEqual(result["loyalty_earned"], 13)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])["loyalty_points"],
            13)

    def test_pickup_on_account_within_credit(self):
        order = self.make_ready_order()
        result = self.svc.pickup_order(order["id"], allow_balance=True)
        self.assertEqual(result["status"], "picked-up")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 1300)
        self.assertEqual(result["balance_due_cents"], 0)

    def test_pickup_on_account_over_credit_blocked(self):
        poor = self.make_customer(credit_limit_cents=1000)
        order = self.make_ready_order(customer=poor)
        with self.assertRaises(ConflictError):
            self.svc.pickup_order(order["id"], allow_balance=True)

    def test_partial_pickup_keeps_order_ready(self):
        order = self.make_order(garments=[
            {"garment_type": "shirt", "service_type": "dry-clean",
             "quantity": 1},
            {"garment_type": "shirt", "service_type": "pressing",
             "quantity": 1}])
        self.advance_to(order["id"], "ready")
        self.pay_full(order["id"])
        first = order["garments"][0]["id"]
        result = self.svc.pickup_order(order["id"],
                                       garment_ids=[first])
        self.assertEqual(result["status"], "ready")
        second = order["garments"][1]["id"]
        result = self.svc.pickup_order(order["id"],
                                       garment_ids=[second])
        self.assertEqual(result["status"], "picked-up")

    def test_partial_pickup_duplicate_ids_rejected(self):
        order = self.make_ready_order()
        gid = order["garments"][0]["id"]
        with self.assertRaises(ValidationError):
            self.svc.pickup_order(order["id"], garment_ids=[gid, gid])

    def test_partial_pickup_foreign_garment_rejected(self):
        order = self.make_ready_order()
        other = self.make_order()
        with self.assertRaises(ValidationError):
            self.svc.pickup_order(
                order["id"],
                garment_ids=[other["garments"][0]["id"]])

    def test_double_pickup_blocked(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.svc.pickup_order(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.pickup_order(order["id"])

    def test_deliver_ready_paid_order(self):
        order = self.make_ready_order(delivery_requested=True)
        self.pay_full(order["id"])
        result = self.svc.deliver_order(order["id"])
        self.assertEqual(result["status"], "delivered")
        self.assertEqual(result["garments"][0]["status"], "delivered")

    def test_deliver_before_ready_blocked(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.deliver_order(order["id"])

    def test_deliver_unpaid_blocked(self):
        order = self.make_ready_order()
        with self.assertRaises(ConflictError):
            self.svc.deliver_order(order["id"])

    def test_mark_garment_lost(self):
        order = self.make_order()
        garment = self.svc.mark_garment_lost(
            order["garments"][0]["id"], notes="Cannot find")
        self.assertEqual(garment["status"], "lost")

    def test_mark_picked_up_garment_lost_blocked(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.svc.pickup_order(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.mark_garment_lost(order["garments"][0]["id"])

    def test_mark_garment_damaged(self):
        order = self.make_order()
        garment = self.svc.mark_garment_damaged(
            order["garments"][0]["id"], notes="Torn cuff")
        self.assertEqual(garment["status"], "damaged")
        self.assertIn("Torn cuff", garment["damage_notes"])


class UnclaimedTests(LaundryTestCase):
    def test_not_unclaimed_within_free_days(self):
        self.make_ready_order()
        self.advance_clock(days=7)
        self.assertEqual(self.svc.unclaimed_orders(), [])

    def test_storage_fee_accrues_after_free_days(self):
        order = self.make_ready_order()
        self.advance_clock(days=10)
        rows = self.svc.unclaimed_orders()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_unclaimed"], 10)
        self.assertEqual(rows[0]["billable_days"], 3)
        self.assertEqual(rows[0]["storage_fee_due_cents"], 300)

    def test_accrue_is_idempotent_and_never_decreases(self):
        order = self.make_ready_order()
        self.advance_clock(days=10)
        self.svc.accrue_storage_fees()
        self.svc.accrue_storage_fees()
        self.assertEqual(
            self.svc.get_order(order["id"])["storage_fee_cents"], 300)
        self.advance_clock(days=2)
        self.svc.accrue_storage_fees()
        self.assertEqual(
            self.svc.get_order(order["id"])["storage_fee_cents"], 500)

    def test_storage_fee_adds_to_balance(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.advance_clock(days=9)
        self.svc.accrue_storage_fees()
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 200)

    def test_warning_requires_ready_order(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.record_unclaimed_warning(order["id"])

    def test_dispose_before_policy_period_blocked(self):
        order = self.make_ready_order()
        self.advance_clock(days=30)
        self.svc.record_unclaimed_warning(order["id"])
        self.svc.record_unclaimed_warning(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(order["id"])

    def test_dispose_without_enough_warnings_blocked(self):
        order = self.make_ready_order()
        self.advance_clock(days=91)
        self.svc.record_unclaimed_warning(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(order["id"])

    def test_dispose_after_policy_and_warnings(self):
        order = self.make_ready_order()
        self.advance_clock(days=91)
        self.svc.record_unclaimed_warning(order["id"], method="phone")
        self.svc.record_unclaimed_warning(order["id"], method="letter")
        result = self.svc.dispose_unclaimed(order["id"])
        self.assertEqual(result["status"], "disposed")
        self.assertEqual(result["garments"][0]["status"], "disposed")
        # 91 - 7 free = 84 days * 100
        self.assertEqual(result["storage_fee_cents"], 8400)

    def test_disposed_order_cannot_be_picked_up(self):
        order = self.make_ready_order()
        self.advance_clock(days=91)
        self.svc.record_unclaimed_warning(order["id"])
        self.svc.record_unclaimed_warning(order["id"])
        self.svc.dispose_unclaimed(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.pickup_order(order["id"], allow_balance=True)

    def test_tag_never_reused_after_disposal(self):
        order = self.make_ready_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "tag_code": "OLD-1"}])
        self.advance_clock(days=91)
        self.svc.record_unclaimed_warning(order["id"])
        self.svc.record_unclaimed_warning(order["id"])
        self.svc.dispose_unclaimed(order["id"])
        with self.assertRaises(ConflictError):
            self.make_order(garments=[{
                "garment_type": "shirt", "service_type": "dry-clean",
                "tag_code": "OLD-1"}])
