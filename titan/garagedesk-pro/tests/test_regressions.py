"""Regression tests for the QA / independent-review findings.

Each test class names the finding it covers (C1, H1-H4, M1-M7,
QA D4/D6, and the low-severity items).  All data is fictional.
"""

import contextlib
import http.client
import io
import os
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from garagedesk import cli, io_csv, reports, services as svc, web
from garagedesk.domain import validate_int
from garagedesk.errors import (
    ConflictError, StateError, ValidationError,
)
from garagedesk.store import Store

TOKEN = "regression-token-0123456789"


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def customer(self, name="Dana Levi"):
        return svc.create_customer(self.store, name)

    def vehicle(self, customer_id=None, plate="12-345-67", odometer_km=50000):
        if customer_id is None:
            customer_id = self.customer()["id"]
        return svc.create_vehicle(
            self.store, customer_id, plate, odometer_km=odometer_km)

    def work_order(self, vehicle_id=None, **kwargs):
        if vehicle_id is None:
            vehicle_id = self.vehicle()["id"]
        return svc.create_work_order(self.store, vehicle_id, **kwargs)

    def ready_work_order(self, vehicle_id=None, unit_price="100"):
        wo = self.work_order(vehicle_id)
        svc.add_work_order_line(
            self.store, wo["id"], "service", "Job", unit_price=unit_price)
        for status in ("approved", "in_progress", "quality_check", "ready"):
            svc.set_work_order_status(self.store, wo["id"], status)
        return svc.get_work_order(self.store, wo["id"])

    def billed_work_order(self, **bill_kwargs):
        wo = self.ready_work_order()
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01", **bill_kwargs)
        return wo, charge


# ---------------------------------------------------------------------------
# C1: billed work order is frozen
# ---------------------------------------------------------------------------

class BilledWorkOrderFrozenTests(Base):
    def test_add_line_after_billing_rejected(self):
        wo, _charge = self.billed_work_order()
        with self.assertRaises(StateError):
            svc.add_work_order_line(
                self.store, wo["id"], "service", "Extra", unit_price="1")

    def test_remove_line_after_billing_rejected(self):
        wo, _charge = self.billed_work_order()
        line_id = svc.list_work_order_lines(self.store, wo["id"])[0]["id"]
        with self.assertRaises(StateError):
            svc.remove_work_order_line(self.store, line_id)
        self.assertEqual(len(svc.list_work_order_lines(self.store, wo["id"])), 1)

    def test_cancel_billed_rejected_until_charge_voided(self):
        wo = self.work_order()
        svc.add_work_order_line(
            self.store, wo["id"], "service", "Job", unit_price="10")
        for status in ("approved", "in_progress", "quality_check"):
            svc.set_work_order_status(self.store, wo["id"], status)
        svc.set_work_order_status(self.store, wo["id"], "ready")
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01")
        svc.set_work_order_status(self.store, wo["id"], "quality_check")
        with self.assertRaises(StateError) as ctx:
            svc.set_work_order_status(self.store, wo["id"], "cancelled")
        self.assertIn("void the charge first", str(ctx.exception))
        svc.void_charge(self.store, charge["id"])
        cancelled = svc.set_work_order_status(
            self.store, wo["id"], "cancelled")
        self.assertEqual(cancelled["status"], "cancelled")

    def test_approve_estimate_after_billing_rejected(self):
        wo, _charge = self.billed_work_order()
        estimate = svc.create_estimate(self.store, wo["id"])
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "More", unit_price="5")
        with self.assertRaises(StateError):
            svc.approve_estimate(self.store, estimate["id"])

    def test_voiding_charge_unfreezes_lines(self):
        wo, charge = self.billed_work_order()
        svc.void_charge(self.store, charge["id"])
        line = svc.add_work_order_line(
            self.store, wo["id"], "service", "Extra", unit_price="1")
        self.assertEqual(line["description"], "Extra")


# ---------------------------------------------------------------------------
# H1: CSV import invariants + stock inflation
# ---------------------------------------------------------------------------

CHARGE_HEADER = (
    "id,customer_id,work_order_id,kind,description,subtotal_cents,"
    "discount_cents,tax_cents,total_cents,tax_rate_bps,due_date,status,"
    "period\n")


