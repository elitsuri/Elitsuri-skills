"""Tests for shiftdesk.domain and shiftdesk.store (Builder A scope).

Run from the project root:
    PYTHONPATH=src:tests python3 -m unittest test_domain_store -v
"""

import os
import tempfile
import unittest

from shiftdesk.domain import (
    Assignment,
    Availability,
    Employee,
    Shift,
    ShiftTemplate,
    SwapRequest,
    TimeOff,
    fmt_minutes,
    fmt_money,
    overlaps,
    parse_date,
    shift_minutes,
    validate_name,
    validate_time_range,
    week_start_of,
)
from shiftdesk.errors import (
    AuthError,
    ConflictError,
    NotFoundError,
    ShiftDeskError,
    ValidationError,
)
from shiftdesk.store import Store


def make_employee(**overrides):
    fields = dict(
        id=None,
        name="Alex Rivera",
        role="barista",
        skills=("espresso", "cashier"),
        hourly_rate_cents=1800,
        max_weekly_minutes=2400,
    )
    fields.update(overrides)
    return Employee(**fields)


class ErrorHierarchyTests(unittest.TestCase):
    def test_all_errors_subclass_base(self):
        for cls in (ValidationError, NotFoundError, ConflictError, AuthError):
            self.assertTrue(issubclass(cls, ShiftDeskError))


class HelperTests(unittest.TestCase):
    def test_validate_name_strips(self):
        self.assertEqual(validate_name("  Alex  "), "Alex")

    def test_validate_name_rejects_empty_and_long(self):
        for bad in ("", "   ", "x" * 121, None, 42):
            with self.assertRaises(ValidationError):
                validate_name(bad)
        self.assertEqual(validate_name("x" * 120), "x" * 120)

    def test_parse_date_valid(self):
        parsed = parse_date("2026-12-19")
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2026, 12, 19))

    def test_parse_date_rejects_bad_formats(self):
        for bad in ("19/12/2026", "2026-2-9", "2026-13-01", "2026-02-30",
                    "2026-12-19T10:00", "", None, 20261219):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_date(bad)

    def test_validate_time_range_bounds(self):
        self.assertEqual(validate_time_range(0, 1440), (0, 1440))
        self.assertEqual(validate_time_range(540, 1020), (540, 1020))
        for bad in ((-1, 60), (0, 1441), (600, 600), (700, 600), (True, 60),
                    (0, "60")):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_time_range(*bad)

    def test_overlaps_half_open(self):
        self.assertTrue(overlaps(540, 720, 700, 900))
        self.assertTrue(overlaps(540, 720, 540, 720))
        self.assertTrue(overlaps(540, 720, 600, 660))
        self.assertFalse(overlaps(540, 720, 720, 900))   # touching is fine
        self.assertFalse(overlaps(720, 900, 540, 720))
        self.assertFalse(overlaps(540, 600, 700, 800))

    def test_shift_minutes(self):
        shift = Shift(None, "2026-12-21", None, "barista", 540, 1020)
        self.assertEqual(shift_minutes(shift), 480)

    def test_week_start_of(self):
        # 2026-12-19 is a Saturday; its Monday is 2026-12-14.
        self.assertEqual(week_start_of("2026-12-19"), "2026-12-14")
        self.assertEqual(week_start_of("2026-12-14"), "2026-12-14")  # Monday
        self.assertEqual(week_start_of("2026-12-20"), "2026-12-14")  # Sunday
        self.assertEqual(week_start_of("2027-01-01"), "2026-12-28")  # year edge
        with self.assertRaises(ValidationError):
            week_start_of("not-a-date")

    def test_fmt_minutes(self):
        self.assertEqual(fmt_minutes(0), "00:00")
        self.assertEqual(fmt_minutes(545), "09:05")
        self.assertEqual(fmt_minutes(1020), "17:00")
        self.assertEqual(fmt_minutes(1440), "24:00")
        for bad in (-1, 1441, "9:00"):
            with self.assertRaises(ValidationError):
                fmt_minutes(bad)

    def test_fmt_money(self):
        self.assertEqual(fmt_money(0), "$0.00")
        self.assertEqual(fmt_money(5), "$0.05")
        self.assertEqual(fmt_money(1800), "$18.00")
        self.assertEqual(fmt_money(123456), "$1,234.56")
        self.assertEqual(fmt_money(-250), "-$2.50")
        with self.assertRaises(ValidationError):
            fmt_money(18.5)


