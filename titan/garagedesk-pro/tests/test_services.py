"""Tests for garagedesk.services (Builder B).

Each test runs against a fresh in-memory store.  Money expectations
are integer cents; the seeded settings are 18% tax (1800 bps) and a
250.00/hour labor rate unless a test changes them.
"""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from garagedesk import services as svc
from garagedesk.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from garagedesk.store import Store


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    # -- fixture helpers -------------------------------------------------
    def customer(self, name="Dana Levi", **kwargs):
        return svc.create_customer(self.store, name, **kwargs)

    def vehicle(self, customer_id=None, plate="12-345-67", **kwargs):
        if customer_id is None:
            customer_id = self.customer()["id"]
        kwargs.setdefault("odometer_km", 50000)
        return svc.create_vehicle(self.store, customer_id, plate, **kwargs)

    def mechanic(self, name="Maya Cohen", **kwargs):
        return svc.create_mechanic(self.store, name, **kwargs)

    def bay(self, name="Bay 1", **kwargs):
        return svc.create_bay(self.store, name, **kwargs)

    def part(self, sku="OF-100", **kwargs):
        kwargs.setdefault("unit_cost", "18")
        kwargs.setdefault("unit_price", "35")
        kwargs.setdefault("stock_qty", 10)
        return svc.create_part(self.store, sku, "Oil filter", **kwargs)

    def work_order(self, vehicle_id=None, **kwargs):
        if vehicle_id is None:
            vehicle_id = self.vehicle()["id"]
        return svc.create_work_order(self.store, vehicle_id, **kwargs)

    def ready_work_order(self, vehicle_id=None, unit_price="100"):
        wo = self.work_order(vehicle_id)
        svc.add_work_order_line(
            self.store, wo["id"], "service", "Inspection",
            unit_price=unit_price,
        )
        for status in ("approved", "in_progress", "quality_check", "ready"):
            svc.set_work_order_status(self.store, wo["id"], status)
        return svc.get_work_order(self.store, wo["id"])

    def delivered_work_order(self, vehicle_id=None, **deliver_kwargs):
        wo = self.ready_work_order(vehicle_id)
        deliver_kwargs.setdefault("odometer_out_km", 50010)
        deliver_kwargs.setdefault("on_date", "2026-01-10")
        return svc.deliver_work_order(self.store, wo["id"], **deliver_kwargs)


class SettingsTests(ServiceTestCase):
    def test_defaults_are_typed(self):
        settings = svc.get_settings(self.store)
        self.assertEqual(settings["business_name"], "GarageDesk Workshop")
        self.assertEqual(settings["currency"], "ILS")
        self.assertEqual(settings["tax_rate_bps"], 1800)
        self.assertEqual(settings["labor_rate_cents"], 25000)
        self.assertEqual(settings["labor_rate_display"], "250.00")
        self.assertEqual(settings["warranty_days"], 90)
        self.assertEqual(settings["warranty_km"], 5000)
        self.assertEqual(settings["service_reminder_days"], 30)
        self.assertEqual(settings["low_stock_threshold"], 5)

    def test_update_business_name_and_currency(self):
        svc.update_setting(self.store, "business_name", "  Demo Garage  ")
        settings = svc.update_setting(self.store, "currency", "usd")
        self.assertEqual(settings["business_name"], "Demo Garage")
        self.assertEqual(settings["currency"], "USD")

    def test_update_numeric_settings(self):
        svc.update_setting(self.store, "tax_rate_bps", "1700")
        svc.update_setting(self.store, "labor_rate_cents", 30000)
        svc.update_setting(self.store, "warranty_days", 180)
        settings = svc.get_settings(self.store)
        self.assertEqual(settings["tax_rate_bps"], 1700)
        self.assertEqual(settings["labor_rate_cents"], 30000)
        self.assertEqual(settings["warranty_days"], 180)

    def test_unknown_key_rejected(self):
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "nope", "1")

    def test_tax_rate_range(self):
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "tax_rate_bps", 10001)
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "tax_rate_bps", -1)
        svc.update_setting(self.store, "tax_rate_bps", 0)
        svc.update_setting(self.store, "tax_rate_bps", 10000)

    def test_negative_labor_rate_rejected(self):
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "labor_rate_cents", -100)

    def test_service_reminder_range(self):
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "service_reminder_days", 366)
        svc.update_setting(self.store, "service_reminder_days", 365)

    def test_currency_must_be_three_letters(self):
        for bad in ("US", "USDD", "U1D", ""):
            with self.assertRaises(ValidationError):
                svc.update_setting(self.store, "currency", bad)

    def test_business_name_required(self):
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "business_name", "   ")


class CustomerVehicleTests(ServiceTestCase):
    def test_create_and_get_customer(self):
        customer = self.customer(kind="fleet", email="a@example.com")
        fetched = svc.get_customer(self.store, customer["id"])
        self.assertEqual(fetched["full_name"], "Dana Levi")
        self.assertEqual(fetched["kind"], "fleet")
        self.assertEqual(fetched["active"], 1)

    def test_customer_validation(self):
        with self.assertRaises(ValidationError):
            svc.create_customer(self.store, "")
        with self.assertRaises(ValidationError):
            svc.create_customer(self.store, "X", kind="vip")
        with self.assertRaises(ValidationError):
            svc.create_customer(self.store, "X", email="not-an-email")
        with self.assertRaises(ValidationError):
            svc.create_customer(self.store, "X", phone="call me!")

    def test_list_customers_filters(self):
        self.customer("Alpha")
        beta = self.customer("Beta", kind="business")
        svc.set_customer_active(self.store, beta["id"], False)
        self.assertEqual(len(svc.list_customers(self.store)), 2)
        active = svc.list_customers(self.store, active_only=True)
        self.assertEqual([c["full_name"] for c in active], ["Alpha"])
        business = svc.list_customers(self.store, kind="business")
        self.assertEqual([c["full_name"] for c in business], ["Beta"])
        with self.assertRaises(ValidationError):
            svc.list_customers(self.store, kind="vip")

    def test_get_missing_customer(self):
        with self.assertRaises(NotFoundError):
            svc.get_customer(self.store, 999)

    def test_create_vehicle_normalizes_plate(self):
        vehicle = self.vehicle(plate="ab 12-34", make="Toyota", year=2019)
        self.assertEqual(vehicle["plate"], "AB12-34")
        by_plate = svc.get_vehicle_by_plate(self.store, "ab12-34")
        self.assertEqual(by_plate["id"], vehicle["id"])
        self.assertEqual(by_plate["customer_name"], "Dana Levi")

    def test_duplicate_plate_conflicts(self):
        customer = self.customer()
        self.vehicle(customer["id"], plate="12-345-67")
        with self.assertRaises(ConflictError):
            self.vehicle(customer["id"], plate=" 12-345-67 ")

    def test_vehicle_requires_existing_customer(self):
        with self.assertRaises(NotFoundError):
            svc.create_vehicle(self.store, 999, "12-345-67")

    def test_vehicle_year_range(self):
        customer = self.customer()
        with self.assertRaises(ValidationError):
            self.vehicle(customer["id"], year=1949)
        with self.assertRaises(ValidationError):
            self.vehicle(customer["id"], year=2101)
        vehicle = self.vehicle(customer["id"], year=1950)
        self.assertEqual(vehicle["year"], 1950)

    def test_vehicle_bad_plate_and_odometer(self):
        customer = self.customer()
        with self.assertRaises(ValidationError):
            self.vehicle(customer["id"], plate="!")
        with self.assertRaises(ValidationError):
            self.vehicle(customer["id"], odometer_km=-5)

    def test_list_vehicles_filters(self):
        first = self.customer("First")
        second = self.customer("Second")
        self.vehicle(first["id"], plate="11-111-11")
        inactive = self.vehicle(second["id"], plate="22-222-22")
        svc.set_vehicle_active(self.store, inactive["id"], 0)
        self.assertEqual(len(svc.list_vehicles(self.store)), 2)
        self.assertEqual(
            len(svc.list_vehicles(self.store, customer_id=first["id"])), 1
        )
        self.assertEqual(
            len(svc.list_vehicles(self.store, active_only=True)), 1
        )

    def test_update_odometer_never_decreases(self):
        vehicle = self.vehicle(odometer_km=50000)
        updated = svc.update_odometer(self.store, vehicle["id"], 50100)
        self.assertEqual(updated["odometer_km"], 50100)
        svc.update_odometer(self.store, vehicle["id"], 50100)  # equal is fine
        with self.assertRaises(ValidationError):
            svc.update_odometer(self.store, vehicle["id"], 50099)


