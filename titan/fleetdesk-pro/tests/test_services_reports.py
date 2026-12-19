"""Tests for fleetdesk.services and fleetdesk.reports.

Runs against the real domain/store modules.  All data is fictional.
"""

import unittest
from datetime import date, timedelta

from fleetdesk import reports
from fleetdesk.errors import (
    ConflictError,
    FleetDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)
from fleetdesk.reports import escape_md
from fleetdesk.services import FleetDeskService
from fleetdesk.store import Store

TODAY = "2026-06-15"


def offset(days, base=TODAY):
    return (date.fromisoformat(base) + timedelta(days=days)).isoformat()


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.service = FleetDeskService(self.store)
        self._plate_seq = 0

    def tearDown(self):
        self.store.close()

    def make_vehicle(self, **overrides):
        self._plate_seq += 1
        fields = {
            "plate": f"TEST-{self._plate_seq:03d}",
            "make": "TestMake",
            "model": "TestModel",
            "year": 2022,
        }
        fields.update(overrides)
        return self.service.create_vehicle(**fields)

    def make_driver(self, **overrides):
        fields = {"name": "Test Driver (fictional)"}
        fields.update(overrides)
        return self.service.create_driver(**fields)


class WrapperTests(ServiceTestCase):
    def test_create_vehicle_round_trip(self):
        vehicle = self.make_vehicle(odometer_km=1234, fuel_type="diesel")
        self.assertEqual(vehicle.plate, "TEST-001")
        self.assertEqual(vehicle.odometer_km, 1234)
        self.assertEqual(vehicle.status, "active")

    def test_create_vehicle_bool_year_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.create_vehicle("BOOL-1", "M", "N", True)

    def test_create_vehicle_string_odometer_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_vehicle(odometer_km="100")

    def test_create_driver_round_trip(self):
        driver = self.make_driver(licence_expiry="2030-01-01")
        self.assertTrue(driver.active)
        self.assertEqual(driver.licence_expiry, "2030-01-01")

    def test_create_driver_bad_expiry_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_driver(licence_expiry="15/06/2026")

    def test_create_plan_for_unknown_vehicle(self):
        with self.assertRaises(NotFoundError):
            self.service.create_plan(999, "Oil", interval_days=90)

    def test_create_plan_without_interval_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.create_plan(vehicle.id, "Oil")

    def test_create_plan_bool_interval_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.create_plan(vehicle.id, "Oil", interval_km=True)

    def test_record_expense_round_trip(self):
        vehicle = self.make_vehicle()
        expense = self.service.record_expense(
            vehicle.id, TODAY, "insurance", 50_000)
        self.assertEqual(expense.amount_cents, 50_000)
        self.assertEqual(expense.category, "insurance")

    def test_record_expense_unknown_vehicle(self):
        with self.assertRaises(NotFoundError):
            self.service.record_expense(999, TODAY, "toll", 100)

    def test_record_expense_zero_amount_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_expense(vehicle.id, TODAY, "toll", 0)

    def test_record_expense_bool_amount_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_expense(vehicle.id, TODAY, "toll", True)

    def test_duplicate_plate_rejected(self):
        self.make_vehicle(plate="DUP-1")
        with self.assertRaises(FleetDeskError):
            self.make_vehicle(plate="dup-1")


