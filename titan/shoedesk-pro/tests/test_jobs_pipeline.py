"""Intake, pricing, pipeline, QC, pickup, unclaimed policy."""
import unittest

from shoedesk.errors import ConflictError, NotFoundError, \
    ValidationError

from helpers import advance_to, make_job, make_service, \
    pay_in_full, seed_catalog, seed_customer


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)

    def test_create_job_numbers_and_totals(self):
        job = make_job(self.svc, self.customer["id"])
        self.assertEqual(job["ticket_number"], "T-000001")
        self.assertEqual(job["items"][0]["tag_code"], "SD-000001")
        self.assertEqual(job["status"], "received")
        self.assertEqual(job["subtotal_cents"], 8000)
        self.assertEqual(job["total_cents"], 8000)
        self.assertEqual(job["deposit_due_cents"], 4000)
        self.assertEqual(job["balance_cents"], 8000)
        # Promised from the resole turnaround (7 days).
        self.assertEqual(job["promised_on"], "2026-03-09")

    def test_numbers_increment_and_never_repeat(self):
        first = make_job(self.svc, self.customer["id"])
        second = make_job(self.svc, self.customer["id"])
        self.assertEqual(second["ticket_number"], "T-000002")
        self.assertNotEqual(first["items"][0]["tag_code"],
                            second["items"][0]["tag_code"])

    def test_multi_item_job(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair", "shoe_type": "boots",
             "lines": [{"service_code": "RESOLE"},
                       {"service_code": "CLEAN"}]},
            {"kind": "key", "shoe_type": "key",
             "lines": [{"service_code": "KEY", "quantity": 2}]},
        ])
        self.assertEqual(job["subtotal_cents"], 8000 + 2500 + 1800)
        self.assertEqual(len(job["items"]), 2)
        self.assertEqual(len(job["lines"]), 3)

    def test_custom_line_without_catalog(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "bag", "shoe_type": "handbag",
             "lines": [{"description": "Strap rebuild",
                        "category": "leather_patch",
                        "unit_cents": 4600}]}])
        self.assertEqual(job["total_cents"], 4600)

    def test_line_needs_price_or_code(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [
                {"kind": "pair", "lines": [{"description": "x"}]}])

    def test_pair_price_on_single_shoe_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [
                {"kind": "single", "shoe_type": "heels",
                 "lines": [{"service_code": "RESOLE"}]}])

    def test_single_price_on_pair_allowed(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair", "shoe_type": "heels",
             "lines": [{"service_code": "HEEL-1", "quantity": 2}]}])
        self.assertEqual(job["total_cents"], 3600)

    def test_key_price_only_on_keys(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [
                {"kind": "pair",
                 "lines": [{"service_code": "KEY"}]}])

    def test_fragile_item_needs_acknowledgment(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     item={"condition": "fragile"})
        job = make_job(self.svc, self.customer["id"],
                       item={"condition": "fragile",
                             "acknowledged": True})
        self.assertEqual(job["items"][0]["acknowledged"], 1)

    def test_delicate_material_needs_acknowledgment(self):
        for material in ("suede", "nubuck", "patent", "exotic"):
            with self.subTest(material=material):
                with self.assertRaises(ValidationError):
                    make_job(self.svc, self.customer["id"],
                             item={"material": material})

    def test_duplicate_custom_tag_rejected(self):
        make_job(self.svc, self.customer["id"],
                 item={"tag_code": "MY-TAG-1"})
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"],
                     item={"tag_code": "my-tag-1"})

    def test_inactive_customer_rejected(self):
        other = self.svc.add_customer("Gone", phone="555-0909")
        self.svc.deactivate_customer(other["id"])
        with self.assertRaises(ConflictError):
            make_job(self.svc, other["id"])

    def test_inactive_service_rejected(self):
        heel = self.svc.find_service("HEEL")
        self.svc.deactivate_service(heel["id"])
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"], code="HEEL")

    def test_empty_items_and_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [])
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"],
                                [{"kind": "pair", "lines": []}])

    def test_future_intake_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     intake_on="2026-03-03")

    def test_promised_before_intake_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     promised_on="2026-03-01")

    def test_unknown_item_field_rejected(self):
        with self.assertRaises(ValidationError):
            make_job(self.svc, self.customer["id"],
                     item={"surprise": 1})

    def test_price_snapshot_survives_catalog_change(self):
        job = make_job(self.svc, self.customer["id"])
        resole = self.svc.find_service("RESOLE")
        self.svc.update_service(resole["id"], price_cents=9999)
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 8000)

    def test_find_by_tag_and_ticket(self):
        job = make_job(self.svc, self.customer["id"])
        found = self.svc.find_by_tag("sd-000001")
        self.assertEqual(found["job"]["id"], job["id"])
        self.assertEqual(
            self.svc.find_by_ticket("t-000001")["id"], job["id"])
        with self.assertRaises(NotFoundError):
            self.svc.find_by_tag("SD-999999")
        with self.assertRaises(NotFoundError):
            self.svc.find_by_ticket("T-999999")


class PricingTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)

    def test_rush_surcharges(self):
        express = make_job(self.svc, self.customer["id"],
                           rush_level="express")
        self.assertEqual(express["rush_cents"], 4000)
        self.assertEqual(express["total_cents"], 12000)
        same_day = make_job(self.svc, self.customer["id"],
                            rush_level="same_day")
        self.assertEqual(same_day["rush_cents"], 8000)
        self.assertEqual(same_day["total_cents"], 16000)
        self.assertEqual(same_day["promised_on"], "2026-03-02")

    def test_discount_cents_and_bps(self):
        job = make_job(self.svc, self.customer["id"],
                       discount_cents=1000, discount_bps=1000)
        # 8000 - 1000 - 10% of 8000 = 6200
        self.assertEqual(job["total_cents"], 6200)

    def test_overlarge_discount_rejected_not_capped(self):
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"],
                     discount_cents=8001)
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"],
                     discount_bps=10000, discount_cents=1)

    def test_full_discount_allowed(self):
        job = make_job(self.svc, self.customer["id"],
                       discount_bps=10000)
        self.assertEqual(job["total_cents"], 0)

    def test_set_discount_after_payment_blocked(self):
        job = make_job(self.svc, self.customer["id"])
        pay_in_full(self.svc, job["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_job_discount(job["id"], discount_cents=100)

    def test_set_rush_locked_after_bench_starts(self):
        job = make_job(self.svc, self.customer["id"])
        updated = self.svc.set_job_rush(job["id"], "express")
        self.assertEqual(updated["total_cents"], 12000)
        advance_to(self.svc, job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.svc.set_job_rush(job["id"], "standard")

    def test_add_and_remove_lines(self):
        job = make_job(self.svc, self.customer["id"])
        item_id = job["items"][0]["id"]
        line = self.svc.add_job_line(
            job["id"], item_id, {"service_code": "CLEAN"})
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 10500)
        self.svc.remove_job_line(job["id"], line["id"])
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 8000)

    def test_cannot_remove_last_line_of_item(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.remove_job_line(job["id"], job["lines"][0]["id"])

    def test_lines_locked_after_bench_starts(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.svc.add_job_line(job["id"], job["items"][0]["id"],
                                  {"service_code": "CLEAN"})

    def test_deposit_percent_override(self):
        job = make_job(self.svc, self.customer["id"],
                       deposit_percent=25)
        self.assertEqual(job["deposit_due_cents"], 2000)
        free = make_job(self.svc, self.customer["id"],
                        deposit_percent=0)
        self.assertEqual(free["deposit_due_cents"], 0)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])

    def test_happy_path(self):
        for target in ("assessed", "in_progress", "quality_check"):
            job = self.svc.advance_job(self.job["id"])
            self.assertEqual(job["status"], target)
        job = self.svc.record_qc(self.job["id"], "pass")
        self.assertEqual(job["status"], "ready")
        self.assertEqual(job["ready_on"], "2026-03-02")
        self.assertEqual(job["items"][0]["status"], "ready")
        pay_in_full(self.svc, self.job["id"])
        job = self.svc.pickup_job(self.job["id"])
        self.assertEqual(job["status"], "picked_up")
        self.assertEqual(job["items"][0]["status"], "picked_up")

    def test_no_skipped_stages(self):
        for target in ("in_progress", "quality_check", "ready",
                       "picked_up", "unclaimed", "disposed"):
            with self.subTest(target=target):
                with self.assertRaises(ConflictError):
                    self.svc.advance_job(self.job["id"], target)

    def test_ready_requires_qc_pass(self):
        advance_to(self.svc, self.job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")

    def test_qc_fail_is_free_rework(self):
        advance_to(self.svc, self.job["id"], "quality_check")
        job = self.svc.record_qc(self.job["id"], "fail",
                                 notes="stitching loose")
        self.assertEqual(job["status"], "in_progress")
        self.assertEqual(job["rework_count"], 1)
        self.assertEqual(job["total_cents"], 8000)
        self.svc.advance_job(self.job["id"], "quality_check")
        job = self.svc.record_qc(self.job["id"], "pass")
        self.assertEqual(job["status"], "ready")
        self.assertEqual(len(self.svc.list_qc_records(
            self.job["id"])), 2)

    def test_qc_only_in_quality_check(self):
        with self.assertRaises(ConflictError):
            self.svc.record_qc(self.job["id"], "pass")

    def test_bare_rework_advance_rejected(self):
        advance_to(self.svc, self.job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "in_progress")

    def test_cancel_before_bench_work(self):
        job = self.svc.cancel_job(self.job["id"])
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(job["items"][0]["status"], "returned")

    def test_cancel_after_bench_starts_rejected(self):
        advance_to(self.svc, self.job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(self.job["id"])

    def test_cancel_with_money_held_rejected(self):
        self.svc.collect_deposit(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(self.job["id"])
        self.svc.add_refund(self.job["id"], 4000)
        self.assertEqual(self.svc.cancel_job(self.job["id"])
                         ["status"], "cancelled")

    def test_pickup_before_ready_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(self.job["id"])

    def test_pickup_with_balance_rejected(self):
        advance_to(self.svc, self.job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(self.job["id"])

    def test_partial_pickup(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair", "lines": [{"service_code": "HEEL"}]},
            {"kind": "pair", "lines": [{"service_code": "CLEAN"}]},
        ])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        first = job["items"][0]["id"]
        partial = self.svc.pickup_job(job["id"], item_ids=[first])
        self.assertEqual(partial["status"], "ready")
        done = self.svc.pickup_job(job["id"])
        self.assertEqual(done["status"], "picked_up")

    def test_partial_pickup_unpaid_rejected(self):
        job = self.svc.create_job(self.customer["id"], [
            {"kind": "pair", "lines": [{"service_code": "HEEL"}]},
            {"kind": "pair", "lines": [{"service_code": "CLEAN"}]},
        ])
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(job["id"],
                                item_ids=[job["items"][0]["id"]])

    def test_pickup_on_account_within_credit_limit(self):
        customer = self.svc.add_customer(
            "Credit Customer", phone="555-0303",
            credit_limit_cents=10000)
        job = make_job(self.svc, customer["id"])
        advance_to(self.svc, job["id"], "ready")
        done = self.svc.pickup_job(job["id"], allow_account=True)
        self.assertEqual(done["status"], "picked_up")
        self.assertEqual(done["balance_cents"], 0)
        self.assertEqual(
            self.svc.get_customer(customer["id"])
            ["account_balance_cents"], 8000)

    def test_pickup_on_account_over_limit_rejected(self):
        customer = self.svc.add_customer(
            "Small Credit", phone="555-0404", credit_limit_cents=100)
        job = make_job(self.svc, customer["id"])
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.pickup_job(job["id"], allow_account=True)

    def test_overdue_flag(self):
        self.svc.clock.advance_days(8)
        jobs = self.svc.list_jobs(overdue=True)
        self.assertEqual([j["id"] for j in jobs], [self.job["id"]])

    def test_mark_item_lost_and_damaged(self):
        item_id = self.job["items"][0]["id"]
        lost = self.svc.mark_item_lost(item_id, "misplaced")
        self.assertEqual(lost["status"], "lost")
        with self.assertRaises(ConflictError):
            self.svc.mark_item_damaged(item_id)


class UnclaimedTests(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(self.svc)
        self.job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, self.job["id"], "ready")
        pay_in_full(self.svc, self.job["id"])

    def test_no_storage_fee_inside_free_window(self):
        self.svc.clock.advance_days(14)
        result = self.svc.accrue_storage_fees()
        self.assertEqual(result["total_fee_cents"], 0)
        self.assertEqual(self.svc.unclaimed_jobs(), [])

    def test_storage_fee_accrues_idempotently(self):
        self.svc.clock.advance_days(20)
        result = self.svc.accrue_storage_fees()
        self.assertEqual(result["total_fee_cents"], 600)
        again = self.svc.accrue_storage_fees()
        self.assertEqual(again["total_fee_cents"], 0)
        job = self.svc.job_detail(self.job["id"])
        self.assertEqual(job["storage_fee_cents"], 600)
        self.assertEqual(job["total_cents"], 8600)
        self.assertEqual(job["balance_cents"], 600)

    def test_storage_fee_never_accrues_into_future(self):
        with self.assertRaises(ValidationError):
            self.svc.accrue_storage_fees(as_of="2027-01-01")

    def test_mark_unclaimed_after_free_window(self):
        with self.assertRaises(ConflictError):
            self.svc.mark_unclaimed(self.job["id"])
        self.svc.clock.advance_days(15)
        job = self.svc.mark_unclaimed(self.job["id"])
        self.assertEqual(job["status"], "unclaimed")
        # Still pickable-up (after paying storage fees).
        self.svc.accrue_storage_fees()
        pay_in_full(self.svc, self.job["id"])
        self.assertEqual(self.svc.pickup_job(self.job["id"])
                         ["status"], "picked_up")

    def test_warnings_and_disposal_policy(self):
        self.svc.clock.advance_days(30)
        self.svc.mark_unclaimed(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(self.job["id"])
        self.svc.record_warning(self.job["id"], "phone")
        self.svc.clock.advance_days(8)
        self.svc.record_warning(self.job["id"], "sms")
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(self.job["id"])
        self.svc.clock.advance_days(60)
        job = self.svc.dispose_unclaimed(self.job["id"])
        self.assertEqual(job["status"], "disposed")
        self.assertEqual(job["items"][0]["status"], "disposed")

    def test_warning_before_ready_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_warning(self.job["id"],
                                    warned_on="2026-03-01")

    def test_warning_on_open_job_rejected(self):
        other = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_warning(other["id"])


if __name__ == "__main__":
    unittest.main()