class MechanicBayPartTests(ServiceTestCase):
    def test_mechanic_default_rate_from_settings(self):
        mechanic = self.mechanic()
        self.assertEqual(mechanic["hourly_rate_cents"], 25000)
        self.assertEqual(mechanic["hourly_rate_display"], "250.00")
        svc.update_setting(self.store, "labor_rate_cents", 31000)
        other = self.mechanic("Yossi Bar")
        self.assertEqual(other["hourly_rate_cents"], 31000)

    def test_mechanic_explicit_rate_and_validation(self):
        mechanic = self.mechanic(hourly_rate="300.50", role="senior")
        self.assertEqual(mechanic["hourly_rate_cents"], 30050)
        with self.assertRaises(ValidationError):
            self.mechanic("Bad Role", role="boss")
        with self.assertRaises(ValidationError):
            self.mechanic("Negative", hourly_rate="-1")

    def test_mechanic_list_and_active(self):
        maya = self.mechanic()
        self.mechanic("Yossi Bar")
        svc.set_mechanic_active(self.store, maya["id"], False)
        self.assertEqual(len(svc.list_mechanics(self.store)), 2)
        self.assertEqual(
            len(svc.list_mechanics(self.store, active_only=True)), 1
        )
        with self.assertRaises(NotFoundError):
            svc.get_mechanic(self.store, 999)

    def test_bay_unique_name_case_insensitive(self):
        bay = self.bay("Bay 1", kind="pit")
        self.assertEqual(bay["kind"], "pit")
        with self.assertRaises(ConflictError):
            self.bay("bay 1")
        with self.assertRaises(ValidationError):
            self.bay("Bay 2", kind="roof")

    def test_bay_list_and_active(self):
        bay = self.bay()
        self.bay("Bay 2", kind="alignment")
        svc.set_bay_active(self.store, bay["id"], 0)
        self.assertEqual(len(svc.list_bays(self.store)), 2)
        self.assertEqual(len(svc.list_bays(self.store, active_only=True)), 1)

    def test_create_part_records_initial_stock_movement(self):
        part = self.part(stock_qty=7)
        self.assertEqual(part["unit_cost_cents"], 1800)
        self.assertEqual(part["unit_price_cents"], 3500)
        self.assertEqual(part["unit_price_display"], "35.00")
        self.assertEqual(part["reorder_level"], 5)  # settings threshold
        movements = self.store.all(
            "SELECT * FROM stock_movements WHERE part_id = ?", (part["id"],)
        )
        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0]["delta_qty"], 7)
        self.assertEqual(movements[0]["reason"], "initial_stock")

    def test_create_part_zero_stock_no_movement(self):
        part = self.part(stock_qty=0)
        movements = self.store.all(
            "SELECT * FROM stock_movements WHERE part_id = ?", (part["id"],)
        )
        self.assertEqual(movements, [])

    def test_part_duplicate_sku_conflicts(self):
        self.part("OF-100")
        with self.assertRaises(ConflictError):
            self.part("of-100")
        fetched = svc.get_part_by_sku(self.store, "of-100")
        self.assertEqual(fetched["sku"], "OF-100")
        with self.assertRaises(NotFoundError):
            svc.get_part_by_sku(self.store, "NOPE-1")

    def test_part_validation(self):
        with self.assertRaises(ValidationError):
            svc.create_part(self.store, "", "Name")
        with self.assertRaises(ValidationError):
            self.part(unit_price="-1")
        with self.assertRaises(ValidationError):
            self.part(stock_qty=-1)
        with self.assertRaises(ValidationError):
            self.part(reorder_level=-1)

    def test_list_parts_low_stock(self):
        self.part("A-1", stock_qty=3, reorder_level=5)
        self.part("B-2", stock_qty=9, reorder_level=5)
        inactive = self.part("C-3", stock_qty=0, reorder_level=5)
        svc.set_part_active(self.store, inactive["id"], False)
        low = svc.list_parts(self.store, low_stock_only=True)
        self.assertEqual([p["sku"] for p in low], ["A-1", "C-3"])
        self.assertTrue(low[0]["low_stock"])
        active = svc.list_parts(self.store, active_only=True)
        self.assertEqual([p["sku"] for p in active], ["A-1", "B-2"])

    def test_adjust_stock_up_and_down(self):
        part = self.part(stock_qty=10)
        updated = svc.adjust_stock(self.store, part["id"], 5, "delivery")
        self.assertEqual(updated["stock_qty"], 15)
        updated = svc.adjust_stock(
            self.store, part["id"], -15, "write_off", moved_on="2026-01-05"
        )
        self.assertEqual(updated["stock_qty"], 0)
        movements = self.store.all(
            "SELECT * FROM stock_movements WHERE part_id = ? ORDER BY id",
            (part["id"],),
        )
        self.assertEqual([m["delta_qty"] for m in movements], [10, 5, -15])
        self.assertEqual(movements[-1]["moved_on"], "2026-01-05")

    def test_adjust_stock_never_negative(self):
        part = self.part(stock_qty=2)
        with self.assertRaises(ConflictError):
            svc.adjust_stock(self.store, part["id"], -3, "sale")
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 2)

    def test_adjust_stock_validation(self):
        part = self.part()
        with self.assertRaises(ValidationError):
            svc.adjust_stock(self.store, part["id"], 0, "noop")
        with self.assertRaises(ValidationError):
            svc.adjust_stock(self.store, part["id"], 1, "")
        with self.assertRaises(NotFoundError):
            svc.adjust_stock(self.store, 999, 1, "delivery")