class AssignTests(ServiceTestCase):
    def test_assign_open_ended(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        assignment = self.service.assign(vehicle.id, driver.id, TODAY)
        self.assertEqual(assignment.end_date, "")
        self.assertEqual(assignment.vehicle_id, vehicle.id)
        self.assertEqual(assignment.driver_id, driver.id)

    def test_assign_advances_odometer(self):
        vehicle, driver = self.make_vehicle(odometer_km=1000), self.make_driver()
        self.service.assign(vehicle.id, driver.id, TODAY,
                            odometer_start_km=1500)
        self.assertEqual(self.store.get_vehicle(vehicle.id).odometer_km, 1500)

    def test_assign_equal_odometer_ok(self):
        vehicle, driver = self.make_vehicle(odometer_km=1000), self.make_driver()
        self.service.assign(vehicle.id, driver.id, TODAY,
                            odometer_start_km=1000)

    def test_assign_below_odometer_state_error(self):
        vehicle, driver = self.make_vehicle(odometer_km=1000), self.make_driver()
        with self.assertRaises(StateError):
            self.service.assign(vehicle.id, driver.id, TODAY,
                                odometer_start_km=999)

    def test_assign_vehicle_in_maintenance_rejected(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        self.store.set_vehicle_status(vehicle.id, "maintenance")
        with self.assertRaises(StateError):
            self.service.assign(vehicle.id, driver.id, TODAY)

    def test_assign_retired_vehicle_rejected(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        self.store.set_vehicle_status(vehicle.id, "retired")
        with self.assertRaises(StateError):
            self.service.assign(vehicle.id, driver.id, TODAY)

    def test_assign_inactive_driver_rejected(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        self.store.set_driver_active(driver.id, False)
        with self.assertRaises(StateError):
            self.service.assign(vehicle.id, driver.id, TODAY)

    def test_assign_unknown_vehicle(self):
        driver = self.make_driver()
        with self.assertRaises(NotFoundError):
            self.service.assign(999, driver.id, TODAY)

    def test_assign_unknown_driver(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(NotFoundError):
            self.service.assign(vehicle.id, 999, TODAY)

    def test_overlap_same_vehicle_open_ended(self):
        vehicle = self.make_vehicle()
        first, second = self.make_driver(), self.make_driver(
            name="Second (fictional)")
        self.service.assign(vehicle.id, first.id, TODAY)
        with self.assertRaises(ConflictError):
            self.service.assign(vehicle.id, second.id, offset(365))

    def test_overlap_same_driver_other_vehicle(self):
        driver = self.make_driver()
        first, second = self.make_vehicle(), self.make_vehicle()
        self.service.assign(first.id, driver.id, TODAY, end_date=offset(10))
        with self.assertRaises(ConflictError):
            self.service.assign(second.id, driver.id, offset(5))

    def test_overlap_contained_interval(self):
        vehicle = self.make_vehicle()
        first, second = self.make_driver(), self.make_driver(
            name="Second (fictional)")
        self.service.assign(vehicle.id, first.id, offset(-10),
                            end_date=offset(10))
        with self.assertRaises(ConflictError):
            self.service.assign(vehicle.id, second.id, offset(-1),
                                end_date=offset(1))

    def test_shared_boundary_day_conflicts(self):
        vehicle = self.make_vehicle()
        first, second = self.make_driver(), self.make_driver(
            name="Second (fictional)")
        self.service.assign(vehicle.id, first.id, TODAY, end_date=offset(10))
        with self.assertRaises(ConflictError):
            self.service.assign(vehicle.id, second.id, offset(10))

    def test_day_after_end_is_free(self):
        vehicle = self.make_vehicle()
        first, second = self.make_driver(), self.make_driver(
            name="Second (fictional)")
        self.service.assign(vehicle.id, first.id, TODAY, end_date=offset(10))
        assignment = self.service.assign(vehicle.id, second.id, offset(11))
        self.assertEqual(assignment.start_date, offset(11))

    def test_interval_before_existing_is_free(self):
        vehicle = self.make_vehicle()
        first, second = self.make_driver(), self.make_driver(
            name="Second (fictional)")
        self.service.assign(vehicle.id, first.id, offset(10))
        assignment = self.service.assign(
            vehicle.id, second.id, TODAY, end_date=offset(9))
        self.assertEqual(assignment.end_date, offset(9))

    def test_assign_end_before_start_rejected(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        with self.assertRaises(ValidationError):
            self.service.assign(vehicle.id, driver.id, TODAY,
                                end_date=offset(-1))

    def test_assign_bool_id_rejected(self):
        driver = self.make_driver()
        with self.assertRaises(ValidationError):
            self.service.assign(True, driver.id, TODAY)

    def test_assign_bad_date_rejected(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        with self.assertRaises(ValidationError):
            self.service.assign(vehicle.id, driver.id, "2026-02-30")

    def test_failed_assign_does_not_advance_odometer(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        first, second = self.make_driver(), self.make_driver(
            name="Second (fictional)")
        self.service.assign(vehicle.id, first.id, TODAY,
                            odometer_start_km=1000)
        with self.assertRaises(ConflictError):
            self.service.assign(vehicle.id, second.id, TODAY,
                                odometer_start_km=5000)
        self.assertEqual(self.store.get_vehicle(vehicle.id).odometer_km, 1000)


class UnassignTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.vehicle = self.make_vehicle(odometer_km=1000)
        self.driver = self.make_driver()
        self.assignment = self.service.assign(
            self.vehicle.id, self.driver.id, TODAY, odometer_start_km=1000)

    def test_unassign_closes_and_advances(self):
        closed = self.service.unassign(self.assignment.id, offset(5), 1600)
        self.assertEqual(closed.end_date, offset(5))
        self.assertEqual(closed.odometer_end_km, 1600)
        self.assertEqual(
            self.store.get_vehicle(self.vehicle.id).odometer_km, 1600)

    def test_unassign_already_closed(self):
        self.service.unassign(self.assignment.id, offset(5), 1600)
        with self.assertRaises(StateError):
            self.service.unassign(self.assignment.id, offset(6), 1700)

    def test_unassign_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.service.unassign(self.assignment.id, offset(-1), 1600)

    def test_unassign_odometer_below_start(self):
        with self.assertRaises(StateError):
            self.service.unassign(self.assignment.id, offset(5), 999)

    def test_unassign_odometer_below_vehicle(self):
        self.service.record_fuel(self.vehicle.id, offset(2), 2000, 10000, 1500)
        with self.assertRaises(StateError):
            self.service.unassign(self.assignment.id, offset(5), 1500)

    def test_unassign_unknown(self):
        with self.assertRaises(NotFoundError):
            self.service.unassign(999, offset(5), 1600)

    def test_reassign_after_unassign_next_day(self):
        self.service.unassign(self.assignment.id, offset(5), 1600)
        other = self.make_driver(name="Other (fictional)")
        assignment = self.service.assign(
            self.vehicle.id, other.id, offset(6), odometer_start_km=1600)
        self.assertEqual(assignment.driver_id, other.id)

    def test_reassign_same_day_as_close_conflicts(self):
        self.service.unassign(self.assignment.id, offset(5), 1600)
        other = self.make_driver(name="Other (fictional)")
        with self.assertRaises(ConflictError):
            self.service.assign(self.vehicle.id, other.id, offset(5),
                                odometer_start_km=1600)


class MaintenanceTests(ServiceTestCase):
    def test_record_advances_odometer(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        record = self.service.record_maintenance(
            vehicle.id, TODAY, 2000, "Oil change", 15000)
        self.assertEqual(record.cost_cents, 15000)
        self.assertEqual(self.store.get_vehicle(vehicle.id).odometer_km, 2000)

    def test_record_below_odometer_state_error(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        with self.assertRaises(StateError):
            self.service.record_maintenance(
                vehicle.id, TODAY, 999, "Oil change", 15000)

    def test_record_equal_odometer_ok(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        self.service.record_maintenance(
            vehicle.id, TODAY, 1000, "Oil change", 15000)

    def test_zero_cost_ok(self):
        vehicle = self.make_vehicle()
        record = self.service.record_maintenance(
            vehicle.id, TODAY, 100, "Inspection", 0)
        self.assertEqual(record.cost_cents, 0)

    def test_negative_cost_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_maintenance(
                vehicle.id, TODAY, 100, "Oil", -1)

    def test_unknown_vehicle(self):
        with self.assertRaises(NotFoundError):
            self.service.record_maintenance(999, TODAY, 100, "Oil", 100)

    def test_plan_advances_date_and_km(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        plan = self.service.create_plan(
            vehicle.id, "Oil", interval_days=180, interval_km=10000,
            last_done_date=offset(-100), last_done_km=500)
        self.service.record_maintenance(
            vehicle.id, TODAY, 2000, "Oil", 15000, plan_id=plan.id)
        updated = self.store.get_plan(plan.id)
        self.assertEqual(updated.last_done_date, TODAY)
        self.assertEqual(updated.last_done_km, 2000)

    def test_plan_date_never_goes_backwards(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        plan = self.service.create_plan(
            vehicle.id, "Oil", interval_days=180,
            last_done_date=offset(10), last_done_km=500)
        self.service.record_maintenance(
            vehicle.id, TODAY, 2000, "Oil", 15000, plan_id=plan.id)
        updated = self.store.get_plan(plan.id)
        self.assertEqual(updated.last_done_date, offset(10))
        self.assertEqual(updated.last_done_km, 2000)

    def test_plan_km_never_goes_backwards(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        plan = self.service.create_plan(
            vehicle.id, "Oil", interval_km=10000,
            last_done_date=offset(-100), last_done_km=9000)
        self.service.record_maintenance(
            vehicle.id, TODAY, 2000, "Oil", 15000, plan_id=plan.id)
        updated = self.store.get_plan(plan.id)
        self.assertEqual(updated.last_done_km, 9000)
        self.assertEqual(updated.last_done_date, TODAY)

    def test_plan_of_other_vehicle_rejected(self):
        vehicle, other = self.make_vehicle(), self.make_vehicle()
        plan = self.service.create_plan(other.id, "Oil", interval_days=90)
        with self.assertRaises(ValidationError):
            self.service.record_maintenance(
                vehicle.id, TODAY, 100, "Oil", 100, plan_id=plan.id)

    def test_unknown_plan(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(NotFoundError):
            self.service.record_maintenance(
                vehicle.id, TODAY, 100, "Oil", 100, plan_id=999)


class FuelTests(ServiceTestCase):
    def test_record_advances_odometer(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        log = self.service.record_fuel(vehicle.id, TODAY, 1500, 30000, 4500)
        self.assertFalse(log.full_tank)
        self.assertEqual(self.store.get_vehicle(vehicle.id).odometer_km, 1500)

    def test_record_below_odometer_state_error(self):
        vehicle = self.make_vehicle(odometer_km=1000)
        with self.assertRaises(StateError):
            self.service.record_fuel(vehicle.id, TODAY, 999, 30000, 4500)

    def test_record_with_driver(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        log = self.service.record_fuel(
            vehicle.id, TODAY, 100, 30000, 4500, driver_id=driver.id,
            full_tank=True)
        self.assertEqual(log.driver_id, driver.id)
        self.assertTrue(log.full_tank)

    def test_record_unknown_driver(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(NotFoundError):
            self.service.record_fuel(
                vehicle.id, TODAY, 100, 30000, 4500, driver_id=999)

    def test_record_inactive_driver_allowed(self):
        vehicle, driver = self.make_vehicle(), self.make_driver()
        self.store.set_driver_active(driver.id, False)
        log = self.service.record_fuel(
            vehicle.id, TODAY, 100, 30000, 4500, driver_id=driver.id)
        self.assertEqual(log.driver_id, driver.id)

    def test_zero_volume_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_fuel(vehicle.id, TODAY, 100, 0, 4500)

    def test_volume_too_large_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_fuel(vehicle.id, TODAY, 100, 1_000_001, 4500)

    def test_zero_cost_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_fuel(vehicle.id, TODAY, 100, 30000, 0)

    def test_non_bool_full_tank_rejected(self):
        vehicle = self.make_vehicle()
        with self.assertRaises(ValidationError):
            self.service.record_fuel(
                vehicle.id, TODAY, 100, 30000, 4500, full_tank=1)


class PlanDueTests(ServiceTestCase):
    def due(self, vehicle_fields=None, plan_fields=None, today=TODAY):
        vehicle = self.make_vehicle(**(vehicle_fields or {}))
        plan = self.service.create_plan(vehicle.id, "Oil",
                                        **(plan_fields or {}))
        return self.service.plan_due(
            self.store.get_plan(plan.id),
            self.store.get_vehicle(vehicle.id), today)

    def test_date_ok(self):
        result = self.due(plan_fields={
            "interval_days": 180, "last_done_date": offset(-100)})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["days_left"], 80)
        self.assertEqual(result["due_date"], offset(80))
        self.assertIsNone(result["due_km"])
        self.assertIsNone(result["km_left"])

    def test_date_due_soon_boundary_14(self):
        result = self.due(plan_fields={
            "interval_days": 180, "last_done_date": offset(-166)})
        self.assertEqual(result["status"], "due_soon")
        self.assertEqual(result["days_left"], 14)

    def test_date_15_days_is_ok(self):
        result = self.due(plan_fields={
            "interval_days": 180, "last_done_date": offset(-165)})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["days_left"], 15)

    def test_exactly_due_date_is_due_soon_not_overdue(self):
        result = self.due(plan_fields={
            "interval_days": 180, "last_done_date": offset(-180)})
        self.assertEqual(result["status"], "due_soon")
        self.assertEqual(result["days_left"], 0)

    def test_date_overdue(self):
        result = self.due(plan_fields={
            "interval_days": 180, "last_done_date": offset(-181)})
        self.assertEqual(result["status"], "overdue")
        self.assertEqual(result["days_left"], -1)

    def test_km_overdue(self):
        result = self.due(
            vehicle_fields={"odometer_km": 10001},
            plan_fields={"interval_km": 10000, "last_done_km": 0})
        self.assertEqual(result["status"], "overdue")
        self.assertEqual(result["due_km"], 10000)
        self.assertEqual(result["km_left"], -1)

    def test_km_exactly_due_is_due_soon(self):
        result = self.due(
            vehicle_fields={"odometer_km": 10000},
            plan_fields={"interval_km": 10000, "last_done_km": 0})
        self.assertEqual(result["status"], "due_soon")
        self.assertEqual(result["km_left"], 0)

    def test_km_due_soon_boundary_500(self):
        result = self.due(
            vehicle_fields={"odometer_km": 9500},
            plan_fields={"interval_km": 10000, "last_done_km": 0})
        self.assertEqual(result["status"], "due_soon")
        self.assertEqual(result["km_left"], 500)

    def test_km_501_left_is_ok(self):
        result = self.due(
            vehicle_fields={"odometer_km": 9499},
            plan_fields={"interval_km": 10000, "last_done_km": 0})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["km_left"], 501)

    def test_fallback_to_purchase_date(self):
        result = self.due(
            vehicle_fields={"purchase_date": offset(-200)},
            plan_fields={"interval_days": 180})
        self.assertEqual(result["status"], "overdue")
        self.assertEqual(result["days_left"], -20)

    def test_fallback_to_zero_km(self):
        result = self.due(
            vehicle_fields={"odometer_km": 3000},
            plan_fields={"interval_km": 10000})
        self.assertEqual(result["due_km"], 10000)
        self.assertEqual(result["km_left"], 7000)
        self.assertEqual(result["status"], "ok")

    def test_unknown_without_any_baseline(self):
        result = self.due(plan_fields={"interval_days": 180})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["due_date"], "")
        self.assertIsNone(result["days_left"])
        self.assertIsNone(result["km_left"])

    def test_one_dimension_overdue_wins(self):
        result = self.due(
            vehicle_fields={"odometer_km": 1000},
            plan_fields={"interval_days": 30, "interval_km": 10000,
                         "last_done_date": offset(-40), "last_done_km": 0})
        self.assertEqual(result["status"], "overdue")

    def test_unknown_date_dimension_but_km_ok(self):
        result = self.due(
            vehicle_fields={"odometer_km": 1000},
            plan_fields={"interval_days": 30, "interval_km": 10000,
                         "last_done_km": 0})
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["days_left"])
        self.assertEqual(result["km_left"], 9000)

    def test_bad_today_rejected(self):
        vehicle = self.make_vehicle()
        plan = self.service.create_plan(vehicle.id, "Oil", interval_days=30)
        with self.assertRaises(ValidationError):
            self.service.plan_due(plan, vehicle, "not-a-date")


class DueReportTests(ServiceTestCase):
    def add_plan(self, status):
        vehicle = self.make_vehicle()
        if status == "overdue":
            fields = {"interval_days": 30, "last_done_date": offset(-40)}
        elif status == "due_soon":
            fields = {"interval_days": 30, "last_done_date": offset(-25)}
        elif status == "ok":
            fields = {"interval_days": 30, "last_done_date": offset(-1)}
        else:  # unknown
            fields = {"interval_days": 30}
        plan = self.service.create_plan(vehicle.id, "Oil", **fields)
        return vehicle, plan

    def test_empty_report(self):
        self.assertEqual(self.service.due_report(TODAY), [])

    def test_sorting_overdue_due_soon_ok_unknown(self):
        for status in ("unknown", "ok", "due_soon", "overdue"):
            self.add_plan(status)
        rows = self.service.due_report(TODAY)
        self.assertEqual(
            [row["status"] for row in rows],
            ["overdue", "due_soon", "ok", "unknown"])

    def test_ties_by_days_left_ascending(self):
        for last_done in (offset(-35), offset(-50), offset(-40)):
            vehicle = self.make_vehicle()
            self.service.create_plan(
                vehicle.id, "Oil", interval_days=30,
                last_done_date=last_done)
        rows = self.service.due_report(TODAY)
        self.assertEqual([row["days_left"] for row in rows], [-20, -10, -5])

    def test_row_carries_plate_and_kind(self):
        vehicle, plan = self.add_plan("overdue")
        (row,) = self.service.due_report(TODAY)
        self.assertEqual(row["plate"], vehicle.plate)
        self.assertEqual(row["kind"], "Oil")
        self.assertEqual(row["plan_id"], plan.id)
        self.assertEqual(row["vehicle_id"], vehicle.id)

    def test_retired_vehicle_excluded(self):
        vehicle, _ = self.add_plan("overdue")
        self.store.set_vehicle_status(vehicle.id, "retired")
        self.assertEqual(self.service.due_report(TODAY), [])

    def test_maintenance_vehicle_included(self):
        vehicle, _ = self.add_plan("overdue")
        self.store.set_vehicle_status(vehicle.id, "maintenance")
        self.assertEqual(len(self.service.due_report(TODAY)), 1)

    def test_inactive_plan_excluded(self):
        _, plan = self.add_plan("overdue")
        self.store.set_plan_active(plan.id, False)
        self.assertEqual(self.service.due_report(TODAY), [])


class LicenceAlertTests(ServiceTestCase):
    def test_expired_included_with_negative_days(self):
        self.make_driver(licence_expiry=offset(-5))
        (row,) = self.service.licence_alerts(TODAY)
        self.assertEqual(row["days_left"], -5)
        self.assertEqual(row["licence_expiry"], offset(-5))

    def test_boundary_60_days_included(self):
        self.make_driver(licence_expiry=offset(60))
        self.assertEqual(len(self.service.licence_alerts(TODAY)), 1)

    def test_61_days_excluded_by_default(self):
        self.make_driver(licence_expiry=offset(61))
        self.assertEqual(self.service.licence_alerts(TODAY), [])

    def test_custom_within_days(self):
        self.make_driver(licence_expiry=offset(61))
        self.assertEqual(
            len(self.service.licence_alerts(TODAY, within_days=90)), 1)
        self.assertEqual(
            self.service.licence_alerts(TODAY, within_days=30), [])

    def test_inactive_driver_excluded(self):
        driver = self.make_driver(licence_expiry=offset(-5))
        self.store.set_driver_active(driver.id, False)
        self.assertEqual(self.service.licence_alerts(TODAY), [])

    def test_no_expiry_excluded(self):
        self.make_driver()
        self.assertEqual(self.service.licence_alerts(TODAY), [])

    def test_sorted_by_expiry(self):
        self.make_driver(name="Later (fictional)",
                         licence_expiry=offset(30))
        self.make_driver(name="Sooner (fictional)",
                         licence_expiry=offset(-2))
        self.make_driver(name="Middle (fictional)",
                         licence_expiry=offset(10))
        rows = self.service.licence_alerts(TODAY)
        self.assertEqual(
            [row["days_left"] for row in rows], [-2, 10, 30])

    def test_bad_within_days_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.licence_alerts(TODAY, within_days=-1)
        with self.assertRaises(ValidationError):
            self.service.licence_alerts(TODAY, within_days=True)


class FuelEfficiencyTests(ServiceTestCase):
    def fill(self, vehicle, days, odometer, volume_ml, cost=1000,
             full=False):
        return self.service.record_fuel(
            vehicle.id, offset(days), odometer, volume_ml, cost,
            full_tank=full)

    def test_two_full_tanks(self):
        vehicle = self.make_vehicle()
        self.fill(vehicle, -20, 10000, 40000, cost=6000, full=True)
        self.fill(vehicle, -5, 11000, 35000, cost=5250, full=True)
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["fills"], 2)
        self.assertEqual(result["distance_km"], 1000)
        self.assertEqual(result["volume_ml"], 35000)
        self.assertEqual(result["ml_per_100km"], 3500)
        self.assertEqual(result["cost_cents"], 5250)

    def test_partial_fill_between_full_tanks_counts(self):
        vehicle = self.make_vehicle()
        self.fill(vehicle, -20, 10000, 40000, cost=6000, full=True)
        self.fill(vehicle, -10, 10500, 10000, cost=1500)
        self.fill(vehicle, -5, 11000, 30000, cost=4500, full=True)
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["volume_ml"], 40000)
        self.assertEqual(result["ml_per_100km"], 4000)
        self.assertEqual(result["cost_cents"], 6000)

    def test_fills_outside_window_excluded(self):
        vehicle = self.make_vehicle()
        self.fill(vehicle, -30, 9000, 20000, cost=3000)          # before
        self.fill(vehicle, -20, 10000, 40000, cost=6000, full=True)
        self.fill(vehicle, -5, 11000, 35000, cost=5250, full=True)
        self.fill(vehicle, -1, 11500, 10000, cost=1500)          # after
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["fills"], 4)
        self.assertEqual(result["volume_ml"], 35000)
        self.assertEqual(result["cost_cents"], 5250)
        self.assertEqual(result["distance_km"], 1000)

    def test_three_full_tanks_window_first_to_last(self):
        vehicle = self.make_vehicle()
        self.fill(vehicle, -30, 10000, 40000, cost=6000, full=True)
        self.fill(vehicle, -20, 11000, 35000, cost=5250, full=True)
        self.fill(vehicle, -5, 12000, 45000, cost=6750, full=True)
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["distance_km"], 2000)
        self.assertEqual(result["volume_ml"], 80000)
        self.assertEqual(result["ml_per_100km"], 4000)

    def test_fewer_than_two_full_tanks(self):
        vehicle = self.make_vehicle()
        self.fill(vehicle, -20, 10000, 40000, full=True)
        self.fill(vehicle, -5, 11000, 20000)
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["fills"], 2)
        self.assertIsNone(result["ml_per_100km"])
        self.assertEqual(result["distance_km"], 0)
        self.assertEqual(result["volume_ml"], 0)
        self.assertEqual(result["cost_cents"], 0)

    def test_no_fills(self):
        vehicle = self.make_vehicle()
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["fills"], 0)
        self.assertIsNone(result["ml_per_100km"])

    def test_zero_distance_full_tanks(self):
        vehicle = self.make_vehicle()
        self.fill(vehicle, -20, 10000, 40000, full=True)
        self.fill(vehicle, -5, 10000, 5000, full=True)
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["distance_km"], 0)
        self.assertIsNone(result["ml_per_100km"])

    def test_half_up_rounding(self):
        # 996 ml over 800 km = 124.5 ml/100km -> 125 half-up
        # (banker's rounding would give 124).
        vehicle = self.make_vehicle()
        self.fill(vehicle, -20, 10000, 40000, full=True)
        self.fill(vehicle, -5, 10800, 996, full=True)
        result = self.service.fuel_efficiency(vehicle.id)
        self.assertEqual(result["ml_per_100km"], 125)

    def test_unknown_vehicle(self):
        with self.assertRaises(NotFoundError):
            self.service.fuel_efficiency(999)


class VehicleCostsTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.vehicle = self.make_vehicle(odometer_km=9000)
        self.service.record_fuel(
            self.vehicle.id, offset(-20), 10000, 40000, 6000, full_tank=True)
        self.service.record_maintenance(
            self.vehicle.id, offset(-10), 10500, "Oil", 15000)
        self.service.record_fuel(
            self.vehicle.id, offset(-5), 11000, 35000, 5250, full_tank=True)
        self.service.record_expense(
            self.vehicle.id, offset(-15), "insurance", 120000)
        self.service.record_expense(
            self.vehicle.id, offset(-2), "toll", 1500)
        self.service.record_expense(
            self.vehicle.id, offset(-1), "toll", 500)

    def test_totals(self):
        costs = self.service.vehicle_costs(self.vehicle.id)
        self.assertEqual(costs["fuel_cents"], 11250)
        self.assertEqual(costs["maintenance_cents"], 15000)
        self.assertEqual(costs["expenses_cents"], 122000)
        self.assertEqual(costs["total_cents"], 148250)

    def test_expense_by_category(self):
        costs = self.service.vehicle_costs(self.vehicle.id)
        self.assertEqual(costs["expense_by_category"],
                         {"insurance": 120000, "toll": 2000})

    def test_distance_and_cents_per_km(self):
        costs = self.service.vehicle_costs(self.vehicle.id)
        self.assertEqual(costs["distance_km"], 1000)
        # 148250 / 1000 = 148.25 -> 148
        self.assertEqual(costs["cents_per_km"], 148)

    def test_date_range_inclusive(self):
        costs = self.service.vehicle_costs(
            self.vehicle.id, offset(-10), offset(-5))
        self.assertEqual(costs["maintenance_cents"], 15000)
        self.assertEqual(costs["fuel_cents"], 5250)
        self.assertEqual(costs["expenses_cents"], 0)
        self.assertEqual(costs["expense_by_category"], {})
        self.assertEqual(costs["distance_km"], 500)

    def test_open_ended_range(self):
        costs = self.service.vehicle_costs(self.vehicle.id, offset(-2))
        self.assertEqual(costs["expenses_cents"], 2000)
        self.assertEqual(costs["fuel_cents"], 0)

    def test_empty_vehicle(self):
        vehicle = self.make_vehicle()
        costs = self.service.vehicle_costs(vehicle.id)
        self.assertEqual(costs["total_cents"], 0)
        self.assertEqual(costs["distance_km"], 0)
        self.assertIsNone(costs["cents_per_km"])

    def test_single_reading_distance_zero(self):
        vehicle = self.make_vehicle()
        self.service.record_fuel(vehicle.id, TODAY, 1000, 30000, 4500)
        costs = self.service.vehicle_costs(vehicle.id)
        self.assertEqual(costs["distance_km"], 0)
        self.assertIsNone(costs["cents_per_km"])

    def test_cents_per_km_half_up(self):
        # Total 20100 over 200 km = 100.5 -> 101 half-up.
        vehicle = self.make_vehicle()
        self.service.record_fuel(vehicle.id, offset(-2), 1000, 30000, 10000)
        self.service.record_fuel(vehicle.id, offset(-1), 1200, 30000, 10100)
        costs = self.service.vehicle_costs(vehicle.id)
        self.assertEqual(costs["distance_km"], 200)
        self.assertEqual(costs["cents_per_km"], 101)

    def test_start_after_end_rejected(self):
        with self.assertRaises(ValidationError):
            self.service.vehicle_costs(
                self.vehicle.id, offset(1), offset(-1))

    def test_unknown_vehicle(self):
        with self.assertRaises(NotFoundError):
            self.service.vehicle_costs(999)


class DashboardTests(ServiceTestCase):
    def test_empty_dashboard(self):
        data = self.service.dashboard(TODAY)
        self.assertEqual(data["counts"]["vehicles"], 0)
        self.assertEqual(data["overdue_plans"], 0)
        self.assertEqual(data["due_soon_plans"], 0)
        self.assertEqual(data["licence_alerts"], 0)
        self.assertEqual(data["total_fuel_cents"], 0)
        self.assertEqual(data["total_maintenance_cents"], 0)
        self.assertEqual(data["total_expenses_cents"], 0)
        self.assertEqual(data["vehicles_in_maintenance"], 0)

    def test_dashboard_aggregates(self):
        vehicle = self.make_vehicle()
        other = self.make_vehicle()
        self.store.set_vehicle_status(other.id, "maintenance")
        self.service.create_plan(
            vehicle.id, "Oil", interval_days=30,
            last_done_date=offset(-40))                      # overdue
        self.service.create_plan(
            vehicle.id, "Inspection", interval_days=30,
            last_done_date=offset(-25))                      # due soon
        self.make_driver(licence_expiry=offset(10))          # alert
        self.service.record_fuel(vehicle.id, TODAY, 1000, 30000, 4500)
        self.service.record_maintenance(vehicle.id, TODAY, 1000, "Oil", 15000)
        self.service.record_expense(vehicle.id, TODAY, "toll", 1500)
        data = self.service.dashboard(TODAY)
        self.assertEqual(data["counts"]["vehicles"], 2)
        self.assertEqual(data["overdue_plans"], 1)
        self.assertEqual(data["due_soon_plans"], 1)
        self.assertEqual(data["licence_alerts"], 1)
        self.assertEqual(data["total_fuel_cents"], 4500)
        self.assertEqual(data["total_maintenance_cents"], 15000)
        self.assertEqual(data["total_expenses_cents"], 1500)
        self.assertEqual(data["vehicles_in_maintenance"], 1)


class SeedDemoTests(ServiceTestCase):
    def test_seed_creates_demo_fleet(self):
        result = self.service.seed_demo()
        self.assertTrue(result["seeded"])
        self.assertEqual(result["vehicles"], 3)
        self.assertEqual(result["drivers"], 3)
        self.assertEqual(result["assignments_open"], 3)
        self.assertEqual(result["plans_active"], 3)
        for plate in ("DEMO-101", "DEMO-202", "DEMO-303"):
            self.store.get_vehicle_by_plate(plate)  # must exist

    def test_seed_idempotent(self):
        self.service.seed_demo()
        result = self.service.seed_demo()
        self.assertFalse(result["seeded"])
        self.assertEqual(result["vehicles"], 3)
        self.assertEqual(len(self.store.list_vehicles()), 3)
        self.assertEqual(len(self.store.list_drivers()), 3)

    def test_seed_skipped_when_vehicle_exists(self):
        self.make_vehicle()
        result = self.service.seed_demo()
        self.assertFalse(result["seeded"])
        self.assertEqual(result["vehicles"], 1)

    def test_seed_has_overdue_and_due_soon_plans(self):
        self.service.seed_demo()
        today = date.today().isoformat()
        statuses = [row["status"] for row in self.service.due_report(today)]
        self.assertEqual(statuses.count("overdue"), 1)
        self.assertEqual(statuses.count("due_soon"), 1)

    def test_seed_fuel_efficiency(self):
        self.service.seed_demo()
        van = self.store.get_vehicle_by_plate("DEMO-101")
        result = self.service.fuel_efficiency(van.id)
        self.assertEqual(result["distance_km"], 1000)
        self.assertEqual(result["ml_per_100km"], 4000)

    def test_seed_labelled_fictional(self):
        self.service.seed_demo()
        for vehicle in self.store.list_vehicles():
            self.assertIn("Fictional", vehicle.notes)
        for driver in self.store.list_drivers():
            self.assertIn("fictional", driver.name)

    def test_seed_dashboard(self):
        self.service.seed_demo()
        data = self.service.dashboard(date.today().isoformat())
        self.assertEqual(data["overdue_plans"], 1)
        self.assertEqual(data["due_soon_plans"], 1)
        self.assertEqual(data["licence_alerts"], 1)
        self.assertEqual(data["vehicles_in_maintenance"], 1)


class EscapeTests(unittest.TestCase):
    def test_pipe_escaped(self):
        self.assertEqual(escape_md("a|b"), "a\\|b")

    def test_backslash_escaped(self):
        self.assertEqual(escape_md("a\\b"), "a\\\\b")

    def test_newline_and_tab_collapsed(self):
        self.assertEqual(escape_md("a\nb\tc\r\nd"), "a b c d")

    def test_leading_markers_escaped(self):
        self.assertEqual(escape_md("# heading"), "\\# heading")
        self.assertEqual(escape_md("> quote"), "\\> quote")
        self.assertEqual(escape_md("- item"), "\\- item")

    def test_angle_brackets_escaped(self):
        self.assertEqual(escape_md("<script>"), "\\<script\\>")

    def test_link_and_emphasis_syntax_escaped(self):
        self.assertEqual(
            escape_md("[click](http://x) *bold* _it_ `code` ![img]"),
            "\\[click\\]\\(http\\://x\\) \\*bold\\* \\_it\\_ "
            "\\`code\\` \\!\\[img\\]")

    def test_none_and_numbers(self):
        self.assertEqual(escape_md(None), "")
        self.assertEqual(escape_md(42), "42")


class ReportTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.vehicle = self.make_vehicle(
            plate="RPT-1", make="Make|Co", model="<Van>",
            odometer_km=9000, purchase_date=offset(-300),
            purchase_cents=2000000, notes="line one\n# not a heading")
        self.driver = self.make_driver(
            name="Driver <One> (fictional)", licence_number="LIC-1",
            licence_category="B", licence_expiry=offset(-3))
        self.service.assign(self.vehicle.id, self.driver.id, offset(-30),
                            odometer_start_km=9000)
        self.service.create_plan(
            self.vehicle.id, "Oil | filter", interval_days=30,
            last_done_date=offset(-40))
        self.service.record_fuel(
            self.vehicle.id, offset(-20), 10000, 40000, 6000,
            driver_id=self.driver.id, full_tank=True)
        self.service.record_fuel(
            self.vehicle.id, offset(-5), 11000, 35000, 5250,
            driver_id=self.driver.id, full_tank=True)
        self.service.record_maintenance(
            self.vehicle.id, offset(-4), 11000, "Brakes", 20000,
            vendor="Garage | Sons")
        self.service.record_expense(
            self.vehicle.id, offset(-3), "insurance", 120000)

    def test_dashboard_report(self):
        text = reports.dashboard_report(self.service, TODAY)
        self.assertIn("# FleetDesk Pro dashboard - " + TODAY, text)
        self.assertIn("| Vehicles | 1 |", text)
        self.assertIn("| Overdue plans | 1 |", text)
        self.assertIn("112.50", text)          # fuel 11250 cents
        self.assertIn("generated locally", text)

    def test_due_report_md_escapes_kind(self):
        text = reports.due_report_md(self.service, TODAY)
        self.assertIn("Oil \\| filter", text)
        self.assertIn("overdue", text)
        self.assertIn("RPT-1", text)
        self.assertIn("generated locally", text)

    def test_licence_report_escapes_name(self):
        text = reports.licence_report(self.service, TODAY)
        self.assertIn("Driver \\<One\\> \\(fictional\\)", text)
        self.assertIn("| -3 |", text)
        self.assertIn("generated locally", text)

    def test_vehicle_report_sections_and_escaping(self):
        text = reports.vehicle_report(self.service, self.vehicle.id, TODAY)
        self.assertIn("Make\\|Co", text)
        self.assertIn("\\<Van\\>", text)
        self.assertIn("line one # not a heading", text)
        self.assertNotIn("\n# not a heading", text)
        self.assertIn("## Costs (all time)", text)
        self.assertIn("## Maintenance plans", text)
        self.assertIn("## Assignments", text)
        self.assertIn("## Fuel log", text)
        self.assertIn("## Maintenance history", text)
        self.assertIn("## Expenses", text)
        self.assertIn("Garage \\| Sons", text)
        self.assertIn("generated locally", text)

    def test_vehicle_report_efficiency_and_money(self):
        text = reports.vehicle_report(self.service, self.vehicle.id, TODAY)
        self.assertIn("litres per 100 km", text)
        self.assertIn("35.0", text)            # 35000 ml -> 35.0 litres
        self.assertIn("1200.00", text)         # insurance 120000 cents
        self.assertIn("insurance", text)

    def test_vehicle_report_unknown_vehicle(self):
        with self.assertRaises(NotFoundError):
            reports.vehicle_report(self.service, 999, TODAY)

    def test_fleet_costs_report(self):
        text = reports.fleet_costs_report(self.service)
        self.assertIn("# Fleet costs - all time", text)
        self.assertIn("RPT-1", text)
        self.assertIn("Fleet total", text)
        self.assertIn("generated locally", text)

    def test_fleet_costs_report_range(self):
        text = reports.fleet_costs_report(
            self.service, offset(-10), offset(-1))
        self.assertIn(f"{offset(-10)} to {offset(-1)}", text)
        with self.assertRaises(ValidationError):
            reports.fleet_costs_report(self.service, offset(1), offset(-1))

    def test_empty_reports(self):
        empty = FleetDeskService(Store(":memory:"))
        self.assertIn("No active maintenance plans",
                      reports.due_report_md(empty, TODAY))
        self.assertIn("No active driver licences",
                      reports.licence_report(empty, TODAY))
        self.assertIn("No vehicles.",
                      reports.fleet_costs_report(empty))
        self.assertIn("| Vehicles | 0 |",
                      reports.dashboard_report(empty, TODAY))

    def test_report_bad_date_rejected(self):
        with self.assertRaises(ValidationError):
            reports.dashboard_report(self.service, "15-06-2026")
        with self.assertRaises(ValidationError):
            reports.due_report_md(self.service, None)


if __name__ == "__main__":
    unittest.main()
