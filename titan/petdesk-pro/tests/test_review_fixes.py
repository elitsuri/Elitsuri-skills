"""Regression tests for the independent-review findings.

Each test names the finding it pins down. Fictional data only.
"""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

from helpers import (completed_appointment, future, future_date,
                     make_appointment, make_customer, make_groom_service,
                     make_groomer, make_pet, make_product, make_service,
                     make_station)
from petdesk import io_csv, web
from petdesk.cli import main as cli_main
from petdesk.errors import ConflictError, ValidationError
from petdesk.reports import Reports
from petdesk.services import PetService
from petdesk.store import Store


def run_cli(db, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(["--db", db, *argv])
    return code, out.getvalue(), err.getvalue()


class CliReportTests(unittest.TestCase):
    """Finding 1: `report top-customers` always failed (arg order)."""

    def test_every_report_kind_via_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            service = PetService(Store(db))
            customer = make_customer(service, credit_limit_cents=100000)
            product = make_product(service, stock=5, price=10000)
            service.pos_sale([{"product_id": product["id"], "qty": 1}],
                             customer_id=customer["id"])
            service.store.close()
            kinds = ["summary", "revenue", "revenue-by-service",
                     "revenue-by-product", "utilization", "arrears",
                     "top-customers", "top-pets", "inventory",
                     "vaccinations", "outcomes", "boarding"]
            for kind in kinds:
                code, out, err = run_cli(
                    db, "report", kind,
                    "--from", future_date(-7).isoformat(),
                    "--to", future_date(0).isoformat(), "--limit", "5")
                self.assertEqual(code, 0, f"{kind}: {err}")
                json.loads(out)  # must be valid JSON
            code, out, _ = run_cli(db, "report", "top-customers")
            top = json.loads(out)
            self.assertEqual(top[0]["customer_id"], customer["id"])
            self.assertEqual(top[0]["gross_cents"], 10000)

    def test_cli_bad_json_and_bad_db_are_clean_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            for argv in (("restore", bad), ("demo", bad)):
                code, _, err = run_cli(db, *argv)
                self.assertEqual(code, 1, argv)
                self.assertIn("Error", err)
                self.assertNotIn("Traceback", err)
            # A directory as the database file: sqlite OperationalError.
            code, _, err = run_cli(tmp, "customer-list")
            self.assertEqual(code, 1)
            self.assertIn("Error", err)
            self.assertNotIn("Traceback", err)


class CsvRoundTripTests(unittest.TestCase):
    """Finding 2 + CSV minors."""

    def setUp(self):
        self.s = make_service()
        self.supplier = self.s.add_supplier(
            "Supply Co", contact_name="Noam", phone="03-5550100",
            email="orders@example.com", lead_time_days=3, notes="weekly")
        self.product = self.s.add_product(
            "Dog food", sku="DF1", category="dry_food", brand="HappyPaw",
            species="dog", cost_cents=5000, price_cents=9000,
            default_shelf_life_days=270, low_stock_qty=4,
            supplier_id=self.supplier["id"], notes="big bags")
        self.customer = make_customer(
            self.s, discount_percent=10, credit_limit_cents=50000,
            payment_terms_days=14, notes="prefers mornings")
        self.s.adjust_loyalty(self.customer["id"], 42, reason="seed")
        self.s.store.execute(
            "UPDATE customers SET no_show_count=3 WHERE id=?",
            (self.customer["id"],))
        self.pet = make_pet(self.s, customer=self.customer,
                            breed="Labrador", sex="neutered_male",
                            allergies="chicken", medical_notes="hip watch",
                            handling_flags="muzzle for nails",
                            microchip="123456789")
        self.svc = make_groom_service(self.s, price=12000)
        self.groomer = make_groomer(self.s, skills=["bathing", "nails",
                                                    "cats"])

    def test_round_trip_all_importable_kinds(self):
        other = make_service()
        # Dependency order: suppliers, customers, then the rest.
        for kind in ("suppliers", "customers", "products", "pets",
                     "services", "staff", "vaccinations"):
            text = io_csv.export_csv(self.s, kind)
            result = io_csv.import_csv(other, kind, text)
            self.assertEqual(result["imported"], 1, kind)
        supplier = other.list_suppliers()[0]
        self.assertEqual(supplier["notes"], "weekly")
        self.assertEqual(supplier["lead_time_days"], 3)
        customer = other.list_customers()[0]
        self.assertEqual(customer["discount_percent"], 10)
        self.assertEqual(customer["loyalty_points"], 42)
        self.assertEqual(customer["no_show_count"], 3)
        self.assertEqual(customer["notes"], "prefers mornings")
        product = other.list_products()[0]
        self.assertEqual(product["sku"], "DF1")
        self.assertEqual(product["supplier_id"], supplier["id"])
        self.assertEqual(product["notes"], "big bags")
        pet = other.list_pets()[0]
        self.assertEqual(pet["breed"], "Labrador")
        self.assertEqual(pet["sex"], "neutered_male")
        self.assertEqual(pet["allergies"], "chicken")
        full_pet = other.get_pet(pet["id"])
        self.assertEqual(full_pet["medical_notes"], "hip watch")
        self.assertEqual(full_pet["microchip"], "123456789")
        self.assertEqual(full_pet["rabies"]["status"], "valid")
        svc = other.list_services()[0]
        self.assertEqual(svc["prices_by_size"]["S"], 12000)
        staff = other.list_staff()[0]
        self.assertEqual(staff["skills"], ["bathing", "nails", "cats"])

    def test_staff_skills_comma_and_semicolon_import(self):
        other = make_service()
        io_csv.import_csv(other, "staff",
                          'name,role,skills\nA,groomer,"bathing,nails"\n'
                          "B,groomer,bathing;nails\n")
        self.assertEqual([m["skills"] for m in other.list_staff()],
                         [["bathing", "nails"], ["bathing", "nails"]])

    def test_unsupported_kind_errors_even_header_only(self):
        for kind in ("invoices", "appointments", "batches", "nope"):
            with self.assertRaises(ValidationError):
                io_csv.import_csv(self.s, kind, "id,name\n")
            with self.assertRaises(ValidationError):
                io_csv.import_csv(self.s, kind, "")

    def test_garbage_or_missing_required_columns_error(self):
        other = make_service()
        with self.assertRaises(ValidationError):
            io_csv.import_csv(other, "customers", "foo,bar\n1,2\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(other, "pets", "name\nRex\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(other, "vaccinations", "pet_id\n1\n")
        # Header-only but valid: imports zero, no error.
        result = io_csv.import_csv(other, "customers", "name,phone\n")
        self.assertEqual(result["imported"], 0)

    def test_utf8_bom_tolerated(self):
        other = make_service()
        result = io_csv.import_csv(
            other, "customers", "\ufeffname,phone\nDana,050-1234567\n")
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.list_customers()[0]["name"], "Dana")

    def test_formula_injection_sanitized_and_round_trips(self):
        evil = make_customer(self.s, name="=2+5+cmd|' /C calc'!A0",
                             phone="+972-50-1234567")
        text = io_csv.export_csv(self.s, "customers")
        self.assertIn("'=2+5", text)
        self.assertIn("'+972", text)
        other = make_service()
        io_csv.import_csv(other, "customers", text)
        names = {c["name"]: c for c in other.list_customers()}
        self.assertIn("=2+5+cmd|' /C calc'!A0", names)
        self.assertEqual(names["=2+5+cmd|' /C calc'!A0"]["phone"],
                         "+972-50-1234567")
        self.assertEqual(evil["name"], "=2+5+cmd|' /C calc'!A0")

    def test_inactive_flag_round_trips(self):
        self.s.update_customer(self.customer["id"], active=False)
        other = make_service()
        io_csv.import_csv(other, "customers",
                          io_csv.export_csv(self.s, "customers"))
        self.assertEqual(other.list_customers()[0]["active"], 0)


class VoidOrphanTests(unittest.TestCase):
    """Finding 3: voiding must not orphan appointment/stay."""

    def setUp(self):
        self.s = make_service()

    def test_void_unpaid_grooming_invoice_allows_recheckout(self):
        customer = make_customer(self.s, credit_limit_cents=100000)
        appt = completed_appointment(
            self.s, pet=make_pet(self.s, customer=customer))
        result = self.s.checkout_appointment(appt["id"], payment_cents=0)
        invoice_id = result["invoice"]["id"]
        self.s.void_invoice(invoice_id)
        appt = self.s.get_appointment(appt["id"])
        self.assertEqual(appt["status"], "done")
        self.assertIsNone(appt["invoice_id"])
        again = self.s.checkout_appointment(appt["id"])
        self.assertEqual(again["status"], "checked_out")
        self.assertNotEqual(again["invoice"]["id"], invoice_id)
        self.assertEqual(again["invoice"]["status"], "paid")

    def test_void_unpaid_boarding_invoice_allows_recheckout(self):
        customer = make_customer(self.s, credit_limit_cents=100000)
        pet = make_pet(self.s, customer=customer)
        kennel = self.s.add_kennel("K", size_class="XL",
                                   nightly_rate_cents=10000)
        stay = self.s.book_boarding(pet["id"], kennel["id"],
                                    future_date(0), future_date(2))
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(
            stay["id"], payment_cents=0, checkout_on=future_date(2))
        self.s.void_invoice(result["invoice"]["id"])
        stay = self.s.get_boarding(stay["id"])
        self.assertEqual(stay["status"], "checked_in")
        self.assertIsNone(stay["invoice_id"])
        again = self.s.checkout_boarding(stay["id"],
                                         checkout_on=future_date(2))
        self.assertEqual(again["invoice"]["gross_cents"], 20000)
        self.assertEqual(again["status"], "checked_out")

    def test_void_cancellation_fee_invoice_keeps_cancelled(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(1))
        cancelled = self.s.cancel_appointment(
            appt["id"], cancelled_at=future(1) - timedelta(hours=30))
        self.s.void_invoice(cancelled["invoice_id"])
        appt = self.s.get_appointment(appt["id"])
        self.assertEqual(appt["status"], "cancelled")
        self.assertIsNone(appt["invoice_id"])


class DepositCapTests(unittest.TestCase):
    """Findings 4 and 6."""

    def setUp(self):
        self.s = make_service()

    def test_checkout_deposit_capped_after_loyalty_redeem(self):
        customer = make_customer(self.s, credit_limit_cents=100000)
        self.s.adjust_loyalty(customer["id"], 20)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000, extra=0)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.s.pay_deposit(appt["id"], 9000)
        for status in ("checked_in", "in_progress", "done"):
            self.s.transition_appointment(appt["id"], status)
        # Redeem 20 points = 2000 off: gross 8000 < deposit 9000.
        result = self.s.checkout_appointment(appt["id"],
                                             loyalty_points_redeem=20)
        invoice = result["invoice"]
        self.assertEqual(invoice["gross_cents"], 8000)
        self.assertEqual(invoice["paid_cents"], 8000)
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(sum(p["amount_cents"]
                             for p in invoice["payments"]), 8000)
        self.assertEqual(result["refund_due_cents"], 1000)
        # 20 - 20 redeemed + 8 earned on the 8000 gross.
        self.assertEqual(
            self.s.get_customer(customer["id"])["loyalty_points"], 8)

    def test_cancellation_fee_links_only_fee_and_earns_no_loyalty(self):
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)  # gross 30000
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(1))
        self.s.pay_deposit(appt["id"], 9000)
        cancelled = self.s.cancel_appointment(
            appt["id"], cancelled_at=future(1) - timedelta(hours=30))
        self.assertEqual(cancelled["cancellation_fee_cents"], 7500)
        self.assertEqual(cancelled["refund_due_cents"], 1500)
        invoice = self.s.get_invoice(cancelled["invoice_id"])
        self.assertEqual(invoice["paid_cents"], 7500)
        self.assertEqual(sum(p["amount_cents"]
                             for p in invoice["payments"]), 7500)
        customer = self.s.get_customer(appt["customer_id"])
        self.assertEqual(customer["loyalty_points"], 0)

    def test_no_show_fee_earns_no_loyalty(self):
        customer = make_customer(self.s)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(2))
        self.s.pay_deposit(appt["id"], 10000)
        result = self.s.mark_no_show(appt["id"])
        invoice = self.s.get_invoice(result["invoice_id"])
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(
            self.s.get_customer(customer["id"])["loyalty_points"], 0)


