"""Garments, job pipeline, lines, rush, overdue, storage, disposal."""
import unittest
from datetime import datetime, timezone

from helpers import (ConflictError, NotFoundError, TailorTestCase,
                     ValidationError)


class GarmentTests(TailorTestCase):
    def test_intake_garment(self):
        garment = self.make_garment(tag="TD-9001")
        self.assertEqual(garment["tag"], "TD-9001")
        self.assertEqual(garment["intake_on"], "2026-02-02")

    def test_tag_unique(self):
        self.make_garment(tag="TD-9001")
        with self.assertRaises(ConflictError):
            self.make_garment(tag="TD-9001")

    def test_tag_never_reused_after_pickup(self):
        garment = self.make_garment(tag="TD-9002")
        job = self.make_job(garment=garment)
        self.svc.add_payment(job["id"], job["total_cents"])
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "ready", "picked-up")
        with self.assertRaises(ConflictError):
            self.make_garment(tag="TD-9002")

    def test_bad_tag_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_garment(tag="bad tag!")

    def test_bad_type_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_garment(garment_type="hat")

    def test_bad_condition_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_garment(condition="perfect")

    def test_find_by_tag(self):
        garment = self.make_garment(tag="TD-9010")
        self.assertEqual(
            self.svc.find_garment_by_tag("TD-9010")["id"],
            garment["id"])

    def test_find_missing_tag(self):
        with self.assertRaises(NotFoundError):
            self.svc.find_garment_by_tag("TD-XXXX")

    def test_update_garment(self):
        garment = self.make_garment()
        updated = self.svc.update_garment(garment["id"],
                                          colour="navy")
        self.assertEqual(updated["colour"], "navy")

    def test_tag_not_editable(self):
        garment = self.make_garment()
        with self.assertRaises(ValidationError):
            self.svc.update_garment(garment["id"], tag="NEW-1")

    def test_delete_garment_with_job_blocked(self):
        garment = self.make_garment()
        self.make_job(garment=garment)
        with self.assertRaises(ConflictError):
            self.svc.delete_garment(garment["id"])

    def test_delete_unused_garment(self):
        garment = self.make_garment()
        self.svc.delete_garment(garment["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_garment(garment["id"])

    def test_intake_for_inactive_client_blocked(self):
        self.svc.deactivate_client(self.client["id"])
        with self.assertRaises(ConflictError):
            self.make_garment()


class JobCreateTests(TailorTestCase):
    def test_create_job_totals(self):
        job = self.make_job()
        self.assertEqual(job["status"], "intake")
        self.assertEqual(job["subtotal_cents"], 1800)
        self.assertEqual(job["total_cents"], 1800)
        self.assertEqual(job["balance_cents"], 1800)
        self.assertEqual(job["deposit_due_cents"], 900)

    def test_create_job_wrong_client_garment(self):
        other = self.make_client()
        garment = self.make_garment(client=other)
        with self.assertRaises(ConflictError):
            self.svc.create_job(self.client["id"], garment["id"])

    def test_garment_busy_second_live_job(self):
        garment = self.make_garment()
        self.make_job(garment=garment)
        with self.assertRaises(ConflictError):
            self.make_job(garment=garment)

    def test_garment_free_after_cancel(self):
        garment = self.make_garment()
        job = self.make_job(garment=garment)
        self.svc.cancel_job(job["id"])
        second = self.make_job(garment=garment)
        self.assertEqual(second["status"], "intake")

    def test_promised_before_intake_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_job(promised_on="2026-01-01",
                          intake_on="2026-02-02")

    def test_rush_fee(self):
        job = self.make_job(rush_tier="rush")
        self.assertEqual(job["rush_percent"], 25)
        self.assertEqual(job["rush_cents"], 450)
        self.assertEqual(job["total_cents"], 2250)

    def test_express_fee(self):
        job = self.make_job(rush_tier="express")
        self.assertEqual(job["rush_cents"], 900)
        self.assertEqual(job["total_cents"], 2700)

    def test_rush_setting_snapshot(self):
        job = self.make_job(rush_tier="rush")
        self.svc.update_settings(rush_percent="40")
        self.assertEqual(
            self.svc.job_detail(job["id"])["rush_percent"], 25)

    def test_discount(self):
        job = self.make_job(discount_cents=300)
        self.assertEqual(job["total_cents"], 1500)

    def test_discount_too_big_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_job(discount_cents=99999)

    def test_custom_line(self):
        job = self.make_job(lines=[{
            "description": "Hand stitching",
            "alteration_type": "repair", "quantity": 2,
            "unit_cents": 1500}])
        self.assertEqual(job["total_cents"], 3000)

    def test_line_quantity_multiplies(self):
        job = self.make_job(lines=[{"price_code": "HEM-TROUSER",
                                    "quantity": 3}])
        self.assertEqual(job["total_cents"], 5400)

    def test_line_price_snapshot(self):
        job = self.make_job()
        self.svc.update_price_item(self.price["id"],
                                   base_cents=9999)
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 1800)

    def test_inactive_price_line_rejected(self):
        self.svc.deactivate_price_item(self.price["id"])
        with self.assertRaises(ConflictError):
            self.make_job()

    def test_unknown_price_code(self):
        with self.assertRaises(NotFoundError):
            self.make_job(lines=[{"price_code": "NOPE"}])

    def test_measurement_profile_owner_checked(self):
        other = self.make_client()
        profile = self.svc.add_measurement_profile(other["id"],
                                                   waist_mm=800)
        with self.assertRaises(ConflictError):
            self.make_job(measurement_profile_id=profile["id"])

    def test_job_currency_default(self):
        self.assertEqual(self.make_job()["currency"], "USD")

    def test_job_currency_explicit(self):
        self.assertEqual(
            self.make_job(currency="EUR")["currency"], "EUR")


class JobLineTests(TailorTestCase):
    def test_add_line(self):
        job = self.make_job()
        self.svc.add_job_line(job["id"], description="Buttons",
                              alteration_type="button", quantity=4,
                              unit_cents=200)
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 2600)

    def test_update_line(self):
        job = self.make_job()
        line = job["line_items"][0]
        self.svc.update_job_line(line["id"], quantity=2)
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 3600)

    def test_delete_line(self):
        job = self.make_job()
        self.svc.delete_job_line(job["line_items"][0]["id"])
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 0)

    def test_add_line_to_ready_blocked(self):
        job = self.ready_job()
        with self.assertRaises(ConflictError):
            self.svc.add_job_line(job["id"], description="Extra",
                                  unit_cents=100)

    def test_add_line_to_cancelled_blocked(self):
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_job_line(job["id"], description="Extra",
                                  unit_cents=100)

    def test_line_needs_description(self):
        job = self.make_job()
        with self.assertRaises(ValidationError):
            self.svc.add_job_line(job["id"], unit_cents=100)