class AppointmentTests(ServiceTestCase):
    def book(self, vehicle_id, starts="2026-02-02 09:00",
             ends="2026-02-02 10:00", **kwargs):
        return svc.create_appointment(
            self.store, vehicle_id, starts, ends, **kwargs
        )

    def test_create_appointment(self):
        vehicle = self.vehicle()
        mechanic = self.mechanic()
        bay = self.bay()
        appointment = self.book(
            vehicle["id"], mechanic_id=mechanic["id"], bay_id=bay["id"],
            service_kind="oil", description="Oil service",
        )
        self.assertEqual(appointment["status"], "booked")
        self.assertEqual(appointment["plate"], vehicle["plate"])
        self.assertEqual(appointment["starts_at"], "2026-02-02 09:00")

    def test_t_separator_normalized(self):
        vehicle = self.vehicle()
        appointment = self.book(
            vehicle["id"], "2026-02-02T09:00", "2026-02-02T10:00"
        )
        self.assertEqual(appointment["starts_at"], "2026-02-02 09:00")

    def test_ends_must_be_after_starts(self):
        vehicle = self.vehicle()
        with self.assertRaises(ValidationError):
            self.book(vehicle["id"], ends="2026-02-02 09:00")
        with self.assertRaises(ValidationError):
            self.book(vehicle["id"], starts="not a date")

    def test_vehicle_conflict(self):
        vehicle = self.vehicle()
        self.book(vehicle["id"])
        with self.assertRaises(ConflictError):
            self.book(vehicle["id"], "2026-02-02 09:30", "2026-02-02 10:30")

    def test_mechanic_conflict_across_vehicles(self):
        mechanic = self.mechanic()
        first = self.vehicle(plate="11-111-11")
        second = self.vehicle(plate="22-222-22")
        self.book(first["id"], mechanic_id=mechanic["id"])
        with self.assertRaises(ConflictError):
            self.book(
                second["id"], "2026-02-02 09:59", "2026-02-02 11:00",
                mechanic_id=mechanic["id"],
            )

    def test_bay_conflict_across_vehicles(self):
        bay = self.bay()
        first = self.vehicle(plate="11-111-11")
        second = self.vehicle(plate="22-222-22")
        self.book(first["id"], bay_id=bay["id"])
        with self.assertRaises(ConflictError):
            self.book(second["id"], bay_id=bay["id"])

    def test_back_to_back_allowed(self):
        vehicle = self.vehicle()
        mechanic = self.mechanic()
        bay = self.bay()
        self.book(vehicle["id"], mechanic_id=mechanic["id"], bay_id=bay["id"])
        later = self.book(
            vehicle["id"], "2026-02-02 10:00", "2026-02-02 11:00",
            mechanic_id=mechanic["id"], bay_id=bay["id"],
        )
        earlier = self.book(
            vehicle["id"], "2026-02-02 08:00", "2026-02-02 09:00",
            mechanic_id=mechanic["id"], bay_id=bay["id"],
        )
        self.assertEqual(later["status"], "booked")
        self.assertEqual(earlier["status"], "booked")

    def test_unassigned_resources_do_not_conflict(self):
        first = self.vehicle(plate="11-111-11")
        second = self.vehicle(plate="22-222-22")
        self.book(first["id"])  # no mechanic, no bay
        other = self.book(second["id"])  # same slot, also unassigned
        self.assertEqual(other["status"], "booked")

    def test_cancelled_and_no_show_free_the_slot(self):
        vehicle = self.vehicle()
        first = self.book(vehicle["id"])
        svc.set_appointment_status(self.store, first["id"], "cancelled")
        second = self.book(vehicle["id"])
        svc.set_appointment_status(self.store, second["id"], "no_show")
        third = self.book(vehicle["id"])
        self.assertEqual(third["status"], "booked")

    def test_completed_still_blocks(self):
        vehicle = self.vehicle()
        appointment = self.book(vehicle["id"])
        svc.set_appointment_status(self.store, appointment["id"], "checked_in")
        svc.set_appointment_status(self.store, appointment["id"], "completed")
        with self.assertRaises(ConflictError):
            self.book(vehicle["id"])

    def test_appointment_transitions(self):
        vehicle = self.vehicle()
        appointment = self.book(vehicle["id"])
        with self.assertRaises(StateError):
            svc.set_appointment_status(
                self.store, appointment["id"], "completed"
            )
        with self.assertRaises(StateError):
            svc.set_appointment_status(self.store, appointment["id"], "booked")
        svc.set_appointment_status(self.store, appointment["id"], "checked_in")
        done = svc.set_appointment_status(
            self.store, appointment["id"], "completed"
        )
        self.assertEqual(done["status"], "completed")
        with self.assertRaises(StateError):
            svc.set_appointment_status(
                self.store, appointment["id"], "cancelled"
            )
        with self.assertRaises(ValidationError):
            svc.set_appointment_status(self.store, appointment["id"], "late")

    def test_appointment_missing_references(self):
        vehicle = self.vehicle()
        with self.assertRaises(NotFoundError):
            self.book(999)
        with self.assertRaises(NotFoundError):
            self.book(vehicle["id"], mechanic_id=999)
        with self.assertRaises(NotFoundError):
            self.book(vehicle["id"], bay_id=999)
        with self.assertRaises(NotFoundError):
            svc.get_appointment(self.store, 999)

    def test_list_appointments_filters(self):
        mechanic = self.mechanic()
        bay = self.bay()
        vehicle = self.vehicle()
        self.book(vehicle["id"], mechanic_id=mechanic["id"], bay_id=bay["id"])
        other = self.vehicle(plate="22-222-22")
        self.book(other["id"], "2026-02-03 09:00", "2026-02-03 10:00")
        self.assertEqual(
            len(svc.list_appointments(self.store, on_date="2026-02-02")), 1
        )
        self.assertEqual(
            len(svc.list_appointments(
                self.store, mechanic_id=mechanic["id"])), 1
        )
        self.assertEqual(
            len(svc.list_appointments(self.store, bay_id=bay["id"])), 1
        )
        self.assertEqual(
            len(svc.list_appointments(
                self.store, vehicle_id=other["id"])), 1
        )
        self.assertEqual(
            len(svc.list_appointments(self.store, status="booked")), 2
        )
        self.assertEqual(
            len(svc.list_appointments(self.store, status="cancelled")), 0
        )


