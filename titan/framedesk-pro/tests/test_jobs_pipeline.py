"""Job pipeline, estimate/deposit gates, cutting, QC, unclaimed."""
from helpers import FrameTestCase


class JobCreateTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_ticket_sequential(self):
        first = self.job(items=self.items)
        customer = self.customer()
        art = self.artwork(customer["id"])
        second = self.job(customer, art, items=self.items)
        self.assertEqual(first["ticket_number"], "FRM-000001")
        self.assertEqual(second["ticket_number"], "FRM-000002")

    def test_materials_priced_into_total(self):
        # moulding 4223 + mat 656 + glass 867 + backing 900 = 6646
        job = self.job(items=self.items)
        self.assertEqual(job["materials_cents"], 6646)
        self.assertEqual(job["subtotal_cents"], 12000 + 6646)
        self.assertEqual(job["total_cents"], 18646)

    def test_no_materials_total_is_lines(self):
        job = self.job()
        self.assertEqual(job["materials_cents"], 0)
        self.assertEqual(job["total_cents"], 12000)

    def test_geometry_in_detail(self):
        job = self.job(items=self.items)
        self.assertEqual(job["geometry"]["outer_width_mm"], 580)
        self.assertEqual(job["geometry"]["glass_width_mm"], 518)

    def test_artwork_moves_in_studio(self):
        customer = self.customer()
        art = self.artwork(customer["id"], status="with_owner")
        self.job(customer, art)
        self.assertEqual(
            self.service.get_artwork(art["id"])["status"],
            "in_studio")

    def test_other_customers_artwork_rejected(self):
        owner = self.customer()
        stranger = self.customer()
        art = self.artwork(owner["id"])
        self.assertFails(self.job, stranger, art)

    def test_second_open_job_rejected(self):
        customer = self.customer()
        art = self.artwork(customer["id"])
        self.job(customer, art)
        self.assertFails(self.job, customer, art)

    def test_sold_artwork_rejected(self):
        art = self.artwork(status="for_sale")
        self.service.store.update("artworks", art["id"],
                                  {"status": "sold"})
        customer = self.customer()
        self.assertFails(self.job, customer, art)

    def test_bad_kind_rejected(self):
        self.assertFails(self.job, kind="gilding")

    def test_empty_lines_rejected(self):
        self.assertFails(self.job, lines=[])

    def test_unknown_line_field_rejected(self):
        self.assertFails(
            self.job, lines=[{"service_code": "FRAME",
                              "surprise": 1}])

    def test_free_form_line(self):
        job = self.job(lines=[{"description": "Rush fee",
                               "unit_price_cents": 2500}])
        self.assertEqual(job["total_cents"], 2500)

    def test_discount_bps(self):
        job = self.job(discount_bps=1000)
        self.assertEqual(job["discount_cents"], 1200)
        self.assertEqual(job["total_cents"], 10800)

    def test_discount_over_cap_rejected(self):
        self.assertFails(self.job, discount_bps=6000)

    def test_discount_both_forms_rejected(self):
        self.assertFails(self.job, discount_cents=100,
                         discount_bps=100)

    def test_promised_in_past_rejected(self):
        self.assertFails(self.job, promised_on="2025-12-31")

    def test_installation_needs_address(self):
        self.assertFails(self.job, kind="installation")

    def test_mat_only_needs_border(self):
        self.assertFails(self.job, kind="mat_only",
                         mat_border_mm=0)

    def test_mat_none_with_border_rejected(self):
        self.assertFails(self.job, mat_type="none",
                         mat_border_mm=60)

    def test_wrong_material_category_rejected(self):
        self.assertFails(
            self.job,
            moulding_item_id=self.items["mat"]["id"])

    def test_claim_cap_frozen(self):
        # min(declared 80000, 10 x total 18646) = 80000
        job = self.job(items=self.items)
        self.assertEqual(job["claim_cap_cents"], 80000)

    def test_declared_value_frozen_on_job(self):
        customer = self.customer()
        art = self.artwork(customer["id"],
                           declared_value_cents=50000)
        job = self.job(customer, art)
        self.service.update_artwork(art["id"],
                                    declared_value_cents=999999)
        self.assertEqual(
            self.service.get_job(job["id"])[
                "declared_value_cents"], 50000)


class PipelineTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_happy_path_to_delivered(self):
        job = self.ready_job(items=self.items)
        delivered = self.service.deliver_job(job["id"])
        self.assertEqual(delivered["status"], "delivered")
        self.assertEqual(
            self.service.get_artwork(job["artwork_id"])["status"],
            "with_owner")

    def test_cannot_skip_stages(self):
        job = self.job(items=self.items)
        self.assertFails(self.service.advance_job, job["id"],
                         "cutting")

    def test_estimate_approval_via_advance_blocked(self):
        job = self.job(items=self.items)
        self.service.advance_job(job["id"], "design")
        self.assertFails(self.service.advance_job, job["id"],
                         "estimate_approved")

    def test_approve_sets_deposit_due(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        detail = self.service.job_detail(job["id"])
        self.assertEqual(detail["deposit_due_cents"], 9323)
        self.assertEqual(detail["status"], "estimate_approved")

    def test_approve_wrong_amount_rejected(self):
        job = self.job(items=self.items)
        self.assertFails(self.service.approve_estimate, job["id"],
                         approved_cents=1)

    def test_cutting_blocked_without_deposit(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.assertFails(self.service.advance_job, job["id"],
                         "cutting")

    def test_partial_deposit_still_blocked(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"], amount_cents=100)
        self.assertFails(self.service.advance_job, job["id"],
                         "cutting")

    def test_reject_estimate_cancels(self):
        job = self.job(items=self.items)
        cancelled = self.service.reject_estimate(job["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_hold_and_resume(self):
        job = self.job(items=self.items)
        self.service.advance_job(job["id"], "design")
        self.service.hold_job(job["id"], reason="waiting on mat")
        resumed = self.service.resume_job(job["id"])
        self.assertEqual(resumed["status"], "design")

    def test_cancel_before_cutting(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        cancelled = self.service.cancel_job(job["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_cancel_with_money_rejected(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.assertFails(self.service.cancel_job, job["id"])

    def test_cancel_after_cutting_rejected(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.service.advance_job(job["id"], "cutting")
        self.assertFails(self.service.cancel_job, job["id"])

    def test_deliver_with_balance_rejected(self):
        job = self.ready_job(items=self.items, pay=False)
        self.assertFails(self.service.deliver_job, job["id"])

    def test_deliver_on_account(self):
        job = self.ready_job(items=self.items, pay=False)
        delivered = self.service.deliver_job(
            job["id"], put_on_account=True)
        self.assertEqual(delivered["status"], "delivered")
        customer = self.service.get_customer(job["customer_id"])
        self.assertGreater(customer["account_balance_cents"], 0)

    def test_add_line_in_design(self):
        job = self.job(items=self.items)
        self.service.add_job_line(
            job["id"], {"service_code": "DESIGN"})
        self.assertEqual(
            self.service.job_detail(job["id"])["total_cents"],
            18646 + 6000)

    def test_add_line_after_approval_rejected(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.assertFails(self.service.add_job_line, job["id"],
                         {"service_code": "DESIGN"})

    def test_remove_line(self):
        job = self.job(
            lines=[{"service_code": "FRAME"},
                   {"service_code": "DESIGN"}])
        line_id = job["lines"][1]["id"]
        detail = self.service.remove_job_line(job["id"], line_id)
        self.assertEqual(detail["total_cents"], 12000)

    def test_remove_last_line_rejected(self):
        job = self.job()
        self.assertFails(self.service.remove_job_line, job["id"],
                         job["lines"][0]["id"])

    def test_update_design_reprices_materials(self):
        job = self.job(items=self.items)
        detail = self.service.update_job(job["id"],
                                         mat_border_mm=0,
                                         mat_type="none")
        self.assertLess(detail["materials_cents"], 6646)

    def test_update_design_after_approval_rejected(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.assertFails(self.service.update_job, job["id"],
                         mat_border_mm=80)

    def test_set_discount(self):
        job = self.job()
        detail = self.service.set_job_discount(
            job["id"], discount_bps=2500)
        self.assertEqual(detail["total_cents"], 9000)


class CuttingTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def cutting_job(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.service.advance_job(job["id"], "cutting")
        return job

    def test_cut_decrements_all_materials(self):
        job = self.cutting_job()
        records = self.service.cut_materials(job["id"])
        self.assertEqual(len(records), 4)
        stock = {i["sku"]: i["quantity"]
                 for i in self.service.list_inventory()}
        self.assertEqual(stock["MOULD-OAK-30"], 60000 - 2346)
        self.assertEqual(stock["MAT-WHITE"], 19)
        self.assertEqual(stock["GLASS-CLEAR"], 14)
        self.assertEqual(stock["BACK-FOAM"], 19)

    def test_cut_records_waste(self):
        job = self.cutting_job()
        records = self.service.cut_materials(job["id"])
        moulding = next(r for r in records
                        if r["material_kind"] == "moulding")
        self.assertEqual(moulding["waste_mm"], 226)
        self.assertEqual(moulding["pieces"], "580,580,480,480")
        mat = next(r for r in records
                   if r["material_kind"] == "mat_board")
        self.assertEqual(mat["waste_area_mm2"],
                         815 * 1200 - 520 * 420)
        self.assertEqual(mat["utilization_bps"],
                         520 * 420 * 10000 // (815 * 1200))

    def test_cut_twice_rejected(self):
        job = self.cutting_job()
        self.service.cut_materials(job["id"])
        self.assertFails(self.service.cut_materials, job["id"])

    def test_cut_idempotent_replay(self):
        job = self.cutting_job()
        first = self.service.cut_materials(
            job["id"], idempotency_key="cut-1")
        second = self.service.cut_materials(
            job["id"], idempotency_key="cut-1")
        self.assertEqual(len(first), len(second))
        stock = self.service.get_inventory_by_sku("MAT-WHITE")
        self.assertEqual(stock["quantity"], 19)

    def test_cut_outside_cutting_stage_rejected(self):
        job = self.job(items=self.items)
        self.assertFails(self.service.cut_materials, job["id"])

    def test_cut_short_stock_all_or_nothing(self):
        self.service.adjust_stock(self.items["glass"]["id"], -15)
        job = self.cutting_job()
        self.assertFails(self.service.cut_materials, job["id"])
        # Moulding must not have been cut either.
        stock = self.service.get_inventory_by_sku("MOULD-OAK-30")
        self.assertEqual(stock["quantity"], 60000)
        self.assertEqual(self.service.list_cut_records(job["id"]),
                         [])

    def test_piece_larger_than_sheet_rejected_at_design(self):
        customer = self.customer()
        art = self.artwork(customer["id"], width_mm=900,
                           height_mm=900)
        # Mat outer 1100x1100 exceeds the 815x1200 sheet both
        # ways, so the design is rejected before any estimate.
        self.assertFails(self.job, customer, art,
                         items=self.items, mat_border_mm=100)

    def test_add_hardware_to_job(self):
        # Hardware is fitted into the estimate before approval,
        # so the approved total and deposit cover it.
        job = self.job(items=self.items)
        before = self.service.job_detail(job["id"])["total_cents"]
        line = self.service.add_material_to_job(
            job["id"], self.items["hardware"]["id"], 2)
        self.assertEqual(line["line_total_cents"], 1300)
        detail = self.service.job_detail(job["id"])
        self.assertEqual(detail["total_cents"], before + 1300)
        self.assertEqual(
            self.service.get_inventory_by_sku("HW-KIT")["quantity"],
            48)

    def test_add_cut_material_via_hardware_path_rejected(self):
        job = self.cutting_job()
        self.assertFails(self.service.add_material_to_job,
                         job["id"], self.items["moulding"]["id"], 100)


class QcTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def qc_job(self):
        job = self.job(items=self.items)
        self.service.approve_estimate(job["id"])
        self.service.collect_deposit(job["id"])
        self.service.advance_job(job["id"], "cutting")
        self.service.cut_materials(job["id"])
        self.service.advance_job(job["id"], "assembly")
        self.service.advance_job(job["id"], "quality_check")
        return job

    def test_ready_blocked_without_qc(self):
        job = self.qc_job()
        self.assertFails(self.service.advance_job, job["id"],
                         "ready")

    def test_ready_after_passing_qc(self):
        job = self.qc_job()
        self.service.log_qc(job["id"], 2)
        ready = self.service.advance_job(job["id"], "ready")
        self.assertEqual(ready["status"], "ready")
        self.assertTrue(ready["ready_on"])

    def test_diagonal_over_tolerance_fails(self):
        job = self.qc_job()
        log = self.service.log_qc(job["id"], 4)
        self.assertEqual(log["passed"], 0)
        self.assertFails(self.service.advance_job, job["id"],
                         "ready")

    def test_failed_check_fails_qc(self):
        job = self.qc_job()
        log = self.service.log_qc(job["id"], 0, glass_clean=False)
        self.assertEqual(log["passed"], 0)

    def test_rework_loop_counts(self):
        job = self.qc_job()
        self.service.log_qc(job["id"], 9)
        back = self.service.advance_job(job["id"], "assembly")
        self.assertEqual(back["rework_count"], 1)
        self.service.advance_job(job["id"], "quality_check")
        self.service.log_qc(job["id"], 1)
        self.service.advance_job(job["id"], "ready")

    def test_qc_outside_stage_rejected(self):
        job = self.job(items=self.items)
        self.assertFails(self.service.log_qc, job["id"], 1)

    def test_qc_status(self):
        job = self.qc_job()
        self.service.log_qc(job["id"], 1)
        status = self.service.qc_status(job["id"])
        self.assertTrue(status["required"])
        self.assertTrue(status["latest_passed"])
        self.assertEqual(status["checks"], 1)

    def test_installation_exempt_from_qc(self):
        customer = self.customer()
        art = self.artwork(customer["id"])
        job = self.service.create_job(
            customer["id"], art["id"], "installation",
            [{"description": "Install", "unit_price_cents": 8000}],
            site_address="1 Example Street", mat_border_mm=0,
            moulding_width_mm=0, mat_type="none",
            glass_type="none")
        self.assertFalse(
            self.service.qc_status(job["id"])["required"])


class UnclaimedTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_storage_accrues_after_free_period(self):
        job = self.ready_job(items=self.items)
        self.clock.advance(days=40)  # 30 free + 10 charged
        detail = self.service.accrue_storage(job["id"])
        self.assertEqual(detail["accrued_cents"], 10 * 250)
        self.assertEqual(detail["storage_fee_cents"], 2500)

    def test_storage_accrual_idempotent(self):
        job = self.ready_job(items=self.items)
        self.clock.advance(days=40)
        self.service.accrue_storage(job["id"])
        again = self.service.accrue_storage(job["id"])
        self.assertEqual(again["accrued_cents"], 0)

    def test_no_fee_inside_free_period(self):
        job = self.ready_job(items=self.items)
        self.clock.advance(days=10)
        detail = self.service.accrue_storage(job["id"])
        self.assertEqual(detail["accrued_cents"], 0)

    def test_mark_unclaimed(self):
        job = self.ready_job(items=self.items)
        self.clock.advance(days=45)
        unclaimed = self.service.mark_unclaimed(job["id"])
        self.assertEqual(unclaimed["status"], "unclaimed")

    def test_warnings_recorded(self):
        job = self.ready_job(items=self.items)
        self.service.record_warning(job["id"], channel="email")
        self.assertEqual(
            len(self.service.list_warnings(job["id"])), 1)

    def test_disposal_blocked_early(self):
        job = self.ready_job(items=self.items)
        self.service.mark_unclaimed(job["id"])
        self.assertFails(self.service.dispose_job, job["id"])

    def test_disposal_after_notice_and_warnings(self):
        job = self.ready_job(items=self.items)
        self.service.mark_unclaimed(job["id"])
        for channel in ("phone", "email", "letter"):
            self.service.record_warning(job["id"], channel=channel)
        self.clock.advance(days=181)
        disposed = self.service.dispose_job(job["id"])
        self.assertEqual(disposed["status"], "disposed")
        self.assertEqual(
            self.service.get_artwork(job["artwork_id"])["status"],
            "disposed")

    def test_disposal_needs_minimum_warnings(self):
        job = self.ready_job(items=self.items)
        self.service.mark_unclaimed(job["id"])
        self.service.record_warning(job["id"])
        self.clock.advance(days=200)
        self.assertFails(self.service.dispose_job, job["id"])

    def test_disposal_final_warning_grace(self):
        job = self.ready_job(items=self.items)
        self.service.mark_unclaimed(job["id"])
        self.clock.advance(days=200)
        for _ in range(3):
            self.service.record_warning(job["id"])
        # Warnings recorded today: 30-day grace has not run.
        self.assertFails(self.service.dispose_job, job["id"])
        self.clock.advance(days=31)
        self.service.dispose_job(job["id"])

    def test_unclaimed_list(self):
        job = self.ready_job(items=self.items)
        self.clock.advance(days=45)
        rows = self.service.unclaimed_jobs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["days_waiting"], 45)
        self.assertEqual(rows[0]["overdue_days"], 15)