class PipelineTests(TailorTestCase):
    def test_full_pipeline(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], job["total_cents"])
        result = self.advance(
            job["id"], "measured", "cutting", "sewing", "fitting",
            "adjustments", "fitting", "qc", "ready", "picked-up")
        self.assertEqual(result["status"], "picked-up")
        self.assertEqual(result["picked_up_on"], "2026-02-02")

    def test_skip_stage_rejected(self):
        job = self.make_job()
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "sewing")

    def test_intake_to_ready_rejected(self):
        job = self.make_job()
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "ready")

    def test_back_to_intake_from_measured(self):
        job = self.make_job()
        self.advance(job["id"], "measured")
        result = self.svc.set_job_status(job["id"], "intake")
        self.assertEqual(result["status"], "intake")

    def test_qc_rework_loop(self):
        job = self.make_job()
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "adjustments", "qc", "ready")
        self.assertEqual(
            self.svc.job_detail(job["id"])["status"], "ready")

    def test_ready_stamps_ready_on(self):
        job = self.ready_job()
        self.assertEqual(job["ready_on"], "2026-02-02")

    def test_ready_needs_lines(self):
        job = self.make_job(lines=[])
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc")
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "ready")

    def test_terminal_picked_up(self):
        job = self.ready_job(pay=True)
        self.svc.set_job_status(job["id"], "picked-up")
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "sewing")

    def test_cancel_from_intake(self):
        job = self.make_job()
        result = self.svc.cancel_job(job["id"])
        self.assertEqual(result["status"], "cancelled")

    def test_cancel_ready_rejected(self):
        job = self.ready_job()
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(job["id"])

    def test_cancel_cancels_fittings(self):
        job = self.make_job()
        fitting = self.svc.schedule_fitting(
            job["id"], "2026-02-05T10:00:00", "2026-02-05T10:30:00",
            tailor_id=self.tailor["id"])
        self.svc.cancel_job(job["id"])
        rows = self.svc.list_fittings(job_id=job["id"])
        self.assertEqual(rows[0]["status"], "cancelled")
        self.assertEqual(rows[0]["id"], fitting["id"])

    def test_cancel_cancels_assignments(self):
        job = self.make_job()
        self.svc.assign_tailor(job["id"], self.tailor["id"])
        self.svc.cancel_job(job["id"])
        rows = self.svc.list_assignments(job_id=job["id"])
        self.assertEqual(rows[0]["status"], "cancelled")

    def test_unpaid_pickup_blocked(self):
        job = self.ready_job()
        with self.assertRaises(ConflictError) as ctx:
            self.svc.set_job_status(job["id"], "picked-up")
        self.assertEqual(ctx.exception.code, "UNPAID_PICKUP")

    def test_unpaid_pickup_override_needs_reason(self):
        job = self.ready_job()
        with self.assertRaises(ValidationError):
            self.svc.set_job_status(job["id"], "picked-up",
                                    allow_unpaid=True)

    def test_unpaid_pickup_override_with_reason(self):
        job = self.ready_job()
        result = self.svc.set_job_status(
            job["id"], "picked-up", allow_unpaid=True,
            override_reason="Regular client, pays Friday")
        self.assertEqual(result["status"], "picked-up")
        self.assertIn("Regular client", result["notes"])

    def test_paid_pickup_ok(self):
        job = self.ready_job(pay=True)
        result = self.svc.set_job_status(job["id"], "picked-up")
        self.assertEqual(result["balance_cents"], 0)

    def test_partial_payment_pickup_blocked(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, label="deposit")
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "ready")
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "picked-up")


