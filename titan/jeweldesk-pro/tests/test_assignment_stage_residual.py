"""Regression tests for verifier residual R1: an assignment
could be assigned, started and finished entirely in a later
stage (ready, or started+finished in collected/unclaimed),
earning piece pay for work that never happened at the bench.

Fixed behaviour: start_assignment is allowed only in
bench_work or quality_check (or on_hold held from one of
those). Finishing an assignment that was started at the bench
stays allowed in ready/collected/unclaimed as late recording.
Assigning in a later stage is harmless because the assignment
can never be started there."""
import unittest

from helpers import (advance_to_bench, advance_to_ready, make_job,
                     make_service, pay_in_full, seed_catalog,
                     seed_customer, seed_piece, seed_staff)
from jeweldesk.errors import ConflictError


class Base(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        # PRONG job: total 18,000 cents; master piece rate
        # 2000 bps, so a finished stage pays 3,600.
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"], code="PRONG",
                            kind="prong_retipping")
        self.master, self.tech, self.counter = seed_staff(
            self.svc)

    def piece_pay(self):
        payroll = self.svc.payroll(self.master["id"])
        return payroll["by_currency"].get(
            "USD", {}).get("piece_cents", 0)

    def assign(self, stage="soldering"):
        return self.svc.assign_job(
            self.job["id"], self.master["id"], stage=stage)

    def to_unclaimed(self):
        # Ready, then past the 30-day free-storage period.
        advance_to_ready(self.svc, self.job["id"])
        self.svc.clock.advance_days(31)
        self.svc.advance_job(self.job["id"], "unclaimed")
        self.assertEqual(
            self.svc.get_job(self.job["id"])["status"],
            "unclaimed")


class StartBlockedInLaterStagesTests(Base):
    def test_assign_start_finish_entirely_in_ready_blocked(self):
        advance_to_ready(self.svc, self.job["id"])
        # Assigning in ready is allowed, but it can never
        # be started (or so finished) there.
        assignment = self.assign()
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"])
        rows = self.svc.list_assignments(job_id=self.job["id"])
        self.assertEqual(rows[0]["status"], "assigned")
        self.assertEqual(rows[0]["piece_cents"], 0)
        self.assertEqual(self.piece_pay(), 0)

    def test_start_in_collected_blocked(self):
        advance_to_bench(self.svc, self.job["id"])
        assignment = self.assign()  # assigned, never started
        advance_to_ready(self.svc, self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        self.svc.collect_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(assignment["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"])
        # Assigning on a collected job stays refused outright.
        with self.assertRaises(ConflictError):
            self.assign(stage="polishing")
        self.assertEqual(self.piece_pay(), 0)

    def test_start_in_unclaimed_blocked(self):
        advance_to_bench(self.svc, self.job["id"])
        bench_assigned = self.assign()  # never started
        self.to_unclaimed()
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(bench_assigned["id"])
        # A fresh assignment created in unclaimed likewise
        # can never be started there.
        late = self.assign(stage="polishing")
        with self.assertRaises(ConflictError):
            self.svc.start_assignment(late["id"])
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(late["id"])
        self.assertEqual(self.piece_pay(), 0)


class StartAllowedAtBenchTests(Base):
    def test_start_in_quality_check_allowed(self):
        advance_to_bench(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        assignment = self.assign()
        started = self.svc.start_assignment(assignment["id"])
        self.assertEqual(started["status"], "in_progress")
        done = self.svc.finish_assignment(assignment["id"])
        self.assertEqual(done["piece_cents"], 3600)

    def test_start_on_hold_from_bench_work_allowed(self):
        advance_to_bench(self.svc, self.job["id"])
        assignment = self.assign()
        self.svc.hold_job(self.job["id"])
        started = self.svc.start_assignment(assignment["id"])
        self.assertEqual(started["status"], "in_progress")

    def test_start_on_hold_from_quality_check_allowed(self):
        advance_to_bench(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        assignment = self.assign()
        self.svc.hold_job(self.job["id"])
        started = self.svc.start_assignment(assignment["id"])
        self.assertEqual(started["status"], "in_progress")


class LateFinishAllowedTests(Base):
    def test_started_in_bench_finished_in_ready(self):
        advance_to_bench(self.svc, self.job["id"])
        assignment = self.assign()
        self.svc.start_assignment(assignment["id"])
        advance_to_ready(self.svc, self.job["id"])
        done = self.svc.finish_assignment(assignment["id"])
        self.assertEqual(done["piece_cents"], 3600)
        self.assertEqual(self.piece_pay(), 3600)

    def test_started_in_quality_check_finished_in_collected(self):
        advance_to_bench(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        assignment = self.assign()
        self.svc.start_assignment(assignment["id"])
        self.svc.log_qc(self.job["id"], 10, 95, 0,
                        sizing_ok=True)
        self.svc.advance_job(self.job["id"], "ready")
        pay_in_full(self.svc, self.job["id"])
        self.svc.collect_job(self.job["id"])
        done = self.svc.finish_assignment(assignment["id"])
        self.assertEqual(done["piece_cents"], 3600)
        self.assertEqual(self.piece_pay(), 3600)

    def test_started_in_bench_finished_in_unclaimed(self):
        advance_to_bench(self.svc, self.job["id"])
        assignment = self.assign()
        self.svc.start_assignment(assignment["id"])
        self.to_unclaimed()
        done = self.svc.finish_assignment(assignment["id"])
        self.assertEqual(done["piece_cents"], 3600)
        self.assertEqual(self.piece_pay(), 3600)


if __name__ == "__main__":
    unittest.main()