class PendingDepositCancelTests(unittest.TestCase):
    """Finding 5."""

    def setUp(self):
        self.s = make_service()
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)  # gross 30000
        # Starts tomorrow: a confirmed booking would pay a fee.
        self.appt = self.s.book_appointment(pet["id"], [svc["id"]],
                                            future(1))
        self.assertEqual(self.appt["status"], "pending_deposit")

    def test_unconfirmed_cancel_is_free(self):
        cancelled = self.s.cancel_appointment(self.appt["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["cancellation_fee_cents"], 0)
        self.assertEqual(cancelled["cancellation_fee_percent"], 0)
        self.assertEqual(cancelled["refund_due_cents"], 0)
        self.assertIsNone(cancelled["invoice_id"])
        self.assertEqual(self.s.list_invoices(), [])

    def test_unconfirmed_partial_deposit_refunded_no_fee(self):
        self.s.pay_deposit(self.appt["id"], 1000)
        cancelled = self.s.cancel_appointment(self.appt["id"])
        self.assertEqual(cancelled["cancellation_fee_cents"], 0)
        self.assertEqual(cancelled["refund_due_cents"], 1000)
        self.assertIsNone(cancelled["invoice_id"])
        self.assertEqual(self.s.list_invoices(), [])


class VoidRestockTests(unittest.TestCase):
    """Finding 7: restock into original batches."""

    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s, credit_limit_cents=100000)
        self.product = make_product(self.s, stock=0, price=10000)

    def test_restock_preserves_original_expiry_cost_and_batch(self):
        near = self.s.receive_batch(
            self.product["id"], 5,
            expires_on=future_date(2).isoformat(), unit_cost_cents=1111)
        far = self.s.receive_batch(
            self.product["id"], 5,
            expires_on=future_date(300).isoformat(), unit_cost_cents=2222)
        inv = self.s.pos_sale([{"product_id": self.product["id"],
                                "qty": 7}],
                              customer_id=self.customer["id"],
                              payment_cents=0)
        self.s.void_invoice(inv["id"])
        batches = {b["id"]: b for b in
                   self.s.list_batches(self.product["id"],
                                       include_empty=True)}
        self.assertEqual(len(batches), 2)  # no fresh batch invented
        self.assertEqual(batches[near["id"]]["qty_remaining"], 5)
        self.assertEqual(batches[near["id"]]["expires_on"],
                         future_date(2).isoformat())
        self.assertEqual(batches[near["id"]]["unit_cost_cents"], 1111)
        self.assertEqual(batches[far["id"]]["qty_remaining"], 5)
        product = self.s.get_product(self.product["id"])
        self.assertEqual(product["next_expiry"],
                         future_date(2).isoformat())

    def test_restock_of_since_expired_batch_stays_expired(self):
        batch = self.s.receive_batch(
            self.product["id"], 5,
            expires_on=future_date(2).isoformat(), unit_cost_cents=1111)
        inv = self.s.pos_sale([{"product_id": self.product["id"],
                                "qty": 3}],
                              customer_id=self.customer["id"],
                              payment_cents=0)
        # Time passes: the original batch expires before the void.
        self.s.store.execute(
            "UPDATE batches SET expires_on=? WHERE id=?",
            (future_date(-1).isoformat(), batch["id"]))
        self.s.void_invoice(inv["id"])
        product = self.s.get_product(self.product["id"])
        # All 5 units are back in the (now expired) original batch:
        # none of them became sellable fresh stock.
        self.assertEqual(product["sellable_qty"], 0)
        self.assertEqual(product["expired_qty"], 5)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": self.product["id"], "qty": 1}])


class BoardingGuardTests(unittest.TestCase):
    """Finding 8 + boarding discount."""

    def setUp(self):
        self.s = make_service()
        self.kennel = self.s.add_kennel("K", size_class="XL",
                                        nightly_rate_cents=10000)

    def test_past_checkin_rejected(self):
        pet = make_pet(self.s)
        with self.assertRaises(ValidationError):
            self.s.book_boarding(pet["id"], self.kennel["id"],
                                 future_date(-1), future_date(2))

    def test_early_checkin_rejected_same_day_ok(self):
        pet = make_pet(self.s)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(3), future_date(5))
        with self.assertRaises(ConflictError):
            self.s.transition_boarding(stay["id"], "checked_in")
        with self.assertRaises(ConflictError):
            self.s.transition_boarding(stay["id"], "checked_in",
                                       on=future_date(2))
        stay = self.s.transition_boarding(stay["id"], "checked_in",
                                          on=future_date(3))
        self.assertEqual(stay["actual_checkin_date"],
                         future_date(3).isoformat())

    def test_early_checkout_invoices_actual_nights(self):
        pet = make_pet(self.s)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(0), future_date(5))
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(stay["id"],
                                          checkout_on=future_date(2))
        self.assertEqual(result["nights"], 2)
        self.assertEqual(result["invoice"]["gross_cents"], 20000)

    def test_late_checkout_invoices_extra_nights(self):
        pet = make_pet(self.s)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(0), future_date(2))
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(stay["id"],
                                          checkout_on=future_date(4))
        self.assertEqual(result["nights"], 4)
        self.assertEqual(result["invoice"]["gross_cents"], 40000)

    def test_same_day_checkout_minimum_one_night(self):
        pet = make_pet(self.s)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(0), future_date(3))
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(stay["id"],
                                          checkout_on=future_date(0))
        self.assertEqual(result["nights"], 1)
        self.assertEqual(result["invoice"]["gross_cents"], 10000)

    def test_rabies_must_cover_whole_stay(self):
        # Expires after check-in but before checkout: blocked.
        pet = make_pet(self.s, rabies_days=4)
        with self.assertRaises(ConflictError):
            self.s.book_boarding(pet["id"], self.kennel["id"],
                                 future_date(2), future_date(6))
        # Expiry exactly on the checkout date covers the stay.
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(2), future_date(4))
        self.assertEqual(stay["nights"], 2)

    def test_customer_discount_applies_to_boarding(self):
        customer = make_customer(self.s, discount_percent=10)
        pet = make_pet(self.s, customer=customer)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(0), future_date(2))
        self.assertEqual(stay["gross_cents"], 18000)
        self.assertEqual(stay["discount_percent"], 10)
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(stay["id"],
                                          checkout_on=future_date(2))
        self.assertEqual(result["invoice"]["gross_cents"], 18000)
        self.assertEqual(result["invoice"]["discount_cents"], 2000)


class VaccinationMinorTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_future_given_vaccination_does_not_satisfy_gate_today(self):
        pet = make_pet(self.s, vaccinated=False)
        self.s.add_vaccination(pet["id"], "rabies",
                               given_on=future_date(10).isoformat(),
                               expires_on=future_date(300).isoformat())
        status = self.s.vaccination_status(pet["id"])
        self.assertEqual(status["status"], "missing")
        svc = make_groom_service(self.s)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        # After the given date it does cover a booking.
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(15))
        self.assertEqual(appt["status"], "booked")

    def test_expiring_list_dedupes_and_separates_counts(self):
        pet = make_pet(self.s, vaccinated=False)
        for _ in range(2):  # duplicate records, same expiry
            self.s.add_vaccination(
                pet["id"], "rabies",
                expires_on=future_date(5).isoformat())
        pet2 = make_pet(self.s, vaccinated=False)
        self.s.add_vaccination(pet2["id"], "rabies",
                               expires_on=future_date(-30).isoformat())
        self.s.add_vaccination(pet2["id"], "rabies",
                               expires_on=future_date(10).isoformat())
        make_pet(self.s, rabies_days=-2)  # overdue
        rows = self.s.expiring_vaccinations(30)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["pet_id"] for r in rows].count(pet["id"]), 1)
        report = Reports(self.s).vaccination_report(30)
        self.assertEqual(report["overdue_count"], 1)
        self.assertEqual(report["expiring_soon_count"], 2)
        self.assertEqual(report["total_count"], 3)


class SnapshotMinorTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        make_customer(self.s)

    def test_missing_table_is_error_and_changes_nothing(self):
        snapshot = self.s.snapshot()
        del snapshot["tables"]["customers"]
        other = make_service()
        keeper = make_customer(other, name="Keeper")
        with self.assertRaises(ValidationError):
            other.restore_snapshot(snapshot)
        self.assertEqual(other.get_customer(keeper["id"])["name"],
                         "Keeper")

    def test_invalid_rabies_policy_and_enums_rejected(self):
        snapshot = self.s.snapshot()
        snapshot["tables"]["settings"] = [
            {"key": "rabies_policy", "value": "ignore"}]
        with self.assertRaises(ValidationError):
            make_service().restore_snapshot(snapshot)
        snapshot = self.s.snapshot()
        snapshot["tables"]["settings"] = [
            {"key": "require_shift", "value": "yes"}]
        with self.assertRaises(ValidationError):
            make_service().restore_snapshot(snapshot)
        pet = make_pet(self.s)
        snapshot = self.s.snapshot()
        snapshot["tables"]["pets"][0]["species"] = "dragon"
        with self.assertRaises(ValidationError):
            make_service().restore_snapshot(snapshot)
        self.assertEqual(pet["species"], "dog")

    def test_version1_snapshot_without_allocations_table_restores(self):
        snapshot = self.s.snapshot()
        snapshot["version"] = 1
        del snapshot["tables"]["invoice_line_batches"]
        other = make_service()
        counts = other.restore_snapshot(snapshot)
        self.assertEqual(counts["customers"], 1)


class BookingMinorTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_cashier_and_other_roles_cannot_be_booked_as_groomer(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s)
        for role in ("cashier", "manager", "kennel", "other"):
            member = self.s.add_staff(f"Staff {role}", role=role,
                                      skills=["bathing", "clipping",
                                              "nails"])
            with self.assertRaises(ConflictError, msg=role):
                self.s.book_appointment(pet["id"], [svc["id"]], future(5),
                                        groomer_id=member["id"])
        bather = self.s.add_staff("Bather", role="bather",
                                  skills=["bathing", "clipping", "nails",
                                          "deshedding", "cats",
                                          "large_dogs", "puppies",
                                          "senior_pets", "medicated",
                                          "teeth", "scissoring",
                                          "creative"])
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5),
                                       groomer_id=bather["id"])
        self.assertEqual(appt["status"], "booked")

    def test_done_appointment_still_occupies_slot(self):
        groomer = make_groomer(self.s)
        station = make_station(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        pet1, pet2 = make_pet(self.s), make_pet(self.s)
        appt = self.s.book_appointment(pet1["id"], [svc["id"]],
                                       future(5, 10),
                                       groomer_id=groomer["id"],
                                       station_id=station["id"])
        for status in ("checked_in", "in_progress", "done"):
            self.s.transition_appointment(appt["id"], status)
        with self.assertRaises(ConflictError):  # groomer busy
            self.s.book_appointment(pet2["id"], [svc["id"]],
                                    future(5, 10, 30),
                                    groomer_id=groomer["id"])
        with self.assertRaises(ConflictError):  # station busy
            self.s.book_appointment(pet2["id"], [svc["id"]],
                                    future(5, 10, 30),
                                    station_id=station["id"])
        with self.assertRaises(ConflictError):  # pet busy
            self.s.book_appointment(pet1["id"], [svc["id"]],
                                    future(5, 10, 30))

    def test_require_shift_adjacent_shifts_union(self):
        self.s.set_setting("require_shift", "1")
        groomer = make_groomer(self.s)
        pet = make_pet(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        self.s.add_shift(groomer["id"], future_date(5).isoformat(),
                         "09:00", "10:30")
        self.s.add_shift(groomer["id"], future_date(5).isoformat(),
                         "10:30", "12:00")
        appt = self.s.book_appointment(pet["id"], [svc["id"]],
                                       future(5, 10),
                                       groomer_id=groomer["id"])
        self.assertEqual(appt["status"], "booked")
        # A gap in coverage still blocks.
        self.s.add_shift(groomer["id"], future_date(6).isoformat(),
                         "09:00", "10:00")
        self.s.add_shift(groomer["id"], future_date(6).isoformat(),
                         "11:00", "12:00")
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]],
                                    future(6, 9, 30),
                                    groomer_id=groomer["id"])


class MiscMinorTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_pos_sale_future_date_rejected(self):
        product = make_product(self.s, stock=5)
        with self.assertRaises(ValidationError):
            self.s.pos_sale([{"product_id": product["id"], "qty": 1}],
                            sold_on=future_date(1).isoformat())

    def test_update_pet_and_customer_validate_types(self):
        customer = make_customer(self.s)
        pet = make_pet(self.s, customer=customer)
        for call in (
                lambda: self.s.update_pet(pet["id"], sex="unknown-x"),
                lambda: self.s.update_pet(pet["id"], breed=123),
                lambda: self.s.update_pet(pet["id"], allergies=["x"]),
                lambda: self.s.update_customer(customer["id"], address=42),
                lambda: self.s.update_customer(customer["id"], notes={}),
                lambda: self.s.update_customer(customer["id"], name=7)):
            with self.assertRaises(ValidationError):
                call()
        updated = self.s.update_pet(pet["id"], sex="female",
                                    breed="Poodle")
        self.assertEqual(updated["sex"], "female")

    def test_purchase_order_huge_totals_rejected(self):
        supplier = self.s.add_supplier("Supply Co")
        product = make_product(self.s, stock=0)
        with self.assertRaises(ValidationError):
            self.s.create_purchase_order(
                supplier["id"],
                [{"product_id": product["id"], "qty": 10**6,
                  "unit_cost_cents": 10**12}])
        other = make_product(self.s, stock=0)
        with self.assertRaises(ValidationError):
            self.s.create_purchase_order(
                supplier["id"],
                [{"product_id": product["id"], "qty": 10**6,
                  "unit_cost_cents": 10**6},
                 {"product_id": other["id"], "qty": 10**6,
                  "unit_cost_cents": 10**6}])

    def test_utilization_excludes_cancelled_and_no_show_minutes(self):
        groomer = make_groomer(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        pet1, pet2, pet3 = make_pet(self.s), make_pet(self.s), \
            make_pet(self.s)
        self.s.book_appointment(pet1["id"], [svc["id"]], future(5, 10),
                                groomer_id=groomer["id"])
        cancelled = self.s.book_appointment(
            pet2["id"], [svc["id"]], future(5, 11),
            groomer_id=groomer["id"])
        self.s.cancel_appointment(cancelled["id"])
        no_show = self.s.book_appointment(pet3["id"], [svc["id"]],
                                          future(5, 12),
                                          groomer_id=groomer["id"])
        self.s.mark_no_show(no_show["id"])
        rows = Reports(self.s).groomer_utilization(future_date(4),
                                                   future_date(6))
        row = [r for r in rows if r["staff_id"] == groomer["id"]][0]
        self.assertEqual(row["booked_minutes"], 60)
        self.assertEqual(row["cancellations"], 1)
        self.assertEqual(row["no_shows"], 1)

    def test_old_database_columns_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE boarding_stays "
                         "(id INTEGER PRIMARY KEY, status TEXT)")
            conn.execute("CREATE TABLE invoices "
                         "(id INTEGER PRIMARY KEY, status TEXT)")
            conn.commit()
            conn.close()
            store = Store(path)
            boarding_cols = {r["name"] for r in store.query(
                "PRAGMA table_info(boarding_stays)")}
            invoice_cols = {r["name"] for r in store.query(
                "PRAGMA table_info(invoices)")}
            store.close()
            self.assertTrue({"discount_percent", "actual_checkin_date",
                             "actual_checkout_date"} <= boarding_cols)
            self.assertIn("is_cancellation_fee", invoice_cols)