class WorkOrderTests(ServiceTestCase):
    def test_create_defaults(self):
        vehicle = self.vehicle(odometer_km=43210)
        wo = svc.create_work_order(self.store, vehicle["id"], complaint="Noise")
        self.assertEqual(wo["status"], "open")
        self.assertEqual(wo["opened_on"], date.today().isoformat())
        self.assertEqual(wo["odometer_in_km"], 43210)
        self.assertEqual(wo["lines"], [])
        self.assertEqual(wo["subtotal_cents"], 0)
        self.assertEqual(wo["customer_id"], vehicle["customer_id"])

    def test_create_updates_vehicle_odometer_when_higher(self):
        vehicle = self.vehicle(odometer_km=50000)
        wo = svc.create_work_order(
            self.store, vehicle["id"], odometer_in_km=50500
        )
        self.assertEqual(wo["odometer_in_km"], 50500)
        self.assertEqual(
            svc.get_vehicle(self.store, vehicle["id"])["odometer_km"], 50500
        )

    def test_create_lower_odometer_rejected(self):
        # Odometer rollback is rejected (previously it was accepted
        # and merely did not lower the vehicle reading).
        vehicle = self.vehicle(odometer_km=50000)
        with self.assertRaises(ValidationError):
            svc.create_work_order(
                self.store, vehicle["id"], odometer_in_km=49000)
        self.assertEqual(
            svc.get_vehicle(self.store, vehicle["id"])["odometer_km"], 50000
        )

    def test_create_appointment_must_match_vehicle(self):
        first = self.vehicle(plate="11-111-11")
        second = self.vehicle(plate="22-222-22")
        appointment = svc.create_appointment(
            self.store, first["id"], "2026-02-02 09:00", "2026-02-02 10:00"
        )
        with self.assertRaises(ValidationError):
            svc.create_work_order(
                self.store, second["id"], appointment_id=appointment["id"]
            )
        wo = svc.create_work_order(
            self.store, first["id"], appointment_id=appointment["id"]
        )
        self.assertEqual(wo["appointment_id"], appointment["id"])

    def test_create_missing_references(self):
        vehicle = self.vehicle()
        with self.assertRaises(NotFoundError):
            svc.create_work_order(self.store, 999)
        with self.assertRaises(NotFoundError):
            svc.create_work_order(self.store, vehicle["id"], mechanic_id=999)
        with self.assertRaises(NotFoundError):
            svc.create_work_order(self.store, vehicle["id"], bay_id=999)
        with self.assertRaises(NotFoundError):
            svc.get_work_order(self.store, 999)

    def test_status_happy_path_and_dates(self):
        wo = self.work_order()
        for status in ("diagnosing", "awaiting_approval", "approved",
                       "in_progress", "quality_check"):
            wo = svc.set_work_order_status(self.store, wo["id"], status)
            self.assertEqual(wo["status"], status)
        wo = svc.set_work_order_status(
            self.store, wo["id"], "ready", on_date="2026-01-09"
        )
        self.assertEqual(wo["completed_on"], "2026-01-09")
        wo = svc.set_work_order_status(
            self.store, wo["id"], "delivered", on_date="2026-01-10"
        )
        self.assertEqual(wo["delivered_on"], "2026-01-10")

    def test_illegal_transitions(self):
        wo = self.work_order()
        for bad in ("in_progress", "quality_check", "ready", "delivered",
                    "open"):
            with self.assertRaises(StateError):
                svc.set_work_order_status(self.store, wo["id"], bad)
        svc.set_work_order_status(self.store, wo["id"], "cancelled")
        with self.assertRaises(StateError):
            svc.set_work_order_status(self.store, wo["id"], "diagnosing")
        with self.assertRaises(ValidationError):
            svc.set_work_order_status(self.store, wo["id"], "flying")

    def test_assign_work_order(self):
        mechanic = self.mechanic()
        bay = self.bay()
        wo = self.work_order()
        assigned = svc.assign_work_order(
            self.store, wo["id"], mechanic_id=mechanic["id"]
        )
        self.assertEqual(assigned["mechanic_id"], mechanic["id"])
        self.assertIsNone(assigned["bay_id"])
        assigned = svc.assign_work_order(self.store, wo["id"], bay_id=bay["id"])
        self.assertEqual(assigned["mechanic_id"], mechanic["id"])  # unchanged
        self.assertEqual(assigned["bay_id"], bay["id"])
        with self.assertRaises(NotFoundError):
            svc.assign_work_order(self.store, wo["id"], mechanic_id=999)

    def test_assign_rejected_when_terminal(self):
        delivered = self.delivered_work_order()
        mechanic = self.mechanic()
        with self.assertRaises(StateError):
            svc.assign_work_order(
                self.store, delivered["id"], mechanic_id=mechanic["id"]
            )
        cancelled = self.work_order(self.vehicle(plate="22-222-22")["id"])
        svc.set_work_order_status(self.store, cancelled["id"], "cancelled")
        with self.assertRaises(StateError):
            svc.assign_work_order(
                self.store, cancelled["id"], mechanic_id=mechanic["id"]
            )

    def test_list_work_orders_filters_and_totals(self):
        vehicle = self.vehicle()
        mechanic = self.mechanic(hourly_rate="100")
        wo = svc.create_work_order(
            self.store, vehicle["id"], mechanic_id=mechanic["id"]
        )
        svc.add_work_order_line(
            self.store, wo["id"], "labor", "Diagnosis", qty="2"
        )
        self.work_order(self.vehicle(plate="22-222-22")["id"])
        mine = svc.list_work_orders(self.store, mechanic_id=mechanic["id"])
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["subtotal_cents"], 20000)
        self.assertEqual(mine[0]["line_count"], 1)
        self.assertEqual(
            len(svc.list_work_orders(self.store, status="open")), 2
        )
        self.assertEqual(
            len(svc.list_work_orders(self.store, vehicle_id=vehicle["id"])), 1
        )

    def test_deliver_creates_warranty(self):
        vehicle = self.vehicle(odometer_km=50000)
        delivered = self.delivered_work_order(vehicle["id"])
        warranty = delivered["warranty"]
        self.assertIsNotNone(warranty)
        self.assertEqual(warranty["starts_on"], "2026-01-10")
        self.assertEqual(warranty["expires_on"], "2026-04-10")  # +90 days
        self.assertEqual(warranty["odometer_limit_km"], 50010 + 5000)
        self.assertIn("Inspection", warranty["description"])
        self.assertEqual(delivered["odometer_out_km"], 50010)
        self.assertEqual(
            svc.get_vehicle(self.store, vehicle["id"])["odometer_km"], 50010
        )

    def test_deliver_requires_ready(self):
        wo = self.work_order()
        with self.assertRaises(StateError):
            svc.deliver_work_order(self.store, wo["id"])

    def test_deliver_odometer_must_not_go_backwards(self):
        wo = self.ready_work_order()  # odometer_in 50000
        with self.assertRaises(ValidationError):
            svc.deliver_work_order(
                self.store, wo["id"], odometer_out_km=49999
            )
        self.assertEqual(
            svc.get_work_order(self.store, wo["id"])["status"], "ready"
        )

    def test_deliver_without_odometer_warranty_has_no_km_limit(self):
        wo = self.ready_work_order()
        delivered = svc.deliver_work_order(
            self.store, wo["id"], on_date="2026-01-10"
        )
        self.assertIsNone(delivered["warranty"]["odometer_limit_km"])

    def test_no_warranty_when_disabled_or_no_eligible_lines(self):
        svc.update_setting(self.store, "warranty_days", 0)
        delivered = self.delivered_work_order()
        self.assertIsNone(delivered["warranty"])
        self.assertEqual(svc.list_warranties(self.store), [])

    def test_no_warranty_for_ineligible_lines(self):
        wo = self.work_order()
        svc.add_work_order_line(
            self.store, wo["id"], "service", "Wash", unit_price="50",
            warranty_eligible=False,
        )
        for status in ("approved", "in_progress", "quality_check", "ready"):
            svc.set_work_order_status(self.store, wo["id"], status)
        delivered = svc.deliver_work_order(self.store, wo["id"])
        self.assertIsNone(delivered["warranty"])

    def test_warranty_km_zero_means_no_km_limit(self):
        svc.update_setting(self.store, "warranty_km", 0)
        delivered = self.delivered_work_order()
        self.assertIsNone(delivered["warranty"]["odometer_limit_km"])
        self.assertIsNotNone(delivered["warranty"]["expires_on"])


