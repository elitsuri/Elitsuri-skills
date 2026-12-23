import unittest
from datetime import timedelta

from helpers import (advance_to_ready, advance_to_workshop,
                     log_good_regulation, make_job, make_service,
                     pay_in_full, seed_catalog, seed_clock,
                     seed_customer, seed_inventory, seed_staff)
from clockdesk.errors import ConflictError, ValidationError


class JobCreationTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.clock = seed_clock(self.svc, self.customer["id"])

    def test_create_job(self):
        job = make_job(self.svc, self.customer["id"],
                       self.clock["id"])
        self.assertEqual(job["status"], "intake")
        self.assertEqual(job["ticket_number"], "JOB-000001")
        self.assertEqual(job["total_cents"], 85000)
        self.assertEqual(job["balance_cents"], 85000)
        self.assertEqual(
            self.svc.get_clock(self.clock["id"])["status"],
            "in_studio")

    def test_all_job_kinds(self):
        kinds = [("full_overhaul", "OVERHAUL"),
                 ("movement_service", "SERVICE"),
                 ("case_restoration", "CASE"),
                 ("dial_restoration", "DIAL"),
                 ("pendulum_weight", "PENDULUM"),
                 ("strike_repair", "STRIKE"),
                 ("appraisal", "APPRAISAL")]
        for kind, code in kinds:
            clock = seed_clock(self.svc, self.customer["id"],
                               clock_type="wall")
            job = make_job(self.svc, self.customer["id"], clock["id"],
                           code=code, kind=kind)
            self.assertEqual(job["kind"], kind)
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="tower")
        job = make_job(self.svc, self.customer["id"], clock["id"],
                       code="HOUSE", kind="house_call",
                       site_address="1 High Street")
        self.assertEqual(job["kind"], "house_call")

    def test_bad_kind_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     kind="polish")

    def test_house_call_needs_address(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     code="HOUSE", kind="house_call")

    def test_clock_owner_mismatch_rejected(self):
        other = seed_customer(self.svc, name="Marcus Webb",
                              phone="555-0163",
                              email="marcus@example.com")
        with self.assertRaises(ValidationError):
            make_job(self.svc, other["id"], self.clock["id"])

    def test_second_open_job_on_clock_conflicts(self):
        make_job(self.svc, self.customer["id"], self.clock["id"])
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"], self.clock["id"])

    def test_no_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"],
                                self.clock["id"], "full_overhaul", [])

    def test_unknown_line_field_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(
                self.customer["id"], self.clock["id"],
                "full_overhaul",
                [{"service_code": "OVERHAUL", "quantity": 1,
                  "discount": 5}])

    def test_free_form_line(self):
        job = self.svc.create_job(
            self.customer["id"], self.clock["id"], "full_overhaul",
            [{"description": "Custom bushing work", "quantity": 2,
              "unit_price_cents": 5000}])
        self.assertEqual(job["total_cents"], 10000)

    def test_free_form_line_needs_price(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(
                self.customer["id"], self.clock["id"],
                "full_overhaul", [{"description": "Mystery work"}])

    def test_line_quantity_bounds(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     quantity=0)
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     quantity=True)

    def test_discount_cents(self):
        job = make_job(self.svc, self.customer["id"],
                       self.clock["id"], discount_cents=5000)
        self.assertEqual(job["total_cents"], 80000)

    def test_discount_bps(self):
        job = make_job(self.svc, self.customer["id"],
                       self.clock["id"], discount_bps=1000)
        self.assertEqual(job["discount_cents"], 8500)
        self.assertEqual(job["total_cents"], 76500)

    def test_discount_both_forms_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     discount_cents=100, discount_bps=100)

    def test_discount_over_half_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     discount_bps=6000)
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     discount_cents=50000)

    def test_promised_in_past_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], self.clock["id"],
                     promised_on="2026-03-01")

    def test_inactive_service_line_rejected(self):
        svc_row = self.svc.get_service_by_code("OVERHAUL")
        self.svc.deactivate_service(svc_row["id"])
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"], self.clock["id"])

    def test_declared_value_frozen_on_job(self):
        job = make_job(self.svc, self.customer["id"],
                       self.clock["id"])
        self.svc.update_clock(self.clock["id"],
                              declared_value_cents=500)
        self.assertEqual(
            self.svc.get_job(job["id"])["declared_value_cents"],
            1200000)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.clock = seed_clock(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.clock["id"])

    def test_cannot_skip_stages(self):
        for target in ("in_workshop", "testing", "ready",
                       "delivered"):
            with self.assertRaises(ConflictError, msg=target):
                self.svc.advance_job(self.job["id"], target)

    def test_estimate_approved_via_advance_blocked(self):
        self.svc.advance_job(self.job["id"], "assessment")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "estimate_approved")

    def test_approve_estimate_sets_deposit(self):
        self.svc.advance_job(self.job["id"], "assessment")
        detail = self.svc.approve_estimate(self.job["id"])
        self.assertEqual(detail["status"], "estimate_approved")
        self.assertEqual(detail["approved_estimate_cents"], 85000)
        self.assertEqual(detail["deposit_due_cents"], 42500)

    def test_approve_estimate_custom_amount(self):
        self.svc.advance_job(self.job["id"], "assessment")
        detail = self.svc.approve_estimate(self.job["id"],
                                           approved_cents=90000)
        self.assertEqual(detail["deposit_due_cents"], 45000)

    def test_approve_from_intake_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.approve_estimate(self.job["id"])

    def test_workshop_blocked_without_deposit(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "in_workshop")

    def test_partial_deposit_still_blocked(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        self.svc.collect_deposit(self.job["id"], amount_cents=10000)
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "in_workshop")
        self.svc.collect_deposit(self.job["id"])
        detail = self.svc.advance_job(self.job["id"], "in_workshop")
        self.assertEqual(detail["status"], "in_workshop")

    def test_zero_deposit_percent_allows_workshop(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="wall")
        job = make_job(self.svc, self.customer["id"], clock["id"],
                       deposit_percent=0)
        self.svc.advance_job(job["id"], "assessment")
        self.svc.approve_estimate(job["id"])
        detail = self.svc.advance_job(job["id"], "in_workshop")
        self.assertEqual(detail["status"], "in_workshop")

    def test_reject_estimate_cancels(self):
        self.svc.advance_job(self.job["id"], "assessment")
        detail = self.svc.reject_estimate(self.job["id"],
                                          "too expensive")
        self.assertEqual(detail["status"], "cancelled")
        self.assertEqual(
            self.svc.get_clock(self.clock["id"])["status"],
            "with_owner")

    def test_cancel_before_workshop(self):
        detail = self.svc.cancel_job(self.job["id"], "changed mind")
        self.assertEqual(detail["status"], "cancelled")

    def test_cancel_after_workshop_blocked(self):
        advance_to_workshop(self.svc, self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(self.job["id"])

    def test_cancel_with_money_collected_blocked(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(self.job["id"])

    def test_hold_and_resume(self):
        advance_to_workshop(self.svc, self.job["id"])
        held = self.svc.hold_job(self.job["id"], "awaiting glass")
        self.assertEqual(held["status"], "on_hold")
        self.assertEqual(held["hold_from"], "in_workshop")
        resumed = self.svc.resume_job(self.job["id"])
        self.assertEqual(resumed["status"], "in_workshop")

    def test_resume_when_not_held_conflicts(self):
        with self.assertRaises(ConflictError):
            self.svc.resume_job(self.job["id"])

    def test_held_workshop_job_cannot_cancel(self):
        advance_to_workshop(self.svc, self.job["id"])
        self.svc.hold_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(self.job["id"])

    def test_full_pipeline_to_delivered(self):
        detail = advance_to_ready(self.svc, self.job["id"])
        self.assertEqual(detail["status"], "ready")
        self.assertEqual(detail["ready_on"], "2026-03-04")
        pay_in_full(self.svc, self.job["id"])
        delivered = self.svc.deliver_job(self.job["id"])
        self.assertEqual(delivered["status"], "delivered")
        self.assertEqual(delivered["balance_cents"], 0)

    def test_deliver_with_balance_blocked(self):
        advance_to_ready(self.svc, self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.deliver_job(self.job["id"])

    def test_deliver_on_account_within_credit(self):
        self.svc.update_customer(self.customer["id"],
                                 credit_limit_cents=100000)
        advance_to_ready(self.svc, self.job["id"])
        detail = self.svc.deliver_job(self.job["id"],
                                      put_on_account=True)
        self.assertEqual(detail["status"], "delivered")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 42500)

    def test_deliver_on_account_over_credit_blocked(self):
        advance_to_ready(self.svc, self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.deliver_job(self.job["id"],
                                 put_on_account=True)

    def test_terminal_job_cannot_advance(self):
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "assessment")


class RegulationGateTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.clock = seed_clock(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.clock["id"])
        advance_to_workshop(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "testing")

    def test_ready_blocked_without_readings(self):
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")

    def test_ready_blocked_with_two_days(self):
        log_good_regulation(self.svc, self.job["id"], days=2)
        status = self.svc.regulation_status(self.job["id"])
        self.assertEqual(status["qualifying_days"], 2)
        self.assertFalse(status["passed"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")

    def test_ready_after_three_good_days(self):
        log_good_regulation(self.svc, self.job["id"], days=3)
        detail = self.svc.advance_job(self.job["id"], "ready")
        self.assertEqual(detail["status"], "ready")

    def test_rate_out_of_tolerance_breaks_run(self):
        self.svc.log_regulation(self.job["id"], 10, 270, 5)
        self.svc.clock.advance_days(1)
        self.svc.log_regulation(self.job["id"], 10, 270, 120)
        self.svc.clock.advance_days(1)
        self.svc.log_regulation(self.job["id"], 10, 270, 5)
        status = self.svc.regulation_status(self.job["id"])
        self.assertEqual(status["qualifying_days"], 1)
        self.assertFalse(status["passed"])

    def test_beat_error_over_limit_fails(self):
        for index in range(3):
            if index:
                self.svc.clock.advance_days(1)
            self.svc.log_regulation(self.job["id"], 90, 270, 5)
        self.assertFalse(
            self.svc.regulation_status(self.job["id"])["passed"])

    def test_low_amplitude_fails(self):
        for index in range(3):
            if index:
                self.svc.clock.advance_days(1)
            self.svc.log_regulation(self.job["id"], 10, 120, 5)
        self.assertFalse(
            self.svc.regulation_status(self.job["id"])["passed"])

    def test_negative_rate_within_tolerance_passes(self):
        for index in range(3):
            if index:
                self.svc.clock.advance_days(1)
            self.svc.log_regulation(self.job["id"], 10, 270, -30)
        self.assertTrue(
            self.svc.regulation_status(self.job["id"])["passed"])

    def test_configurable_tolerance(self):
        self.svc.update_settings(regulation_rate_tolerance_sec=5,
                                 regulation_min_test_days=1)
        self.svc.log_regulation(self.job["id"], 10, 270, 20)
        self.assertFalse(
            self.svc.regulation_status(self.job["id"])["passed"])
        # A good reading later the same day does not overwrite
        # the bad one; the next day's good reading passes.
        self.svc.clock.advance_days(1)
        self.svc.log_regulation(self.job["id"], 10, 270, 3)
        self.assertTrue(
            self.svc.regulation_status(self.job["id"])["passed"])

    def test_rework_loop_counts(self):
        detail = self.svc.advance_job(self.job["id"], "in_workshop")
        self.assertEqual(detail["rework_count"], 1)

    def test_log_outside_workshop_blocked(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="wall")
        job = make_job(self.svc, self.customer["id"], clock["id"])
        with self.assertRaises(ConflictError):
            self.svc.log_regulation(job["id"], 10, 270, 5)

    def test_future_reading_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_regulation(self.job["id"], 10, 270, 5,
                                    logged_on="2027-01-01")

    def test_reading_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.log_regulation(self.job["id"], -1, 270, 5)
        with self.assertRaises(ValidationError):
            self.svc.log_regulation(self.job["id"], 10, 361, 5)
        with self.assertRaises(ValidationError):
            self.svc.log_regulation(self.job["id"], 10, 270, 90000)

    def test_appraisal_job_needs_no_regulation(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="mantel")
        job = make_job(self.svc, self.customer["id"], clock["id"],
                       code="APPRAISAL", kind="appraisal")
        advance_to_workshop(self.svc, job["id"])
        self.svc.advance_job(job["id"], "testing")
        detail = self.svc.advance_job(job["id"], "ready")
        self.assertEqual(detail["status"], "ready")
        self.assertFalse(detail["regulation"]["required"])

    def test_case_job_needs_no_regulation(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="mantel")
        job = make_job(self.svc, self.customer["id"], clock["id"],
                       code="CASE", kind="case_restoration")
        advance_to_workshop(self.svc, job["id"])
        self.svc.advance_job(job["id"], "testing")
        self.assertEqual(
            self.svc.advance_job(job["id"], "ready")["status"],
            "ready")


class JobLineAndPartsTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.clock = seed_clock(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.clock["id"])
        (self.spring, self.bushings, self.glass,
         self.hands) = seed_inventory(self.svc)

    def test_add_and_remove_line(self):
        line = self.svc.add_job_line(
            self.job["id"], {"service_code": "DIAL", "quantity": 1})
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["total_cents"],
            113000)
        detail = self.svc.remove_job_line(self.job["id"], line["id"])
        self.assertEqual(detail["total_cents"], 85000)

    def test_cannot_remove_last_line(self):
        line_id = self.job["lines"][0]["id"]
        with self.assertRaises(ConflictError):
            self.svc.remove_job_line(self.job["id"], line_id)

    def test_line_from_other_job_rejected(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="wall")
        other = make_job(self.svc, self.customer["id"], clock["id"])
        with self.assertRaises(ValidationError):
            self.svc.remove_job_line(
                self.job["id"], other["lines"][0]["id"])

    def test_discount_recomputed_on_line_add(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           clock_type="wall")
        job = make_job(self.svc, self.customer["id"], clock["id"],
                       discount_bps=1000)
        self.svc.add_job_line(job["id"],
                              {"service_code": "DIAL",
                               "quantity": 1})
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["subtotal_cents"], 113000)
        self.assertEqual(detail["discount_cents"], 11300)

    def test_set_discount_after_payment_guard(self):
        self.svc.add_payment(60000, job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_job_discount(self.job["id"],
                                      discount_cents=30000)

    def test_part_add_decrements_and_bills(self):
        advance_to_workshop(self.svc, self.job["id"])
        line = self.svc.add_part_to_job(self.job["id"],
                                        self.spring["id"], 2)
        self.assertEqual(line["line_total_cents"], 6400)
        self.assertEqual(
            self.svc.get_inventory_item(self.spring["id"])
            ["quantity"], 22)
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["total_cents"],
            91400)

    def test_part_add_exactly_once_with_key(self):
        advance_to_workshop(self.svc, self.job["id"])
        first = self.svc.add_part_to_job(
            self.job["id"], self.spring["id"], 2,
            idempotency_key="part-1")
        second = self.svc.add_part_to_job(
            self.job["id"], self.spring["id"], 2,
            idempotency_key="part-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            self.svc.get_inventory_item(self.spring["id"])
            ["quantity"], 22)

    def test_part_add_insufficient_stock_rolls_back(self):
        advance_to_workshop(self.svc, self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_part_to_job(self.job["id"],
                                     self.glass["id"], 99)
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["total_cents"], 85000)
        self.assertEqual(len(detail["lines"]), 1)

    def test_part_line_cannot_be_removed(self):
        advance_to_workshop(self.svc, self.job["id"])
        line = self.svc.add_part_to_job(self.job["id"],
                                        self.spring["id"], 1)
        with self.assertRaises(ConflictError):
            self.svc.remove_job_line(self.job["id"], line["id"])

    def test_consume_and_return_parts(self):
        advance_to_workshop(self.svc, self.job["id"])
        self.svc.consume_stock(self.bushings["id"], 5, self.job["id"])
        self.assertEqual(
            self.svc.get_inventory_item(self.bushings["id"])
            ["quantity"], 35)
        self.svc.return_stock_to_shelf(self.bushings["id"], 2,
                                       self.job["id"])
        self.assertEqual(
            self.svc.get_inventory_item(self.bushings["id"])
            ["quantity"], 37)
        with self.assertRaises(ValidationError):
            self.svc.return_stock_to_shelf(self.bushings["id"], 99,
                                           self.job["id"])

    def test_consume_before_workshop_blocked(self):
        with self.assertRaises(ConflictError):
            self.svc.consume_stock(self.spring["id"], 1,
                                   self.job["id"])


if __name__ == "__main__":
    unittest.main()