class CsvInvariantTests(Base):
    def test_charge_arithmetic_rejected(self):
        customer = self.customer()
        bad = CHARGE_HEADER + (
            f"1,{customer['id']},,other,Debt,10000,0,1800,99999,1800,"
            "2026-02-01,unpaid,2026-01\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "charges", bad)
        self.assertEqual(svc.list_charges(self.store), [])

    def test_charge_discount_over_subtotal_rejected(self):
        customer = self.customer()
        bad = CHARGE_HEADER + (
            f"1,{customer['id']},,other,Debt,10000,20000,0,-10000,0,"
            "2026-02-01,unpaid,2026-01\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "charges", bad)

    def test_payments_over_total_rejected_atomically(self):
        customer = self.customer()
        charges = CHARGE_HEADER + (
            f"1,{customer['id']},,other,Debt,10000,0,0,10000,0,"
            "2026-02-01,partial,2026-01\n")
        payments = (
            "id,charge_id,payment_date,amount_cents,method,reference,"
            "voided\n"
            "1,1,2026-01-10,6000,cash,,0\n"
            "2,1,2026-01-11,6000,cash,,0\n")
        with self.assertRaises(ValidationError):
            io_csv.import_all(
                self.store, {"charges": charges, "payments": payments})
        self.assertEqual(svc.list_charges(self.store), [])
        self.assertEqual(svc.list_payments(self.store), [])

    def test_charge_status_mismatch_with_payments_rejected(self):
        customer = self.customer()
        # Fully paid by the payment, but the charge claims unpaid.
        charges = CHARGE_HEADER + (
            f"1,{customer['id']},,other,Debt,10000,0,0,10000,0,"
            "2026-02-01,unpaid,2026-01\n")
        payments = (
            "id,charge_id,payment_date,amount_cents,method,reference,"
            "voided\n1,1,2026-01-10,10000,cash,,0\n")
        with self.assertRaises(ValidationError):
            io_csv.import_all(
                self.store, {"charges": charges, "payments": payments})

    def test_payment_import_against_existing_charge_checked(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False)
        payments = (
            "charge_id,payment_date,amount_cents,method,reference,voided\n"
            f"{charge['id']},2026-01-10,15000,cash,,0\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "payments", payments)

    def test_appointment_overlap_in_file_rejected(self):
        vehicle = self.vehicle()
        text = (
            "vehicle_id,mechanic_id,bay_id,starts_at,ends_at,service_kind,"
            "status\n"
            f"{vehicle['id']},,,2026-02-01 09:00,2026-02-01 10:00,oil,booked\n"
            f"{vehicle['id']},,,2026-02-01 09:30,2026-02-01 10:30,oil,booked\n")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(self.store, "appointments", text)
        self.assertEqual(svc.list_appointments(self.store), [])

    def test_appointment_overlap_against_existing_rejected(self):
        vehicle = self.vehicle()
        svc.create_appointment(
            self.store, vehicle["id"], "2026-02-01 09:00",
            "2026-02-01 10:00")
        text = (
            "vehicle_id,starts_at,ends_at,service_kind,status\n"
            f"{vehicle['id']},2026-02-01 09:30,2026-02-01 10:30,oil,booked\n")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(self.store, "appointments", text)

    def test_cancelled_appointment_overlap_allowed(self):
        vehicle = self.vehicle()
        text = (
            "vehicle_id,starts_at,ends_at,service_kind,status\n"
            f"{vehicle['id']},2026-02-01 09:00,2026-02-01 10:00,oil,cancelled\n"
            f"{vehicle['id']},2026-02-01 09:30,2026-02-01 10:30,oil,booked\n")
        self.assertEqual(
            io_csv.import_csv(self.store, "appointments", text), 2)

    def test_warranty_vehicle_mismatch_rejected(self):
        first = self.vehicle(plate="11-111-11")
        second = self.vehicle(plate="22-222-22")
        wo = self.work_order(first["id"])
        text = (
            "work_order_id,vehicle_id,description,starts_on,expires_on,"
            "status\n"
            f"{wo['id']},{second['id']},Warranty,2026-01-01,2026-04-01,"
            "active\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "warranties", text)

    def test_case_insensitive_sku_and_bay_duplicates(self):
        svc.create_part(self.store, "BRK-001", "Pads")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(
                self.store, "parts",
                "sku,name\nbrk-001,Other pads\n")
        svc.create_bay(self.store, "Bay 1")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(
                self.store, "bays", "name,kind\nbay 1,lift\n")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(
                self.store, "bays",
                "name,kind\nBay 2,lift\nBAY 2,pit\n")

    def test_control_characters_and_empty_names_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                "full_name,kind\nBad\x01Name,private\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                "full_name,kind\n   ,private\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                'full_name,kind,notes\nDana,private,"line1\nline2"\n')

    def test_formula_guard_unguard_inverse(self):
        for cell in ("=2+2", "\tcmd", "\rcmd", "'=literal", "'plain",
                     " =2+2", "' =literal", "'\tx", "''\tx", "-3",
                     "'-3", " @x", "plain"):
            self.assertEqual(
                io_csv._unguard_cell(io_csv._guard_cell(cell)), cell, cell)

    def test_whitespace_prefixed_formula_guard_round_trip(self):
        for name in (" =2+2", "  +cmd", "' =literal", "plain"):
            with self.store.transaction():
                self.store.execute(
                    "INSERT INTO customers (full_name, kind) "
                    "VALUES (?, 'private')", (name,))
        text = io_csv.export_csv(self.store, "customers")
        self.assertIn("' =2+2", text)
        self.assertIn("'  +cmd", text)
        restored = Store(":memory:")
        try:
            io_csv.import_csv(restored, "customers", text)
            names = [r["full_name"] for r in restored.all(
                "SELECT full_name FROM customers ORDER BY id")]
            self.assertEqual(
                names, [" =2+2", "  +cmd", "' =literal", "plain"])
        finally:
            restored.close()


class StockInflationTests(Base):
    def test_remove_line_without_consumption_does_not_inflate(self):
        part = svc.create_part(self.store, "P-1", "Filter", stock_qty=5)
        wo = self.work_order()
        # Fabricated line (as via CSV import): no stock was consumed.
        with self.store.transaction():
            cursor = self.store.execute(
                "INSERT INTO work_order_lines (work_order_id, kind, "
                "description, qty_milli, unit_price_cents, part_id) "
                "VALUES (?, 'part', 'Filter', 3000, 1000, ?)",
                (wo["id"], part["id"]))
            line_id = cursor.lastrowid
        svc.remove_work_order_line(self.store, line_id)
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)

    def test_normal_add_remove_restores_fully(self):
        part = svc.create_part(self.store, "P-1", "Filter", stock_qty=5)
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "part", "Filter", qty="2",
            part_id=part["id"])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 3)
        svc.remove_work_order_line(self.store, line["id"])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)

    def test_partial_consumption_caps_restore(self):
        part = svc.create_part(self.store, "P-1", "Filter", stock_qty=5)
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "part", "Filter", qty="1",
            part_id=part["id"])
        # Inflate the line quantity behind the service's back.
        with self.store.transaction():
            self.store.execute(
                "UPDATE work_order_lines SET qty_milli = 4000 WHERE id = ?",
                (line["id"],))
        svc.remove_work_order_line(self.store, line["id"])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)


