import unittest

from helpers import (advance_to_ready, advance_to_repair, make_job,
                     make_service, seed_bike, seed_catalog,
                     seed_customer, seed_parts, seed_staff)
from bikedesk.errors import BikeDeskError


class JobCreationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])

    def test_create_job_totals_and_ticket(self):
        job = make_job(self.s, self.customer["id"], self.bike["id"])
        self.assertEqual(job["ticket_number"], "JOB-000001")
        self.assertEqual(job["total_cents"], 8500)
        self.assertEqual(job["status"], "intake")
        self.assertEqual(job["frozen_declared_cents"], 120000)

    def test_hourly_line_math(self):
        job = self.s.create_job(
            self.customer["id"], self.bike["id"], "e_bike_diagnostics",
            [{"service_code": "EBIKE-DIAG", "minutes": 45}])
        self.assertEqual(job["total_cents"], 6750)  # 9000 * 45/60

    def test_hourly_line_rounds_half_up(self):
        self.s.add_labor("ODD", "Odd hourly", pricing="hourly",
                         hourly_cents=1001)
        job = self.s.create_job(
            self.customer["id"], self.bike["id"], "general_repair",
            [{"service_code": "ODD", "minutes": 30}])
        self.assertEqual(job["total_cents"], 501)  # 500.5 -> 501

    def test_custom_line(self):
        job = self.s.create_job(
            self.customer["id"], self.bike["id"], "general_repair",
            [{"description": "Straighten hanger",
              "unit_price_cents": 2000, "quantity": 2}])
        self.assertEqual(job["total_cents"], 4000)

    def test_bad_kind_rejected(self):
        with self.assertRaises(BikeDeskError):
            make_job(self.s, self.customer["id"], self.bike["id"],
                     kind="painting")

    def test_bike_owner_mismatch_rejected(self):
        other = seed_customer(self.s, name="Jonas", phone="555-0122",
                              email="jonas@example.com")
        with self.assertRaises(BikeDeskError):
            make_job(self.s, other["id"], self.bike["id"])

    def test_second_open_job_on_bike_rejected(self):
        make_job(self.s, self.customer["id"], self.bike["id"])
        with self.assertRaises(BikeDeskError):
            make_job(self.s, self.customer["id"], self.bike["id"])

    def test_currency_mismatch_with_bike_rejected(self):
        with self.assertRaises(BikeDeskError):
            make_job(self.s, self.customer["id"], self.bike["id"],
                     currency="EUR")

    def test_labor_currency_mismatch_rejected(self):
        self.s.add_labor("EUR-LAB", "Euro labor", flat_cents=1000,
                         currency="EUR")
        with self.assertRaises(BikeDeskError):
            self.s.create_job(self.customer["id"], self.bike["id"],
                              "tune_up",
                              [{"service_code": "EUR-LAB"}])

    def test_past_promised_date_rejected(self):
        with self.assertRaises(BikeDeskError):
            make_job(self.s, self.customer["id"], self.bike["id"],
                     promised_on="2026-03-01")

    def test_unknown_line_field_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.create_job(self.customer["id"], self.bike["id"],
                              "tune_up", [{"service_code": "TUNE",
                                           "discount": 5}])

    def test_zero_quantity_rejected(self):
        with self.assertRaises(BikeDeskError):
            make_job(self.s, self.customer["id"], self.bike["id"],
                     quantity=0)

    def test_inactive_customer_rejected(self):
        self.s.deactivate_customer(self.customer["id"])
        with self.assertRaises(BikeDeskError):
            make_job(self.s, self.customer["id"], self.bike["id"])

    def test_all_job_kinds_accepted(self):
        from bikedesk.domain import JOB_KINDS
        for index, kind in enumerate(JOB_KINDS):
            bike = seed_bike(self.s, self.customer["id"],
                             serial=f"KIND{index}")
            job = make_job(self.s, self.customer["id"], bike["id"],
                           kind=kind)
            self.assertEqual(job["kind"], kind)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])

    def test_no_stage_skipping(self):
        for target in ("in_repair", "quality_check", "ready"):
            with self.assertRaises(BikeDeskError):
                self.s.advance_job(self.job["id"], target)

    def test_advance_to_estimate_approved_blocked(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "estimate_approved")

    def test_estimate_must_cover_total(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        with self.assertRaises(BikeDeskError):
            self.s.set_estimate(self.job["id"], 100)

    def test_approve_without_estimate_rejected(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        with self.assertRaises(BikeDeskError):
            self.s.approve_estimate(self.job["id"])

    def test_approved_cannot_undercut_total(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 9000)
        with self.assertRaises(BikeDeskError):
            self.s.approve_estimate(self.job["id"],
                                    approved_cents=100)

    def test_deposit_due_is_ceiling_percent(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8501)
        job = self.s.approve_estimate(self.job["id"])
        self.assertEqual(job["deposit_due_cents"], 2551)  # ceil 30%

    def test_repair_blocked_until_deposit(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        self.s.approve_estimate(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "in_repair")
        self.s.collect_deposit(self.job["id"])
        job = self.s.advance_job(self.job["id"], "in_repair")
        self.assertEqual(job["status"], "in_repair")
        self.assertEqual(job["reached_repair"], 1)

    def test_partial_deposit_still_blocks(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        self.s.approve_estimate(self.job["id"])
        self.s.collect_deposit(self.job["id"], amount_cents=100)
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "in_repair")

    def test_line_added_after_approval_raises_deposit_due(self):
        advance_to_repair(self.s, self.job["id"])
        before = self.s.get_job(self.job["id"])["deposit_due_cents"]
        self.s.add_job_line(self.job["id"],
                            {"service_code": "BRAKE"})
        after = self.s.get_job(self.job["id"])
        self.assertGreater(after["deposit_due_cents"], before)
        # QC entry re-checks the raised gate.
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "quality_check")

    def test_parts_consumed_raise_deposit_due(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.consume_parts(self.job["id"],
                             [{"sku": "CHAIN-11S", "quantity": 1}])
        job = self.s.get_job(self.job["id"])
        self.assertEqual(job["total_cents"], 8500 + 3499)
        self.assertEqual(job["deposit_due_cents"], 3600)

    def test_hold_and_resume(self):
        advance_to_repair(self.s, self.job["id"])
        held = self.s.hold_job(self.job["id"])
        self.assertEqual(held["hold_from"], "in_repair")
        resumed = self.s.resume_job(self.job["id"])
        self.assertEqual(resumed["status"], "in_repair")

    def test_hold_from_intake_resumes_to_intake(self):
        self.s.hold_job(self.job["id"])
        self.assertEqual(self.s.resume_job(self.job["id"])["status"],
                         "intake")

    def test_ready_job_cannot_hold(self):
        advance_to_ready(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.hold_job(self.job["id"])

    def test_cancel_before_repair_needs_refund_first(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        self.s.approve_estimate(self.job["id"])
        self.s.collect_deposit(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.cancel_job(self.job["id"])
        held = self.s.get_job(self.job["id"])["net_paid_cents"]
        self.s.refund("job", self.job["id"], held)
        cancelled = self.s.cancel_job(self.job["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_cancel_after_repair_rejected(self):
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.cancel_job(self.job["id"])

    def test_cancel_on_hold_from_repair_rejected(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.hold_job(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.cancel_job(self.job["id"])

    def test_deliver_requires_settled_balance(self):
        advance_to_ready(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.deliver_job(self.job["id"])

    def test_deliver_creates_service_reminder(self):
        advance_to_ready(self.s, self.job["id"])
        balance = self.s.get_job(self.job["id"])["balance_cents"]
        self.s.record_payment("job", self.job["id"], balance)
        self.s.deliver_job(self.job["id"])
        reminders = self.s.list_reminders(status="pending")
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["due_date"], "2026-08-29")
        bike = self.s.get_bike(self.bike["id"])
        self.assertEqual(bike["next_service_due"], "2026-08-29")

    def test_future_as_of_rejected_everywhere(self):
        advance_to_ready(self.s, self.job["id"])
        for call in (
                lambda: self.s.deliver_job(self.job["id"],
                                           as_of="2027-01-01"),
                lambda: self.s.accrue_storage(self.job["id"],
                                              as_of="2027-01-01"),
                lambda: self.s.mark_unclaimed(self.job["id"],
                                              as_of="2027-01-01"),
                lambda: self.s.warn_customer(self.job["id"],
                                             warned_on="2027-01-01"),
                lambda: self.s.due_reminders(as_of="2027-01-01"),
                lambda: self.s.expire_gift_cards(as_of="2027-01-01")):
            with self.assertRaises(BikeDeskError):
                call()

    def test_remove_line_before_repair(self):
        line = self.job["lines"][0]
        job = self.s.remove_job_line(self.job["id"], line["id"])
        self.assertEqual(job["total_cents"], 0)

    def test_remove_line_after_repair_rejected(self):
        advance_to_repair(self.s, self.job["id"])
        line = self.s.get_job(self.job["id"])["lines"][0]
        with self.assertRaises(BikeDeskError):
            self.s.remove_job_line(self.job["id"], line["id"])

    def test_bike_frozen_while_job_open(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_bike(self.bike["id"],
                               declared_value_cents=1)
        with self.assertRaises(BikeDeskError):
            self.s.update_bike(self.bike["id"], serial_number="NEW1")
        # Cosmetic fields still editable.
        self.s.update_bike(self.bike["id"], color="green")


class QCTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])
        advance_to_repair(self.s, self.job["id"])
        self.s.advance_job(self.job["id"], "quality_check")

    def test_ready_blocked_without_qc(self):
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "ready")

    def test_failing_qc_blocks_ready(self):
        check = self.s.log_qc(self.job["id"], False, True, True,
                              True, True, 95)
        self.assertEqual(check["passed"], 0)
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "ready")

    def test_low_safety_score_fails(self):
        check = self.s.log_qc(self.job["id"], True, True, True, True,
                              True, 79)
        self.assertEqual(check["passed"], 0)

    def test_passing_qc_allows_ready(self):
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      80)
        job = self.s.advance_job(self.job["id"], "ready")
        self.assertEqual(job["ready_on"], "2026-03-02")

    def test_latest_check_must_pass(self):
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      95)
        self.s.log_qc(self.job["id"], True, False, True, True, True,
                      95)
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "ready")

    def test_rework_invalidates_same_day_pass(self):
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      95)
        job = self.s.advance_job(self.job["id"], "in_repair")
        self.assertEqual(job["rework_count"], 1)
        self.assertEqual(job["qc_epoch"], 1)
        self.s.advance_job(self.job["id"], "quality_check")
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "ready")
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      90)
        self.assertEqual(
            self.s.advance_job(self.job["id"], "ready")["status"],
            "ready")

    def test_qc_threshold_frozen_on_check(self):
        check = self.s.log_qc(self.job["id"], True, True, True, True,
                              True, 85)
        self.assertEqual(check["passed"], 1)
        self.s.update_settings(qc_min_safety_score=99)
        status = self.s.qc_status(self.job["id"])
        self.assertTrue(status["gate_passed"])  # not retro-failed

    def test_qc_only_in_quality_check(self):
        bike = seed_bike(self.s, self.customer["id"], serial="QC2")
        job = make_job(self.s, self.customer["id"], bike["id"])
        with self.assertRaises(BikeDeskError):
            self.s.log_qc(job["id"], True, True, True, True, True, 95)

    def test_qc_score_range(self):
        with self.assertRaises(BikeDeskError):
            self.s.log_qc(self.job["id"], True, True, True, True,
                          True, 101)

    def test_qc_min_checks_setting(self):
        self.s.update_settings(qc_min_checks=2)
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      95)
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "ready")
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      95)
        self.s.advance_job(self.job["id"], "ready")


class PartsOnJobTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.chain, self.pads, _, _ = seed_parts(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])

    def test_consume_before_repair_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.consume_parts(self.job["id"],
                                 [{"sku": "CHAIN-11S", "quantity": 1}])

    def test_consume_on_hold_rejected(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.hold_job(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.consume_parts(self.job["id"],
                                 [{"sku": "CHAIN-11S", "quantity": 1}])

    def test_consume_decrements_and_bills(self):
        advance_to_repair(self.s, self.job["id"])
        job = self.s.consume_parts(
            self.job["id"], [{"sku": "CHAIN-11S", "quantity": 2}])
        self.assertEqual(self.s.get_part(self.chain["id"])["stock"],
                         22)
        self.assertEqual(job["parts_cents"], 6998)

    def test_consume_all_or_nothing(self):
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.consume_parts(self.job["id"], [
                {"sku": "CHAIN-11S", "quantity": 1},
                {"sku": "PAD-DISC", "quantity": 999}])
        self.assertEqual(self.s.get_part(self.chain["id"])["stock"],
                         24)
        self.assertEqual(self.s.get_job(self.job["id"])["parts"], [])

    def test_consume_same_part_twice_checks_sum(self):
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.consume_parts(self.job["id"], [
                {"sku": "CHAIN-11S", "quantity": 20},
                {"sku": "CHAIN-11S", "quantity": 20}])

    def test_consume_idempotent(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.consume_parts(self.job["id"],
                             [{"sku": "CHAIN-11S", "quantity": 1}],
                             idempotency_key="c1")
        self.s.consume_parts(self.job["id"],
                             [{"sku": "CHAIN-11S", "quantity": 1}],
                             idempotency_key="c1")
        self.assertEqual(self.s.get_part(self.chain["id"])["stock"],
                         23)

    def test_return_job_part_restocks(self):
        advance_to_repair(self.s, self.job["id"])
        job = self.s.consume_parts(
            self.job["id"], [{"sku": "CHAIN-11S", "quantity": 2}])
        part_line = job["parts"][0]
        # Pay enough that the return does not undercut collected.
        self.s.record_payment("job", self.job["id"], 100)
        updated = self.s.return_job_part(self.job["id"],
                                         part_line["id"], 1)
        self.assertEqual(self.s.get_part(self.chain["id"])["stock"],
                         23)
        self.assertEqual(updated["parts_cents"], 3499)

    def test_return_more_than_consumed_rejected(self):
        advance_to_repair(self.s, self.job["id"])
        job = self.s.consume_parts(
            self.job["id"], [{"sku": "CHAIN-11S", "quantity": 1}])
        with self.assertRaises(BikeDeskError):
            self.s.return_job_part(self.job["id"],
                                   job["parts"][0]["id"], 2)

    def test_stock_never_negative(self):
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.consume_parts(self.job["id"],
                                 [{"sku": "CHAIN-11S",
                                   "quantity": 25}])


if __name__ == "__main__":
    unittest.main()