class WebMinorTests(unittest.TestCase):
    def test_non_loopback_host_warns(self):
        stream = io.StringIO()
        self.assertTrue(web.warn_if_non_loopback("0.0.0.0", stream))
        self.assertIn("WARNING", stream.getvalue())
        self.assertFalse(web.warn_if_non_loopback("127.0.0.1",
                                                  io.StringIO()))
        self.assertFalse(web.warn_if_non_loopback("localhost",
                                                  io.StringIO()))

    def test_500_response_does_not_echo_exception(self):
        service = make_service()
        handler_cls = web.make_handler(service)
        handler = object.__new__(handler_cls)
        handler.path = "/"
        handler.wfile = io.BytesIO()
        sent = {}
        handler.send_response = lambda code: sent.update(code=code)
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        original = web.render

        def boom(service_, path):
            raise RuntimeError("secret-db-path-and-details")

        web.render = boom
        try:
            with redirect_stderr(io.StringIO()):
                handler.do_GET()
        finally:
            web.render = original
        body = handler.wfile.getvalue().decode("utf-8")
        self.assertEqual(sent["code"], 500)
        self.assertNotIn("secret-db-path-and-details", body)


if __name__ == "__main__":
    unittest.main()


class ExtraProbeTests(unittest.TestCase):
    """Follow-up probes from self-review of the fixes."""

    def setUp(self):
        self.s = make_service()

    def test_fee_invoice_paid_later_still_earns_no_loyalty(self):
        customer = make_customer(self.s, credit_limit_cents=100000)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(1))
        cancelled = self.s.cancel_appointment(
            appt["id"], cancelled_at=future(1) - timedelta(hours=30))
        invoice = self.s.record_payment(cancelled["invoice_id"], 2500)
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(
            self.s.get_customer(customer["id"])["loyalty_points"], 0)

    def test_multiple_deposit_payments_split_at_fee(self):
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)  # gross 30000
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(1))
        self.s.pay_deposit(appt["id"], 5000)
        self.s.pay_deposit(appt["id"], 4000)
        cancelled = self.s.cancel_appointment(
            appt["id"], cancelled_at=future(1) - timedelta(hours=30))
        invoice = self.s.get_invoice(cancelled["invoice_id"])
        self.assertEqual(sum(p["amount_cents"]
                             for p in invoice["payments"]), 7500)
        self.assertEqual(cancelled["refund_due_cents"], 1500)
        unlinked = self.s.store.query(
            "SELECT COALESCE(SUM(amount_cents),0) AS total FROM payments "
            "WHERE appointment_id=? AND invoice_id IS NULL",
            (appt["id"],))
        self.assertEqual(unlinked[0]["total"], 1500)

    def test_future_booster_does_not_mask_expiring_cover(self):
        pet = make_pet(self.s, vaccinated=False)
        self.s.add_vaccination(pet["id"], "rabies",
                               expires_on=future_date(5).isoformat())
        self.s.add_vaccination(pet["id"], "rabies",
                               given_on=future_date(10).isoformat(),
                               expires_on=future_date(300).isoformat())
        rows = self.s.expiring_vaccinations(30)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["expires_on"],
                         future_date(5).isoformat())
        self.assertEqual(self.s.vaccination_status(pet["id"])["status"],
                         "expiring_soon")

    def test_boarding_checkout_before_checkin_rejected(self):
        pet = make_pet(self.s)
        kennel = self.s.add_kennel("K", size_class="XL",
                                   nightly_rate_cents=10000)
        stay = self.s.book_boarding(pet["id"], kennel["id"],
                                    future_date(0), future_date(3))
        self.s.transition_boarding(stay["id"], "checked_in")
        with self.assertRaises(ValidationError):
            self.s.checkout_boarding(stay["id"],
                                     checkout_on=future_date(-1))

    def test_cli_boarding_date_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            service = PetService(Store(db))
            pet = make_pet(service)
            kennel = service.add_kennel("K", size_class="XL",
                                        nightly_rate_cents=10000)
            stay = service.book_boarding(pet["id"], kennel["id"],
                                         future_date(0), future_date(3))
            service.store.close()
            code, _, err = run_cli(db, "boarding-transition",
                                   str(stay["id"]), "checked_in",
                                   "--on", future_date(0).isoformat())
            self.assertEqual(code, 0, err)
            code, out, err = run_cli(
                db, "boarding-checkout", str(stay["id"]),
                "--checkout-on", future_date(2).isoformat())
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["invoice"]["gross_cents"],
                             20000)
