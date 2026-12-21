import unittest

from helpers import (advance_to, make_job, make_service, pay_in_full,
                     ready_paid_job, seed_catalog, seed_customer,
                     seed_inventory)
from watchdesk import ConflictError, NotFoundError, ValidationError


class JobIntakeTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
    def test_create_job_claim_number(self):
        job = make_job(self.svc, self.customer["id"])
        self.assertEqual(job["claim_number"], "T-000001")
        self.assertEqual(job["status"], "received")
    def test_claim_numbers_sequential(self):
        first = make_job(self.svc, self.customer["id"])
        second = make_job(self.svc, self.customer["id"])
        self.assertEqual(second["claim_number"], "T-000002")
        self.assertNotEqual(first["id"], second["id"])
    def test_total_from_catalog(self):
        job = make_job(self.svc, self.customer["id"])
        self.assertEqual(job["subtotal_cents"], 28000)
        self.assertEqual(job["total_cents"], 28000)
    def test_deposit_due_half(self):
        job = make_job(self.svc, self.customer["id"])
        self.assertEqual(job["deposit_due_cents"], 14000)
    def test_deposit_percent_override(self):
        job = make_job(self.svc, self.customer["id"],
                       deposit_percent=25)
        self.assertEqual(job["deposit_due_cents"], 7000)
    def test_item_tag_assigned(self):
        job = make_job(self.svc, self.customer["id"])
        self.assertTrue(
            job["items"][0]["tag_code"].startswith("WD-"))
    def test_watch_registered_on_intake(self):
        job = make_job(self.svc, self.customer["id"])
        watch = job["items"][0]["watch"]
        self.assertEqual(watch["caliber"], "NH35")
        self.assertEqual(watch["status"], "received")
    def test_multi_item_job(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "wristwatch", "serial": "M-1",
             "lines": [{"service_code": "BATTERY"}]},
            {"kind": "mantel_clock", "serial": "M-2",
             "lines": [{"service_code": "CLOCK-OH"}]}])
        self.assertEqual(len(job["items"]), 2)
        self.assertEqual(job["total_cents"], 2500 + 32000)
    def test_no_items_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [])
    def test_item_without_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"],
                                [{"kind": "wristwatch"}])
    def test_unknown_service_rejected(self):
        with self.assertRaises(NotFoundError):
            make_job(self.svc, self.customer["id"], code="NOPE")
    def test_clock_service_on_watch_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], code="CLOCK-OH")
    def test_watch_service_on_clock_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"], code="BATTERY",
                     item={"kind": "wall_clock"})
    def test_movement_unit_any_kind(self):
        job = make_job(self.svc, self.customer["id"],
                       code="REGULATE",
                       item={"kind": "grandfather_clock"})
        self.assertEqual(job["total_cents"], 6000)
    def test_item_unit_any_kind(self):
        job = make_job(self.svc, self.customer["id"], code="POLISH",
                       item={"kind": "pocket_watch"})
        self.assertEqual(job["total_cents"], 8000)
    def test_coded_line_cannot_reprice(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     lines=[{"service_code": "BATTERY",
                             "unit_cents": 100}])
    def test_uncoded_line_priced_inline(self):
        job = make_job(self.svc, self.customer["id"],
                       lines=[{"description": "Dial feet repair",
                               "unit_cents": 4200,
                               "category": "dial"}])
        self.assertEqual(job["total_cents"], 4200)
    def test_uncoded_line_needs_price(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     lines=[{"description": "Mystery work"}])
    def test_quantity_multiplies(self):
        job = make_job(self.svc, self.customer["id"],
                       lines=[{"service_code": "BATTERY",
                               "quantity": 2}])
        self.assertEqual(job["total_cents"], 5000)
    def test_price_snapshot_survives_catalog_change(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        service = self.svc.find_service("BATTERY")
        self.svc.update_service(service["id"], price_cents=9999)
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 2500)
    def test_inactive_service_rejected(self):
        service = self.svc.find_service("BATTERY")
        self.svc.deactivate_service(service["id"])
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"], code="BATTERY")
    def test_inactive_customer_rejected(self):
        self.svc.deactivate_customer(self.customer["id"])
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"])
    def test_fragile_intake_needs_ack(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     item={"condition": "fragile"})
    def test_existing_watch_intake(self):
        watch = self.svc.add_watch(
            customer_id=self.customer["id"], serial="EX-1")
        job = self.svc.create_job(self.customer["id"], [
            {"watch_id": watch["id"],
             "lines": [{"service_code": "BATTERY"}]}])
        self.assertEqual(job["items"][0]["watch_id"], watch["id"])
    def test_watch_on_open_job_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        watch_id = job["items"][0]["watch_id"]
        with self.assertRaises(ConflictError):
            self.svc.create_job(self.customer["id"], [
                {"watch_id": watch_id,
                 "lines": [{"service_code": "BATTERY"}]}])
    def test_other_customers_watch_rejected(self):
        other = self.svc.add_customer("Other", phone="555-7777")
        watch = self.svc.add_watch(customer_id=other["id"],
                                   serial="EX-9")
        with self.assertRaises(ConflictError):
            self.svc.create_job(self.customer["id"], [
                {"watch_id": watch["id"],
                 "lines": [{"service_code": "BATTERY"}]}])
    def test_promised_from_turnaround(self):
        job = make_job(self.svc, self.customer["id"])
        self.assertEqual(job["intake_on"], "2026-03-02")
        self.assertEqual(job["promised_on"], "2026-03-23")
    def test_future_intake_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     intake_on="2026-04-01")
    def test_find_by_claim(self):
        job = make_job(self.svc, self.customer["id"])
        found = self.svc.find_by_claim(job["claim_number"])
        self.assertEqual(found["id"], job["id"])
    def test_find_by_tag(self):
        job = make_job(self.svc, self.customer["id"])
        tag = job["items"][0]["tag_code"]
        self.assertEqual(self.svc.find_by_tag(tag)["id"],
                         job["id"])


class RushDiscountTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
    def test_express_surcharge_half(self):
        job = make_job(self.svc, self.customer["id"],
                       rush_level="express")
        self.assertEqual(job["rush_cents"], 14000)
        self.assertEqual(job["total_cents"], 42000)
    def test_same_day_surcharge_double(self):
        job = make_job(self.svc, self.customer["id"],
                       rush_level="same_day")
        self.assertEqual(job["total_cents"], 56000)
    def test_bad_rush_level(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     rush_level="whenever")
    def test_discount_bps(self):
        job = make_job(self.svc, self.customer["id"],
                       discount_bps=1000)
        self.assertEqual(job["discount_cents"], 2800)
        self.assertEqual(job["total_cents"], 25200)
    def test_discount_at_cap_ok(self):
        job = make_job(self.svc, self.customer["id"],
                       discount_bps=3000)
        self.assertEqual(job["discount_cents"], 8400)
    def test_discount_over_cap_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     discount_bps=3001)
    def test_fixed_discount_over_cap_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     discount_fixed_cents=9000)
    def test_combined_discount_capped(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     discount_bps=2000,
                     discount_fixed_cents=4000)
    def test_set_discount_before_bench(self):
        job = make_job(self.svc, self.customer["id"])
        updated = self.svc.set_job_discount(job["id"],
                                            discount_bps=500)
        self.assertEqual(updated["discount_cents"], 1400)
    def test_set_rush_before_bench(self):
        job = make_job(self.svc, self.customer["id"])
        updated = self.svc.set_job_rush(job["id"], "express")
        self.assertEqual(updated["total_cents"], 42000)
    def test_discount_locked_on_bench(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.svc.set_job_discount(job["id"], discount_bps=500)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
    def test_full_pipeline(self):
        job = make_job(self.svc, self.customer["id"])
        detail = advance_to(self.svc, job["id"], "ready")
        self.assertEqual(detail["status"], "ready")
        self.assertEqual(detail["ready_on"], "2026-03-02")
    def test_no_skipped_stages(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "in_progress")
    def test_estimate_gate_blocks_bench(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.advance_job(job["id"], "assessed")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "in_progress")
    def test_approve_estimate_opens_gate(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.advance_job(job["id"], "assessed")
        self.svc.approve_estimate(job["id"],
                                  approved_by="Emma by phone")
        detail = self.svc.advance_job(job["id"], "in_progress")
        self.assertEqual(detail["status"], "in_progress")
        self.assertEqual(detail["estimate_approved_by"],
                         "Emma by phone")
    def test_double_approval_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.approve_estimate(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.approve_estimate(job["id"])
    def test_line_change_resets_approval(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.advance_job(job["id"], "assessed")
        self.svc.approve_estimate(job["id"])
        self.svc.add_job_line(
            job["id"], job["items"][0]["id"],
            {"service_code": "WR-TEST"})
        self.assertEqual(
            self.svc.get_job(job["id"])["estimate_approved_on"],
            "")
    def test_qc_pass_ready(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "quality_check")
        record = self.svc.record_qc(job["id"], "pass",
                                    rate_seconds_per_day=3,
                                    amplitude_deg=290,
                                    beat_error_x10_ms=1,
                                    water_test="pass")
        self.assertEqual(record["job"]["status"], "ready")
        self.assertEqual(record["rate_seconds_per_day"], 3)
    def test_qc_fail_free_rework(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "quality_check")
        record = self.svc.record_qc(job["id"], "fail",
                                    notes="rate +40s/day")
        self.assertEqual(record["job"]["status"], "in_progress")
        self.assertEqual(record["job"]["rework_count"], 1)
        self.assertEqual(record["job"]["total_cents"], 28000)
    def test_qc_only_from_qc_stage(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_qc(job["id"], "pass")
    def test_water_fail_cannot_pass(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "quality_check")
        with self.assertRaises(ValidationError):
            self.svc.record_qc(job["id"], "pass",
                               water_test="fail")
    def test_advance_from_qc_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "ready")
    def test_cancel_before_bench(self):
        job = make_job(self.svc, self.customer["id"])
        detail = self.svc.cancel_job(job["id"])
        self.assertEqual(detail["status"], "cancelled")
        self.assertEqual(detail["items"][0]["status"], "returned")
    def test_cancel_on_bench_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(job["id"])
    def test_cancel_with_money_held_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.collect_deposit(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(job["id"])
    def test_cancel_after_refund_returns_stock(self):
        batteries, _c, _s = seed_inventory(self.svc)
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        self.svc.advance_job(job["id"], "assessed")
        self.svc.consume_material(job["id"], batteries["id"], 2)
        self.assertEqual(
            self.svc.get_inventory_item(batteries["id"])
            ["quantity"], 38)
        self.svc.cancel_job(job["id"])
        self.assertEqual(
            self.svc.get_inventory_item(batteries["id"])
            ["quantity"], 40)
    def test_add_and_remove_line(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        line = self.svc.add_job_line(
            job["id"], job["items"][0]["id"],
            {"service_code": "WR-TEST"})
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 6000)
        self.svc.remove_job_line(job["id"], line["id"])
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 2500)
    def test_remove_last_line_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.remove_job_line(job["id"],
                                     job["lines"][0]["id"])
    def test_total_floor_below_collected(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(25000, job_id=job["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_job_discount(job["id"],
                                      discount_bps=3000)
    def test_promised_locked_when_ready(self):
        job = ready_paid_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_job_promised(job["id"], "2026-04-01")
    def test_overdue_flag(self):
        job = make_job(self.svc, self.customer["id"],
                       code="BATTERY")
        self.svc.clock.advance_days(5)
        detail = self.svc.job_detail(job["id"])
        self.assertTrue(detail["overdue"])
        self.assertEqual(
            len(self.svc.list_jobs(overdue=True)), 1)


class PickupWarrantyTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc,
                                      credit_limit_cents=100000)
    def test_pickup_happy_path(self):
        job = ready_paid_job(self.svc, self.customer["id"])
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["status"], "picked_up")
        self.assertEqual(detail["picked_up_on"], "2026-03-02")
    def test_pickup_before_ready_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(job["id"])
    def test_unpaid_pickup_blocked(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(job["id"])
    def test_pickup_on_account_within_credit(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        detail = self.svc.pickup_job(job["id"],
                                     allow_account=True)
        self.assertEqual(detail["status"], "picked_up")
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 28000)
    def test_pickup_on_account_over_credit(self):
        poor = self.svc.add_customer(
            "Poor Credit", phone="555-3333",
            credit_limit_cents=1000)
        job = make_job(self.svc, poor["id"])
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(job["id"], allow_account=True)
    def test_partial_pickup(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "wristwatch", "serial": "PP-1",
             "lines": [{"service_code": "BATTERY"}]},
            {"kind": "wristwatch", "serial": "PP-2",
             "lines": [{"service_code": "BATTERY"}]}])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        first_item = job["items"][0]["id"]
        detail = self.svc.pickup_job(job["id"],
                                     item_ids=[first_item])
        self.assertEqual(detail["status"], "ready")
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["status"], "picked_up")
    def test_warranty_until_set_on_pickup(self):
        job = ready_paid_job(self.svc, self.customer["id"])
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["warranty_days"], 730)
        self.assertEqual(detail["warranty_until"], "2028-03-01")
    def test_warranty_status_under(self):
        job = ready_paid_job(self.svc, self.customer["id"])
        self.svc.pickup_job(job["id"])
        status = self.svc.warranty_status(job["id"])
        self.assertTrue(status["under_warranty"])
    def test_warranty_rework_free(self):
        job = ready_paid_job(self.svc, self.customer["id"])
        self.svc.pickup_job(job["id"])
        rework = self.svc.create_warranty_rework(job["id"])
        self.assertEqual(rework["total_cents"], 0)
        self.assertEqual(rework["is_warranty_rework"], 1)
        self.assertEqual(rework["warranty_of_job_id"], job["id"])
    def test_warranty_rework_after_expiry_rejected(self):
        job = ready_paid_job(self.svc, self.customer["id"],
                             code="BATTERY")
        self.svc.pickup_job(job["id"])
        self.svc.clock.advance_days(400)
        with self.assertRaises(ConflictError):
            self.svc.create_warranty_rework(job["id"])
    def test_service_history_by_serial(self):
        job = ready_paid_job(self.svc, self.customer["id"])
        self.svc.pickup_job(job["id"])
        serial = job["items"][0]["watch"]["serial"]
        history = self.svc.watch_service_history(serial=serial)
        self.assertEqual(history["job_count"], 1)
        self.assertEqual(
            history["history"][0]["claim_number"],
            job["claim_number"])
    def test_lost_item_blocks_close_until_claim_resolved(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "wristwatch", "serial": "LT-1",
             "lines": [{"service_code": "BATTERY"}]},
            {"kind": "wristwatch", "serial": "LT-2",
             "lines": [{"service_code": "BATTERY"}]}])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        lost_item = job["items"][1]["id"]
        self.svc.mark_item_lost(lost_item)
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["status"], "ready")
        claim = self.svc.add_claim(
            job["id"], "loss", "Watch lost", 5000,
            item_id=lost_item)
        self.svc.set_claim_status(claim["id"], "rejected")
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["status"], "picked_up")


if __name__ == "__main__":
    unittest.main()