class LineTests(ServiceTestCase):
    def test_labor_line_defaults_to_mechanic_rate(self):
        mechanic = self.mechanic(hourly_rate="300")
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "labor", "Brake labor", qty="1.5",
            mechanic_id=mechanic["id"],
        )
        self.assertEqual(line["qty_milli"], 1500)
        self.assertEqual(line["unit_price_cents"], 30000)
        self.assertEqual(line["line_total_cents"], 45000)
        self.assertEqual(line["line_total_display"], "450.00")
        self.assertEqual(line["qty"], "1.5")

    def test_labor_line_defaults_to_work_order_mechanic_then_settings(self):
        mechanic = self.mechanic(hourly_rate="280")
        wo = svc.create_work_order(
            self.store, self.vehicle()["id"], mechanic_id=mechanic["id"]
        )
        line = svc.add_work_order_line(
            self.store, wo["id"], "labor", "Work", qty="1"
        )
        self.assertEqual(line["unit_price_cents"], 28000)
        plain = self.work_order(self.vehicle(plate="22-222-22")["id"])
        line = svc.add_work_order_line(
            self.store, plain["id"], "labor", "Work", qty="1"
        )
        self.assertEqual(line["unit_price_cents"], 25000)  # settings rate

    def test_part_line_defaults_to_part_price_and_consumes_stock(self):
        part = self.part(stock_qty=10, unit_price="35")
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "part", "Oil filter", qty="2",
            part_id=part["id"],
        )
        self.assertEqual(line["unit_price_cents"], 3500)
        self.assertEqual(line["line_total_cents"], 7000)
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 8)
        movements = self.store.all(
            "SELECT * FROM stock_movements WHERE part_id = ? ORDER BY id",
            (part["id"],),
        )
        self.assertEqual(movements[-1]["delta_qty"], -2)
        self.assertEqual(movements[-1]["work_order_id"], wo["id"])

    def test_fractional_part_qty_consumes_ceil_units(self):
        part = self.part(stock_qty=5)
        wo = self.work_order()
        svc.add_work_order_line(
            self.store, wo["id"], "part", "Oil filter", qty="1.2",
            part_id=part["id"],
        )
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 3)

    def test_insufficient_stock_conflicts_and_adds_nothing(self):
        part = self.part(stock_qty=1)
        wo = self.work_order()
        with self.assertRaises(ConflictError):
            svc.add_work_order_line(
                self.store, wo["id"], "part", "Oil filter", qty="2",
                part_id=part["id"],
            )
        self.assertEqual(svc.list_work_order_lines(self.store, wo["id"]), [])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 1)

    def test_remove_line_restores_stock(self):
        part = self.part(stock_qty=5)
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "part", "Oil filter", qty="1.2",
            part_id=part["id"],
        )
        removed = svc.remove_work_order_line(self.store, line["id"])
        self.assertEqual(removed["id"], line["id"])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)
        self.assertEqual(svc.list_work_order_lines(self.store, wo["id"]), [])
        with self.assertRaises(NotFoundError):
            svc.remove_work_order_line(self.store, line["id"])

    def test_line_total_rounds_half_up(self):
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "other", "Half cent", qty="0.5",
            unit_price="0.01",
        )
        self.assertEqual(line["line_total_cents"], 1)  # 0.5 rounds up
        line = svc.add_work_order_line(
            self.store, wo["id"], "other", "Thirds", qty="0.333",
            unit_price="10.01",
        )
        self.assertEqual(line["line_total_cents"], 333)

    def test_qty_validation(self):
        wo = self.work_order()
        for bad in ("0", "-1", "1.2345", "abc", "", None, True):
            with self.assertRaises(ValidationError):
                svc.add_work_order_line(
                    self.store, wo["id"], "other", "X", qty=bad,
                    unit_price="1",
                )

    def test_line_validation(self):
        wo = self.work_order()
        part = self.part()
        with self.assertRaises(ValidationError):
            svc.add_work_order_line(self.store, wo["id"], "magic", "X")
        with self.assertRaises(ValidationError):
            svc.add_work_order_line(self.store, wo["id"], "labor", "")
        with self.assertRaises(ValidationError):
            svc.add_work_order_line(
                self.store, wo["id"], "labor", "X", part_id=part["id"]
            )
        with self.assertRaises(ValidationError):
            svc.add_work_order_line(
                self.store, wo["id"], "other", "X", unit_price="-5"
            )
        with self.assertRaises(NotFoundError):
            svc.add_work_order_line(
                self.store, wo["id"], "part", "X", part_id=999
            )
        with self.assertRaises(NotFoundError):
            svc.add_work_order_line(self.store, 999, "other", "X")

    def test_part_line_without_part_id_is_free_text(self):
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "part", "Customer-supplied part",
            unit_price="10",
        )
        self.assertIsNone(line["part_id"])
        self.assertEqual(line["line_total_cents"], 1000)

    def test_lines_blocked_on_terminal_work_orders(self):
        delivered = self.delivered_work_order()
        with self.assertRaises(StateError):
            svc.add_work_order_line(
                self.store, delivered["id"], "other", "Late", unit_price="1"
            )
        cancelled = self.work_order(self.vehicle(plate="22-222-22")["id"])
        line = svc.add_work_order_line(
            self.store, cancelled["id"], "other", "X", unit_price="1"
        )
        svc.set_work_order_status(self.store, cancelled["id"], "cancelled")
        with self.assertRaises(StateError):
            svc.add_work_order_line(
                self.store, cancelled["id"], "other", "Late", unit_price="1"
            )
        with self.assertRaises(StateError):
            svc.remove_work_order_line(self.store, line["id"])

    def test_work_order_totals_split_labor_and_parts(self):
        mechanic = self.mechanic(hourly_rate="200")
        part = self.part(unit_price="35")
        wo = self.work_order()
        svc.add_work_order_line(
            self.store, wo["id"], "labor", "Labor", qty="2",
            mechanic_id=mechanic["id"],
        )
        svc.add_work_order_line(
            self.store, wo["id"], "part", "Oil filter", part_id=part["id"]
        )
        svc.add_work_order_line(
            self.store, wo["id"], "service", "Wash", unit_price="50"
        )
        fetched = svc.get_work_order(self.store, wo["id"])
        self.assertEqual(fetched["labor_cents"], 40000)
        self.assertEqual(fetched["parts_cents"], 3500)
        self.assertEqual(fetched["subtotal_cents"], 48500)
        self.assertEqual(fetched["subtotal_display"], "485.00")
        self.assertEqual(len(fetched["lines"]), 3)