# ---------------------------------------------------------------------------
# H2: estimates
# ---------------------------------------------------------------------------

class EstimateTests(Base):
    def estimate(self, wo, discount_bps=1000, valid_until=None):
        estimate = svc.create_estimate(
            self.store, wo["id"], discount_bps=discount_bps,
            valid_until=valid_until)
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "Job",
            unit_price="100")
        return estimate

    def test_approved_discount_carries_into_billing(self):
        wo = self.work_order()
        estimate = self.estimate(wo, discount_bps=1000)
        svc.approve_estimate(self.store, estimate["id"])
        self.assertEqual(
            svc.get_work_order(self.store, wo["id"])
            ["approved_discount_bps"], 1000)
        for status in ("in_progress", "quality_check", "ready"):
            svc.set_work_order_status(self.store, wo["id"], status)
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01")
        self.assertEqual(charge["discount_cents"], 1000)
        self.assertEqual(charge["total_cents"], 10620)

    def test_explicit_discount_overrides_approved(self):
        wo = self.work_order()
        estimate = self.estimate(wo, discount_bps=1000)
        svc.approve_estimate(self.store, estimate["id"])
        for status in ("in_progress", "quality_check", "ready"):
            svc.set_work_order_status(self.store, wo["id"], status)
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01", discount_bps=0)
        self.assertEqual(charge["discount_cents"], 0)

    def test_approve_expired_estimate_rejected(self):
        wo = self.work_order()
        estimate = self.estimate(wo, valid_until="2026-01-10")
        with self.assertRaises(StateError):
            svc.approve_estimate(
                self.store, estimate["id"], on_date="2026-01-11")
        approved = svc.approve_estimate(
            self.store, estimate["id"], on_date="2026-01-10")
        self.assertEqual(approved["status"], "approved")

    def test_sent_estimate_lines_frozen(self):
        wo = self.work_order()
        estimate = self.estimate(wo)
        svc.set_estimate_status(self.store, estimate["id"], "sent")
        with self.assertRaises(StateError):
            svc.add_estimate_line(
                self.store, estimate["id"], "service", "Late",
                unit_price="1")
        line_id = svc.get_estimate(
            self.store, estimate["id"])["lines"][0]["id"]
        with self.assertRaises(StateError):
            svc.remove_estimate_line(self.store, line_id)

    def test_warranty_eligible_preserved_through_approval(self):
        wo = self.work_order()
        estimate = svc.create_estimate(self.store, wo["id"])
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "No warranty",
            unit_price="10", warranty_eligible=False)
        svc.add_estimate_line(
            self.store, estimate["id"], "service", "Covered",
            unit_price="10", warranty_eligible=True)
        svc.approve_estimate(self.store, estimate["id"])
        lines = svc.list_work_order_lines(self.store, wo["id"])
        self.assertEqual(
            [(l["description"], l["warranty_eligible"]) for l in lines],
            [("No warranty", 0), ("Covered", 1)])

    def test_set_status_approved_performs_full_approval(self):
        wo = self.work_order()
        estimate = self.estimate(wo)
        result = svc.set_estimate_status(
            self.store, estimate["id"], "approved")
        self.assertEqual(result["status"], "approved")
        self.assertEqual(
            len(svc.list_work_order_lines(self.store, wo["id"])), 1)

    def test_second_approved_estimate_conflicts(self):
        wo = self.work_order()
        first = self.estimate(wo)
        svc.approve_estimate(self.store, first["id"])
        second = self.estimate(wo)
        with self.assertRaises(ConflictError):
            svc.approve_estimate(self.store, second["id"])

    def test_migration_adds_columns_to_old_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            with Store(path):
                pass
            # Simulate a pre-upgrade database without the new columns.
            conn = sqlite3.connect(path)
            conn.execute(
                "ALTER TABLE work_orders DROP COLUMN approved_discount_bps")
            conn.execute(
                "ALTER TABLE estimate_lines DROP COLUMN warranty_eligible")
            conn.commit()
            conn.close()
            with Store(path) as store:
                wo_cols = {r["name"] for r in store.all(
                    "PRAGMA table_info(work_orders)")}
                el_cols = {r["name"] for r in store.all(
                    "PRAGMA table_info(estimate_lines)")}
            self.assertIn("approved_discount_bps", wo_cols)
            self.assertIn("warranty_eligible", el_cols)


