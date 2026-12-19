"""Tests for shiftdesk.services (scheduling engine) and shiftdesk.io_csv.

Run from the project root:
    PYTHONPATH=src:tests python3 -m unittest test_services_csv -v

All people and figures are fictional.  2026-12-21 is a Monday; most
tests schedule inside the week of 2026-12-21 .. 2026-12-27.
"""

from __future__ import annotations

import unittest
from datetime import date

from shiftdesk.domain import Availability, Employee, Shift, ShiftTemplate
from shiftdesk.errors import ConflictError, NotFoundError, ValidationError
from shiftdesk.io_csv import (
    export_employees,
    export_templates,
    import_employees,
    import_templates,
)
from shiftdesk.services import Scheduler, seed_demo
from shiftdesk.store import Store

MONDAY = "2026-12-21"
TUESDAY = "2026-12-22"
WEDNESDAY = "2026-12-23"
SUNDAY = "2026-12-27"
NEXT_MONDAY = "2026-12-28"


class SchedulerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = Store(":memory:")
        self.scheduler = Scheduler(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def make_employee(
        self,
        name="Demo Worker",
        role="cashier",
        skills=("pos",),
        rate=5000,
        cap=2400,
        active=True,
        weekdays=range(7),
        window=(0, 1440),
    ) -> Employee:
        employee = self.store.add_employee(
            Employee(
                id=None,
                name=name,
                role=role,
                skills=tuple(skills),
                hourly_rate_cents=rate,
                max_weekly_minutes=cap,
                active=active,
            )
        )
        if weekdays is not None:
            self.store.set_availability(
                employee.id,
                [
                    Availability(employee.id, weekday, window[0], window[1])
                    for weekday in weekdays
                ],
            )
        return employee

    def make_shift(
        self,
        day=MONDAY,
        role="cashier",
        start=9 * 60,
        end=13 * 60,
        headcount=1,
        skill=None,
        status="open",
    ) -> Shift:
        return self.store.add_shift(
            Shift(
                id=None,
                date=day,
                template_id=None,
                role=role,
                start_min=start,
                end_min=end,
                headcount=headcount,
                required_skill=skill,
                status=status,
            )
        )

    def make_template(self, weekday=0, name="Morning", **kwargs) -> ShiftTemplate:
        fields = dict(
            id=None,
            name=name,
            role="cashier",
            weekday=weekday,
            start_min=9 * 60,
            end_min=13 * 60,
            headcount=1,
            required_skill="pos",
        )
        fields.update(kwargs)
        return self.store.add_template(ShiftTemplate(**fields))


class TestGenerateShifts(SchedulerTestCase):
    def test_generates_matching_weekdays_only(self):
        self.make_template(weekday=0, name="Monday shift")
        self.make_template(weekday=2, name="Wednesday shift")
        result = self.scheduler.generate_shifts(MONDAY, SUNDAY)
        self.assertEqual(result, {"created": 2, "skipped_existing": 0})
        dates = [s.date for s in self.store.list_shifts()]
        self.assertEqual(dates, [MONDAY, WEDNESDAY])

    def test_generation_is_idempotent(self):
        self.make_template(weekday=0)
        self.make_template(weekday=2, name="Wednesday shift")
        first = self.scheduler.generate_shifts(MONDAY, "2027-01-03")
        second = self.scheduler.generate_shifts(MONDAY, "2027-01-03")
        self.assertEqual(first["created"], 4)  # two Mondays + two Wednesdays
        self.assertEqual(second, {"created": 0, "skipped_existing": 4})
        self.assertEqual(len(self.store.list_shifts()), 4)

    def test_generated_shift_copies_template_fields(self):
        template = self.make_template(weekday=1, headcount=3)
        self.scheduler.generate_shifts(MONDAY, SUNDAY)
        (shift,) = self.store.list_shifts()
        self.assertEqual(shift.template_id, template.id)
        self.assertEqual(shift.date, TUESDAY)
        self.assertEqual(shift.headcount, 3)
        self.assertEqual(shift.required_skill, "pos")
        self.assertEqual(shift.status, "open")

    def test_range_validation(self):
        with self.assertRaises(ValidationError):
            self.scheduler.generate_shifts(SUNDAY, MONDAY)
        with self.assertRaises(ValidationError):
            self.scheduler.generate_shifts("2026-01-01", "2027-01-02")  # 367 days
        with self.assertRaises(ValidationError):
            self.scheduler.generate_shifts("21/12/2026", SUNDAY)
        # Exactly 366 days is allowed (2028 is a leap year).
        result = self.scheduler.generate_shifts("2028-01-01", "2028-12-31")
        self.assertEqual(result["created"], 0)


class TestEligibility(SchedulerTestCase):
    def test_eligible_employee(self):
        employee = self.make_employee()
        shift = self.make_shift(skill="pos")
        self.assertEqual(self.scheduler.eligibility(employee, shift), (True, "ok"))

    def test_inactive_employee(self):
        employee = self.make_employee(active=False)
        ok, reason = self.scheduler.eligibility(employee, self.make_shift())
        self.assertFalse(ok)
        self.assertIn("inactive", reason)

    def test_role_mismatch(self):
        employee = self.make_employee(role="cook")
        ok, reason = self.scheduler.eligibility(employee, self.make_shift())
        self.assertFalse(ok)
        self.assertIn("role mismatch", reason)

    def test_missing_skill(self):
        employee = self.make_employee(skills=("pos",))
        ok, reason = self.scheduler.eligibility(
            employee, self.make_shift(skill="returns")
        )
        self.assertFalse(ok)
        self.assertIn("missing required skill: returns", reason)

    def test_availability_window_must_cover_shift(self):
        employee = self.make_employee(weekdays=[0], window=(9 * 60, 12 * 60))
        ok, reason = self.scheduler.eligibility(employee, self.make_shift())
        self.assertFalse(ok)
        self.assertIn("not available on Monday", reason)
        # Wrong weekday entirely.
        ok, reason = self.scheduler.eligibility(
            employee, self.make_shift(day=TUESDAY, start=9 * 60, end=12 * 60)
        )
        self.assertFalse(ok)
        self.assertIn("not available on Tuesday", reason)

    def test_no_availability_means_unavailable(self):
        employee = self.make_employee(weekdays=None)
        ok, reason = self.scheduler.eligibility(employee, self.make_shift())
        self.assertFalse(ok)
        self.assertIn("not available", reason)

    def test_approved_time_off_blocks_but_pending_does_not(self):
        employee = self.make_employee()
        shift = self.make_shift()
        request = self.scheduler.request_time_off(employee.id, MONDAY, TUESDAY)
        ok, _ = self.scheduler.eligibility(employee, shift)
        self.assertTrue(ok)
        self.scheduler.approve_time_off(request.id)
        ok, reason = self.scheduler.eligibility(employee, shift)
        self.assertFalse(ok)
        self.assertIn("approved time off", reason)

    def test_overlapping_shift_blocks_back_to_back_allowed(self):
        employee = self.make_employee()
        first = self.make_shift(start=9 * 60, end=13 * 60)
        self.scheduler.assign(first.id, employee.id)
        ok, reason = self.scheduler.eligibility(
            employee, self.make_shift(start=12 * 60, end=16 * 60)
        )
        self.assertFalse(ok)
        self.assertIn("overlapping shift", reason)
        ok, _ = self.scheduler.eligibility(
            employee, self.make_shift(start=13 * 60, end=17 * 60)
        )
        self.assertTrue(ok)

    def test_already_assigned(self):
        employee = self.make_employee()
        shift = self.make_shift()
        self.scheduler.assign(shift.id, employee.id)
        ok, reason = self.scheduler.eligibility(employee, shift)
        self.assertFalse(ok)
        self.assertIn("already assigned", reason)

    def test_weekly_cap(self):
        employee = self.make_employee(cap=300)
        first = self.make_shift(start=9 * 60, end=13 * 60)  # 240 minutes
        self.scheduler.assign(first.id, employee.id)
        ok, reason = self.scheduler.eligibility(
            employee, self.make_shift(day=TUESDAY, start=9 * 60, end=11 * 60)
        )
        self.assertFalse(ok)
        self.assertIn("weekly cap exceeded", reason)
        # Exactly reaching the cap is allowed.
        ok, _ = self.scheduler.eligibility(
            employee, self.make_shift(day=TUESDAY, start=9 * 60, end=10 * 60)
        )
        self.assertTrue(ok)
        # A different week is unaffected.
        ok, _ = self.scheduler.eligibility(
            employee, self.make_shift(day=NEXT_MONDAY, start=9 * 60, end=13 * 60)
        )
        self.assertTrue(ok)

    def test_zero_cap_means_unlimited(self):
        employee = self.make_employee(cap=0)
        ok, _ = self.scheduler.eligibility(employee, self.make_shift())
        self.assertTrue(ok)


class TestAssign(SchedulerTestCase):
    def test_assign_and_confirm(self):
        employee = self.make_employee()
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, employee.id)
        self.assertEqual(assignment.status, "assigned")
        confirmed = self.scheduler.confirm_assignment(assignment.id)
        self.assertEqual(confirmed.status, "confirmed")
        # Confirming again is idempotent.
        self.assertEqual(
            self.scheduler.confirm_assignment(assignment.id).status, "confirmed"
        )

    def test_headcount_never_exceeded(self):
        first = self.make_employee(name="Demo One")
        second = self.make_employee(name="Demo Two")
        shift = self.make_shift(headcount=1)
        self.scheduler.assign(shift.id, first.id)
        with self.assertRaises(ConflictError) as caught:
            self.scheduler.assign(shift.id, second.id)
        self.assertIn("full", str(caught.exception))
        # Even force cannot exceed headcount.
        with self.assertRaises(ConflictError):
            self.scheduler.assign(shift.id, second.id, force=True)

    def test_ineligible_assign_reports_reason(self):
        employee = self.make_employee(skills=())
        shift = self.make_shift(skill="pos")
        with self.assertRaises(ConflictError) as caught:
            self.scheduler.assign(shift.id, employee.id)
        self.assertIn("missing required skill", str(caught.exception))

    def test_force_bypasses_eligibility(self):
        employee = self.make_employee(role="cook", weekdays=None)
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, employee.id, force=True)
        self.assertEqual(assignment.employee_id, employee.id)

    def test_duplicate_assignment_rejected(self):
        employee = self.make_employee()
        shift = self.make_shift(headcount=2)
        self.scheduler.assign(shift.id, employee.id)
        with self.assertRaises(ConflictError):
            self.scheduler.assign(shift.id, employee.id)

    def test_cancelled_shift_rejected(self):
        employee = self.make_employee()
        shift = self.make_shift(status="cancelled")
        with self.assertRaises(ConflictError):
            self.scheduler.assign(shift.id, employee.id, force=True)

    def test_unknown_ids(self):
        employee = self.make_employee()
        shift = self.make_shift()
        with self.assertRaises(NotFoundError):
            self.scheduler.assign(9999, employee.id)
        with self.assertRaises(NotFoundError):
            self.scheduler.assign(shift.id, 9999)
        with self.assertRaises(ValidationError):
            self.scheduler.assign(shift.id, -1)

    def test_decline_frees_slot_and_allows_reassign(self):
        first = self.make_employee(name="Demo One")
        second = self.make_employee(name="Demo Two")
        shift = self.make_shift(headcount=1)
        assignment = self.scheduler.assign(shift.id, first.id)
        declined = self.scheduler.decline_assignment(assignment.id)
        self.assertEqual(declined.status, "declined")
        replacement = self.scheduler.assign(shift.id, second.id)
        self.assertEqual(replacement.employee_id, second.id)
        with self.assertRaises(ConflictError):
            self.scheduler.confirm_assignment(assignment.id)

    def test_unassign(self):
        employee = self.make_employee()
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, employee.id)
        result = self.scheduler.unassign(assignment.id)
        self.assertTrue(result["deleted"])
        self.assertEqual(self.store.list_assignments(shift.id), [])
        with self.assertRaises(NotFoundError):
            self.scheduler.unassign(assignment.id)