class OverdueReadyTests(TailorTestCase):
    def test_overdue_job_listed(self):
        self.make_job(promised_on="2026-01-30", intake_on="2026-01-20")
        rows = self.svc.overdue_jobs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_overdue"], 3)

    def test_future_job_not_overdue(self):
        self.make_job(promised_on="2026-02-10")
        self.assertEqual(self.svc.overdue_jobs(), [])

    def test_ready_job_not_overdue(self):
        job = self.make_job(promised_on="2026-01-30", intake_on="2026-01-20")
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "ready")
        self.assertEqual(self.svc.overdue_jobs(), [])

    def test_job_detail_overdue_flag(self):
        job = self.make_job(promised_on="2026-01-30", intake_on="2026-01-20")
        self.assertTrue(job["overdue"])

    def test_ready_list_days(self):
        self.ready_job()
        self._now = datetime(2026, 2, 12, 9, 0,
                             tzinfo=timezone.utc)
        rows = self.svc.ready_jobs()
        self.assertEqual(rows[0]["days_ready"], 10)
        self.assertEqual(rows[0]["accrued_storage_cents"], 0)

    def test_ready_list_storage_accrual(self):
        self.ready_job()
        self._now = datetime(2026, 2, 22, 9, 0,
                             tzinfo=timezone.utc)
        rows = self.svc.ready_jobs()
        # 20 days ready, 14 grace, 100/day = 600.
        self.assertEqual(rows[0]["accrued_storage_cents"], 600)