class DomainValidationTests(unittest.TestCase):
    def test_employee_normalizes(self):
        emp = make_employee(name="  Alex Rivera ", skills=["espresso", "espresso", " cashier "])
        self.assertEqual(emp.name, "Alex Rivera")
        self.assertEqual(emp.skills, ("espresso", "cashier"))
        self.assertTrue(emp.active)

    def test_employee_bounds(self):
        for overrides in (
            dict(name=""),
            dict(role=" "),
            dict(hourly_rate_cents=-1),
            dict(hourly_rate_cents=1_000_001),
            dict(hourly_rate_cents=True),
            dict(max_weekly_minutes=-1),
            dict(max_weekly_minutes=10_081),
            dict(skills=("x" * 41,)),
            dict(skills=tuple(f"s{i}" for i in range(21))),
            dict(skills="espresso"),
            dict(skills=("",)),
            dict(id=0),
            dict(id=-3),
            dict(active="yes"),
        ):
            with self.assertRaises(ValidationError, msg=repr(overrides)):
                make_employee(**overrides)
        # Boundary values are accepted.
        make_employee(hourly_rate_cents=0, max_weekly_minutes=0)
        make_employee(hourly_rate_cents=1_000_000, max_weekly_minutes=10_080)
        make_employee(skills=tuple(f"s{i}" for i in range(20)))

    def test_employee_frozen(self):
        emp = make_employee()
        with self.assertRaises(Exception):
            emp.name = "Other"

    def test_availability_validation(self):
        Availability(1, 0, 540, 1020)
        for args in ((1, 7, 540, 1020), (1, -1, 540, 1020), (0, 0, 540, 1020),
                     (None, 0, 540, 1020), (1, 0, 1020, 540)):
            with self.assertRaises(ValidationError, msg=repr(args)):
                Availability(*args)

    def test_time_off_validation(self):
        entry = TimeOff(None, 1, "2026-12-24", "2026-12-26", " family trip ")
        self.assertEqual(entry.reason, "family trip")
        self.assertEqual(entry.status, "pending")
        for kwargs in (
            dict(start_date="2026-12-26", end_date="2026-12-24"),
            dict(status="maybe"),
            dict(reason="x" * 501),
        ):
            fields = dict(id=None, employee_id=1, start_date="2026-12-24",
                          end_date="2026-12-26")
            fields.update(kwargs)
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                TimeOff(**fields)

    def test_template_and_shift_validation(self):
        ShiftTemplate(None, "Morning", "barista", 0, 420, 720, 2, "espresso")
        Shift(None, "2026-12-21", None, "barista", 420, 720, 2, None, "open")
        for make in (
            lambda: ShiftTemplate(None, "M", "barista", 0, 420, 720, 0),
            lambda: ShiftTemplate(None, "M", "barista", 0, 420, 720, 101),
            lambda: ShiftTemplate(None, "M", "barista", 0, 420, 720, 1, ""),
            lambda: Shift(None, "21-12-2026", None, "barista", 420, 720),
            lambda: Shift(None, "2026-12-21", None, "barista", 420, 720, 1, None, "draft"),
            lambda: Shift(None, "2026-12-21", 0, "barista", 420, 720),
        ):
            with self.assertRaises(ValidationError):
                make()

    def test_assignment_and_swap_validation(self):
        Assignment(None, 1, 2)
        SwapRequest(None, 1, 2, None)
        SwapRequest(None, 1, 2, 3, "approved")
        for make in (
            lambda: Assignment(None, 1, 2, "maybe"),
            lambda: Assignment(None, 0, 2),
            lambda: SwapRequest(None, 1, 2, 2),          # same person
            lambda: SwapRequest(None, 1, 2, 3, "open"),  # bad status
        ):
            with self.assertRaises(ValidationError):
                make()


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)


