"""Tests for fleetdesk.domain, fleetdesk.errors, and fleetdesk.store."""

import os
import stat
import tempfile
import unittest
from dataclasses import FrozenInstanceError

from fleetdesk.domain import (
    Assignment,
    Driver,
    Expense,
    FuelLog,
    MaintenancePlan,
    MaintenanceRecord,
    Vehicle,
    add_days,
    days_between,
    format_cents,
    format_litres,
    normalize_plate,
    validate_date,
)
from fleetdesk.errors import (
    AuthError,
    ConflictError,
    FleetDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)
from fleetdesk.store import Store


def make_vehicle(**overrides):
    fields = dict(id=None, plate="DEMO-101", make="Acme", model="Van", year=2022)
    fields.update(overrides)
    return Vehicle(**fields)


class ErrorHierarchyTests(unittest.TestCase):
    def test_subclasses(self):
        for cls in (ValidationError, NotFoundError, ConflictError,
                    StateError, AuthError):
            self.assertTrue(issubclass(cls, FleetDeskError))
            self.assertTrue(issubclass(cls, Exception))


class DateHelperTests(unittest.TestCase):
    def test_valid_date(self):
        self.assertEqual(validate_date("2026-02-28"), "2026-02-28")
        self.assertEqual(validate_date("2024-02-29"), "2024-02-29")
        self.assertEqual(validate_date("2000-01-01"), "2000-01-01")
        self.assertEqual(validate_date("2100-12-31"), "2100-12-31")

    def test_invalid_dates(self):
        for bad in ("2026-02-30", "2026-13-01", "2026-00-10", "2026-1-01",
                    "26-01-01", "2026/01/01", " 2026-01-01", "2026-01-01 ",
                    "", "1999-12-31", "2101-01-01", None, 20260101, True):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_date(bad)

    def test_add_days(self):
        self.assertEqual(add_days("2026-01-31", 1), "2026-02-01")
        self.assertEqual(add_days("2026-03-01", -1), "2026-02-28")
        self.assertEqual(add_days("2024-02-28", 1), "2024-02-29")
        self.assertEqual(add_days("2026-01-01", 365), "2027-01-01")
        self.assertEqual(add_days("2026-01-01", 0), "2026-01-01")

    def test_add_days_invalid(self):
        for args in (("2026-01-01", True), ("2026-01-01", "5"),
                     ("2026-01-01", 1.5), ("bad", 1),
                     ("2100-12-31", 1), ("2000-01-01", -1),
                     ("2026-01-01", 10**9)):
            with self.assertRaises(ValidationError, msg=repr(args)):
                add_days(*args)

    def test_days_between(self):
        self.assertEqual(days_between("2026-01-01", "2026-01-11"), 10)
        self.assertEqual(days_between("2026-01-11", "2026-01-01"), -10)
        self.assertEqual(days_between("2026-01-01", "2026-01-01"), 0)
        with self.assertRaises(ValidationError):
            days_between("2026-01-01", "nope")


class PlateTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_plate(" demo-101 "), "DEMO-101")
        self.assertEqual(normalize_plate("ab"), "AB")
        self.assertEqual(normalize_plate("X" * 20), "X" * 20)

    def test_invalid_plates(self):
        for bad in ("A", "X" * 21, "", "  ", "DE MO", "DEMO_1", "DEMO.1",
                    "--", "-", "plate!", None, 123, "AB\u202eCD",
                    "AB\x00CD"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                normalize_plate(bad)


class FormatTests(unittest.TestCase):
    def test_format_cents(self):
        self.assertEqual(format_cents(1234), "12.34")
        self.assertEqual(format_cents(0), "0.00")
        self.assertEqual(format_cents(5), "0.05")
        self.assertEqual(format_cents(100), "1.00")
        self.assertEqual(format_cents(100_000_000), "1000000.00")
        self.assertEqual(format_cents(250_000_001), "2500000.01")

    def test_format_cents_invalid(self):
        for bad in (-1, True, "1234", 12.34, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                format_cents(bad)

    def test_format_litres(self):
        self.assertEqual(format_litres(1500), "1.5")
        self.assertEqual(format_litres(1234), "1.234")
        self.assertEqual(format_litres(1000), "1.0")
        self.assertEqual(format_litres(0), "0.0")
        self.assertEqual(format_litres(1), "0.001")
        self.assertEqual(format_litres(1200), "1.2")
        self.assertEqual(format_litres(1010), "1.01")
        self.assertEqual(format_litres(2_500_000), "2500.0")

    def test_format_litres_invalid(self):
        for bad in (-1000, False, "1500", 1.5, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                format_litres(bad)


class VehicleDomainTests(unittest.TestCase):
    def test_defaults_and_normalization(self):
        v = make_vehicle(plate=" demo-101 ", make="  Acme  ")
        self.assertEqual(v.plate, "DEMO-101")
        self.assertEqual(v.make, "Acme")
        self.assertEqual(v.fuel_type, "petrol")
        self.assertEqual(v.status, "active")
        self.assertEqual(v.odometer_km, 0)
        self.assertIsNone(v.id)

    def test_frozen(self):
        with self.assertRaises(FrozenInstanceError):
            make_vehicle().plate = "OTHER-1"

    def test_year_bounds(self):
        make_vehicle(year=1950)
        make_vehicle(year=2100)
        for bad in (1949, 2101, True, "2022", 2022.0):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                make_vehicle(year=bad)

    def test_fuel_and_status_choices(self):
        for fuel in ("petrol", "diesel", "electric", "hybrid", "lpg", "other"):
            make_vehicle(fuel_type=fuel)
        for status in ("active", "maintenance", "retired"):
            make_vehicle(status=status)
        for kwargs in ({"fuel_type": "gas"}, {"fuel_type": "PETROL"},
                       {"status": "broken"}, {"status": ""}, {"status": None}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                make_vehicle(**kwargs)

    def test_odometer_bounds(self):
        make_vehicle(odometer_km=0)
        make_vehicle(odometer_km=10_000_000)
        for bad in (-1, 10_000_001, True, "100"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                make_vehicle(odometer_km=bad)

    def test_purchase_fields(self):
        make_vehicle(purchase_date="2026-01-15", purchase_cents=100_000_000)
        for kwargs in ({"purchase_date": "2026-02-30"},
                       {"purchase_date": "15-01-2026"},
                       {"purchase_cents": -1},
                       {"purchase_cents": 100_000_001},
                       {"purchase_cents": True}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                make_vehicle(**kwargs)

    def test_name_bounds_and_control_chars(self):
        make_vehicle(make="x" * 120)
        for kwargs in ({"make": ""}, {"make": "   "}, {"make": "x" * 121},
                       {"model": "Van\x07"}, {"make": "Acme\u2066"},
                       {"model": None}, {"make": 42}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                make_vehicle(**kwargs)

    def test_notes_rules(self):
        v = make_vehicle(notes="line one\nline two\ttabbed")
        self.assertIn("\n", v.notes)
        make_vehicle(notes="x" * 500)
        for bad in ("x" * 501, "bell\x07", "bidi\u202e", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                make_vehicle(notes=bad)

    def test_id_validation(self):
        make_vehicle(id=1)
        for bad in (0, -3, True, "1", 2**63):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                make_vehicle(id=bad)


class DriverDomainTests(unittest.TestCase):
    def test_defaults(self):
        d = Driver(id=None, name="Demo Driver")
        self.assertTrue(d.active)
        self.assertEqual(d.licence_expiry, "")

    def test_licence_fields(self):
        Driver(id=None, name="Demo", licence_number="AB-123",
               licence_category="B", licence_expiry="2030-05-01")
        Driver(id=None, name="Demo", licence_number="x" * 32,
               licence_category="x" * 10)
        for kwargs in ({"licence_number": "x" * 33},
                       {"licence_number": "AB 123"},
                       {"licence_number": "AB/123"},
                       {"licence_category": "x" * 11},
                       {"licence_expiry": "2030-02-30"},
                       {"licence_expiry": "01/05/2030"}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                Driver(id=None, name="Demo", **kwargs)

    def test_email_rules(self):
        Driver(id=None, name="Demo", email=" driver@example.com ")
        for bad in ("no-at-sign", "a@b@c", "@example.com", "driver@",
                    "a b@example.com", "x" * 250 + "@e.com", 42):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Driver(id=None, name="Demo", email=bad)

    def test_phone_rules(self):
        Driver(id=None, name="Demo", phone="+1 (555) 010-2030")
        for bad in ("call-me", "+", "()", "1" * 33, "555.010.2030", 123):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Driver(id=None, name="Demo", phone=bad)

    def test_active_must_be_bool(self):
        Driver(id=None, name="Demo", active=False)
        for bad in (1, 0, "yes", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Driver(id=None, name="Demo", active=bad)


class AssignmentDomainTests(unittest.TestCase):
    def test_open_ended(self):
        a = Assignment(id=None, vehicle_id=1, driver_id=2,
                       start_date="2026-01-01")
        self.assertEqual(a.end_date, "")
        self.assertIsNone(a.odometer_end_km)

    def test_closed_valid(self):
        Assignment(id=None, vehicle_id=1, driver_id=2,
                   start_date="2026-01-01", end_date="2026-01-01",
                   odometer_start_km=100, odometer_end_km=100)

    def test_invalid(self):
        base = dict(id=None, vehicle_id=1, driver_id=2,
                    start_date="2026-01-10")
        for kwargs in ({"end_date": "2026-01-09"},
                       {"odometer_start_km": 100, "odometer_end_km": 99},
                       {"vehicle_id": None}, {"driver_id": 0},
                       {"vehicle_id": True}, {"start_date": ""},
                       {"odometer_start_km": -1},
                       {"odometer_end_km": 10_000_001}):
            merged = {**base, **kwargs}
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                Assignment(**merged)


class PlanDomainTests(unittest.TestCase):
    def test_interval_variants(self):
        MaintenancePlan(id=None, vehicle_id=1, kind="Oil", interval_km=10000)
        MaintenancePlan(id=None, vehicle_id=1, kind="Inspection",
                        interval_days=365)
        MaintenancePlan(id=None, vehicle_id=1, kind="Both",
                        interval_km=1, interval_days=1)
        MaintenancePlan(id=None, vehicle_id=1, kind="Max",
                        interval_km=1_000_000, interval_days=3650)

    def test_invalid(self):
        base = dict(id=None, vehicle_id=1, kind="Oil")
        for kwargs in ({}, {"interval_km": 0}, {"interval_km": 1_000_001},
                       {"interval_days": 0}, {"interval_days": 3651},
                       {"interval_km": True}, {"interval_days": "365"},
                       {"kind": "", "interval_km": 10},
                       {"kind": "x" * 61, "interval_km": 10},
                       {"interval_km": 10, "last_done_km": -1},
                       {"interval_km": 10, "last_done_date": "2026-02-30"},
                       {"interval_km": 10, "active": 1}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                MaintenancePlan(**{**base, **kwargs})


class RecordDomainTests(unittest.TestCase):
    def test_maintenance(self):
        MaintenanceRecord(id=None, vehicle_id=1, plan_id=None,
                          date="2026-01-01", odometer_km=0, kind="Oil",
                          cost_cents=0)
        for kwargs in ({"cost_cents": -1}, {"cost_cents": 100_000_001},
                       {"kind": ""}, {"kind": "x" * 61},
                       {"plan_id": 0}, {"vendor": "x" * 121},
                       {"date": "2026-02-30"}, {"odometer_km": True}):
            base = dict(id=None, vehicle_id=1, plan_id=1, date="2026-01-01",
                        odometer_km=10, kind="Oil", cost_cents=100)
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                MaintenanceRecord(**{**base, **kwargs})

    def test_fuel(self):
        FuelLog(id=None, vehicle_id=1, driver_id=None, date="2026-01-01",
                odometer_km=0, volume_ml=1, cost_cents=1)
        FuelLog(id=None, vehicle_id=1, driver_id=2, date="2026-01-01",
                odometer_km=10_000_000, volume_ml=1_000_000,
                cost_cents=100_000_000, full_tank=True)
        base = dict(id=None, vehicle_id=1, driver_id=None,
                    date="2026-01-01", odometer_km=10, volume_ml=1000,
                    cost_cents=100)
        for kwargs in ({"volume_ml": 0}, {"volume_ml": 1_000_001},
                       {"cost_cents": 0}, {"full_tank": 1},
                       {"driver_id": -1}, {"volume_ml": True}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                FuelLog(**{**base, **kwargs})

    def test_expense(self):
        for category in ("insurance", "tax", "toll", "parking", "repair",
                         "tyres", "cleaning", "fine", "other"):
            Expense(id=None, vehicle_id=1, date="2026-01-01",
                    category=category, amount_cents=1)
        base = dict(id=None, vehicle_id=1, date="2026-01-01",
                    category="toll", amount_cents=100)
        for kwargs in ({"category": "fuel"}, {"amount_cents": 0},
                       {"amount_cents": 100_000_001},
                       {"amount_cents": "100"}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                Expense(**{**base, **kwargs})


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def add_vehicle(self, plate="DEMO-101", **kwargs):
        kwargs.setdefault("odometer_km", 10000)
        return self.store.add_vehicle(plate, "Acme", "Van", 2022, **kwargs)

    def add_driver(self, name="Demo Driver", **kwargs):
        return self.store.add_driver(name, **kwargs)


class VehicleStoreTests(StoreTestCase):
    def test_add_and_get(self):
        v = self.add_vehicle(plate=" demo-101 ", fuel_type="diesel",
                             purchase_date="2026-01-15", purchase_cents=5000)
        self.assertEqual(v.id, 1)
        self.assertEqual(v.plate, "DEMO-101")
        self.assertEqual(v.status, "active")
        self.assertTrue(v.created_at)
        self.assertEqual(self.store.get_vehicle(v.id), v)
        self.assertEqual(self.store.get_vehicle_by_plate("demo-101"), v)

    def test_duplicate_plate_case_insensitive(self):
        self.add_vehicle()
        with self.assertRaises(ConflictError):
            self.add_vehicle(plate="demo-101")
        with self.assertRaises(ConflictError):
            self.store.add_vehicle(" DEMO-101 ", "Other", "Car", 2020)
        self.assertEqual(len(self.store.list_vehicles()), 1)

    def test_get_missing_and_invalid(self):
        with self.assertRaises(NotFoundError):
            self.store.get_vehicle(999)
        with self.assertRaises(NotFoundError):
            self.store.get_vehicle_by_plate("NOPE-1")
        for bad in (0, -1, True, "1", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self.store.get_vehicle(bad)
        with self.assertRaises(ValidationError):
            self.store.get_vehicle_by_plate("bad plate!")

    def test_list_and_status_filter(self):
        a = self.add_vehicle("DEMO-101")
        b = self.add_vehicle("DEMO-102")
        self.store.set_vehicle_status(b.id, "maintenance")
        self.assertEqual([v.id for v in self.store.list_vehicles()],
                         [a.id, b.id])
        self.assertEqual(
            [v.id for v in self.store.list_vehicles(status="active")], [a.id])
        self.assertEqual(
            [v.id for v in self.store.list_vehicles(status="retired")], [])
        with self.assertRaises(ValidationError):
            self.store.list_vehicles(status="broken")

    def test_set_vehicle_status(self):
        v = self.add_vehicle()
        updated = self.store.set_vehicle_status(v.id, "retired")
        self.assertEqual(updated.status, "retired")
        self.assertEqual(self.store.get_vehicle(v.id).status, "retired")
        with self.assertRaises(NotFoundError):
            self.store.set_vehicle_status(999, "active")
        with self.assertRaises(ValidationError):
            self.store.set_vehicle_status(v.id, "gone")

    def test_advance_odometer(self):
        v = self.add_vehicle(odometer_km=10000)
        self.assertEqual(self.store.advance_odometer(v.id, 10000).odometer_km,
                         10000)
        self.assertEqual(self.store.advance_odometer(v.id, 12500).odometer_km,
                         12500)
        with self.assertRaises(StateError):
            self.store.advance_odometer(v.id, 12499)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 12500)

    def test_advance_odometer_invalid(self):
        v = self.add_vehicle()
        for bad in (-1, 10_000_001, True, "20000", 1.5, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self.store.advance_odometer(v.id, bad)
        with self.assertRaises(NotFoundError):
            self.store.advance_odometer(999, 20000)


class DriverStoreTests(StoreTestCase):
    def test_add_get_list(self):
        d = self.add_driver(licence_number="AB-123", licence_category="B",
                            licence_expiry="2030-05-01",
                            email="driver@example.com", phone="+1 555 010")
        self.assertTrue(d.active)
        self.assertEqual(self.store.get_driver(d.id), d)
        other = self.add_driver("Second Driver")
        self.store.set_driver_active(other.id, False)
        self.assertEqual(len(self.store.list_drivers()), 2)
        self.assertEqual([x.id for x in self.store.list_drivers(True)],
                         [d.id])

    def test_driver_errors(self):
        with self.assertRaises(NotFoundError):
            self.store.get_driver(999)
        with self.assertRaises(ValidationError):
            self.store.list_drivers(active_only=1)
        d = self.add_driver()
        with self.assertRaises(ValidationError):
            self.store.set_driver_active(d.id, "yes")
        with self.assertRaises(NotFoundError):
            self.store.set_driver_active(999, True)
        with self.assertRaises(ValidationError):
            self.store.add_driver("")


class AssignmentStoreTests(StoreTestCase):
    def test_add_advances_odometer(self):
        v = self.add_vehicle(odometer_km=10000)
        d = self.add_driver()
        a = self.store.add_assignment(v.id, d.id, "2026-01-01",
                                      odometer_start_km=10500)
        self.assertEqual(a.end_date, "")
        self.assertEqual(self.store.get_assignment(a.id), a)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 10500)

    def test_add_below_odometer_rejected(self):
        v = self.add_vehicle(odometer_km=10000)
        d = self.add_driver()
        with self.assertRaises(StateError):
            self.store.add_assignment(v.id, d.id, "2026-01-01",
                                      odometer_start_km=9999)
        self.assertEqual(self.store.list_assignments(), [])

    def test_add_missing_refs(self):
        v = self.add_vehicle()
        d = self.add_driver()
        with self.assertRaises(NotFoundError):
            self.store.add_assignment(999, d.id, "2026-01-01")
        with self.assertRaises(NotFoundError):
            self.store.add_assignment(v.id, 999, "2026-01-01")

    def test_list_filters(self):
        v1 = self.add_vehicle("DEMO-101")
        v2 = self.add_vehicle("DEMO-102")
        d1 = self.add_driver("Driver One")
        d2 = self.add_driver("Driver Two")
        a1 = self.store.add_assignment(v1.id, d1.id, "2026-01-01",
                                       odometer_start_km=10000)
        a2 = self.store.add_assignment(v2.id, d1.id, "2026-02-01",
                                       odometer_start_km=10000)
        a3 = self.store.add_assignment(v1.id, d2.id, "2026-03-01",
                                       odometer_start_km=10000)
        self.assertEqual([a.id for a in self.store.list_assignments()],
                         [a1.id, a2.id, a3.id])
        self.assertEqual(
            [a.id for a in self.store.list_assignments(vehicle_id=v1.id)],
            [a1.id, a3.id])
        self.assertEqual(
            [a.id for a in self.store.list_assignments(driver_id=d1.id)],
            [a1.id, a2.id])
        self.assertEqual(
            [a.id for a in self.store.list_assignments(v1.id, d2.id)],
            [a3.id])
        with self.assertRaises(ValidationError):
            self.store.list_assignments(vehicle_id="1")

    def test_close_assignment(self):
        v = self.add_vehicle(odometer_km=10000)
        d = self.add_driver()
        a = self.store.add_assignment(v.id, d.id, "2026-01-01",
                                      odometer_start_km=10000)
        closed = self.store.close_assignment(a.id, "2026-02-01", 11200)
        self.assertEqual(closed.end_date, "2026-02-01")
        self.assertEqual(closed.odometer_end_km, 11200)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 11200)
        with self.assertRaises(StateError):
            self.store.close_assignment(a.id, "2026-03-01", 12000)

    def test_close_assignment_invalid(self):
        v = self.add_vehicle(odometer_km=10000)
        d = self.add_driver()
        a = self.store.add_assignment(v.id, d.id, "2026-02-01",
                                      odometer_start_km=10000)
        with self.assertRaises(ValidationError):
            self.store.close_assignment(a.id, "2026-01-01", 11000)
        with self.assertRaises(ValidationError):
            self.store.close_assignment(a.id, "2026-03-01", 9999)
        with self.assertRaises(ValidationError):
            self.store.close_assignment(a.id, "not-a-date", 11000)
        with self.assertRaises(NotFoundError):
            self.store.close_assignment(999, "2026-03-01", 11000)
        # Still open after the failures.
        self.assertEqual(self.store.get_assignment(a.id).end_date, "")

    def test_close_below_vehicle_odometer(self):
        v = self.add_vehicle(odometer_km=10000)
        d = self.add_driver()
        a = self.store.add_assignment(v.id, d.id, "2026-01-01",
                                      odometer_start_km=10000)
        self.store.advance_odometer(v.id, 13000)
        with self.assertRaises(StateError):
            self.store.close_assignment(a.id, "2026-02-01", 12000)


class PlanStoreTests(StoreTestCase):
    def test_add_get_list(self):
        v = self.add_vehicle()
        p = self.store.add_plan(v.id, "Oil change", interval_km=10000,
                                interval_days=180,
                                last_done_date="2026-01-01",
                                last_done_km=5000)
        self.assertTrue(p.active)
        self.assertEqual(self.store.get_plan(p.id), p)
        other = self.store.add_plan(v.id, "Inspection", interval_days=365)
        self.store.set_plan_active(other.id, False)
        self.assertEqual(len(self.store.list_plans()), 2)
        self.assertEqual([x.id for x in self.store.list_plans(v.id, True)],
                         [p.id])
        self.assertEqual(self.store.list_plans(vehicle_id=999), [])

    def test_plan_errors(self):
        v = self.add_vehicle()
        with self.assertRaises(NotFoundError):
            self.store.add_plan(999, "Oil", interval_km=10000)
        with self.assertRaises(ValidationError):
            self.store.add_plan(v.id, "Oil")
        with self.assertRaises(NotFoundError):
            self.store.get_plan(999)
        with self.assertRaises(ValidationError):
            self.store.list_plans(active_only="yes")

    def test_update_plan_done(self):
        v = self.add_vehicle(odometer_km=50000)
        p = self.store.add_plan(v.id, "Oil", interval_km=10000)
        # Historical baseline below the current odometer is allowed.
        updated = self.store.update_plan_done(p.id, "2025-06-01", 40000)
        self.assertEqual(updated.last_done_date, "2025-06-01")
        self.assertEqual(updated.last_done_km, 40000)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 50000)
        with self.assertRaises(ValidationError):
            self.store.update_plan_done(p.id, "2025-13-01", 40000)
        with self.assertRaises(ValidationError):
            self.store.update_plan_done(p.id, "2025-06-01", True)
        with self.assertRaises(NotFoundError):
            self.store.update_plan_done(999, "2025-06-01", 40000)


class MaintenanceStoreTests(StoreTestCase):
    def test_add_advances_odometer(self):
        v = self.add_vehicle(odometer_km=10000)
        p = self.store.add_plan(v.id, "Oil", interval_km=10000)
        r = self.store.add_maintenance(v.id, p.id, "2026-01-10", 10800,
                                       "Oil change", 7500, vendor="Garage")
        self.assertEqual(r.plan_id, p.id)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 10800)
        r2 = self.store.add_maintenance(v.id, None, "2026-01-11", 10800,
                                        "Check", 0)
        self.assertIsNone(r2.plan_id)
        self.assertEqual([x.id for x in self.store.list_maintenance(v.id)],
                         [r.id, r2.id])
        self.assertEqual(len(self.store.list_maintenance()), 2)

    def test_maintenance_errors(self):
        v = self.add_vehicle(odometer_km=10000)
        with self.assertRaises(StateError):
            self.store.add_maintenance(v.id, None, "2026-01-10", 9999,
                                       "Oil", 100)
        with self.assertRaises(NotFoundError):
            self.store.add_maintenance(999, None, "2026-01-10", 10000,
                                       "Oil", 100)
        with self.assertRaises(NotFoundError):
            self.store.add_maintenance(v.id, 999, "2026-01-10", 10000,
                                       "Oil", 100)
        self.assertEqual(self.store.list_maintenance(), [])
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 10000)


class FuelStoreTests(StoreTestCase):
    def test_add_and_filters(self):
        v = self.add_vehicle(odometer_km=10000)
        d = self.add_driver()
        f1 = self.store.add_fuel(v.id, d.id, "2026-01-05", 10400, 40000,
                                 6000, full_tank=True)
        f2 = self.store.add_fuel(v.id, None, "2026-01-20", 10900, 35000,
                                 5250)
        self.assertTrue(f1.full_tank)
        self.assertFalse(f2.full_tank)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 10900)
        self.assertEqual([f.id for f in self.store.list_fuel(v.id)],
                         [f1.id, f2.id])
        self.assertEqual(
            [f.id for f in self.store.list_fuel(driver_id=d.id)], [f1.id])
        self.assertEqual(len(self.store.list_fuel()), 2)

    def test_fuel_errors(self):
        v = self.add_vehicle(odometer_km=10000)
        with self.assertRaises(StateError):
            self.store.add_fuel(v.id, None, "2026-01-05", 9000, 1000, 100)
        with self.assertRaises(NotFoundError):
            self.store.add_fuel(v.id, 999, "2026-01-05", 10000, 1000, 100)
        with self.assertRaises(NotFoundError):
            self.store.add_fuel(999, None, "2026-01-05", 10000, 1000, 100)
        with self.assertRaises(ValidationError):
            self.store.add_fuel(v.id, None, "2026-01-05", 10000, 0, 100)
        self.assertEqual(self.store.list_fuel(), [])


class ExpenseStoreTests(StoreTestCase):
    def test_add_and_filters(self):
        v = self.add_vehicle()
        e1 = self.store.add_expense(v.id, "2026-01-01", "insurance", 120000)
        e2 = self.store.add_expense(v.id, "2026-01-02", "toll", 450,
                                    vendor="Toll Co")
        self.assertEqual([e.id for e in self.store.list_expenses(v.id)],
                         [e1.id, e2.id])
        self.assertEqual(
            [e.id for e in self.store.list_expenses(category="toll")],
            [e2.id])
        self.assertEqual(
            [e.id for e in self.store.list_expenses(v.id, "insurance")],
            [e1.id])
        with self.assertRaises(ValidationError):
            self.store.list_expenses(category="fuel")

    def test_expense_errors(self):
        with self.assertRaises(NotFoundError):
            self.store.add_expense(999, "2026-01-01", "toll", 100)
        v = self.add_vehicle()
        with self.assertRaises(ValidationError):
            self.store.add_expense(v.id, "2026-01-01", "toll", 0)


class CountsTests(StoreTestCase):
    def test_counts_empty(self):
        self.assertEqual(
            self.store.counts(),
            {"vehicles": 0, "vehicles_active": 0, "drivers": 0,
             "drivers_active": 0, "assignments_open": 0, "plans_active": 0})

    def test_counts_populated(self):
        v1 = self.add_vehicle("DEMO-101")
        v2 = self.add_vehicle("DEMO-102")
        self.store.set_vehicle_status(v2.id, "maintenance")
        d1 = self.add_driver("Driver One")
        d2 = self.add_driver("Driver Two")
        self.store.set_driver_active(d2.id, False)
        a = self.store.add_assignment(v1.id, d1.id, "2026-01-01",
                                      odometer_start_km=10000)
        self.store.add_assignment(v1.id, d1.id, "2026-02-01",
                                  end_date="2026-02-28",
                                  odometer_start_km=10000)
        self.store.add_plan(v1.id, "Oil", interval_km=10000)
        p2 = self.store.add_plan(v1.id, "Inspection", interval_days=365)
        self.store.set_plan_active(p2.id, False)
        counts = self.store.counts()
        self.assertEqual(counts["vehicles"], 2)
        self.assertEqual(counts["vehicles_active"], 1)
        self.assertEqual(counts["drivers"], 2)
        self.assertEqual(counts["drivers_active"], 1)
        self.assertEqual(counts["assignments_open"], 1)
        self.assertEqual(counts["plans_active"], 1)
        self.store.close_assignment(a.id, "2026-03-01", 11000)
        self.assertEqual(self.store.counts()["assignments_open"], 0)


class TransactionTests(StoreTestCase):
    def test_rollback_on_exception(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.add_vehicle()
                raise RuntimeError("boom")
        self.assertEqual(self.store.list_vehicles(), [])
        # Store still usable afterwards.
        self.add_vehicle()
        self.assertEqual(len(self.store.list_vehicles()), 1)

    def test_commit(self):
        with self.store.transaction():
            self.add_vehicle()
            self.add_driver()
        self.assertEqual(self.store.counts()["vehicles"], 1)
        self.assertEqual(self.store.counts()["drivers"], 1)

    def test_nested_savepoint_rollback(self):
        with self.store.transaction():
            self.add_vehicle("DEMO-101")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.add_vehicle("DEMO-102")
                    raise RuntimeError("inner boom")
            self.add_vehicle("DEMO-103")
        plates = [v.plate for v in self.store.list_vehicles()]
        self.assertEqual(plates, ["DEMO-101", "DEMO-103"])

    def test_nested_inner_commit_outer_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self.add_vehicle()
                raise RuntimeError("outer boom")
        self.assertEqual(self.store.list_vehicles(), [])

    def test_failed_record_rolls_back_odometer(self):
        v = self.add_vehicle(odometer_km=10000)
        with self.assertRaises(NotFoundError):
            # Bad plan id: nothing inserted, odometer unchanged.
            self.store.add_maintenance(v.id, 999, "2026-01-10", 20000,
                                       "Oil", 100)
        self.assertEqual(self.store.get_vehicle(v.id).odometer_km, 10000)
        self.assertEqual(self.store.list_maintenance(), [])


class AuditLogTests(StoreTestCase):
    def audit_rows(self):
        return self.store._conn.execute(
            "SELECT table_name, record_id, action FROM audit_log ORDER BY id"
        ).fetchall()

    def test_audit_records_table_record_action_only(self):
        columns = [row[1] for row in self.store._conn.execute(
            "PRAGMA table_info(audit_log)").fetchall()]
        self.assertEqual(columns, ["id", "table_name", "record_id", "action"])

    def test_audit_entries(self):
        v = self.add_vehicle(odometer_km=10000)
        self.store.set_vehicle_status(v.id, "maintenance")
        self.store.advance_odometer(v.id, 11000)
        d = self.add_driver()
        self.store.add_fuel(v.id, d.id, "2026-01-05", 11500, 10000, 1500)
        rows = [(r[0], r[1], r[2]) for r in self.audit_rows()]
        self.assertEqual(rows, [
            ("vehicles", v.id, "insert"),
            ("vehicles", v.id, "update"),
            ("vehicles", v.id, "update"),
            ("drivers", d.id, "insert"),
            ("fuel_logs", 1, "insert"),
            ("vehicles", v.id, "update"),  # odometer advance
        ])

    def test_no_audit_on_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.add_vehicle()
                raise RuntimeError("boom")
        self.assertEqual(self.audit_rows(), [])

    def test_no_audit_for_equal_odometer(self):
        v = self.add_vehicle(odometer_km=10000)
        before = len(self.audit_rows())
        self.store.advance_odometer(v.id, 10000)
        self.assertEqual(len(self.audit_rows()), before)


class StoreLifecycleTests(unittest.TestCase):
    def test_context_manager_and_close(self):
        with Store(":memory:") as store:
            store.add_vehicle("DEMO-101", "Acme", "Van", 2022)
            self.assertEqual(store.counts()["vehicles"], 1)
        store.close()  # idempotent
        with self.assertRaises(StateError):
            store.list_vehicles()
        with self.assertRaises(StateError):
            with store.transaction():
                pass

    def test_invalid_path(self):
        for bad in ("", None, 42, True):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Store(bad)

    def test_file_db_permissions_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fleet.db")
            with Store(path) as store:
                store.add_vehicle("DEMO-101", "Acme", "Van", 2022)
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)
            with Store(path) as store:
                self.assertEqual(store.counts()["vehicles"], 1)
                journal = store._conn.execute(
                    "PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(journal.lower(), "wal")
                fk = store._conn.execute(
                    "PRAGMA foreign_keys").fetchone()[0]
                self.assertEqual(fk, 1)


if __name__ == "__main__":
    unittest.main()
