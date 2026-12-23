"""Regression tests for the independent review in docs/REVIEW.md
(7.5/10: majors M1-M5, minors m1-m7). Each test reproduces the
reviewer's scenario and asserts the fixed behaviour."""
import copy
import unittest

from helpers import (advance_to_bench, advance_to_ready, make_job,
                     make_service, pay_in_full, seed_catalog,
                     seed_customer, seed_inventory, seed_piece,
                     seed_staff)
from jeweldesk.errors import ConflictError, ValidationError
from jeweldesk.io_csv import backup, restore, validate_backup


class Base(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        # PRONG job: total 18,000 cents, deposit 50% = 9,000.
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"], code="PRONG",
                            kind="prong_retipping")


class M1DepositBasisTests(Base):
    def test_tiny_approved_estimate_rejected(self):
        self.svc.advance_job(self.job["id"], "assessment")
        with self.assertRaises(ValidationError):
            self.svc.approve_estimate(self.job["id"],
                                      approved_cents=2)
        job = self.svc.get_job(self.job["id"])
        self.assertEqual(job["status"], "assessment")
        self.assertEqual(job["deposit_due_cents"], 0)

    def test_tiny_estimate_update_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_job(self.job["id"], estimate_cents=2)

    def test_approval_after_line_growth_must_cover_total(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.add_job_line(self.job["id"],
                              {"service_code": "CLASP",
                               "quantity": 1})
        # Estimate still 18,000 but the job now totals 27,000.
        with self.assertRaises(ValidationError):
            self.svc.approve_estimate(self.job["id"])
        detail = self.svc.approve_estimate(
            self.job["id"], approved_cents=27000)
        self.assertEqual(detail["deposit_due_cents"], 13500)

    def test_deposit_gate_and_own_backup_reconcile(self):
        self.svc.advance_job(self.job["id"], "assessment")
        detail = self.svc.approve_estimate(self.job["id"])
        self.assertEqual(detail["deposit_due_cents"], 9000)
        self.svc.collect_deposit(self.job["id"])
        self.svc.advance_job(self.job["id"], "bench_work")
        other = make_service()
        restore(other, backup(self.svc))
        self.assertEqual(other.get_job(1)["deposit_due_cents"],
                         9000)

    def test_preapproval_deposit_floored_at_total(self):
        payment = self.svc.collect_deposit(self.job["id"])
        self.assertEqual(payment["amount_cents"], 9000)

    def test_restore_rejects_undercut_approved_estimate(self):
        advance_to_bench(self.svc, self.job["id"])
        data = backup(self.svc)
        data["tables"]["jobs"][0]["approved_estimate_cents"] = 2
        with self.assertRaises(ValidationError):
            validate_backup(data)


class M2OnHoldRefundTests(Base):
    def test_refund_below_deposit_blocked_while_on_hold(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        deposit = self.svc.collect_deposit(self.job["id"])
        self.svc.advance_job(self.job["id"], "bench_work")
        self.svc.hold_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(deposit["id"], 100)
        resumed = self.svc.resume_job(self.job["id"])
        self.assertEqual(resumed["status"], "bench_work")
        self.assertEqual(resumed["paid_cents"], 9000)

    def test_refund_above_floor_allowed_while_on_hold(self):
        advance_to_bench(self.svc, self.job["id"])
        extra = self.svc.add_payment(5000, job_id=self.job["id"])
        self.svc.hold_job(self.job["id"])
        refund = self.svc.refund_payment(extra["id"], 5000)
        self.assertEqual(refund["amount_cents"], 5000)


class M3ZeroClaimCapTests(Base):
    def test_zero_multiplier_means_zero_cap(self):
        self.svc.update_settings(claim_cap_multiplier=0)
        piece = seed_piece(self.svc, self.customer["id"],
                           piece_type="necklace")
        job = make_job(self.svc, self.customer["id"],
                       piece["id"], code="PRONG",
                       kind="prong_retipping")
        self.assertEqual(job["claim_cap_cents"], 0)
        claim = self.svc.add_claim(job["id"], 1000)
        self.assertEqual(claim["cap_cents"], 0)
        with self.assertRaises(ValidationError):
            self.svc.approve_claim(claim["id"], 1)

    def test_zero_cap_backup_round_trips_and_tamper_rejected(self):
        self.svc.update_settings(claim_cap_multiplier=0)
        piece = seed_piece(self.svc, self.customer["id"],
                           piece_type="necklace")
        make_job(self.svc, self.customer["id"], piece["id"],
                 code="PRONG", kind="prong_retipping")
        other = make_service()
        restore(other, backup(self.svc))
        data = backup(self.svc)
        data["tables"]["jobs"][-1]["claim_cap_cents"] = 1200000
        with self.assertRaises(ValidationError):
            validate_backup(data)


class M4RestoreSettingsTests(Base):
    def test_partial_or_empty_settings_rejected(self):
        for settings in ({"shop_name": "X"}, {}):
            data = backup(self.svc)
            data["settings"] = settings
            with self.assertRaises(ValidationError):
                validate_backup(data)

    def test_restore_replaces_settings_wholesale(self):
        self.svc.update_settings(deposit_percent=25,
                                 free_storage_days=7)
        other = make_service()
        other.update_settings(deposit_percent=99,
                              free_storage_days=999)
        restore(other, backup(self.svc))
        self.assertEqual(other.settings()["deposit_percent"],
                         "25")
        self.assertEqual(other.settings()["free_storage_days"],
                         "7")

    def test_legacy_incomplete_settings_fill_defaults(self):
        data = backup(self.svc)
        data["schema_version"] = 3
        data["settings"] = {"shop_name": "Legacy Studio"}
        other = make_service()
        other.update_settings(deposit_percent=99,
                              free_storage_days=999)
        restore(other, data)
        # Defaults, never the target's policy.
        self.assertEqual(other.settings()["deposit_percent"],
                         "50")
        self.assertEqual(other.settings()["free_storage_days"],
                         "30")
        self.assertEqual(other.settings()["shop_name"],
                         "Legacy Studio")


class M5PiecePayTests(Base):
    def setUp(self):
        super().setUp()
        self.master, self.tech, self.counter = seed_staff(
            self.svc)

    def test_no_piece_pay_at_intake(self):
        assignment = self.svc.assign_job(
            self.job["id"], self.master["id"], stage="soldering")
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"])
        self.assertEqual(
            self.svc.payroll(self.master["id"])["by_currency"],
            {})

    def test_no_piece_pay_approved_without_deposit(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        assignment = self.svc.assign_job(
            self.job["id"], self.master["id"], stage="soldering")
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(assignment["id"])

    def test_no_piece_pay_after_cancellation(self):
        assignment = self.svc.assign_job(
            self.job["id"], self.master["id"], stage="soldering")
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"])
        self.assertEqual(
            self.svc.payroll(self.master["id"])["by_currency"],
            {})

    def test_piece_pay_on_bench_work(self):
        advance_to_bench(self.svc, self.job["id"])
        assignment = self.svc.assign_job(
            self.job["id"], self.master["id"], stage="soldering")
        self.svc.start_assignment(assignment["id"])
        done = self.svc.finish_assignment(assignment["id"])
        # 2000 bps of 18,000 = 3,600.
        self.assertEqual(done["piece_cents"], 3600)
        payroll = self.svc.payroll(self.master["id"])
        self.assertEqual(
            payroll["by_currency"]["USD"]["piece_cents"], 3600)

    def test_restore_rejects_done_assignment_without_bench(self):
        advance_to_bench(self.svc, self.job["id"])
        assignment = self.svc.assign_job(
            self.job["id"], self.master["id"], stage="soldering")
        self.svc.start_assignment(assignment["id"])
        self.svc.finish_assignment(assignment["id"])
        data = backup(self.svc)
        data["tables"]["jobs"][0]["status"] = "intake"
        with self.assertRaises(ValidationError):
            validate_backup(data)


class Minor1QcVerdictFrozenTests(Base):
    def to_qc(self):
        advance_to_bench(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")

    def test_loosening_settings_does_not_retro_pass(self):
        self.to_qc()
        row = self.svc.log_qc(self.job["id"], 500, 10, 0,
                              sizing_ok=True)
        self.assertEqual(row["passed"], 0)
        self.svc.update_settings(qc_weight_tolerance_mg=100000,
                                 qc_min_finish_score=0)
        self.assertFalse(
            self.svc.qc_status(self.job["id"])["passed"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")
        # A fresh check under the new thresholds passes.
        self.svc.log_qc(self.job["id"], 500, 10, 0,
                        sizing_ok=True)
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])

    def test_tightening_settings_does_not_retro_fail(self):
        self.to_qc()
        row = self.svc.log_qc(self.job["id"], 10, 95, 0,
                              sizing_ok=True)
        self.assertEqual(row["passed"], 1)
        self.assertEqual(row["threshold_min_finish_score"], 80)
        self.svc.update_settings(qc_min_finish_score=100)
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])
        detail = self.svc.advance_job(self.job["id"], "ready")
        self.assertEqual(detail["status"], "ready")
        # The ready state reconciles with its own backup even
        # though the frozen job thresholds are the tightened
        # ones: the check's verdict is frozen on its row.
        other = make_service()
        restore(other, backup(self.svc))
        self.assertTrue(other.qc_status(1)["passed"])

    def test_restore_rejects_tampered_verdict_or_readings(self):
        advance_to_ready(self.svc, self.job["id"])
        for mutate in (
                lambda log: log.update(passed=0),
                lambda log: log.update(finish_score=10),
                lambda log: log.update(
                    threshold_min_finish_score=100)):
            data = copy.deepcopy(backup(self.svc))
            mutate(data["tables"]["qc_logs"][0])
            with self.assertRaises(ValidationError):
                validate_backup(data)


class Minor2MaterialsGateTests(Base):
    def setUp(self):
        super().setUp()
        self.wire, self.sheet, self.solder, self.clasps = \
            seed_inventory(self.svc)

    def assert_materials_blocked(self):
        with self.assertRaises(ConflictError):
            self.svc.add_material_to_job(
                self.job["id"], self.clasps["id"], 1)
        with self.assertRaises(ConflictError):
            self.svc.consume_materials(
                self.job["id"],
                [{"item_id": self.clasps["id"], "quantity": 1}])
        with self.assertRaises(ConflictError):
            self.svc.consume_stock(self.clasps["id"], 1,
                                   self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.clasps["id"], -1,
                                  "consume",
                                  job_id=self.job["id"])
        self.assertEqual(
            self.svc.get_inventory_item(self.clasps["id"])
            ["quantity"], 12)
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["total_cents"],
            18000)

    def test_no_materials_at_intake_or_assessment(self):
        self.assert_materials_blocked()
        self.svc.advance_job(self.job["id"], "assessment")
        self.assert_materials_blocked()

    def test_no_materials_approved_before_bench_or_on_hold(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        self.svc.collect_deposit(self.job["id"])
        self.assert_materials_blocked()
        self.svc.advance_job(self.job["id"], "bench_work")
        self.svc.hold_job(self.job["id"])
        self.assert_materials_blocked()
        self.svc.resume_job(self.job["id"])
        line = self.svc.add_material_to_job(
            self.job["id"], self.clasps["id"], 1)
        self.assertEqual(line["line_total_cents"], 4200)


class Minor3PieceFrozenTests(Base):
    def test_weight_metal_purity_and_stones_frozen(self):
        # The base job is open on self.piece.
        with self.assertRaises(ConflictError):
            self.svc.add_stone(self.piece["id"], "ruby",
                               carat_hundredths=10)
        with self.assertRaises(ConflictError):
            self.svc.update_piece(self.piece["id"],
                                  weight_mg=9999)
        with self.assertRaises(ConflictError):
            self.svc.update_piece(self.piece["id"],
                                  metal_type="silver",
                                  purity="925")
        with self.assertRaises(ConflictError):
            self.svc.update_piece(self.piece["id"], purity="14k")
        # Non-identity fields still edit fine.
        updated = self.svc.update_piece(
            self.piece["id"], notes="Handle with care",
            declared_value_cents=1300000)
        self.assertEqual(updated["weight_mg"], 4200)

    def test_piece_unfrozen_after_job_closes(self):
        self.svc.cancel_job(self.job["id"])
        updated = self.svc.update_piece(self.piece["id"],
                                        weight_mg=9999)
        self.assertEqual(updated["weight_mg"], 9999)
        stone = self.svc.add_stone(self.piece["id"], "ruby",
                                   carat_hundredths=10)
        self.assertEqual(stone["stone_type"], "ruby")


class Minor4GiftCommissionTests(Base):
    def setUp(self):
        super().setUp()
        self.master, self.tech, self.counter = seed_staff(
            self.svc)

    def commission(self):
        payroll = self.svc.payroll(self.master["id"])
        return payroll["by_currency"].get(
            "USD", {}).get("commission_cents", 0)

    def test_cancel_reverses_sale_commission(self):
        card = self.svc.issue_gift_card(
            10000, staff_id=self.master["id"])
        self.assertEqual(self.commission(), 500)
        self.svc.cancel_gift_card(card["id"])
        self.assertEqual(self.commission(), 0)

    def test_cancel_after_partial_redeem_reverses_balance(self):
        card = self.svc.issue_gift_card(
            10000, staff_id=self.master["id"])
        self.svc.add_payment(4000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"])
        self.svc.cancel_gift_card(card["id"])
        # Commission kept on the redeemed 4,000 only.
        self.assertEqual(self.commission(), 200)


class Minor5FutureShiftTests(Base):
    def setUp(self):
        super().setUp()
        self.master, self.tech, self.counter = seed_staff(
            self.svc)

    def test_future_shift_excluded_from_payroll(self):
        self.svc.add_shift(self.master["id"],
                           "2027-01-01T09:00:00+00:00",
                           "2027-01-01T17:00:00+00:00")
        payroll = self.svc.payroll(self.master["id"])
        self.assertEqual(payroll["by_currency"], {})
        payroll = self.svc.payroll(
            self.master["id"], date_from="2027-01-01",
            date_to="2027-01-31")
        self.assertEqual(payroll["by_currency"], {})

    def test_shift_counts_once_its_day_arrives(self):
        self.svc.add_shift(self.master["id"],
                           "2026-03-03T09:00:00+00:00",
                           "2026-03-03T17:00:00+00:00")
        self.assertEqual(
            self.svc.payroll(self.master["id"])["by_currency"],
            {})
        self.svc.clock.advance_days(1)
        payroll = self.svc.payroll(self.master["id"])
        usd = payroll["by_currency"]["USD"]
        self.assertEqual(usd["shift_minutes"], 480)
        self.assertEqual(usd["hourly_cents"], 36000)


class Minor6StockReturnReplayTests(Base):
    def test_replay_returns_original_move(self):
        clasps = seed_inventory(self.svc)[3]
        advance_to_bench(self.svc, self.job["id"])
        self.svc.consume_stock(clasps["id"], 3, self.job["id"])
        first = self.svc.return_stock_to_shelf(
            clasps["id"], 2, self.job["id"],
            idempotency_key="ret1")
        self.assertEqual(
            self.svc.get_inventory_item(clasps["id"])
            ["quantity"], 11)
        replay = self.svc.return_stock_to_shelf(
            clasps["id"], 2, self.job["id"],
            idempotency_key="ret1")
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(
            self.svc.get_inventory_item(clasps["id"])
            ["quantity"], 11)

    def test_same_key_different_return_conflicts(self):
        clasps = seed_inventory(self.svc)[3]
        advance_to_bench(self.svc, self.job["id"])
        self.svc.consume_stock(clasps["id"], 3, self.job["id"])
        self.svc.return_stock_to_shelf(
            clasps["id"], 2, self.job["id"],
            idempotency_key="ret1")
        with self.assertRaises(ConflictError):
            self.svc.return_stock_to_shelf(
                clasps["id"], 1, self.job["id"],
                idempotency_key="ret1")


class Minor7IntakeSnapshotRestoreTests(Base):
    def setUp(self):
        super().setUp()
        # Rebuild with one stone frozen at intake: cancel the
        # base job, add the stone, open a fresh job.
        self.svc.cancel_job(self.job["id"])
        self.svc.add_stone(self.piece["id"], "diamond",
                           carat_hundredths=50)
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"], code="PRONG",
                            kind="prong_retipping")
        advance_to_ready(self.svc, self.job["id"])

    def test_impossible_intake_stone_count_rejected(self):
        data = backup(self.svc)
        for job in data["tables"]["jobs"]:
            if job["status"] == "ready":
                job["intake_stone_count"] = 99
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_impossible_intake_weight_rejected(self):
        data = backup(self.svc)
        for job in data["tables"]["jobs"]:
            if job["status"] == "ready":
                job["intake_weight_mg"] = 9999
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_terminal_job_piece_changes_restore_fine(self):
        pay_in_full(self.svc, self.job["id"])
        self.svc.collect_job(self.job["id"])
        self.svc.add_stone(self.piece["id"], "ruby",
                           carat_hundredths=10)
        self.svc.update_piece(self.piece["id"], weight_mg=4300)
        other = make_service()
        restore(other, backup(self.svc))
        self.assertEqual(other.piece_stone_count(
            self.piece["id"]), 2)


if __name__ == "__main__":
    unittest.main()
