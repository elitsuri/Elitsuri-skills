import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_customer,
                     seed_staff)
from keydesk import ConflictError, ValidationError


class JobCreationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)

    def test_ticket_numbers_sequential(self):
        j1 = make_job(self.s, self.c["id"])
        j2 = make_job(self.s, self.c["id"])
        self.assertEqual(j1["ticket_number"], "J-000001")
        self.assertEqual(j2["ticket_number"], "J-000002")

    def test_totals_and_deposit(self):
        job = make_job(self.s, self.c["id"], quantity=3)
        self.assertEqual(job["subtotal_cents"], 2700)
        self.assertEqual(job["total_cents"], 2700)
        self.assertEqual(job["deposit_due_cents"], 1350)
        self.assertEqual(job["balance_cents"], 2700)

    def test_rush_surcharges(self):
        for rush, expected in (("express", 1800 + 900),
                               ("same_day", 1800 + 1800),
                               ("emergency", 1800 + 2700)):
            job = make_job(self.s, self.c["id"], rush_level=rush)
            self.assertEqual(job["total_cents"], expected, rush)

    def test_after_hours_surcharge(self):
        job = self.s.create_job(
            self.c["id"], "callout",
            [{"service_code": "LOCKOUT-HOME"}],
            site_address="1 Main St", after_hours=True)
        # 8500 + travel 4500 + 50% of 8500 = 17250
        self.assertEqual(job["after_hours_cents"], 4250)
        self.assertEqual(job["travel_fee_cents"], 4500)
        self.assertEqual(job["total_cents"], 17250)

    def test_travel_fee_override_and_non_callout_zero(self):
        job = self.s.create_job(
            self.c["id"], "callout",
            [{"service_code": "LOCKOUT-HOME"}],
            site_address="1 Main St", travel_fee_cents=0)
        self.assertEqual(job["travel_fee_cents"], 0)
        bench = make_job(self.s, self.c["id"])
        self.assertEqual(bench["travel_fee_cents"], 0)

    def test_discount_rejected_when_over_large(self):
        with self.assertRaises(ValidationError):
            make_job(self.s, self.c["id"], discount_bps=6000)
        with self.assertRaises(ValidationError):
            make_job(self.s, self.c["id"], discount_cents=99999)
        ok = make_job(self.s, self.c["id"], discount_bps=1000)
        self.assertEqual(ok["total_cents"], 1800 - 180)

    def test_custom_line(self):
        job = self.s.create_job(self.c["id"], "lock_repair", [
            {"description": "Repair mortise lock", "quantity": 1,
             "unit_price_cents": 7500, "category": "lock_repair"}])
        self.assertEqual(job["total_cents"], 7500)

    def test_lines_required(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(self.c["id"], "key_cutting", [])

    def test_unknown_service_code(self):
        with self.assertRaises(Exception):
            self.s.create_job(self.c["id"], "key_cutting",
                              [{"service_code": "NOPE"}])

    def test_inactive_customer_blocked(self):
        c2 = seed_customer(self.s, name="Gone", phone="555-7777",
                           email="gone@example.com")
        self.s.deactivate_customer(c2["id"])
        with self.assertRaises(ConflictError):
            make_job(self.s, c2["id"])

    def test_promised_date_from_turnaround(self):
        job = self.s.create_job(
            self.c["id"], "installation",
            [{"service_code": "INSTALL", "quantity": 1}])
        self.assertEqual(job["promised_on"], "2026-03-04")
        rush = self.s.create_job(
            self.c["id"], "installation",
            [{"service_code": "INSTALL", "quantity": 1}],
            rush_level="same_day")
        self.assertEqual(rush["promised_on"], "2026-03-02")

    def test_overdue_flag(self):
        job = make_job(self.s, self.c["id"])
        self.assertFalse(job["overdue"])
        self.s.clock.advance_days(5)
        self.assertTrue(self.s.job_detail(job["id"])["overdue"])
        self.assertEqual(len(self.s.list_jobs(overdue_only=True)), 1)


class DomainGuardTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)

    def test_code_cut_needs_authorization(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "key_cutting",
                [{"service_code": "KEY-CODE"}],
                key_type="house", key_origin="code_cut")
        job = self.s.create_job(
            self.c["id"], "key_cutting",
            [{"service_code": "KEY-CODE"}], key_type="house",
            key_origin="code_cut",
            authorization_note="Deed + ID shown, ref D-114")
        self.assertEqual(job["status"], "received")

    def test_decode_needs_authorization(self):
        with self.assertRaises(ValidationError):
            make_job(self.s, self.c["id"], key_origin="decode")

    def test_automotive_needs_valid_vin(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "automotive",
                [{"service_code": "KEY-TRANSPONDER"}],
                key_type="transponder")
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "automotive",
                [{"service_code": "KEY-TRANSPONDER"}],
                vin="SHORT")
        job = self.s.create_job(
            self.c["id"], "automotive",
            [{"service_code": "KEY-TRANSPONDER"}],
            vin="1HGCM82633A004352", vehicle="Sedan",
            immobilizer_notes="PIN from dealer")
        self.assertEqual(job["vin"], "1HGCM82633A004352")

    def test_master_key_needs_system(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(self.c["id"], "master_key",
                              [{"service_code": "MASTER"}])

    def test_callout_needs_address(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(self.c["id"], "callout",
                              [{"service_code": "LOCKOUT-HOME"}])

    def test_destructive_safe_needs_authorization(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "safe",
                [{"service_code": "SAFE-OPEN"}],
                safe_opening_method="drilling")
        job = self.s.create_job(
            self.c["id"], "safe", [{"service_code": "SAFE-OPEN"}],
            safe_opening_method="drilling",
            authorization_note="Owner present, ID + invoice shown")
        self.assertEqual(job["safe_opening_method"], "drilling")

    def test_id_verified_needs_type(self):
        with self.assertRaises(ValidationError):
            self.s.create_job(
                self.c["id"], "callout",
                [{"service_code": "LOCKOUT-HOME"}],
                site_address="1 Main", id_verified=True)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)

    def test_no_skipped_stages(self):
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "ready")

    def test_full_bench_pipeline_and_qc_rework(self):
        job = make_job(self.s, self.c["id"])
        self.s.advance_job(job["id"], "assessed")
        self.s.advance_job(job["id"], "in_progress")
        self.s.advance_job(job["id"], "quality_check")
        failed = self.s.record_qc(job["id"], "fail",
                                  notes="Burr on blade")
        self.assertEqual(failed["status"], "in_progress")
        self.assertEqual(failed["rework_count"], 1)
        self.s.advance_job(job["id"], "quality_check")
        ready = self.s.record_qc(job["id"], "pass")
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["ready_on"], "2026-03-02")
        self.assertEqual(len(self.s.list_qc_records(job["id"])), 2)

    def test_qc_only_from_quality_check(self):
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ConflictError):
            self.s.record_qc(job["id"], "pass")

    def test_ready_only_via_qc(self):
        job = make_job(self.s, self.c["id"])
        self.s.advance_job(job["id"], "assessed")
        self.s.advance_job(job["id"], "in_progress")
        self.s.advance_job(job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "ready")

    def test_site_pipeline_has_scheduled(self):
        job = self.s.create_job(self.c["id"], "installation",
                                [{"service_code": "INSTALL"}],
                                site_address="9 Oak Ave")
        self.s.advance_job(job["id"], "assessed")
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "in_progress")
        self.s.advance_job(job["id"], "scheduled")
        self.s.advance_job(job["id"], "in_progress")

    def test_callout_pipeline_and_id_gate(self):
        job = self.s.create_job(
            self.c["id"], "callout",
            [{"service_code": "LOCKOUT-HOME"}],
            site_address="1 Main St",
            callout_reason="locked_out_home")
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "assessed")
        self.s.dispatch_callout(job["id"])
        self.s.arrive_callout(job["id"])
        # Entry blocked until ID verified and recorded.
        with self.assertRaises(ConflictError):
            self.s.advance_job(job["id"], "in_progress")
        self.s.verify_callout_id(job["id"], "driving_licence",
                                 id_last4="4417")
        self.s.advance_job(job["id"], "in_progress")
        self.s.advance_job(job["id"], "quality_check")
        self.s.record_qc(job["id"], "pass")
        pay_in_full(self.s, job["id"])
        done = self.s.complete_job(job["id"])
        self.assertEqual(done["status"], "completed")

    def test_verify_id_only_on_callouts(self):
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ValidationError):
            self.s.verify_callout_id(job["id"], "passport")

    def test_cancel_before_work_refund_first(self):
        job = make_job(self.s, self.c["id"])
        payment = self.s.collect_deposit(job["id"])
        with self.assertRaises(ConflictError):
            self.s.cancel_job(job["id"])
        self.s.refund_payment(payment["id"])
        cancelled = self.s.cancel_job(job["id"], reason="Changed mind")
        self.assertEqual(cancelled["status"], "cancelled")
        # Ticket number never reused.
        nxt = make_job(self.s, self.c["id"])
        self.assertNotEqual(nxt["ticket_number"],
                            job["ticket_number"])

    def test_cancel_after_work_started_blocked(self):
        job = make_job(self.s, self.c["id"])
        self.s.advance_job(job["id"], "assessed")
        self.s.advance_job(job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.s.cancel_job(job["id"])

    def test_complete_requires_ready_and_paid(self):
        job = make_job(self.s, self.c["id"])
        with self.assertRaises(ConflictError):
            self.s.complete_job(job["id"])
        advance_to_ready(self.s, job["id"])
        with self.assertRaises(ConflictError):
            self.s.complete_job(job["id"])  # unpaid
        pay_in_full(self.s, job["id"])
        self.assertEqual(self.s.complete_job(job["id"])["status"],
                         "completed")

    def test_complete_on_account_within_credit(self):
        c = seed_customer(self.s, name="Harbor", phone="555-0210",
                          email="ops@harbor.example.com",
                          credit_limit_cents=10000)
        job = make_job(self.s, c["id"])
        advance_to_ready(self.s, job["id"])
        done = self.s.complete_job(job["id"], put_on_account=True)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(
            self.s.get_customer(c["id"])["account_balance_cents"],
            1800)

    def test_complete_on_account_over_credit_blocked(self):
        job = make_job(self.s, self.c["id"])  # no credit limit
        advance_to_ready(self.s, job["id"])
        with self.assertRaises(ConflictError):
            self.s.complete_job(job["id"], put_on_account=True)

    def test_line_add_remove_before_work(self):
        job = make_job(self.s, self.c["id"])
        line = self.s.add_job_line(
            job["id"], {"service_code": "KEY-HOUSE", "quantity": 1})
        self.assertEqual(self.s.job_detail(job["id"])["total_cents"],
                         2700)
        self.s.remove_job_line(job["id"], line["id"])
        self.assertEqual(self.s.job_detail(job["id"])["total_cents"],
                         1800)
        self.s.advance_job(job["id"], "assessed")
        self.s.advance_job(job["id"], "in_progress")
        with self.assertRaises(ConflictError):
            self.s.add_job_line(job["id"],
                                {"service_code": "KEY-HOUSE"})

    def test_remove_last_line_blocked(self):
        job = make_job(self.s, self.c["id"])
        line_id = job["lines"][0]["id"]
        with self.assertRaises(ConflictError):
            self.s.remove_job_line(job["id"], line_id)

    def test_set_discount(self):
        job = make_job(self.s, self.c["id"])
        updated = self.s.set_job_discount(job["id"],
                                          discount_bps=2500)
        self.assertEqual(updated["total_cents"], 1350)
        with self.assertRaises(ValidationError):
            self.s.set_job_discount(job["id"], discount_bps=9000)


class UnclaimedTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.c = seed_customer(self.s)
        self.job = make_job(self.s, self.c["id"])
        advance_to_ready(self.s, self.job["id"])

    def test_storage_after_free_window_idempotent(self):
        self.s.clock.advance_days(14)  # last free day
        detail = self.s.accrue_storage(self.job["id"])
        self.assertEqual(detail["storage_fee_added_cents"], 0)
        self.s.clock.advance_days(10)  # 10 billable days x 150
        detail = self.s.accrue_storage(self.job["id"])
        self.assertEqual(detail["storage_fee_added_cents"], 1500)
        self.assertEqual(detail["status"], "unclaimed")
        again = self.s.accrue_storage(self.job["id"])
        self.assertEqual(again["storage_fee_added_cents"], 0)
        self.assertEqual(again["total_cents"], 1800 + 1500)

    def test_storage_never_future(self):
        with self.assertRaises(ValidationError):
            self.s.accrue_storage(self.job["id"], as_of="2027-01-01")

    def test_warnings_and_disposal_policy(self):
        self.s.clock.advance_days(20)
        self.s.accrue_storage(self.job["id"])
        with self.assertRaises(ConflictError):
            self.s.dispose_job(self.job["id"])  # too early
        # Warnings must be spaced on distinct days after the
        # free-storage window (review M8).
        for channel in ("phone", "sms", "letter"):
            self.s.record_warning(self.job["id"], channel=channel)
            self.s.clock.advance_days(7)
        self.s.clock.advance_days(59)  # 100 days after ready
        self.s.accrue_storage(self.job["id"])
        pay_in_full(self.s, self.job["id"])  # settle before disposal
        disposed = self.s.dispose_job(self.job["id"])
        self.assertEqual(disposed["status"], "disposed")

    def test_disposal_needs_minimum_warnings(self):
        self.s.clock.advance_days(100)
        self.s.accrue_storage(self.job["id"])
        self.s.record_warning(self.job["id"], channel="phone")
        with self.assertRaises(ConflictError):
            self.s.dispose_job(self.job["id"])

    def test_unclaimed_still_completable(self):
        self.s.clock.advance_days(20)
        self.s.accrue_storage(self.job["id"])
        pay_in_full(self.s, self.job["id"])
        done = self.s.complete_job(self.job["id"])
        self.assertEqual(done["status"], "completed")


class CodeRecordTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.master, self.smith, self.counter = seed_staff(self.s)
        self.c = seed_customer(self.s)
        self.job = self.s.create_job(
            self.c["id"], "key_cutting",
            [{"service_code": "KEY-CODE"}], key_type="house",
            key_origin="code_cut",
            authorization_note="Deed shown")

    def test_code_masked_in_list(self):
        record = self.s.add_code_record(
            self.job["id"], "KW-114", "34251", key_type="house")
        self.assertEqual(record["code_value"], "********")
        listed = self.s.list_code_records(self.job["id"])
        self.assertEqual(listed[0]["code_value"], "********")

    def test_reveal_requires_master_or_manager(self):
        record = self.s.add_code_record(self.job["id"], "KW-114",
                                        "34251")
        with self.assertRaises(ConflictError):
            self.s.reveal_code_record(record["id"],
                                      self.smith["id"])
        with self.assertRaises(ConflictError):
            self.s.reveal_code_record(record["id"],
                                      self.counter["id"])
        revealed = self.s.reveal_code_record(record["id"],
                                             self.master["id"])
        self.assertEqual(revealed["code_value"], "34251")
        log = self.s.list_code_access_log(record["id"])
        # Blocked attempts are logged too (review minor).
        self.assertEqual([e["action"] for e in log],
                         ["reveal_blocked", "reveal_blocked",
                          "reveal"])
        self.assertEqual(log[-1]["staff_id"], self.master["id"])

    def test_unrestricted_code_visible(self):
        record = self.s.add_code_record(
            self.job["id"], "PAD-9", "1234", restricted=False)
        # List/add output is masked even when unrestricted; the
        # logged reveal route shows it (review minor).
        self.assertEqual(record["code_value"], "********")
        revealed = self.s.reveal_code_record(record["id"],
                                             self.counter["id"])
        self.assertEqual(revealed["code_value"], "1234")


if __name__ == "__main__":
    unittest.main()