class EmployeeStoreTests(StoreTestCase):
    def test_add_get_list_roundtrip(self):
        saved = self.store.add_employee(make_employee())
        self.assertIsNotNone(saved.id)
        fetched = self.store.get_employee(saved.id)
        self.assertEqual(fetched, saved)
        self.assertEqual(fetched.skills, ("espresso", "cashier"))
        self.assertEqual(self.store.list_employees(), [saved])

    def test_add_employee_kwargs(self):
        saved = self.store.add_employee(name="Sam Lee", role="cook",
                                        hourly_rate_cents=2000)
        self.assertEqual(saved.name, "Sam Lee")
        self.assertEqual(saved.skills, ())

    def test_get_missing_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            self.store.get_employee(999)

    def test_update_and_active_filter(self):
        saved = self.store.add_employee(make_employee())
        updated = self.store.update_employee(
            make_employee(id=saved.id, name="Alex R.", hourly_rate_cents=1900)
        )
        self.assertEqual(updated.name, "Alex R.")
        self.assertEqual(self.store.get_employee(saved.id).hourly_rate_cents, 1900)
        self.store.set_employee_active(saved.id, False)
        self.assertEqual(self.store.list_employees(active_only=True), [])
        self.assertEqual(len(self.store.list_employees()), 1)
        with self.assertRaises(NotFoundError):
            self.store.update_employee(make_employee(id=999))
        with self.assertRaises(ValidationError):
            self.store.update_employee(make_employee(id=None))
        with self.assertRaises(NotFoundError):
            self.store.set_employee_active(999, True)


class AvailabilityStoreTests(StoreTestCase):
    def test_replace_all_semantics(self):
        emp = self.store.add_employee(make_employee())
        self.store.set_availability(emp.id, [
            Availability(emp.id, 0, 540, 1020),
            Availability(emp.id, 2, 540, 720),
        ])
        self.assertEqual(len(self.store.list_availability(emp.id)), 2)
        # Second call replaces, not appends; duplicates collapse.
        result = self.store.set_availability(emp.id, [
            Availability(emp.id, 1, 600, 900),
            Availability(emp.id, 1, 600, 900),
        ])
        self.assertEqual(result, [Availability(emp.id, 1, 600, 900)])
        self.assertEqual(self.store.list_availability(emp.id), result)
        # Clearing works.
        self.assertEqual(self.store.set_availability(emp.id, []), [])
        self.assertEqual(self.store.list_availability(emp.id), [])

    def test_availability_errors(self):
        emp = self.store.add_employee(make_employee())
        with self.assertRaises(ValidationError):
            self.store.set_availability(emp.id, [Availability(emp.id + 1, 0, 1, 2)])
        with self.assertRaises(NotFoundError):
            self.store.set_availability(999, [Availability(999, 0, 1, 2)])

    def test_list_availability_all_employees(self):
        a = self.store.add_employee(make_employee(name="A One"))
        b = self.store.add_employee(make_employee(name="B Two"))
        self.store.set_availability(b.id, [Availability(b.id, 3, 540, 720)])
        self.store.set_availability(a.id, [Availability(a.id, 0, 540, 720)])
        all_windows = self.store.list_availability()
        self.assertEqual([w.employee_id for w in all_windows], [a.id, b.id])


class TimeOffStoreTests(StoreTestCase):
    def test_crud_and_filters(self):
        emp = self.store.add_employee(make_employee())
        entry = self.store.add_time_off(
            employee_id=emp.id, start_date="2026-12-24",
            end_date="2026-12-26", reason="family trip",
        )
        self.assertEqual(self.store.get_time_off(entry.id), entry)
        self.assertEqual(self.store.list_time_off(employee_id=emp.id), [entry])
        self.assertEqual(self.store.list_time_off(status="approved"), [])
        approved = self.store.set_time_off_status(entry.id, "approved")
        self.assertEqual(approved.status, "approved")
        self.assertEqual(self.store.list_time_off(status="approved"), [approved])
        with self.assertRaises(ValidationError):
            self.store.set_time_off_status(entry.id, "maybe")
        with self.assertRaises(NotFoundError):
            self.store.set_time_off_status(999, "approved")
        with self.assertRaises(NotFoundError):
            self.store.add_time_off(employee_id=999, start_date="2026-12-24",
                                    end_date="2026-12-24")