class EstimateTests(ServiceTestCase):
    def estimate_with_lines(self, wo=None, discount_bps=0):
        if wo is None:
            wo = self.work_order()
        estimate = svc.create_estimate(
            self.store, wo["id"], discount_bps=discount_bps
        )
        return wo, estimate

    def test_create_estimate(self):
        wo, estimate = self.estimate_with_lines()
        self.assertEqual(estimate["status"], "draft")
        self.assertEqual(estimate["lines"], [])
        self.assertEqual(estimate["total_cents"], 0)
        with self.assertRaises(NotFoundError):
            svc.create_estimate(self.store, 999)
        with self.assertRaises(ValidationError):
            svc.create_estimate(self.store, wo["id"], discount_bps=10001)

    def test_estimate_line_does_not_consume_stock(self):
        part = self.part(stock_qty=4)
        _wo, estimate = self.estimate_with_lines()
        line = svc.add_estimate_line(
            self.store, estimate["id"], "part", "Oil filter", qty="2",
            part_id=part["id"],
        )
        self.assertEqual(line["unit_price_cents"], 3500)  # part price default
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 4)

    def test_estimate_totals_with_discount_and_tax(self):
        _wo, estimate = self.estimate_with_lines(discount_bps=1000)
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "Job", unit_price="100"
        )
        fetched = svc.get_estimate(self.store, estimate["id"])
        self.assertEqual(fetched["subtotal_cents"], 10000)
        self.assertEqual(fetched["discount_cents"], 1000)
        self.assertEqual(fetched["tax_cents"], 1620)  # 18% of 9000
        self.assertEqual(fetched["total_cents"], 10620)
        self.assertEqual(fetched["total_display"], "106.20")
        self.assertEqual(fetched["tax_rate_bps"], 1800)

    def test_estimate_discount_rounds_half_up(self):
        _wo, estimate = self.estimate_with_lines(discount_bps=5000)
        svc.add_estimate_line(
            self.store, estimate["id"], "other", "Odd", unit_price="3.33"
        )
        fetched = svc.get_estimate(self.store, estimate["id"])
        self.assertEqual(fetched["discount_cents"], 167)  # 166.5 -> 167

    def test_estimate_status_transitions(self):
        _wo, estimate = self.estimate_with_lines()
        with self.assertRaises(StateError):
            svc.set_estimate_status(self.store, estimate["id"], "expired")
        svc.set_estimate_status(self.store, estimate["id"], "sent")
        rejected = svc.set_estimate_status(
            self.store, estimate["id"], "rejected", on_date="2026-01-15"
        )
        self.assertEqual(rejected["decided_on"], "2026-01-15")
        with self.assertRaises(StateError):
            svc.set_estimate_status(self.store, estimate["id"], "approved")

    def test_estimate_lines_blocked_when_terminal(self):
        _wo, estimate = self.estimate_with_lines()
        svc.set_estimate_status(self.store, estimate["id"], "rejected")
        with self.assertRaises(StateError):
            svc.add_estimate_line(
                self.store, estimate["id"], "other", "X", unit_price="1"
            )

    def test_approve_copies_lines_consumes_stock_moves_work_order(self):
        mechanic = self.mechanic(hourly_rate="200")
        part = self.part(stock_qty=5, unit_price="35")
        wo = self.work_order()
        svc.set_work_order_status(self.store, wo["id"], "awaiting_approval")
        estimate = svc.create_estimate(self.store, wo["id"])
        svc.add_estimate_line(
            self.store, estimate["id"], "part", "Oil filter", qty="2",
            part_id=part["id"],
        )
        svc.add_estimate_line(
            self.store, estimate["id"], "labor", "Labor", qty="1.5",
            mechanic_id=mechanic["id"],
        )
        approved = svc.approve_estimate(
            self.store, estimate["id"], on_date="2026-01-12"
        )
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["decided_on"], "2026-01-12")
        fetched = svc.get_work_order(self.store, wo["id"])
        self.assertEqual(fetched["status"], "approved")
        self.assertEqual(len(fetched["lines"]), 2)
        self.assertEqual(fetched["subtotal_cents"], 7000 + 30000)
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 3)

    def test_approve_is_atomic_when_stock_short(self):
        part = self.part(stock_qty=1)
        wo = self.work_order()
        estimate = svc.create_estimate(self.store, wo["id"])
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "Job", unit_price="10"
        )
        svc.add_estimate_line(
            self.store, estimate["id"], "part", "Oil filter", qty="2",
            part_id=part["id"],
        )
        with self.assertRaises(ConflictError):
            svc.approve_estimate(self.store, estimate["id"])
        # Nothing copied, estimate unapproved, stock untouched.
        self.assertEqual(
            svc.get_estimate(self.store, estimate["id"])["status"], "draft"
        )
        self.assertEqual(svc.list_work_order_lines(self.store, wo["id"]), [])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 1)

    def test_approve_aggregates_same_part_lines(self):
        part = self.part(stock_qty=3)
        wo = self.work_order()
        estimate = svc.create_estimate(self.store, wo["id"])
        for _ in range(2):
            svc.add_estimate_line(
                self.store, estimate["id"], "part", "Oil filter", qty="1.5",
                part_id=part["id"],
            )  # each consumes ceil(1.5) = 2, total 4 > 3
        with self.assertRaises(ConflictError):
            svc.approve_estimate(self.store, estimate["id"])

    def test_approve_rejected_estimate_fails(self):
        _wo, estimate = self.estimate_with_lines()
        svc.set_estimate_status(self.store, estimate["id"], "rejected")
        with self.assertRaises(StateError):
            svc.approve_estimate(self.store, estimate["id"])

    def test_approve_keeps_advanced_work_order_status(self):
        wo = self.work_order()
        svc.set_work_order_status(self.store, wo["id"], "diagnosing")
        svc.set_work_order_status(self.store, wo["id"], "in_progress")
        estimate = svc.create_estimate(self.store, wo["id"])
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "Extra", unit_price="10"
        )
        svc.approve_estimate(self.store, estimate["id"])
        fetched = svc.get_work_order(self.store, wo["id"])
        self.assertEqual(fetched["status"], "in_progress")
        self.assertEqual(len(fetched["lines"]), 1)

    def test_list_estimates_filters(self):
        wo, estimate = self.estimate_with_lines()
        self.estimate_with_lines(self.work_order(self.vehicle(plate="22-222-22")["id"]))
        svc.set_estimate_status(self.store, estimate["id"], "sent")
        self.assertEqual(len(svc.list_estimates(self.store)), 2)
        self.assertEqual(
            len(svc.list_estimates(self.store, work_order_id=wo["id"])), 1
        )
        self.assertEqual(
            len(svc.list_estimates(self.store, status="sent")), 1
        )