class TestAutoAssign(SchedulerTestCase):
    def test_fairness_fewest_weekly_minutes_first(self):
        cheap = self.make_employee(name="Demo Cheap", rate=4000)
        pricey = self.make_employee(name="Demo Pricey", rate=6000)
        monday = self.make_shift(day=MONDAY)
        tuesday = self.make_shift(day=TUESDAY)
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(result["assigned"], 2)
        by_shift = {a["shift_id"]: a["employee_id"] for a in result["assignments"]}
        # Both idle on Monday: cheaper employee wins.
        self.assertEqual(by_shift[monday.id], cheap.id)
        # Tuesday: pricey has fewer weekly minutes, so fairness wins.
        self.assertEqual(by_shift[tuesday.id], pricey.id)

    def test_deterministic_tie_break_by_employee_id(self):
        first = self.make_employee(name="Demo One", rate=5000)
        self.make_employee(name="Demo Two", rate=5000)
        self.make_shift()
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(result["assignments"][0]["employee_id"], first.id)

    def test_headcount_and_cap_respected(self):
        self.make_employee(name="Demo One", cap=240)
        self.make_employee(name="Demo Two", cap=240)
        self.make_employee(name="Demo Three", cap=240)
        self.make_shift(day=MONDAY, headcount=2)  # 240 minutes each
        self.make_shift(day=TUESDAY, headcount=2)
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        # Monday fills 2, Tuesday only the remaining uncapped employee.
        self.assertEqual(result["assigned"], 3)
        self.assertEqual(len(result["unfilled"]), 1)
        self.assertEqual(result["unfilled"][0]["missing"], 1)
        self.assertTrue(
            any("weekly cap" in r for r in result["unfilled"][0]["reasons"])
        )

    def test_unfilled_reasons_for_missing_skill(self):
        self.make_employee(skills=("pos",))
        self.make_employee(name="Demo Cook", role="cook", skills=("grill",))
        shift = self.make_shift(skill="returns")
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(result["assigned"], 0)
        (unfilled,) = result["unfilled"]
        self.assertEqual(unfilled["shift_id"], shift.id)
        self.assertEqual(unfilled["missing"], 1)
        self.assertTrue(any("missing required skill" in r for r in unfilled["reasons"]))
        self.assertTrue(any("role mismatch" in r for r in unfilled["reasons"]))

    def test_scarcest_shift_gets_first_pick(self):
        # Common shift created first; the scarce-skill shift starts at
        # the same time and must claim the only "returns" employee.
        common = self.make_shift(skill="pos")
        scarce = self.make_shift(skill="returns")
        versatile = self.make_employee(
            name="Demo Versatile", skills=("pos", "returns"), rate=4000
        )
        plain = self.make_employee(name="Demo Plain", skills=("pos",), rate=6000)
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(result["assigned"], 2)
        by_shift = {a["shift_id"]: a["employee_id"] for a in result["assignments"]}
        self.assertEqual(by_shift[scarce.id], versatile.id)
        self.assertEqual(by_shift[common.id], plain.id)

    def test_cancelled_shifts_ignored_and_existing_kept(self):
        employee = self.make_employee()
        cancelled = self.make_shift(day=TUESDAY, status="cancelled")
        filled = self.make_shift(day=MONDAY)
        self.scheduler.assign(filled.id, employee.id)
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(result["assigned"], 0)
        self.assertEqual(result["unfilled"], [])
        self.assertEqual(self.store.list_assignments(cancelled.id), [])

    def test_auto_assign_is_repeatable_without_duplicates(self):
        self.make_employee()
        self.make_shift(headcount=2)
        first = self.scheduler.auto_assign(MONDAY, SUNDAY)
        second = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(first["assigned"], 1)
        self.assertEqual(second["assigned"], 0)
        self.assertEqual(second["unfilled"][0]["missing"], 1)