class TemplateShiftStoreTests(StoreTestCase):
    def test_template_crud(self):
        template = self.store.add_template(ShiftTemplate(
            None, "Weekday morning", "barista", 0, 420, 720, 2, "espresso"))
        self.assertEqual(self.store.get_template(template.id), template)
        self.assertEqual(self.store.list_templates(), [template])
        with self.assertRaises(NotFoundError):
            self.store.get_template(999)

    def test_shift_crud_filters_and_lookup(self):
        template = self.store.add_template(ShiftTemplate(
            None, "Morning", "barista", 0, 420, 720, 2, "espresso"))
        first = self.store.add_shift(Shift(
            None, "2026-12-21", template.id, "barista", 420, 720, 2, "espresso"))
        second = self.store.add_shift(Shift(
            None, "2026-12-22", None, "cook", 600, 1080, 1))
        self.assertEqual(self.store.get_shift(first.id), first)
        self.assertEqual(
            self.store.find_shift_by_template_date(template.id, "2026-12-21"),
            first,
        )
        self.assertIsNone(
            self.store.find_shift_by_template_date(template.id, "2026-12-22"))
        self.assertEqual(
            self.store.list_shifts(date_from="2026-12-22"), [second])
        self.assertEqual(
            self.store.list_shifts(date_to="2026-12-21"), [first])
        published = self.store.set_shift_status(first.id, "published")
        self.assertEqual(published.status, "published")
        self.assertEqual(self.store.list_shifts(status="published"), [published])
        with self.assertRaises(ValidationError):
            self.store.list_shifts(status="draft")
        with self.assertRaises(NotFoundError):
            self.store.add_shift(Shift(None, "2026-12-23", 999, "cook", 1, 2))


class AssignmentStoreTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.emp = self.store.add_employee(make_employee())
        self.other = self.store.add_employee(make_employee(name="Sam Lee"))
        self.shift = self.store.add_shift(
            Shift(None, "2026-12-21", None, "barista", 420, 720, 2))

    def test_add_get_list_count(self):
        assignment = self.store.add_assignment(self.shift.id, self.emp.id)
        self.assertEqual(assignment.status, "assigned")
        self.assertEqual(self.store.get_assignment(assignment.id), assignment)
        self.assertEqual(
            self.store.list_assignments(shift_id=self.shift.id), [assignment])
        self.assertEqual(
            self.store.list_assignments(employee_id=self.emp.id), [assignment])
        self.assertEqual(self.store.count_assignments(self.shift.id), 1)
        self.store.set_assignment_status(assignment.id, "declined")
        self.assertEqual(self.store.count_assignments(self.shift.id), 0)
        self.assertEqual(
            self.store.count_assignments(self.shift.id, statuses=("declined",)), 1)
        self.assertEqual(
            self.store.count_assignments(self.shift.id, statuses=()), 0)

    def test_duplicate_assignment_conflicts(self):
        self.store.add_assignment(self.shift.id, self.emp.id)
        with self.assertRaises(ConflictError):
            self.store.add_assignment(self.shift.id, self.emp.id)
        # A different employee on the same shift is fine.
        self.store.add_assignment(self.shift.id, self.other.id)
        self.assertEqual(self.store.count_assignments(self.shift.id), 2)

    def test_assignment_errors_and_delete(self):
        with self.assertRaises(NotFoundError):
            self.store.add_assignment(999, self.emp.id)
        with self.assertRaises(NotFoundError):
            self.store.add_assignment(self.shift.id, 999)
        with self.assertRaises(ValidationError):
            self.store.add_assignment(self.shift.id, self.emp.id, status="maybe")
        assignment = self.store.add_assignment(self.shift.id, self.emp.id)
        self.assertTrue(self.store.delete_assignment(assignment.id))
        self.assertEqual(self.store.list_assignments(), [])
        with self.assertRaises(NotFoundError):
            self.store.delete_assignment(assignment.id)


