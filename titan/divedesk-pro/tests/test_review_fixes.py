"""Regression tests for the independent review findings (M1-M10
plus minors). Each test reproduces the reviewer's sequence and
asserts the fixed behaviour."""
import contextlib
import hashlib
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from divedesk.cli import main as cli_main
from divedesk.errors import ConflictError, ValidationError
from divedesk.io_csv import (export_backup, export_customers_csv,
                             import_customers_csv, restore_backup)
from divedesk.reports import Reports
from divedesk.web import make_server


def reseal(payload):
    payload = {k: v for k, v in payload.items() if k != "checksum"}
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode()
    payload["checksum"] = hashlib.sha256(canonical).hexdigest()
    return payload


class DepositCancelledTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)

    def test_card_deposit_refundable_after_cancel(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 20000,
                                kind="deposit", method="card")
        self.svc.cancel_rental(rental["id"])
        self.svc.refund_payment("rental", rental["id"], 20000,
                                kind="deposit", method="card")
        self.assertEqual(
            self.svc.get_rental(rental["id"])
            ["deposit_collected_cents"], 0)

    def test_gift_deposit_refundable_after_cancel(self):
        card = self.svc.issue_gift_card(30000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.redeem_gift_card(card["code"], "rental",
                                  rental["id"], 20000,
                                  kind="deposit")
        self.svc.cancel_rental(rental["id"])
        self.svc.refund_to_gift_card(card["code"], "rental",
                                     rental["id"], 20000,
                                     kind="deposit")
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            30000)
        self.assertEqual(
            self.svc.get_rental(rental["id"])
            ["deposit_collected_cents"], 0)

    def test_release_deposit_after_cancel_returns_all(self):
        card = self.svc.issue_gift_card(30000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.redeem_gift_card(card["code"], "rental",
                                  rental["id"], 20000,
                                  kind="deposit")
        self.svc.cancel_rental(rental["id"])
        result = self.svc.release_deposit(rental["id"])
        self.assertEqual(result["deposit_released_cents"], 20000)
        self.assertEqual(result["deposit_applied_cents"], 0)
        self.assertEqual(
            self.svc.get_gift_card(card["code"])["balance_cents"],
            30000)


class DamagedAndQcTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        self.svc.seed_service_catalog()

    def test_damaged_equipment_quarantined_and_unrentable(self):
        reg = seed_equipment(self.svc, "REG-DMG", "regulator",
                             condition="damaged", status="available")
        self.assertEqual(reg["status"], "maintenance")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"], reg["id"])

    def test_damaged_return_cannot_be_freed_by_status_flip(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["regulator"]["id"])
        self.svc.return_items(rental["id"], [{
            "equipment_id": self.fleet["regulator"]["id"],
            "condition": "damaged", "damage_cents": 1000,
            "damage_notes": "free-flow"}])
        with self.assertRaises(ConflictError):
            self.svc.set_equipment_status(
                self.fleet["regulator"]["id"], "available")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"],
                        self.fleet["regulator"]["id"])

    def test_qc_fail_rework_cancel_quarantines(self):
        job = self.svc.create_job(
            equipment_id=self.fleet["regulator"]["id"],
            services=["REG-ANNUAL"])
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        self.svc.record_qc(job["id"], passed=False,
                           pressure_bar=200, notes="leaks")
        self.svc.advance_job(job["id"], "in_progress")  # rework
        self.svc.cancel_job(job["id"])
        equip = self.svc.get_equipment(self.fleet["regulator"]["id"])
        self.assertEqual(equip["status"], "maintenance")
        with self.assertRaises(ConflictError):
            self.svc.set_equipment_status(equip["id"], "available")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"], equip["id"])
        # A fresh job that passes QC releases it.
        job2 = self.svc.create_job(equipment_id=equip["id"],
                                   services=["REG-ANNUAL"])
        self.svc.advance_job(job2["id"], "in_progress")
        self.svc.advance_job(job2["id"], "quality_check")
        self.svc.record_qc(job2["id"], passed=True, pressure_bar=200)
        self.svc.advance_job(job2["id"], "ready")
        self.svc.record_payment("job", job2["id"],
                                job2["total_cents"])
        self.svc.advance_job(job2["id"], "picked_up")
        self.assertEqual(
            self.svc.get_equipment(equip["id"])["status"],
            "available")

    def test_qc_pass_pressure_floor(self):
        job = self.svc.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Reg set", services=["REG-ANNUAL"])
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        with self.assertRaises(ValidationError):
            self.svc.record_qc(job["id"], passed=True, pressure_bar=1)


class RentalWindowAndExpiryTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)

    def test_vip_must_cover_whole_rental(self):
        tank = seed_equipment(self.svc, "TNK-VIP", "tank",
                              vip_expires_on="2026-12-21")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"], tank["id"],
                        hours=24 * 7, plan="week")

    def test_service_due_must_cover_whole_rental(self):
        reg = seed_equipment(self.svc, "REG-DUE", "regulator",
                             service_due_on="2026-12-22")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"], reg["id"],
                        hours=24 * 7, plan="week")

    def test_extend_reruns_safety_gates(self):
        tank = seed_equipment(self.svc, "TNK-VIP", "tank",
                              vip_expires_on="2026-12-25")
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    tank["id"])
        with self.assertRaises(ConflictError):
            self.svc.extend_rental(
                rental["id"],
                self.svc.now() + timedelta(days=30))

    def test_checkout_before_start_blocked(self):
        rental = make_rental(
            self.svc, self.customer["id"], self.fleet["bcd"]["id"],
            start=self.svc.now() + timedelta(days=30))
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])

    def test_checkout_after_end_blocked(self):
        rental = make_rental(
            self.svc, self.customer["id"], self.fleet["bcd"]["id"],
            start=self.svc.now() - timedelta(days=5), hours=24)
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])

    def test_extend_while_overdue_keeps_late_fee(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.clock.advance(hours=34)  # 10h overdue
        extended = self.svc.extend_rental(
            rental["id"],
            parse_start(rental) + timedelta(days=3))
        self.assertEqual(extended["late_fee_cents"], 5000)
        returned = self.svc.return_rental(rental["id"])
        self.assertEqual(returned["late_fee_cents"], 5000)
        self.assertEqual(returned["total_cents"], 7500 + 5000)


def parse_start(rental):
    from divedesk.domain import parse_datetime
    return parse_datetime(rental["start_at"], "start_at")


class CourseGateTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.instructor, self.guide, self.tech = seed_staff(self.svc)

    def _course(self, code, starts_on, ends_on, price=0):
        return self.svc.create_course(
            code, "open_water", self.instructor["id"], capacity=8,
            price_cents=price, starts_on=starts_on, ends_on=ends_on)

    def test_backdated_course_stale_medical_blocked(self):
        course = self._course("OW-2020", "2020-06-01", "2020-06-04")
        student = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none", medical_form_on="2020-01-01")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_future_course_current_medical_ok(self):
        course = self._course("OW-2028", "2028-06-01", "2028-06-04")
        student = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none", medical_form_on="2026-12-01")
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.assertEqual(enrollment["status"], "enrolled")

    def test_completion_rechecks_medical_currency(self):
        course = self._course("OW-1", "2027-01-10", "2027-01-13",
                              price=1000)
        student = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none", medical_form_on="2026-06-01")
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.svc.record_payment("enrollment", enrollment["id"],
                                1000, method="card")
        self.svc.clock.advance(days=400)
        with self.assertRaises(ConflictError):
            self.svc.complete_enrollment(enrollment["id"])
        self.svc.record_medical(student["id"])
        done = self.svc.complete_enrollment(enrollment["id"])
        self.assertEqual(done["status"], "completed")

    def test_inactive_instructor_blocks_session_and_enroll(self):
        course = self._course("OW-1", "2027-01-10", "2027-01-13")
        self.svc.set_staff_active(self.instructor["id"], False)
        with self.assertRaises(ConflictError):
            self.svc.add_session(course["id"],
                                 "2027-01-10T09:00:00+00:00",
                                 "2027-01-10T12:00:00+00:00")
        student = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_refund_after_certification_blocked(self):
        course = self._course("OW-1", "2027-01-10", "2027-01-13",
                              price=1000)
        student = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none")
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.svc.record_payment("enrollment", enrollment["id"],
                                1000, method="card")
        self.svc.complete_enrollment(enrollment["id"])
        with self.assertRaises(ConflictError):
            self.svc.refund_payment("enrollment", enrollment["id"],
                                    1000, method="card")


class TripGateTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.instructor, self.guide, self.tech = seed_staff(self.svc)
        self.customer = seed_customer(self.svc)
        self.trip = self.svc.create_trip(
            "Reef", self.guide["id"], "2026-12-21T08:00:00+00:00",
            "2026-12-21T12:00:00+00:00", capacity=12,
            price_per_seat_cents=8500, max_depth_m=18,
            min_cert_level="open_water")

    def test_extra_seats_need_named_divers(self):
        with self.assertRaises(ValidationError):
            self.svc.book_trip(self.trip["id"], self.customer["id"],
                               seats=3)

    def test_passenger_gated_and_on_manifest(self):
        uncertified = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none")
        with self.assertRaises(ConflictError):
            self.svc.book_trip(
                self.trip["id"], self.customer["id"], seats=2,
                passenger_customer_ids=[uncertified["id"]])
        passenger = seed_customer(self.svc, name="Bob",
                                  email="bob@example.com")
        self.svc.book_trip(
            self.trip["id"], self.customer["id"], seats=2,
            passenger_customer_ids=[passenger["id"]])
        manifest = self.svc.trip_manifest(self.trip["id"])
        self.assertEqual(manifest["total_seats"], 2)
        names = [manifest["manifest"][0]["customer_name"]] + [
            p["customer_name"]
            for p in manifest["manifest"][0]["passengers"]]
        self.assertEqual(names, ["Maya Chen", "Bob"])

    def test_check_in_rechecks_certification(self):
        booking = self.svc.book_trip(self.trip["id"],
                                     self.customer["id"])
        self.svc.update_customer(self.customer["id"],
                                 cert_level="none", active=False)
        with self.assertRaises(ConflictError):
            self.svc.check_in_booking(booking["id"])

    def test_session_trip_guide_clash_both_ways(self):
        course = self.svc.create_course(
            "OW-1", "open_water", self.instructor["id"],
            starts_on="2026-12-21", ends_on="2026-12-21")
        self.svc.add_session(course["id"],
                             "2026-12-21T09:00:00+00:00",
                             "2026-12-21T13:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.create_trip(
                "Boat", self.instructor["id"],
                "2026-12-21T10:00:00+00:00",
                "2026-12-21T14:00:00+00:00")
        trip = self.svc.create_trip(
            "Boat2", self.instructor["id"],
            "2026-12-22T10:00:00+00:00",
            "2026-12-22T14:00:00+00:00")
        self.assertEqual(trip["status"], "scheduled")
        with self.assertRaises(ConflictError):
            self.svc.add_session(course["id"],
                                 "2026-12-22T11:00:00+00:00",
                                 "2026-12-22T12:00:00+00:00")


class FillGateTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        _i, _g, self.tech = seed_staff(self.svc)

    def _trimix(self, **kwargs):
        kwargs.setdefault("gas_type", "trimix")
        kwargs.setdefault("o2_percent_x10", 180)
        kwargs.setdefault("helium_percent_x10", 450)
        kwargs.setdefault("measured_o2_x10", 180)
        return self.svc.create_fill(self.fleet["tank"]["id"],
                                    **kwargs)

    def test_trimix_needs_customer_and_operator(self):
        with self.assertRaises(ValidationError):
            self._trimix()
        with self.assertRaises(ValidationError):
            self._trimix(customer_id=self.customer["id"])
        with self.assertRaises(ValidationError):
            self._trimix(filled_by_id=self.tech["id"])
        fill = self._trimix(customer_id=self.customer["id"],
                            filled_by_id=self.tech["id"])
        self.assertEqual(fill["gas_type"], "trimix")

    def test_nitrox_tank_not_rentable_to_non_nitrox(self):
        self.svc.create_fill(
            self.fleet["tank"]["id"], gas_type="nitrox",
            o2_percent_x10=320, measured_o2_x10=320,
            customer_id=self.customer["id"],
            filled_by_id=self.tech["id"], end_pressure_bar=200)
        ow = seed_customer(self.svc, name="Bob",
                           email="bob@example.com",
                           cert_level="open_water",
                           nitrox_certified=False)
        with self.assertRaises(ConflictError):
            make_rental(self.svc, ow["id"], self.fleet["tank"]["id"])
        # An air fill resets the contents; then it rents.
        self.svc.create_fill(self.fleet["tank"]["id"],
                             end_pressure_bar=200)
        rental = make_rental(self.svc, ow["id"],
                             self.fleet["tank"]["id"])
        self.assertEqual(rental["status"], "reserved")

    def test_trimix_tank_not_rentable_below_advanced(self):
        self._trimix(customer_id=self.customer["id"],
                     filled_by_id=self.tech["id"],
                     end_pressure_bar=200)
        ow_nitrox = seed_customer(
            self.svc, name="Bob", email="bob@example.com",
            cert_level="open_water", nitrox_certified=True)
        with self.assertRaises(ConflictError):
            make_rental(self.svc, ow_nitrox["id"],
                        self.fleet["tank"]["id"])

    def test_fill_end_pressure_floor(self):
        with self.assertRaises(ValidationError):
            self.svc.create_fill(self.fleet["tank"]["id"],
                                 end_pressure_bar=1)


class OutstandingTests(unittest.TestCase):
    def test_returned_rental_debt_is_outstanding(self):
        svc = make_service()
        customer = seed_customer(svc)
        fleet = seed_fleet(svc)
        rental = checked_out_rental(svc, customer["id"],
                                    fleet["bcd"]["id"])
        svc.return_items(rental["id"], [{
            "equipment_id": fleet["bcd"]["id"],
            "condition": "damaged", "damage_cents": 10000,
            "damage_notes": "torn bladder"}])
        rows = Reports(svc).outstanding_balances()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ref_type"], "rental")
        self.assertEqual(rows[0]["balance_cents"], 12500)
        self.assertEqual(Reports(svc).summary()
                         ["outstanding_cents"], 12500)


class LiveInvoiceBlockTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)
        self.svc.seed_service_catalog()

    def test_partial_sale_return_blocked_under_invoice(self):
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR", "quantity": 2}])
        self.svc.record_payment("sale", sale["id"], 17998,
                                method="card")
        invoice = self.svc.create_invoice("sale", sale["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_sale_items(sale["id"],
                                       [{"sku": "MASK-CLR"}])
        self.svc.void_invoice(invoice["id"], "return coming")
        result = self.svc.return_sale_items(sale["id"],
                                            [{"sku": "MASK-CLR"}])
        self.assertEqual(result["refund_cents"], 8999)

    def test_job_part_and_extension_blocked_under_invoice(self):
        job = self.svc.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Reg set", services=["REG-ANNUAL"])
        self.svc.create_invoice("job", job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_job_part(job["id"], sku="ORING-KIT")
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.create_invoice("rental", rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.extend_rental(
                rental["id"], self.svc.now() + timedelta(days=2))


class BackupTamperTests(unittest.TestCase):
    def _scenario(self):
        svc = make_service()
        customer = seed_customer(svc)
        fleet = seed_fleet(svc)
        seed_products(svc)
        _i, guide, tech = seed_staff(svc)
        return svc, customer, fleet, guide, tech

    def _rejected(self, payload):
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), reseal(payload))

    def test_gift_double_spend_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        card = svc.issue_gift_card(10000, code="GIFT-BASE")
        sale = svc.create_sale([{"sku": "MASK-CLR"}])
        payload = export_backup(svc)
        payload["tables"]["payments"].append({
            "id": 999, "ref_type": "sale", "ref_id": sale["id"],
            "kind": "charge", "method": "gift_card",
            "amount_cents": 8999, "gift_card_code": card["code"],
            "notes": "gift card redemption",
            "created_at": "2026-12-20T10:00:00+00:00"})
        self._rejected(payload)

    def test_gift_balance_above_initial_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        svc.issue_gift_card(10000)
        payload = export_backup(svc)
        payload["tables"]["gift_cards"][0]["balance_cents"] = 1000000
        entry = payload["tables"]["gift_ledger"][0]
        entry["delta_cents"] = 1000000
        entry["balance_after"] = 1000000
        self._rejected(payload)

    def test_invoice_detached_from_record_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        sale = svc.create_sale([{"sku": "MASK-CLR"}])
        svc.create_invoice("sale", sale["id"])
        payload = export_backup(svc)
        invoice = payload["tables"]["invoices"][0]
        invoice["subtotal_cents"] = 100
        invoice["total_cents"] = 100
        invoice["lines_json"] = json.dumps({
            "lines": [{"description": "x", "amount_cents": 100}],
            "returns_cents": 0})
        self._rejected(payload)

    def test_500_percent_tax_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        svc.create_sale([{"sku": "MASK-CLR"}])
        payload = export_backup(svc)
        sale = payload["tables"]["sales"][0]
        sale["tax_bps"] = 50000
        sale["tax_cents"] = 44995
        sale["total_cents"] = 53994
        self._rejected(payload)

    def test_corrupt_fill_rejected(self):
        svc, customer, fleet, _g, tech = self._scenario()
        svc.create_fill(fleet["tank"]["id"], gas_type="nitrox",
                        o2_percent_x10=320, measured_o2_x10=320,
                        customer_id=customer["id"],
                        filled_by_id=tech["id"],
                        end_pressure_bar=200)
        payload = export_backup(svc)
        fill = payload["tables"]["tank_fills"][0]
        fill["o2_percent_x10"] = 900
        fill["measured_o2_x10"] = 200
        fill["helium_percent_x10"] = 500
        fill["mod_m"] = 999
        self._rejected(payload)

    def test_checked_out_gate_violation_rejected(self):
        svc, customer, fleet, _g, _t = self._scenario()
        checked_out_rental(svc, customer["id"], fleet["tank"]["id"])
        payload = export_backup(svc)
        for row in payload["tables"]["equipment"]:
            if row["asset_code"] == "TNK-001":
                row["vip_expires_on"] = "2020-01-01"
        cust = payload["tables"]["customers"][0]
        cust["cert_level"] = "none"
        cust["waiver_signed"] = 0
        cust["waiver_signed_on"] = None
        payload["tables"]["rentals"][0][
            "planned_max_depth_m"] = 40
        self._rejected(payload)

    def test_picked_up_job_without_qc_rejected(self):
        svc, customer, _f, _g, _t = self._scenario()
        svc.seed_service_catalog()
        job = svc.create_job(customer_id=customer["id"],
                             customer_equipment="Reg set",
                             services=["REG-ANNUAL"])
        svc.advance_job(job["id"], "in_progress")
        svc.advance_job(job["id"], "quality_check")
        svc.record_qc(job["id"], passed=True, pressure_bar=200)
        svc.advance_job(job["id"], "ready")
        svc.record_payment("job", job["id"], job["total_cents"])
        svc.advance_job(job["id"], "picked_up")
        payload = export_backup(svc)
        payload["tables"]["service_jobs"][0]["qc_passed"] = 0
        payload["tables"]["service_jobs"][0]["qc_quarantine"] = 1
        self._rejected(payload)

    def test_negative_capacity_and_bad_flags_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        instructor = svc.list_staff(role="instructor")[0]
        svc.create_course("OW-1", "open_water", instructor["id"],
                          starts_on="2027-01-10")
        payload = export_backup(svc)
        payload["tables"]["courses"][0]["capacity"] = -5
        self._rejected(payload)
        payload = export_backup(svc)
        cust = payload["tables"]["customers"][0]
        cust["waiver_signed"] = 2
        cust["nitrox_certified"] = 99
        cust["logged_dives"] = -50
        self._rejected(payload)

    def test_arbitrary_refunded_cents_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        svc.create_sale([{"sku": "MASK-CLR"}])
        payload = export_backup(svc)
        payload["tables"]["sales"][0]["refunded_cents"] = 5000
        self._rejected(payload)

    def test_stock_move_detached_from_sale_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        svc.create_sale([{"sku": "MASK-CLR"}])
        payload = export_backup(svc)
        for move in payload["tables"]["stock_moves"]:
            if move["reason"] == "sale":
                move["delta"] = 999
                move["balance_after"] = 1011
        for product in payload["tables"]["products"]:
            if product["sku"] == "MASK-CLR":
                product["stock"] = 1011
        self._rejected(payload)

    def test_duplicate_counter_and_extra_keys_rejected(self):
        svc, _c, _f, _g, _t = self._scenario()
        svc.create_sale([{"sku": "MASK-CLR"}])
        svc.create_invoice("sale", 1)
        payload = export_backup(svc)
        payload["tables"]["counters"].append(
            dict(payload["tables"]["counters"][0]))
        self._rejected(payload)
        payload = export_backup(svc)
        payload["tables"]["invoices"][0]["number"] = "HACKED-1"
        self._rejected(payload)
        payload = export_backup(svc)
        payload["evil"] = 1
        self._rejected(payload)

    def test_booking_seats_without_passengers_rejected(self):
        svc, customer, _f, guide, _t = self._scenario()
        trip = svc.create_trip(
            "Reef", guide["id"], "2026-12-21T08:00:00+00:00",
            "2026-12-21T12:00:00+00:00", price_per_seat_cents=8500)
        svc.book_trip(trip["id"], customer["id"])
        payload = export_backup(svc)
        booking = payload["tables"]["trip_bookings"][0]
        booking["seats"] = 3
        booking["subtotal_cents"] = 25500
        booking["total_cents"] = 25500
        self._rejected(payload)

    def test_v1_backup_still_restores(self):
        svc, customer, fleet, _g, _t = self._scenario()
        checked_out_rental(svc, customer["id"], fleet["bcd"]["id"])
        payload = export_backup(svc)
        payload["version"] = 1
        del payload["tables"]["trip_passengers"]
        for job in payload["tables"]["service_jobs"]:
            del job["qc_quarantine"]
        other = make_service()
        result = restore_backup(other, reseal(payload))
        self.assertTrue(result["restored"])
        self.assertEqual(len(other.list_rentals()), 1)


class MinorFixTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)

    def test_csv_quote_formula_round_trip(self):
        self.svc.add_customer("'=cmd", email="q@example.com")
        self.svc.add_customer("=cmd", email="f@example.com")
        text = export_customers_csv(self.svc)
        other = make_service()
        import_customers_csv(other, text)
        names = {c["name"] for c in other.list_customers()}
        self.assertIn("'=cmd", names)
        self.assertIn("=cmd", names)

    def test_search_like_wildcards_are_literal(self):
        seed_customer(self.svc, name="Bob", email="bob@example.com")
        seed_customer(self.svc, name="100% Diver",
                      email="pct@example.com")
        self.assertEqual(
            [c["name"] for c in self.svc.list_customers(search="%")],
            ["100% Diver"])
        self.assertEqual(
            self.svc.list_customers(search="_ob"), [])

    def test_absurd_money_return_not_stuck(self):
        self.svc.set_setting("tax_bps", 1000)
        bcd = seed_equipment(
            self.svc, "BCD-BIG", "bcd",
            purchase_cost_cents=10 ** 15,
            rate_day_cents=9 * 10 ** 14, deposit_cents=0)
        rental = make_rental(self.svc, self.customer["id"],
                             bcd["id"])
        self.svc.checkout_rental(rental["id"])
        returned = self.svc.return_items(rental["id"], [{
            "equipment_id": bcd["id"], "condition": "damaged",
            "damage_cents": 9 * 10 ** 14,
            "damage_notes": "destroyed"}])
        self.assertEqual(returned["status"], "returned")
        self.assertGreater(returned["total_cents"], 10 ** 15)

    def test_cli_clean_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "dive.db")
            for argv in (["--db", db, "sale-create", "MASK:abc"],
                         ["--db", db, "restore", "/nonexistent.json"]):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli_main(argv)
                self.assertEqual(code, 1)
                self.assertNotIn("Traceback", err.getvalue())
                self.assertIn("error", json.loads(err.getvalue()))

    def test_web_post_origin_and_content_length(self):
        server = make_server(self.svc, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            def post(headers, body="name=Evil"):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                conn.request("POST", "/customers", body=body,
                             headers=headers)
                response = conn.getresponse()
                response.read()
                conn.close()
                return response.status

            form = {"Content-Type":
                    "application/x-www-form-urlencoded"}
            self.assertEqual(post(form), 403)  # no Origin
            self.assertEqual(post({**form, "Origin":
                                   "http://localhost:9999"}), 403)
            self.assertEqual(post({**form, "Origin":
                                   f"http://127.0.0.1:{port}"},
                                  body="name=Legit"), 200)
            for bad_length in ("abc", "-5"):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                conn.putrequest("POST", "/customers",
                                skip_host=False,
                                skip_accept_encoding=True)
                conn.putheader("Origin", f"http://127.0.0.1:{port}")
                conn.putheader("Content-Type",
                               "application/x-www-form-urlencoded")
                conn.putheader("Content-Length", bad_length)
                conn.endheaders(b"name=Evil")
                response = conn.getresponse()
                response.read()
                conn.close()
                self.assertEqual(response.status, 400)
            names = [c["name"] for c in self.svc.list_customers()]
            self.assertNotIn("Evil", names)
        finally:
            server.shutdown()
            server.server_close()


class Round2QcQuarantineTests(unittest.TestCase):
    """Re-verification M3 residual: quarantine keyed only to the
    latest job, so a second created-and-cancelled job freed
    QC-failed gear. Quarantine is equipment-level now."""

    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        self.svc.seed_service_catalog()
        self.reg = self.fleet["regulator"]

    def _quarantine_regulator(self):
        job = self.svc.create_job(equipment_id=self.reg["id"],
                                  services=["REG-ANNUAL"])
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        self.svc.record_qc(job["id"], passed=False,
                           pressure_bar=200, notes="leaks")
        self.svc.advance_job(job["id"], "in_progress")  # rework
        self.svc.cancel_job(job["id"])
        equip = self.svc.get_equipment(self.reg["id"])
        self.assertEqual(equip["status"], "maintenance")
        self.assertTrue(equip["qc_quarantined"])

    def _assert_still_quarantined(self):
        equip = self.svc.get_equipment(self.reg["id"])
        self.assertEqual(equip["status"], "maintenance")
        self.assertTrue(equip["qc_quarantined"])
        with self.assertRaises(ConflictError):
            self.svc.set_equipment_status(equip["id"], "available")
        with self.assertRaises(ConflictError):
            self.svc.set_equipment_status(
                equip["id"], "available", condition="good")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"], equip["id"])

    def _release_via_qc_pass_and_pickup(self):
        job = self.svc.create_job(equipment_id=self.reg["id"],
                                  services=["REG-ANNUAL"])
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        self.svc.record_qc(job["id"], passed=True, pressure_bar=200)
        self.svc.advance_job(job["id"], "ready")
        # Passed QC but not yet picked up: still quarantined.
        self.assertTrue(self.svc.get_equipment(
            self.reg["id"])["qc_quarantined"])
        self.svc.record_payment("job", job["id"],
                                job["total_cents"])
        self.svc.advance_job(job["id"], "picked_up")
        equip = self.svc.get_equipment(self.reg["id"])
        self.assertEqual(equip["status"], "available")
        self.assertFalse(equip["qc_quarantined"])

    def test_second_job_cancelled_while_received_keeps_quarantine(
            self):
        self._quarantine_regulator()
        job2 = self.svc.create_job(equipment_id=self.reg["id"],
                                   services=["REG-ANNUAL"])
        self.svc.cancel_job(job2["id"])  # cancelled while received
        self._assert_still_quarantined()
        self._release_via_qc_pass_and_pickup()
        rental = make_rental(self.svc, self.customer["id"],
                             self.reg["id"])
        self.assertEqual(rental["status"], "reserved")

    def test_second_job_cancelled_in_progress_keeps_quarantine(
            self):
        self._quarantine_regulator()
        job2 = self.svc.create_job(equipment_id=self.reg["id"],
                                   services=["REG-ANNUAL"])
        self.svc.advance_job(job2["id"], "in_progress")
        self.svc.cancel_job(job2["id"])
        self._assert_still_quarantined()

    def test_repeated_cancels_and_updates_never_clear_quarantine(
            self):
        self._quarantine_regulator()
        for advance in (False, True, False):
            job = self.svc.create_job(equipment_id=self.reg["id"],
                                      services=["REG-ANNUAL"])
            if advance:
                self.svc.advance_job(job["id"], "in_progress")
            self.svc.cancel_job(job["id"])
            self._assert_still_quarantined()
        # Field updates do not clear it either.
        self.svc.update_equipment(
            self.reg["id"], condition="excellent",
            service_due_on="2028-01-01", notes="looks fine")
        self._assert_still_quarantined()
        # Retiring is allowed; un-retiring into the fleet is not.
        self.svc.set_equipment_status(self.reg["id"], "retired")
        with self.assertRaises(ConflictError):
            self.svc.set_equipment_status(self.reg["id"],
                                          "available")
        self.svc.set_equipment_status(self.reg["id"], "maintenance")
        self._assert_still_quarantined()
        # Availability views exclude it.
        now = self.svc.now()
        self.assertFalse(self.svc.check_availability(
            self.reg["id"], now, now + timedelta(days=1))
            ["available"])
        codes = [e["asset_code"] for e in
                 self.svc.search_availability(
                     now, now + timedelta(days=1))]
        self.assertNotIn("REG-001", codes)

    def test_requarantine_after_release(self):
        self._quarantine_regulator()
        self._release_via_qc_pass_and_pickup()
        self._quarantine_regulator()
        job = self.svc.create_job(equipment_id=self.reg["id"],
                                  services=["REG-ANNUAL"])
        self.svc.cancel_job(job["id"])
        self._assert_still_quarantined()

    def test_backup_with_laundered_quarantine_rejected(self):
        self._quarantine_regulator()
        job2 = self.svc.create_job(equipment_id=self.reg["id"],
                                   services=["REG-ANNUAL"])
        self.svc.cancel_job(job2["id"])
        # The honest backup restores, quarantine intact.
        other = make_service()
        restore_backup(other, reseal(export_backup(self.svc)))
        reg = other.find_equipment("REG-001")
        self.assertTrue(reg["qc_quarantined"])
        with self.assertRaises(ConflictError):
            other.set_equipment_status(reg["id"], "available")
        # A resealed backup claiming the gear is available --
        # the state the old second-job sequence produced -- is
        # rejected.
        payload = export_backup(self.svc)
        for row in payload["tables"]["equipment"]:
            if row["asset_code"] == "REG-001":
                row["status"] = "available"
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), reseal(payload))