# ---------------------------------------------------------------------------
# H3: warranty claims; H4: cancel restores stock
# ---------------------------------------------------------------------------

class WarrantyClaimTests(Base):
    def delivered(self):
        wo = self.ready_work_order()
        delivered = svc.deliver_work_order(
            self.store, wo["id"], odometer_out_km=50010,
            on_date="2026-01-10")
        return delivered["warranty"]

    def test_claim_before_start_rejected(self):
        warranty = self.delivered()
        with self.assertRaises(StateError):
            svc.claim_warranty(
                self.store, warranty["id"], "Early", on_date="2026-01-09")

    def test_claim_uses_vehicle_odometer_when_higher(self):
        warranty = self.delivered()  # limit 55010
        svc.update_odometer(self.store, warranty["vehicle_id"], 56000)
        with self.assertRaises(StateError):
            svc.claim_warranty(
                self.store, warranty["id"], "Hidden rollback",
                on_date="2026-02-01", odometer_km=51000)

    def test_claim_after_expiry_rejected_without_expire_run(self):
        warranty = self.delivered()
        with self.assertRaises(StateError):
            svc.claim_warranty(
                self.store, warranty["id"], "Late",
                on_date="2027-01-01")
        # Expiry day itself remains valid.
        claimed = svc.claim_warranty(
            self.store, warranty["id"], "Just in time",
            on_date=warranty["expires_on"])
        self.assertEqual(claimed["status"], "claimed")