class BillingTests(ServiceTestCase):
    def test_bill_ready_work_order(self):
        vehicle = self.vehicle()
        wo = self.ready_work_order(vehicle["id"], unit_price="100")
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01",
            on_date="2026-01-20",
        )
        self.assertEqual(charge["customer_id"], vehicle["customer_id"])
        self.assertEqual(charge["kind"], "work_order")
        self.assertEqual(charge["subtotal_cents"], 10000)
        self.assertEqual(charge["discount_cents"], 0)
        self.assertEqual(charge["tax_cents"], 1800)
        self.assertEqual(charge["total_cents"], 11800)
        self.assertEqual(charge["paid_cents"], 0)
        self.assertEqual(charge["balance_cents"], 11800)
        self.assertEqual(charge["status"], "unpaid")
        self.assertEqual(charge["period"], "2026-01")

    def test_bill_with_discount(self):
        wo = self.ready_work_order(unit_price="100")
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01", discount_bps=1000
        )
        self.assertEqual(charge["discount_cents"], 1000)
        self.assertEqual(charge["tax_cents"], 1620)
        self.assertEqual(charge["total_cents"], 10620)

    def test_bill_delivered_work_order(self):
        delivered = self.delivered_work_order()
        charge = svc.bill_work_order(
            self.store, delivered["id"], due_date="2026-02-01"
        )
        self.assertEqual(charge["total_cents"], 11800)

    def test_bill_requires_ready_or_delivered(self):
        wo = self.work_order()
        svc.add_work_order_line(
            self.store, wo["id"], "service", "Job", unit_price="10"
        )
        with self.assertRaises(StateError):
            svc.bill_work_order(self.store, wo["id"], due_date="2026-02-01")

    def test_bill_requires_lines(self):
        wo = self.work_order()
        for status in ("approved", "in_progress", "quality_check", "ready"):
            svc.set_work_order_status(self.store, wo["id"], status)
        with self.assertRaises(StateError):
            svc.bill_work_order(self.store, wo["id"], due_date="2026-02-01")

    def test_second_bill_conflicts_until_voided(self):
        wo = self.ready_work_order()
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01"
        )
        with self.assertRaises(ConflictError):
            svc.bill_work_order(self.store, wo["id"], due_date="2026-02-01")
        svc.void_charge(self.store, charge["id"])
        rebilled = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-15"
        )
        self.assertNotEqual(rebilled["id"], charge["id"])
        self.assertEqual(rebilled["status"], "unpaid")

    def test_create_manual_charge_taxable_and_not(self):
        customer = self.customer()
        taxable = svc.create_charge(
            self.store, customer["id"], "service", "Plan", "100",
            due_date="2026-02-01",
        )
        self.assertEqual(taxable["total_cents"], 11800)
        plain = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        self.assertEqual(plain["tax_cents"], 0)
        self.assertEqual(plain["total_cents"], 10000)
        self.assertIsNone(plain["work_order_id"])

    def test_create_charge_validation(self):
        customer = self.customer()
        with self.assertRaises(ValidationError):
            # Zero is allowed (born paid); negative is not.
            svc.create_charge(
                self.store, customer["id"], "service", "X", "-1",
                due_date="2026-02-01",
            )
        with self.assertRaises(ValidationError):
            svc.create_charge(
                self.store, customer["id"], "magic", "X", "10",
                due_date="2026-02-01",
            )
        with self.assertRaises(NotFoundError):
            svc.create_charge(
                self.store, 999, "service", "X", "10", due_date="2026-02-01"
            )

    def test_record_payment_partial_then_paid(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        payment = svc.record_payment(
            self.store, charge["id"], "2026-01-20", "40", method="card",
            reference="REF-1",
        )
        self.assertEqual(payment["amount_cents"], 4000)
        self.assertEqual(payment["charge_status"], "partial")
        self.assertEqual(payment["balance_cents"], 6000)
        fetched = svc.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["status"], "partial")
        self.assertEqual(fetched["paid_cents"], 4000)
        svc.record_payment(self.store, charge["id"], "2026-01-21", "60")
        fetched = svc.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["status"], "paid")
        self.assertEqual(fetched["balance_cents"], 0)

    def test_overpayment_rejected(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        svc.record_payment(self.store, charge["id"], "2026-01-20", "90")
        with self.assertRaises(ValidationError):
            svc.record_payment(self.store, charge["id"], "2026-01-21", "10.01")
        fetched = svc.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["paid_cents"], 9000)
        self.assertEqual(fetched["status"], "partial")

    def test_payment_validation(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        with self.assertRaises(ValidationError):
            svc.record_payment(self.store, charge["id"], "2026-01-20", "0")
        with self.assertRaises(ValidationError):
            svc.record_payment(self.store, charge["id"], "2026-01-20", "-5")
        with self.assertRaises(ValidationError):
            svc.record_payment(
                self.store, charge["id"], "2026-01-20", "5", method="barter"
            )
        with self.assertRaises(NotFoundError):
            svc.record_payment(self.store, 999, "2026-01-20", "5")

    def test_void_charge_rules(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        payment = svc.record_payment(
            self.store, charge["id"], "2026-01-20", "10"
        )
        with self.assertRaises(StateError):
            svc.void_charge(self.store, charge["id"])
        svc.void_payment(self.store, payment["id"])
        voided = svc.void_charge(self.store, charge["id"])
        self.assertEqual(voided["status"], "void")
        with self.assertRaises(StateError):
            svc.void_charge(self.store, charge["id"])
        with self.assertRaises(StateError):
            svc.record_payment(self.store, charge["id"], "2026-01-22", "1")

    def test_void_payment_recomputes_status(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        first = svc.record_payment(self.store, charge["id"], "2026-01-20", "60")
        svc.record_payment(self.store, charge["id"], "2026-01-21", "40")
        self.assertEqual(svc.get_charge(self.store, charge["id"])["status"],
                         "paid")
        svc.void_payment(self.store, first["id"])
        fetched = svc.get_charge(self.store, charge["id"])
        self.assertEqual(fetched["status"], "partial")
        self.assertEqual(fetched["paid_cents"], 4000)
        with self.assertRaises(StateError):
            svc.void_payment(self.store, first["id"])

    def test_list_charges_and_payments(self):
        customer = self.customer()
        other = self.customer("Other Person")
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False,
        )
        svc.create_charge(
            self.store, other["id"], "other", "Fee", "50",
            due_date="2026-01-15", taxable=False,
        )
        svc.record_payment(self.store, charge["id"], "2026-01-20", "25")
        self.assertEqual(len(svc.list_charges(self.store)), 2)
        self.assertEqual(
            len(svc.list_charges(self.store, customer_id=customer["id"])), 1
        )
        partial = svc.list_charges(self.store, status="partial")
        self.assertEqual([c["id"] for c in partial], [charge["id"]])
        self.assertEqual(partial[0]["balance_cents"], 7500)
        payments = svc.list_payments(self.store, charge_id=charge["id"])
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["amount_display"], "25.00")
        self.assertEqual(len(svc.list_payments(self.store)), 1)


class WarrantyServiceRecordTests(ServiceTestCase):
    def test_claim_warranty(self):
        delivered = self.delivered_work_order()
        warranty_id = delivered["warranty"]["id"]
        claimed = svc.claim_warranty(
            self.store, warranty_id, "Pads noisy again",
            on_date="2026-02-01", odometer_km=51000,
        )
        self.assertEqual(claimed["status"], "claimed")
        self.assertEqual(claimed["claim_notes"], "Pads noisy again")
        with self.assertRaises(StateError):
            svc.claim_warranty(self.store, warranty_id, "Again")

    def test_claim_after_expiry_rejected(self):
        delivered = self.delivered_work_order()  # expires 2026-04-10
        with self.assertRaises(StateError):
            svc.claim_warranty(
                self.store, delivered["warranty"]["id"], "Late",
                on_date="2026-04-11",
            )
        # The expiry date itself is still valid.
        claimed = svc.claim_warranty(
            self.store, delivered["warranty"]["id"], "Just in time",
            on_date="2026-04-10",
        )
        self.assertEqual(claimed["status"], "claimed")

    def test_claim_over_odometer_limit_rejected(self):
        delivered = self.delivered_work_order()  # limit 55010
        with self.assertRaises(StateError):
            svc.claim_warranty(
                self.store, delivered["warranty"]["id"], "Too far",
                on_date="2026-02-01", odometer_km=55011,
            )
        claimed = svc.claim_warranty(
            self.store, delivered["warranty"]["id"], "At limit",
            on_date="2026-02-01", odometer_km=55010,
        )
        self.assertEqual(claimed["status"], "claimed")

    def test_claim_validation(self):
        delivered = self.delivered_work_order()
        with self.assertRaises(ValidationError):
            svc.claim_warranty(self.store, delivered["warranty"]["id"], "")
        with self.assertRaises(NotFoundError):
            svc.claim_warranty(self.store, 999, "Notes")
        with self.assertRaises(NotFoundError):
            svc.get_warranty(self.store, 999)

    def test_expire_warranties(self):
        delivered = self.delivered_work_order()  # expires 2026-04-10
        self.assertEqual(svc.expire_warranties(self.store, "2026-04-10"), 0)
        self.assertEqual(svc.expire_warranties(self.store, "2026-04-11"), 1)
        warranty = svc.get_warranty(self.store, delivered["warranty"]["id"])
        self.assertEqual(warranty["status"], "expired")
        self.assertEqual(svc.expire_warranties(self.store, "2026-05-01"), 0)
        with self.assertRaises(StateError):
            svc.claim_warranty(
                self.store, warranty["id"], "Late", on_date="2026-04-09"
            )

    def test_list_warranties_filters(self):
        vehicle = self.vehicle()
        delivered = self.delivered_work_order(vehicle["id"])
        self.assertEqual(len(svc.list_warranties(self.store)), 1)
        self.assertEqual(
            len(svc.list_warranties(self.store, vehicle_id=vehicle["id"])), 1
        )
        self.assertEqual(
            len(svc.list_warranties(self.store, status="active")), 1
        )
        self.assertEqual(
            svc.list_warranties(self.store, status="claimed"), []
        )
        self.assertEqual(
            svc.list_warranties(self.store)[0]["id"],
            delivered["warranty"]["id"],
        )

    def test_record_service_defaults_and_odometer_update(self):
        vehicle = self.vehicle(odometer_km=50000)
        record = svc.record_service(
            self.store, vehicle["id"], "oil", "2026-01-05",
            next_due_on="2026-07-05", next_due_km=60000,
        )
        self.assertEqual(record["odometer_km"], 50000)
        record = svc.record_service(
            self.store, vehicle["id"], "brakes", "2026-01-06",
            odometer_km=50100,
        )
        self.assertEqual(record["odometer_km"], 50100)
        self.assertEqual(
            svc.get_vehicle(self.store, vehicle["id"])["odometer_km"], 50100
        )
        records = svc.list_service_records(self.store, vehicle_id=vehicle["id"])
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["service_kind"], "brakes")  # newest first

    def test_record_service_validation(self):
        vehicle = self.vehicle()
        other = self.vehicle(plate="22-222-22")
        wo = self.work_order(other["id"])
        with self.assertRaises(ValidationError):
            svc.record_service(self.store, vehicle["id"], "magic", "2026-01-05")
        with self.assertRaises(ValidationError):
            svc.record_service(
                self.store, vehicle["id"], "oil", "2026-01-05",
                work_order_id=wo["id"],
            )
        with self.assertRaises(NotFoundError):
            svc.record_service(self.store, 999, "oil", "2026-01-05")

    def test_service_due_by_date_within_window(self):
        vehicle = self.vehicle()
        svc.record_service(
            self.store, vehicle["id"], "oil", "2025-07-01",
            next_due_on="2026-01-20",
        )
        svc.record_service(
            self.store, vehicle["id"], "brakes", "2025-07-01",
            next_due_on="2026-06-01",
        )
        due = svc.service_due(self.store, "2026-01-01")  # 30-day window
        self.assertEqual([r["service_kind"] for r in due], ["oil"])
        self.assertEqual(due[0]["days_until"], 19)
        self.assertFalse(due[0]["is_overdue"])
        self.assertEqual(due[0]["plate"], vehicle["plate"])

    def test_service_due_overdue_by_date(self):
        vehicle = self.vehicle()
        svc.record_service(
            self.store, vehicle["id"], "oil", "2025-01-01",
            next_due_on="2025-12-01",
        )
        due = svc.service_due(self.store, "2026-01-01", within_days=0)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["days_until"], -31)
        self.assertTrue(due[0]["overdue_by_date"])
        self.assertTrue(due[0]["is_overdue"])

    def test_service_due_by_odometer(self):
        vehicle = self.vehicle(odometer_km=50000)
        svc.record_service(
            self.store, vehicle["id"], "tires", "2025-06-01",
            odometer_km=50000, next_due_km=50400,  # within 500 km
        )
        svc.record_service(
            self.store, vehicle["id"], "battery", "2025-06-01",
            odometer_km=50000, next_due_km=52000,  # too far away
        )
        due = svc.service_due(self.store, "2026-01-01")
        self.assertEqual([r["service_kind"] for r in due], ["tires"])
        self.assertEqual(due[0]["km_until"], 400)
        self.assertIsNone(due[0]["days_until"])

    def test_service_due_overdue_by_km(self):
        vehicle = self.vehicle(odometer_km=51000)
        svc.record_service(
            self.store, vehicle["id"], "oil", "2025-06-01",
            odometer_km=51000, next_due_km=50500,
        )
        due = svc.service_due(self.store, "2026-01-01")
        self.assertEqual(due[0]["km_until"], -500)
        self.assertTrue(due[0]["overdue_by_km"])
        self.assertTrue(due[0]["is_overdue"])

    def test_service_due_uses_latest_record_only(self):
        vehicle = self.vehicle()
        svc.record_service(
            self.store, vehicle["id"], "oil", "2025-01-01",
            next_due_on="2025-07-01",  # long overdue, but superseded
        )
        svc.record_service(
            self.store, vehicle["id"], "oil", "2025-12-01",
            next_due_on="2026-06-01",
        )
        self.assertEqual(svc.service_due(self.store, "2026-01-01"), [])

    def test_service_due_within_days_override_and_validation(self):
        vehicle = self.vehicle()
        svc.record_service(
            self.store, vehicle["id"], "oil", "2025-07-01",
            next_due_on="2026-02-15",
        )
        self.assertEqual(svc.service_due(self.store, "2026-01-01"), [])
        due = svc.service_due(self.store, "2026-01-01", within_days=60)
        self.assertEqual(len(due), 1)
        with self.assertRaises(ValidationError):
            svc.service_due(self.store, "2026-01-01", within_days=-1)
        with self.assertRaises(ValidationError):
            svc.service_due(self.store, "not-a-date")