class Round2FillCancelAndDepthTests(unittest.TestCase):
    """Re-verification minors: cancelling a completed enriched
    fill erased the tank's gas, and planned_max_depth_m=0 (the
    CLI default) skipped the MOD gate."""

    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)  # AOW, nitrox
        self.fleet = seed_fleet(self.svc)
        self.tank = self.fleet["tank"]
        _i, _g, self.tech = seed_staff(self.svc)
        self.ow_plain = seed_customer(
            self.svc, name="Bob", email="bob@example.com",
            cert_level="open_water", nitrox_certified=False)

    def _nitrox(self, o2=320):
        return self.svc.create_fill(
            self.tank["id"], gas_type="nitrox", o2_percent_x10=o2,
            measured_o2_x10=o2, customer_id=self.customer["id"],
            filled_by_id=self.tech["id"], end_pressure_bar=200)

    def test_cancelled_nitrox_fill_retains_gas(self):
        fill = self._nitrox()
        cancelled = self.svc.cancel_fill(fill["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        equip = self.svc.get_equipment(self.tank["id"])
        self.assertEqual(equip["current_gas_type"], "nitrox")
        self.assertEqual(equip["current_mod_m"], 33)
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.ow_plain["id"],
                        self.tank["id"])
        # A nitrox diver with an explicit in-MOD depth rents it.
        rental = make_rental(self.svc, self.customer["id"],
                             self.tank["id"],
                             planned_max_depth_m=18)
        self.assertEqual(rental["status"], "reserved")

    def test_cancelled_air_refill_reverts_to_nitrox(self):
        self._nitrox()
        air = self.svc.create_fill(self.tank["id"],
                                   end_pressure_bar=200)
        self.assertEqual(self.svc.get_equipment(
            self.tank["id"])["current_gas_type"], "air")
        # Voiding the air fill cannot prove the nitrox is gone.
        self.svc.cancel_fill(air["id"])
        self.assertEqual(self.svc.get_equipment(
            self.tank["id"])["current_gas_type"], "nitrox")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.ow_plain["id"],
                        self.tank["id"])

    def test_completed_air_fill_resets_after_cancel(self):
        fill = self._nitrox()
        self.svc.cancel_fill(fill["id"])
        self.svc.create_fill(self.tank["id"], end_pressure_bar=200)
        self.assertEqual(self.svc.get_equipment(
            self.tank["id"])["current_gas_type"], "air")
        rental = make_rental(self.svc, self.ow_plain["id"],
                             self.tank["id"])
        self.assertEqual(rental["status"], "reserved")

    def test_cancelled_trimix_and_stronger_nitrox_retained(self):
        fill = self.svc.create_fill(
            self.tank["id"], gas_type="trimix", o2_percent_x10=180,
            helium_percent_x10=450, measured_o2_x10=180,
            customer_id=self.customer["id"],
            filled_by_id=self.tech["id"], end_pressure_bar=200)
        self.svc.cancel_fill(fill["id"])
        self.assertEqual(self.svc.get_equipment(
            self.tank["id"])["current_gas_type"], "trimix")
        ow_nitrox = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="open_water", nitrox_certified=True)
        with self.assertRaises(ConflictError):
            make_rental(self.svc, ow_nitrox["id"], self.tank["id"])
        # A cancelled stronger mix keeps its shallower MOD.
        self.svc.create_fill(self.tank["id"], end_pressure_bar=200)
        self._nitrox(o2=320)  # MOD 33
        strong = self._nitrox(o2=400)  # MOD 25
        self.svc.cancel_fill(strong["id"])
        equip = self.svc.get_equipment(self.tank["id"])
        self.assertEqual(equip["current_mod_m"], 25)
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"],
                        self.tank["id"], planned_max_depth_m=30)

    def test_depth_zero_cannot_rent_enriched_tank(self):
        self._nitrox(o2=400)  # MOD 25
        # Explicit 0 and the omitted-depth default both block,
        # even for a diver whose cert limit is inside the MOD.
        ow_nitrox = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="open_water", nitrox_certified=True)
        for customer in (self.customer, ow_nitrox):
            with self.assertRaises(ConflictError):
                make_rental(self.svc, customer["id"],
                            self.tank["id"], planned_max_depth_m=0)
        now = self.svc.now()
        with self.assertRaises(ConflictError):
            self.svc.create_rental(
                self.customer["id"],
                [{"equipment_id": self.tank["id"]}],
                now, now + timedelta(days=1))
        # Explicit depth at the MOD rents; beyond it does not.
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"],
                        self.tank["id"], planned_max_depth_m=26)
        rental = make_rental(self.svc, self.customer["id"],
                             self.tank["id"],
                             planned_max_depth_m=25)
        self.assertEqual(rental["status"], "reserved")

    def test_depth_zero_blocks_checkout_and_extend_after_fill(
            self):
        # Booked with unspecified depth while the tank held no
        # enriched gas; filling it with nitrox then blocks both
        # checkout and extension until the gas is reset.
        rental = make_rental(self.svc, self.customer["id"],
                             self.tank["id"], planned_max_depth_m=0)
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        self._nitrox(o2=400)
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.svc.extend_rental(
                rental["id"], self.svc.now() + timedelta(days=2))
        self.svc.create_fill(self.tank["id"], end_pressure_bar=200)
        checked = self.svc.checkout_rental(rental["id"])
        self.assertEqual(checked["status"], "checked_out")

    def test_depth_zero_still_ok_for_air_and_soft_gear(self):
        self.svc.create_fill(self.tank["id"], end_pressure_bar=200)
        rental = make_rental(self.svc, self.ow_plain["id"],
                             self.tank["id"], planned_max_depth_m=0)
        self.assertEqual(rental["status"], "reserved")
        soft = make_rental(self.svc, self.ow_plain["id"],
                           self.fleet["wetsuit"]["id"],
                           planned_max_depth_m=0)
        self.assertEqual(soft["status"], "reserved")

    def test_trip_depth_zero_rejected(self):
        _instructor, guide, _tech = seed_staff(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.create_trip(
                "Reef", guide["id"], "2026-12-21T08:00:00+00:00",
                "2026-12-21T12:00:00+00:00", max_depth_m=0)

    def test_backup_checked_out_cancelled_fill_gas_gated(self):
        fill = self._nitrox()
        self.svc.cancel_fill(fill["id"])
        checked_out_rental(self.svc, self.customer["id"],
                           self.tank["id"], planned_max_depth_m=18)
        # Honest backup restores.
        restore_backup(make_service(),
                       reseal(export_backup(self.svc)))
        # Tampering the diver to non-nitrox is rejected: the
        # cancelled fill's gas still gates the live rental.
        payload = export_backup(self.svc)
        for row in payload["tables"]["customers"]:
            if row["id"] == self.customer["id"]:
                row["nitrox_certified"] = 0
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), reseal(payload))
        # So is tampering the planned depth to unspecified (0).
        payload = export_backup(self.svc)
        payload["tables"]["rentals"][0][
            "planned_max_depth_m"] = 0
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), reseal(payload))


if __name__ == "__main__":
    unittest.main()