class CancelRestoresStockTests(Base):
    def test_cancel_restores_consumed_stock_once(self):
        part = svc.create_part(self.store, "P-1", "Filter", stock_qty=5)
        wo = self.work_order()
        svc.add_work_order_line(
            self.store, wo["id"], "part", "Filter", qty="2",
            part_id=part["id"])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 3)
        svc.set_work_order_status(self.store, wo["id"], "cancelled")
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)
        movements = self.store.all(
            "SELECT reason, delta_qty FROM stock_movements "
            "WHERE work_order_id = ? ORDER BY id", (wo["id"],))
        self.assertEqual(
            [(m["reason"], m["delta_qty"]) for m in movements],
            [("work_order_line", -2), ("work_order_cancelled", 2)])

    def test_cancel_after_line_removal_does_not_double_restore(self):
        part = svc.create_part(self.store, "P-1", "Filter", stock_qty=5)
        wo = self.work_order()
        line = svc.add_work_order_line(
            self.store, wo["id"], "part", "Filter", qty="2",
            part_id=part["id"])
        svc.remove_work_order_line(self.store, line["id"])
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)
        svc.set_work_order_status(self.store, wo["id"], "cancelled")
        self.assertEqual(svc.get_part(self.store, part["id"])["stock_qty"], 5)


# ---------------------------------------------------------------------------
# M1 zero-total, M2 odometer, M3 caps, M4 duplicates, M5 snapshot, M7
# ---------------------------------------------------------------------------

class ZeroTotalChargeTests(Base):
    def test_manual_zero_charge_born_paid(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Free check", "0",
            due_date="2026-02-01")
        self.assertEqual(charge["total_cents"], 0)
        self.assertEqual(charge["status"], "paid")
        self.assertEqual(charge["balance_cents"], 0)

    def test_billed_zero_total_born_paid(self):
        wo = self.ready_work_order(unit_price="0")
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01")
        self.assertEqual(charge["status"], "paid")

    def test_full_discount_born_paid(self):
        wo = self.ready_work_order()
        charge = svc.bill_work_order(
            self.store, wo["id"], due_date="2026-02-01",
            discount_bps=10000)
        self.assertEqual(charge["total_cents"], 0)
        self.assertEqual(charge["status"], "paid")


class OdometerRollbackTests(Base):
    def test_create_work_order_lower_odometer_rejected_equal_ok(self):
        vehicle = self.vehicle(odometer_km=50000)
        with self.assertRaises(ValidationError):
            svc.create_work_order(
                self.store, vehicle["id"], odometer_in_km=49999)
        wo = svc.create_work_order(
            self.store, vehicle["id"], odometer_in_km=50000)
        self.assertEqual(wo["odometer_in_km"], 50000)

    def test_deliver_below_vehicle_odometer_rejected(self):
        wo = self.ready_work_order()
        svc.update_odometer(self.store, wo["vehicle_id"], 50500)
        with self.assertRaises(ValidationError):
            svc.deliver_work_order(
                self.store, wo["id"], odometer_out_km=50100)

    def test_record_service_lower_odometer_rejected(self):
        vehicle = self.vehicle(odometer_km=50000)
        with self.assertRaises(ValidationError):
            svc.record_service(
                self.store, vehicle["id"], "oil", "2026-01-05",
                odometer_km=45000)
        record = svc.record_service(
            self.store, vehicle["id"], "oil", "2026-01-05",
            odometer_km=50100)
        self.assertEqual(record["odometer_km"], 50100)
        self.assertEqual(
            svc.get_vehicle(self.store, vehicle["id"])["odometer_km"],
            50100)


class MagnitudeCapTests(Base):
    def test_validate_int_default_cap(self):
        self.assertEqual(validate_int(10**12, "x"), 10**12)
        with self.assertRaises(ValidationError):
            validate_int(10**12 + 1, "x")
        with self.assertRaises(ValidationError):
            validate_int("9" * 5000, "x")
        with self.assertRaises(ValidationError):
            validate_int(-(10**13), "x")

    def test_service_caps(self):
        customer = self.customer()
        with self.assertRaises(ValidationError):
            svc.create_vehicle(
                self.store, customer["id"], "33-333-33",
                odometer_km=10**9)
        with self.assertRaises(ValidationError):
            svc.create_part(self.store, "P-1", "Filter",
                            stock_qty=10**12)
        wo = self.work_order()
        with self.assertRaises(ValidationError):
            svc.add_work_order_line(
                self.store, wo["id"], "labor", "Huge", qty="99999999")
        with self.assertRaises(ValidationError):
            svc.get_customer(self.store, 10**13)

    def test_update_setting_caps(self):
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "warranty_days", 36501)
        with self.assertRaises(ValidationError):
            svc.update_setting(self.store, "warranty_km", 10**7 + 1)
        svc.update_setting(self.store, "warranty_days", 36500)
        svc.update_setting(self.store, "warranty_km", 10**7)