class DemoTests(ServiceTestCase):
    def test_load_demo_contents(self):
        summary = svc.load_demo(self.store)
        self.assertEqual(summary["customers"], 3)
        self.assertEqual(summary["vehicles"], 4)
        self.assertEqual(summary["mechanics"], 3)
        self.assertEqual(summary["bays"], 3)
        self.assertEqual(summary["parts"], 8)
        self.assertEqual(len(svc.list_customers(self.store)), 3)
        self.assertEqual(len(svc.list_vehicles(self.store)), 4)
        self.assertEqual(len(svc.list_parts(self.store)), 8)

    def test_load_demo_work_order_statuses(self):
        svc.load_demo(self.store)
        statuses = {wo["status"] for wo in svc.list_work_orders(self.store)}
        self.assertTrue(
            {"open", "approved", "in_progress", "ready", "delivered"}
            <= statuses
        )

    def test_load_demo_approved_estimate_and_warranty(self):
        summary = svc.load_demo(self.store)
        estimates = svc.list_estimates(self.store, status="approved")
        self.assertEqual(len(estimates), 1)
        warranties = svc.list_warranties(self.store, status="active")
        self.assertEqual(len(warranties), 1)
        self.assertEqual(warranties[0]["id"], summary["warranty_id"])

    def test_load_demo_billed_partially_paid_and_overdue(self):
        summary = svc.load_demo(self.store)
        billed = svc.get_charge(self.store, summary["billed_charge_id"])
        self.assertEqual(billed["status"], "partial")
        self.assertGreater(billed["paid_cents"], 0)
        self.assertGreater(billed["balance_cents"], 0)
        overdue = svc.get_charge(self.store, summary["overdue_charge_id"])
        self.assertEqual(overdue["status"], "unpaid")
        self.assertLess(overdue["due_date"], date.today().isoformat())

    def test_load_demo_service_due_soon(self):
        svc.load_demo(self.store)
        due = svc.service_due(self.store, date.today().isoformat())
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["service_kind"], "oil")
        self.assertEqual(due[0]["days_until"], 5)

    def test_load_demo_appointments_relative_to_today(self):
        svc.load_demo(self.store)
        today = date.today().isoformat()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertEqual(
            len(svc.list_appointments(self.store, on_date=today)), 1
        )
        self.assertEqual(
            len(svc.list_appointments(self.store, on_date=tomorrow)), 1
        )
        completed = svc.list_appointments(self.store, status="completed")
        self.assertEqual(len(completed), 1)

    def test_load_demo_twice_conflicts(self):
        svc.load_demo(self.store)
        with self.assertRaises(ConflictError):
            svc.load_demo(self.store)
        self.assertEqual(len(svc.list_customers(self.store)), 3)

    def test_load_demo_rejected_when_customers_exist(self):
        self.customer()
        with self.assertRaises(ConflictError):
            svc.load_demo(self.store)


if __name__ == "__main__":
    unittest.main()