class TestSwaps(SchedulerTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.make_employee(name="Demo Owner")
        self.target = self.make_employee(name="Demo Target")
        self.shift = self.make_shift()
        self.assignment = self.scheduler.assign(self.shift.id, self.owner.id)

    def test_swap_lifecycle(self):
        swap = self.scheduler.request_swap(self.assignment.id, self.target.id)
        self.assertEqual(swap.status, "pending")
        self.assertEqual(swap.from_employee_id, self.owner.id)
        moved = self.scheduler.approve_swap(swap.id)
        self.assertEqual(moved.employee_id, self.target.id)
        self.assertEqual(moved.shift_id, self.shift.id)
        self.assertEqual(self.store.get_swap(swap.id).status, "approved")
        # The old assignment is kept as declined for the audit trail.
        self.assertEqual(
            self.store.get_assignment(self.assignment.id).status, "declined"
        )
        active = [
            a
            for a in self.store.list_assignments(self.shift.id)
            if a.status in ("assigned", "confirmed")
        ]
        self.assertEqual([a.employee_id for a in active], [self.target.id])
        with self.assertRaises(ConflictError):
            self.scheduler.approve_swap(swap.id)

    def test_swap_preserves_confirmed_status(self):
        self.scheduler.confirm_assignment(self.assignment.id)
        swap = self.scheduler.request_swap(self.assignment.id, self.target.id)
        moved = self.scheduler.approve_swap(swap.id)
        self.assertEqual(moved.status, "confirmed")

    def test_duplicate_pending_swap_rejected(self):
        self.scheduler.request_swap(self.assignment.id, self.target.id)
        with self.assertRaises(ConflictError):
            self.scheduler.request_swap(self.assignment.id)

    def test_swap_to_self_rejected(self):
        with self.assertRaises(ValidationError):
            self.scheduler.request_swap(self.assignment.id, self.owner.id)

    def test_ineligible_target_blocks_approval_swap_stays_pending(self):
        unskilled = self.make_employee(name="Demo Unskilled", skills=())
        skilled_shift = self.make_shift(day=TUESDAY, skill="pos")
        assignment = self.scheduler.assign(skilled_shift.id, self.owner.id)
        swap = self.scheduler.request_swap(assignment.id, unskilled.id)
        with self.assertRaises(ConflictError) as caught:
            self.scheduler.approve_swap(swap.id)
        self.assertIn("missing required skill", str(caught.exception))
        self.assertEqual(self.store.get_swap(swap.id).status, "pending")
        rejected = self.scheduler.reject_swap(swap.id)
        self.assertEqual(rejected.status, "rejected")

    def test_open_swap_picks_eligible_employee(self):
        swap = self.scheduler.request_swap(self.assignment.id)
        moved = self.scheduler.approve_swap(swap.id)
        self.assertEqual(moved.employee_id, self.target.id)

    def test_open_swap_without_candidates_fails(self):
        # Remove the only other employee from eligibility.
        self.store.set_employee_active(self.target.id, False)
        swap = self.scheduler.request_swap(self.assignment.id)
        with self.assertRaises(ConflictError):
            self.scheduler.approve_swap(swap.id)
        self.assertEqual(self.store.get_swap(swap.id).status, "pending")
        cancelled = self.scheduler.cancel_swap(swap.id)
        self.assertEqual(cancelled.status, "cancelled")
        with self.assertRaises(ConflictError):
            self.scheduler.reject_swap(swap.id)

    def test_declined_assignment_cannot_be_swapped(self):
        self.scheduler.decline_assignment(self.assignment.id)
        with self.assertRaises(ConflictError):
            self.scheduler.request_swap(self.assignment.id, self.target.id)


class TestTimeOff(SchedulerTestCase):
    def test_approve_reports_conflicting_assignments(self):
        employee = self.make_employee()
        inside = self.make_shift(day=TUESDAY)
        outside = self.make_shift(day=NEXT_MONDAY)
        inside_assignment = self.scheduler.assign(inside.id, employee.id)
        self.scheduler.assign(outside.id, employee.id)
        request = self.scheduler.request_time_off(
            employee.id, MONDAY, WEDNESDAY, "Demo trip"
        )
        result = self.scheduler.approve_time_off(request.id)
        self.assertEqual(result["time_off"].status, "approved")
        self.assertEqual(result["conflicting_assignments"], [inside_assignment.id])
        with self.assertRaises(ConflictError):
            self.scheduler.approve_time_off(request.id)

    def test_reject_time_off(self):
        employee = self.make_employee()
        request = self.scheduler.request_time_off(employee.id, MONDAY, TUESDAY)
        rejected = self.scheduler.reject_time_off(request.id)
        self.assertEqual(rejected.status, "rejected")
        with self.assertRaises(ConflictError):
            self.scheduler.reject_time_off(request.id)

    def test_request_validation(self):
        employee = self.make_employee()
        with self.assertRaises(ValidationError):
            self.scheduler.request_time_off(employee.id, TUESDAY, MONDAY)
        with self.assertRaises(NotFoundError):
            self.scheduler.request_time_off(9999, MONDAY, TUESDAY)


class TestLaborCost(SchedulerTestCase):
    def assign_hours(self, employee, day, start_hour, hours):
        shift = self.make_shift(
            day=day, start=start_hour * 60, end=(start_hour + hours) * 60
        )
        return self.scheduler.assign(shift.id, employee.id, force=True)

    def test_overtime_exact_cents(self):
        # $60.00/hour = 100 cents/minute. 44 hours in one week:
        # 2400 regular minutes * 100 + 240 overtime * 150 = 276000.
        employee = self.make_employee(rate=6000, cap=0)
        for day in (MONDAY, TUESDAY, WEDNESDAY, "2026-12-24", "2026-12-25"):
            self.assign_hours(employee, day, 9, 8)
        self.assign_hours(employee, "2026-12-26", 9, 4)
        report = self.scheduler.labor_cost(MONDAY, SUNDAY)
        row = report["employees"][employee.id]
        self.assertEqual(row["minutes"], 44 * 60)
        self.assertEqual(row["regular_minutes"], 2400)
        self.assertEqual(row["overtime_minutes"], 240)
        self.assertEqual(row["cost_cents"], 276_000)
        self.assertEqual(report["totals"]["cost_cents"], 276_000)

    def test_overtime_resets_each_week(self):
        employee = self.make_employee(rate=6000, cap=0)
        for day in (MONDAY, TUESDAY, WEDNESDAY, "2026-12-24", "2026-12-25"):
            self.assign_hours(employee, day, 9, 8)  # exactly 40h, no overtime
        self.assign_hours(employee, NEXT_MONDAY, 9, 8)
        report = self.scheduler.labor_cost(MONDAY, "2027-01-03")
        row = report["employees"][employee.id]
        self.assertEqual(row["overtime_minutes"], 0)
        self.assertEqual(row["cost_cents"], 48 * 60 * 100)

    def test_rounding_half_up_once_per_employee_week(self):
        # 30 cents/hour = 0.5 cents/minute. Two 1-minute shifts in the
        # same week cost exactly 1 cent (not 1 + 1 after per-shift
        # rounding); a single 1-minute shift rounds half up to 1 cent.
        employee = self.make_employee(rate=30, cap=0)
        for day in (MONDAY, TUESDAY):
            shift = self.make_shift(day=day, start=9 * 60, end=9 * 60 + 1)
            self.scheduler.assign(shift.id, employee.id, force=True)
        report = self.scheduler.labor_cost(MONDAY, SUNDAY)
        self.assertEqual(report["employees"][employee.id]["cost_cents"], 1)

        other = self.make_employee(name="Demo Other", rate=30, cap=0)
        shift = self.make_shift(day=MONDAY, start=10 * 60, end=10 * 60 + 1)
        self.scheduler.assign(shift.id, other.id, force=True)
        report = self.scheduler.labor_cost(MONDAY, SUNDAY)
        self.assertEqual(report["employees"][other.id]["cost_cents"], 1)

    def test_declined_and_cancelled_excluded(self):
        employee = self.make_employee(rate=6000, cap=0)
        kept = self.assign_hours(employee, MONDAY, 9, 4)
        declined = self.assign_hours(employee, TUESDAY, 9, 4)
        self.scheduler.decline_assignment(declined.id)
        cancelled_shift = self.make_shift(
            day=WEDNESDAY, start=9 * 60, end=13 * 60, status="cancelled"
        )
        self.store.add_assignment(cancelled_shift.id, employee.id)
        self.scheduler.confirm_assignment(kept.id)
        report = self.scheduler.labor_cost(MONDAY, SUNDAY)
        row = report["employees"][employee.id]
        self.assertEqual(row["minutes"], 240)
        self.assertEqual(row["cost_cents"], 24_000)

    def test_empty_range(self):
        report = self.scheduler.labor_cost(MONDAY, SUNDAY)
        self.assertEqual(report["employees"], {})
        self.assertEqual(report["totals"]["cost_cents"], 0)


class TestCoverageAndHours(SchedulerTestCase):
    def test_coverage_summary(self):
        employee = self.make_employee()
        full = self.make_shift(day=MONDAY, headcount=1)
        partial = self.make_shift(day=TUESDAY, headcount=2)
        self.make_shift(day=WEDNESDAY, status="cancelled")
        self.scheduler.assign(full.id, employee.id)
        self.scheduler.assign(partial.id, employee.id)
        report = self.scheduler.coverage(MONDAY, SUNDAY)
        self.assertEqual(len(report["shifts"]), 3)
        self.assertEqual(
            report["summary"],
            {
                "shifts": 2,
                "cancelled_shifts": 1,
                "needed": 3,
                "assigned": 2,
                "missing": 1,
                "fully_covered": 1,
            },
        )
        partial_row = next(r for r in report["shifts"] if r["shift_id"] == partial.id)
        self.assertEqual(partial_row["missing"], 1)
        self.assertEqual(partial_row["date"], TUESDAY)

    def test_employee_hours(self):
        employee = self.make_employee()
        monday = self.make_shift(day=MONDAY)
        tuesday = self.make_shift(day=TUESDAY, start=9 * 60, end=11 * 60)
        self.scheduler.assign(monday.id, employee.id)
        declined = self.scheduler.assign(tuesday.id, employee.id)
        self.scheduler.decline_assignment(declined.id)
        report = self.scheduler.employee_hours(employee.id, MONDAY, SUNDAY)
        self.assertEqual(report["minutes"], 240)
        self.assertEqual(report["shift_count"], 1)
        self.assertEqual(report["shifts"][0]["shift_id"], monday.id)
        with self.assertRaises(NotFoundError):
            self.scheduler.employee_hours(9999, MONDAY, SUNDAY)


class TestCsv(SchedulerTestCase):
    def test_employee_round_trip(self):
        self.make_employee(
            name="Demo Maya", skills=("pos", "returns"), rate=4200, cap=1800
        )
        self.make_employee(name="Demo Inactive", skills=(), active=False)
        text = export_employees(self.store)
        fresh = Store(":memory:")
        try:
            result = import_employees(fresh, text)
            self.assertEqual(result["imported"], 2)
            self.assertEqual(result["errors"], [])
            imported = {e.name: e for e in fresh.list_employees()}
            self.assertEqual(imported["Demo Maya"].skills, ("pos", "returns"))
            self.assertEqual(imported["Demo Maya"].hourly_rate_cents, 4200)
            self.assertEqual(imported["Demo Maya"].max_weekly_minutes, 1800)
            self.assertFalse(imported["Demo Inactive"].active)
        finally:
            fresh.close()

    def test_template_round_trip(self):
        self.make_template(weekday=0, name="Morning register")
        self.make_template(
            weekday=5, name="Weekend", required_skill=None, headcount=2
        )
        text = export_templates(self.store)
        fresh = Store(":memory:")
        try:
            result = import_templates(fresh, text)
            self.assertEqual(result["imported"], 2)
            self.assertEqual(result["errors"], [])
            by_name = {t.name: t for t in fresh.list_templates()}
            self.assertEqual(by_name["Morning register"].required_skill, "pos")
            self.assertIsNone(by_name["Weekend"].required_skill)
            self.assertEqual(by_name["Weekend"].headcount, 2)
            self.assertEqual(by_name["Weekend"].weekday, 5)
        finally:
            fresh.close()

    def test_formula_injection_guard_round_trips(self):
        self.make_employee(name="=SUM(A1:A2)", role="+cashier", skills=("@pos",))
        self.make_employee(name="-Demo Dash")
        text = export_employees(self.store)
        self.assertIn("'=SUM(A1:A2)", text)
        self.assertIn("'+cashier", text)
        self.assertIn("'@pos", text)
        self.assertIn("'-Demo Dash", text)
        fresh = Store(":memory:")
        try:
            result = import_employees(fresh, text)
            self.assertEqual(result["errors"], [])
            names = {e.name for e in fresh.list_employees()}
            self.assertEqual(names, {"=SUM(A1:A2)", "-Demo Dash"})
        finally:
            fresh.close()

    def test_bad_header_rejected(self):
        with self.assertRaises(ValidationError):
            import_employees(self.store, "name,role\nDemo,cashier\n")
        with self.assertRaises(ValidationError):
            import_templates(self.store, "")
        with self.assertRaises(ValidationError):
            import_employees(self.store, "id,name,role,skills,hourly_rate_cents,"
                                         "max_weekly_minutes,active,extra\n")

    def test_header_without_id_accepted(self):
        text = (
            "name,role,skills,hourly_rate_cents,max_weekly_minutes,active\n"
            "Demo No Id,cashier,pos;returns,5000,2400,true\n"
        )
        result = import_employees(self.store, text)
        self.assertEqual(result["imported"], 1)
        (employee,) = self.store.list_employees()
        self.assertEqual(employee.skills, ("pos", "returns"))

    def test_bad_rows_reported_valid_rows_imported(self):
        text = (
            "id,name,role,skills,hourly_rate_cents,max_weekly_minutes,active\n"
            ",Demo Good,cashier,pos,5000,2400,true\n"
            ",Demo Bad Rate,cashier,pos,not-a-number,2400,true\n"
            ",,cashier,pos,5000,2400,true\n"
            ",Demo Short,cashier,pos\n"
            ",Demo Float,cashier,pos,50.5,2400,true\n"
            ",Demo Huge,cashier,pos,99999999999999999999,2400,true\n"
            ",Demo Bool,cashier,pos,true,2400,maybe\n"
        )
        result = import_employees(self.store, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4, 5, 6, 7, 8])
        self.assertEqual(self.store.list_employees()[0].name, "Demo Good")

    def test_template_bad_rows(self):
        text = (
            "id,name,role,weekday,start_min,end_min,headcount,required_skill\n"
            ",Good,cashier,0,540,780,2,pos\n"
            ",Bad Weekday,cashier,7,540,780,1,pos\n"
            ",Backwards,cashier,0,780,540,1,pos\n"
            ",Zero Heads,cashier,0,540,780,0,pos\n"
        )
        result = import_templates(self.store, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4, 5])

    def test_row_cap(self):
        header = "name,role,skills,hourly_rate_cents,max_weekly_minutes,active\n"
        row = "Demo Worker,cashier,pos,5000,2400,true\n"
        with self.assertRaises(ValidationError):
            import_employees(self.store, header + row * 5001)
        self.assertEqual(self.store.list_employees(), [])

    def test_oversized_cell_is_row_error(self):
        text = (
            "name,role,skills,hourly_rate_cents,max_weekly_minutes,active\n"
            + "x" * 501
            + ",cashier,pos,5000,2400,true\n"
        )
        result = import_employees(self.store, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_quoted_commas_and_bom(self):
        text = (
            "\ufeffname,role,skills,hourly_rate_cents,max_weekly_minutes,active\n"
            '"Demo, With Comma",cashier,pos,5000,2400,yes\n'
        )
        result = import_employees(self.store, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(self.store.list_employees()[0].name, "Demo, With Comma")
        self.assertTrue(self.store.list_employees()[0].active)


class TestSeedDemo(SchedulerTestCase):
    def test_seed_demo(self):
        result = seed_demo(self.store)
        self.assertTrue(result["seeded"])
        self.assertEqual(result["employees"], 8)
        self.assertEqual(result["templates"], 6)
        self.assertGreater(result["shifts_created"], 0)
        self.assertGreater(result["assignments"], 0)
        self.assertEqual(date.fromisoformat(result["date_from"]).weekday(), 0)
        employees = self.store.list_employees()
        self.assertTrue(all(e.name.startswith("Demo ") for e in employees))
        pending_swaps = self.store.list_swaps(status="pending")
        self.assertEqual(len(pending_swaps), 1)
        pending_time_off = self.store.list_time_off(status="pending")
        self.assertEqual(len(pending_time_off), 1)

    def test_seed_demo_is_idempotent(self):
        seed_demo(self.store)
        again = seed_demo(self.store)
        self.assertFalse(again["seeded"])
        self.assertEqual(len(self.store.list_employees()), 8)


if __name__ == "__main__":
    unittest.main()