class SwapStoreTests(StoreTestCase):
    def test_swap_crud(self):
        emp = self.store.add_employee(make_employee())
        other = self.store.add_employee(make_employee(name="Sam Lee"))
        shift = self.store.add_shift(
            Shift(None, "2026-12-21", None, "barista", 420, 720, 1))
        assignment = self.store.add_assignment(shift.id, emp.id)
        swap = self.store.add_swap(
            assignment_id=assignment.id, from_employee_id=emp.id,
            to_employee_id=other.id)
        self.assertEqual(self.store.get_swap(swap.id), swap)
        self.assertEqual(self.store.list_swaps(status="pending"), [swap])
        approved = self.store.set_swap_status(swap.id, "approved")
        self.assertEqual(approved.status, "approved")
        self.assertEqual(self.store.list_swaps(status="pending"), [])
        open_swap = self.store.add_swap(SwapRequest(None, assignment.id, emp.id))
        self.assertIsNone(open_swap.to_employee_id)
        with self.assertRaises(NotFoundError):
            self.store.add_swap(assignment_id=999, from_employee_id=emp.id)
        with self.assertRaises(ValidationError):
            self.store.set_swap_status(swap.id, "maybe")


class ScheduleQueryTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.emp = self.store.add_employee(make_employee())
        # Week of Monday 2026-12-14 .. Sunday 2026-12-20.
        self.mon = self.store.add_shift(
            Shift(None, "2026-12-14", None, "barista", 540, 1020, 1))  # 480m
        self.wed = self.store.add_shift(
            Shift(None, "2026-12-16", None, "barista", 540, 780, 1))   # 240m
        self.next_mon = self.store.add_shift(
            Shift(None, "2026-12-21", None, "barista", 540, 1020, 1))  # 480m
        self.store.add_assignment(self.mon.id, self.emp.id)
        declined = self.store.add_assignment(self.wed.id, self.emp.id)
        self.store.set_assignment_status(declined.id, "declined")
        self.store.add_assignment(self.next_mon.id, self.emp.id, status="confirmed")

    def test_weekly_assigned_minutes(self):
        # Declined Wednesday does not count; next week does not count.
        self.assertEqual(
            self.store.weekly_assigned_minutes(self.emp.id, "2026-12-14"), 480)
        # Any date in the week normalizes to its Monday.
        self.assertEqual(
            self.store.weekly_assigned_minutes(self.emp.id, "2026-12-20"), 480)
        self.assertEqual(
            self.store.weekly_assigned_minutes(self.emp.id, "2026-12-21"), 480)
        self.assertEqual(
            self.store.weekly_assigned_minutes(999, "2026-12-14"), 0)

    def test_employee_shifts(self):
        pairs = self.store.employee_shifts(
            self.emp.id, "2026-12-14", "2026-12-21")
        self.assertEqual([s.id for s, _ in pairs],
                         [self.mon.id, self.next_mon.id])
        self.assertTrue(all(isinstance(a, Assignment) for _, a in pairs))
        with self.assertRaises(ValidationError):
            self.store.employee_shifts(self.emp.id, "2026-12-21", "2026-12-14")


class TransactionTests(StoreTestCase):
    def test_rollback_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.add_employee(make_employee())
                raise RuntimeError("boom")
        self.assertEqual(self.store.list_employees(), [])

    def test_commit_and_nesting(self):
        with self.store.transaction():
            emp = self.store.add_employee(make_employee())
            with self.store.transaction():
                self.store.set_availability(
                    emp.id, [Availability(emp.id, 0, 540, 720)])
        self.assertEqual(len(self.store.list_employees()), 1)
        self.assertEqual(len(self.store.list_availability(emp.id)), 1)

    def test_init_schema_idempotent(self):
        self.store.init_schema()
        self.store.init_schema()
        emp = self.store.add_employee(make_employee())
        self.assertEqual(self.store.get_employee(emp.id), emp)


class FileStoreTests(unittest.TestCase):
    def test_persistence_across_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shiftdesk.db")
            with Store(path) as store:
                saved = store.add_employee(make_employee())
            with Store(path) as reopened:
                self.assertEqual(reopened.get_employee(saved.id), saved)


if __name__ == "__main__":
    unittest.main()