class StorageUnclaimedTests(TailorTestCase):
    def test_assess_storage_fees(self):
        job = self.ready_job()
        result = self.svc.assess_storage_fees(
            job["id"], as_of="2026-02-22")
        self.assertEqual(result["assessed_cents"], 600)
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["storage_fees_cents"], 600)
        self.assertEqual(detail["balance_cents"], 2400)

    def test_assess_storage_idempotent(self):
        job = self.ready_job()
        self.svc.assess_storage_fees(job["id"], as_of="2026-02-22")
        again = self.svc.assess_storage_fees(job["id"],
                                             as_of="2026-02-22")
        self.assertEqual(again["assessed_cents"], 0)

    def test_assess_storage_incremental(self):
        job = self.ready_job()
        self.svc.assess_storage_fees(job["id"], as_of="2026-02-22")
        more = self.svc.assess_storage_fees(job["id"],
                                            as_of="2026-02-25")
        self.assertEqual(more["assessed_cents"], 300)

    def test_assess_storage_grace_period(self):
        job = self.ready_job()
        result = self.svc.assess_storage_fees(
            job["id"], as_of="2026-02-10")
        self.assertEqual(result["assessed_cents"], 0)

    def test_assess_storage_open_job_blocked(self):
        job = self.make_job()
        with self.assertRaises(ConflictError):
            self.svc.assess_storage_fees(job["id"])

    def test_unclaimed_inside_grace_blocked(self):
        job = self.ready_job()
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "unclaimed",
                                    on="2026-02-10")

    def test_unclaimed_after_grace(self):
        job = self.ready_job()
        result = self.svc.set_job_status(job["id"], "unclaimed",
                                         on="2026-02-20")
        self.assertEqual(result["status"], "unclaimed")

    def test_disposal_too_early_blocked(self):
        job = self.ready_job()
        self.svc.set_job_status(job["id"], "unclaimed",
                                on="2026-02-20")
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "disposed",
                                    on="2026-03-01")

    def test_disposal_after_window(self):
        job = self.ready_job()
        self.svc.set_job_status(job["id"], "unclaimed",
                                on="2026-02-20")
        result = self.svc.set_job_status(job["id"], "disposed",
                                         on="2026-05-10")
        self.assertEqual(result["status"], "disposed")

    def test_unclaimed_pickup_still_possible(self):
        job = self.ready_job(pay=True)
        self.svc.set_job_status(job["id"], "unclaimed",
                                on="2026-02-20")
        # Accrued storage (5 billable days) must be settled first.
        self.svc.add_payment(job["id"], 500, label="storage-fee")
        result = self.svc.set_job_status(job["id"], "picked-up",
                                         on="2026-02-21")
        self.assertEqual(result["status"], "picked-up")

    def test_storage_fee_blocks_pickup_until_paid(self):
        job = self.ready_job(pay=True)
        self.svc.assess_storage_fees(job["id"], as_of="2026-02-22")
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "picked-up",
                                    on="2026-02-22")


class JobEditDeleteTests(TailorTestCase):
    def test_update_promised(self):
        job = self.make_job()
        updated = self.svc.update_job(job["id"],
                                      promised_on="2026-02-15")
        self.assertEqual(updated["promised_on"], "2026-02-15")

    def test_update_rush_recomputes(self):
        job = self.make_job()
        updated = self.svc.update_job(job["id"], rush_tier="express")
        self.assertEqual(updated["total_cents"], 2700)

    def test_update_terminal_blocked(self):
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_job(job["id"], notes="x")

    def test_delete_job_no_payments(self):
        job = self.make_job()
        self.svc.delete_job(job["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_job(job["id"])

    def test_delete_job_with_payment_blocked(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, label="deposit")
        with self.assertRaises(ConflictError):
            self.svc.delete_job(job["id"])

    def test_list_jobs_by_status(self):
        self.make_job()
        rows = self.svc.list_jobs(status="intake")
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.svc.list_jobs(status="ready"), [])


if __name__ == "__main__":
    unittest.main()