class DuplicateTests(Base):
    def test_exact_duplicate_payment_conflicts(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "other", "Fee", "100",
            due_date="2026-02-01", taxable=False)
        svc.record_payment(
            self.store, charge["id"], "2026-01-20", "40", method="card",
            reference="REF-1")
        with self.assertRaises(ConflictError):
            svc.record_payment(
                self.store, charge["id"], "2026-01-20", "40",
                method="card", reference="REF-1")
        # Different reference or empty reference is a distinct payment.
        svc.record_payment(
            self.store, charge["id"], "2026-01-20", "40", method="card",
            reference="REF-2")
        svc.record_payment(
            self.store, charge["id"], "2026-01-21", "20", method="cash")

    def test_manual_work_order_kind_rejected(self):
        customer = self.customer()
        with self.assertRaises(ValidationError):
            svc.create_charge(
                self.store, customer["id"], "work_order", "Sneaky", "10",
                due_date="2026-02-01")


class ReadSnapshotTests(Base):
    def test_snapshot_writes_are_rolled_back(self):
        self.customer()
        with self.store.read_snapshot():
            self.store.execute(
                "INSERT INTO customers (full_name) VALUES ('Ghost')")
            self.assertEqual(
                len(self.store.all("SELECT id FROM customers")), 2)
        self.assertEqual(
            len(self.store.all("SELECT id FROM customers")), 1)

    def test_transaction_inside_snapshot_rejected(self):
        with self.store.read_snapshot():
            with self.assertRaises(StateError):
                with self.store.transaction():
                    pass

    def test_reports_work_inside_snapshot(self):
        svc.load_demo(self.store)
        with self.store.read_snapshot():
            dashboard = reports.dashboard(self.store)
            revenue = reports.revenue_report(
                self.store, "2020-01-01", "2030-01-01")
        self.assertEqual(dashboard["customers"], 3)
        self.assertGreater(revenue["billed_cents"], 0)


class InactiveEntityTests(Base):
    def test_inactive_vehicle_and_customer_rejected(self):
        customer = self.customer()
        vehicle = self.vehicle(customer["id"])
        svc.set_vehicle_active(self.store, vehicle["id"], 0)
        with self.assertRaises(StateError):
            svc.create_appointment(
                self.store, vehicle["id"], "2026-02-01 09:00",
                "2026-02-01 10:00")
        with self.assertRaises(StateError):
            svc.create_work_order(self.store, vehicle["id"])
        svc.set_vehicle_active(self.store, vehicle["id"], 1)
        svc.set_customer_active(self.store, customer["id"], 0)
        with self.assertRaises(StateError):
            svc.create_work_order(self.store, vehicle["id"])

    def test_inactive_mechanic_and_bay_assignment_rejected(self):
        vehicle = self.vehicle()
        mechanic = svc.create_mechanic(self.store, "Maya Cohen")
        bay = svc.create_bay(self.store, "Bay 1")
        svc.set_mechanic_active(self.store, mechanic["id"], 0)
        svc.set_bay_active(self.store, bay["id"], 0)
        with self.assertRaises(StateError):
            svc.create_appointment(
                self.store, vehicle["id"], "2026-02-01 09:00",
                "2026-02-01 10:00", mechanic_id=mechanic["id"])
        wo = self.work_order(vehicle["id"])
        with self.assertRaises(StateError):
            svc.assign_work_order(
                self.store, wo["id"], mechanic_id=mechanic["id"])
        with self.assertRaises(StateError):
            svc.assign_work_order(self.store, wo["id"], bay_id=bay["id"])
        with self.assertRaises(StateError):
            svc.create_work_order(
                self.store, vehicle["id"], bay_id=bay["id"])

    def test_completed_on_cleared_when_leaving_ready(self):
        wo = self.ready_work_order()
        self.assertIsNotNone(
            svc.get_work_order(self.store, wo["id"])["completed_on"])
        back = svc.set_work_order_status(
            self.store, wo["id"], "quality_check")
        self.assertIsNone(back["completed_on"])


# ---------------------------------------------------------------------------
# QA D4 revenue basis, D6 CLI labels, lows
# ---------------------------------------------------------------------------

class RevenueBasisTests(Base):
    def test_billed_by_period_not_due_date(self):
        customer = self.customer()
        svc.create_charge(
            self.store, customer["id"], "service", "March work", "100",
            due_date="2026-04-15", taxable=False, on_date="2026-03-05")
        march = reports.revenue_report(
            self.store, "2026-03-01", "2026-03-31")
        self.assertEqual(march["charge_count"], 1)
        self.assertEqual(march["billed_cents"], 10000)
        self.assertIn("period", march["basis"])
        april = reports.revenue_report(
            self.store, "2026-04-01", "2026-04-30")
        self.assertEqual(april["charge_count"], 0)

    def test_legacy_empty_period_falls_back_to_due_date(self):
        customer = self.customer()
        charge = svc.create_charge(
            self.store, customer["id"], "service", "Legacy", "100",
            due_date="2026-03-15", taxable=False, on_date="2026-01-05")
        with self.store.transaction():
            self.store.execute(
                "UPDATE charges SET period = '' WHERE id = ?",
                (charge["id"],))
        march = reports.revenue_report(
            self.store, "2026-03-01", "2026-03-31")
        self.assertEqual(march["charge_count"], 1)


class CliRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "test.db")

    def run_cli(self, *args, stdin_bytes=None):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.TextIOWrapper(
            io.BytesIO(stdin_bytes or b""), encoding="utf-8")
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", stdin):
            code = cli.main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_money_and_qty_labels_not_raw_units(self):
        with Store(self.db) as store:
            customer = svc.create_customer(store, "Dana Levi")
            vehicle = svc.create_vehicle(store, customer["id"], "12-345-67")
            wo = svc.create_work_order(store, vehicle["id"])
            svc.add_work_order_line(
                store, wo["id"], "labor", "Work", qty="1.5",
                unit_price="100")
            for status in ("approved", "in_progress", "quality_check",
                           "ready"):
                svc.set_work_order_status(store, wo["id"], status)
            charge = svc.bill_work_order(
                store, wo["id"], due_date="2026-02-01")
        code, out, _err = self.run_cli("charge", str(charge["id"]))
        self.assertEqual(code, 0)
        self.assertIn("total: 177.00", out)
        self.assertNotIn("total_cents:", out)
        code, out, _err = self.run_cli("lines", str(wo["id"]))
        self.assertEqual(code, 0)
        self.assertIn("qty", out)
        self.assertNotIn("qty_milli", out)

    def test_import_non_utf8_clean_error(self):
        path = Path(self.tmp.name) / "bad.csv"
        path.write_bytes(b"full_name,kind\nDana \xff\xfe,private\n")
        code, _out, err = self.run_cli(
            "import-csv", "customers", "--input", str(path))
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertIn("UTF-8", err)

    def test_claim_warranty_notes_optional(self):
        with Store(self.db) as store:
            customer = svc.create_customer(store, "Dana Levi")
            vehicle = svc.create_vehicle(
                store, customer["id"], "12-345-67", odometer_km=1000)
            wo = svc.create_work_order(store, vehicle["id"])
            svc.add_work_order_line(
                store, wo["id"], "service", "Job", unit_price="10")
            for status in ("approved", "in_progress", "quality_check",
                           "ready"):
                svc.set_work_order_status(store, wo["id"], status)
            delivered = svc.deliver_work_order(store, wo["id"])
            warranty_id = delivered["warranty"]["id"]
        code, out, err = self.run_cli("claim-warranty", str(warranty_id))
        self.assertEqual(code, 0, err)
        self.assertIn("claimed", out)

    def test_cli_huge_int_clean_error(self):
        code, _out, err = self.run_cli(
            "add-vehicle", "--customer-id", "1", "--plate", "12-345-67",
            "--odometer-km", "99999999999999999999")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)


class LowSeverityTests(Base):
    def test_settings_currency_normalized_on_import(self):
        io_csv.import_csv(self.store, "settings", "key,value\ncurrency,eur\n")
        self.assertEqual(svc.get_settings(self.store)["currency"], "EUR")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "settings", "key,value\ncurrency,euro\n")

    def test_database_file_created_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "garage.db")
            with Store(path):
                pass
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)


# ---------------------------------------------------------------------------
# M6: web hardening
# ---------------------------------------------------------------------------

class WebHardeningTests(unittest.TestCase):
    def start(self, host="127.0.0.1", token=TOKEN, env=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = str(Path(tmp.name) / "web.db")
        with Store(db) as store:
            svc.create_customer(store, "Dana Levi")
        with mock.patch.dict(os.environ, env or {}):
            server = web.make_server(db, host, 0, token)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        return server

    @staticmethod
    def _stop(server, thread):
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    @staticmethod
    def _connect_host(server):
        host = server.server_address[0]
        return {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(
            host, host)

    def request(self, server, method="GET", path="/", headers=None,
                body=None, family=socket.AF_INET):
        host, port = self._connect_host(server), server.server_address[1]
        conn = http.client.HTTPConnection(host, port, timeout=10)
        hdrs = {"Authorization": f"Bearer {TOKEN}"}
        hdrs.update(headers or {})
        try:
            conn.request(method, path, body=body, headers=hdrs)
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def raw_request(self, server, payload: bytes) -> bytes:
        host, port = self._connect_host(server), server.server_address[1]
        with socket.create_connection((host, port), timeout=10) as sock:
            sock.sendall(payload)
            chunks = []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"\r\n\r\n" in b"".join(chunks):
                    break
            return b"".join(chunks)

    def test_host_allowlist_on_wildcard_bind(self):
        server = self.start(host="0.0.0.0")
        self.assertEqual(
            self.request(server, headers={"Host": "evil.example.com"}),
            403)
        self.assertEqual(
            self.request(server, headers={"Host": "localhost"}), 200)

    def test_allow_any_host_requires_explicit_bind_and_env(self):
        # Wildcard bind + env is NOT enough.
        server = self.start(
            host="0.0.0.0", env={"GARAGEDESK_ALLOW_ANY_HOST": "1"})
        with mock.patch.dict(
                os.environ, {"GARAGEDESK_ALLOW_ANY_HOST": "1"}):
            self.assertEqual(
                self.request(server, headers={"Host": "evil.example.com"}),
                403)
        # Explicit non-loopback bind + env allows any Host.
        server2 = self.start(
            host="127.0.0.2", env={"GARAGEDESK_ALLOW_ANY_HOST": "1"})
        with mock.patch.dict(
                os.environ, {"GARAGEDESK_ALLOW_ANY_HOST": "1"}):
            self.assertEqual(
                self.request(
                    server2, headers={"Host": "garage.example.com"}),
                200)
        # Without the env var, a foreign Host is rejected there too.
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                self.request(
                    server2, headers={"Host": "garage.example.com"}),
                403)

    def test_ipv6_loopback_bind(self):
        try:
            server = self.start(host="::1")
        except (OSError, ValidationError) as exc:
            self.skipTest(f"IPv6 unavailable: {exc}")
        self.assertEqual(
            self.request(server, headers={"Host": "[::1]"}), 200)

    def test_short_token_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "web.db")
            with self.assertRaises(ValidationError):
                web.make_server(db, "127.0.0.1", 0, "short")
            with mock.patch.dict(
                    os.environ, {"GARAGEDESK_TOKEN": "short"}):
                with self.assertRaises(ValidationError):
                    web.make_server(db, "127.0.0.1", 0, None)

    def test_chunked_and_duplicate_content_length_rejected(self):
        server = self.start()
        response = self.raw_request(server, (
            b"POST /customers HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n"))
        self.assertIn(b" 400 ", response.split(b"\r\n", 1)[0])
        response = self.raw_request(server, (
            b"POST /customers HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
            b"Content-Length: 0\r\nContent-Length: 0\r\n\r\n"))
        self.assertIn(b" 400 ", response.split(b"\r\n", 1)[0])

    def test_handler_timeout_and_thread_cap_configured(self):
        self.assertEqual(web._Handler.timeout, 10)
        server = self.start()
        self.assertGreaterEqual(server.request_queue_size, 16)
        self.assertEqual(
            server._request_semaphore._value,
            web.MAX_CONCURRENT_REQUESTS)


if __name__ == "__main__":
    unittest.main()
