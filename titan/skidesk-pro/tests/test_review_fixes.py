"""Regression tests for the independent adversarial review
(docs/REVIEW.md): every Critical/Major/Minor finding gets a test
that fails on the pre-fix code."""
import copy
import hashlib
import http.client
import io
import contextlib
import json
import os
import socket
import tempfile
import threading
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from skidesk import Reports, SkiService
from skidesk import io_csv
from skidesk.cli import main as cli_main
from skidesk.errors import (ConflictError, SkiDeskError,
                            ValidationError)
from skidesk.web import make_server, render_page


def race(fn_a, fn_b=None):
    """Run two callables released on a barrier; return outcomes."""
    barrier = threading.Barrier(2)
    outcomes = []

    def worker(fn):
        barrier.wait()
        try:
            outcomes.append(("ok", fn()))
        except Exception as exc:  # noqa: BLE001 - recorded, asserted
            outcomes.append(("err", type(exc).__name__))

    threads = [threading.Thread(target=worker, args=(fn_a,)),
               threading.Thread(target=worker,
                                args=(fn_b or fn_a,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def ok_count(outcomes):
    return sum(1 for outcome in outcomes if outcome[0] == "ok")


class ConcurrencyFixTests(unittest.TestCase):
    """C1: check-then-act races must have exactly one winner."""

    def test_concurrent_release_deposit_pays_once(self):
        for _ in range(10):
            s = make_service()
            customer = seed_customer(s)
            fleet = seed_fleet(s)
            rental = checked_out_rental(s, customer["id"],
                                        fleet["skis"]["id"])
            s.return_rental(rental["id"])
            s.record_payment("rental", rental["id"], 4000)
            outcomes = race(
                lambda: s.release_deposit(rental["id"]))
            self.assertEqual(ok_count(outcomes), 1)
            self.assertEqual(
                s.get_rental(rental["id"])
                ["deposit_collected_cents"], 0)

    def test_concurrent_refund_pays_once(self):
        for _ in range(10):
            s = make_service()
            s.add_product("P-1", "x", stock=10, price_cents=5000)
            sale = s.create_sale([{"sku": "P-1"}])
            s.record_payment("sale", sale["id"], 5000)
            outcomes = race(
                lambda: s.refund_payment("sale", sale["id"], 5000))
            self.assertEqual(ok_count(outcomes), 1)
            self.assertEqual(s.get_sale(sale["id"])["paid_cents"], 0)

    def test_concurrent_void_gift_card_once(self):
        for _ in range(10):
            s = make_service()
            card = s.issue_gift_card(10000)
            outcomes = race(
                lambda: s.void_gift_card(card["code"], "lost"))
            self.assertEqual(ok_count(outcomes), 1)
            ledger = s.store.query(
                "SELECT delta_cents FROM gift_ledger "
                "WHERE reason='void'")
            self.assertEqual(len(ledger), 1)
            self.assertEqual(ledger[0]["delta_cents"], -10000)

    def test_concurrent_cancel_job_restocks_once(self):
        for _ in range(10):
            s = make_service()
            customer = seed_customer(s)
            s.seed_service_catalog()
            s.add_product("P-1", "x", stock=10, price_cents=100)
            job = s.create_job(
                customer_id=customer["id"],
                customer_equipment="x", services=[{"code": "WAX"}],
                parts=[{"sku": "P-1", "quantity": 3}])
            outcomes = race(lambda: s.cancel_job(job["id"]))
            self.assertEqual(ok_count(outcomes), 1)
            self.assertEqual(s.find_product("P-1")["stock"], 10)

    def test_concurrent_adjust_stock_no_lost_update(self):
        for _ in range(10):
            s = make_service()
            product = s.add_product("P-1", "x", stock=100,
                                    price_cents=100)
            outcomes = race(
                lambda: s.adjust_stock(product["id"], -60))
            self.assertEqual(ok_count(outcomes), 1)
            self.assertEqual(s.get_product(product["id"])["stock"],
                             40)

    def test_concurrent_gift_redeem_exact_balance(self):
        for _ in range(10):
            s = make_service()
            s.add_product("P-1", "x", stock=10, price_cents=10000)
            sale_a = s.create_sale([{"sku": "P-1"}])
            sale_b = s.create_sale([{"sku": "P-1"}])
            card = s.issue_gift_card(10000)
            race(lambda: s.redeem_gift_card(
                     card["code"], "sale", sale_a["id"], 4000),
                 lambda: s.redeem_gift_card(
                     card["code"], "sale", sale_b["id"], 6000))
            self.assertEqual(
                s.get_gift_card(card["code"])["balance_cents"], 0)

    def test_concurrent_release_across_service_instances(self):
        # Separate connections to one file (the cross-process case).
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "race.db")
            setup = make_service()
            setup.close()
            first = SkiService(db)
            customer = first.add_customer("Ada",
                                          waiver_signed=True)
            equip = first.add_equipment(
                "SKI-1", "skis", rate_day_cents=4000,
                deposit_cents=20000)
            rental = first.create_rental(
                customer["id"], [{"equipment_id": equip["id"]}],
                "2026-12-20T09:00", "2026-12-21T09:00")
            first.record_payment("rental", rental["id"], 20000,
                                 kind="deposit")
            first.checkout_rental(rental["id"])
            first.return_rental(rental["id"])
            first.record_payment("rental", rental["id"], 4000)
            second = SkiService(db)
            outcomes = race(
                lambda: first.release_deposit(rental["id"]),
                lambda: second.release_deposit(rental["id"]))
            self.assertEqual(ok_count(outcomes), 1)
            self.assertEqual(
                first.get_rental(rental["id"])
                ["deposit_collected_cents"], 0)
            first.close()
            second.close()


class SaleReturnFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_duplicate_return_entries_aggregated_and_rejected(self):
        # C2
        self.s.add_product("P-1", "x", stock=10, price_cents=100)
        sale = self.s.create_sale([{"sku": "P-1", "quantity": 2}])
        self.s.record_payment("sale", sale["id"], 200)
        with self.assertRaises(ConflictError):
            self.s.return_sale_items(
                sale["id"], [{"sku": "P-1", "quantity": 2},
                             {"sku": "P-1", "quantity": 2}])
        self.assertEqual(self.s.find_product("P-1")["stock"], 8)
        # Duplicates within the returnable quantity aggregate fine.
        result = self.s.return_sale_items(
            sale["id"], [{"sku": "P-1", "quantity": 1},
                         {"sku": "P-1", "quantity": 1}])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(self.s.find_product("P-1")["stock"], 10)
        self.assertEqual(result["paid_cents"], 0)

    def test_unpaid_return_reduces_balance(self):
        # C3
        self.s.add_product("P-1", "x", stock=10, price_cents=5000)
        sale = self.s.create_sale([{"sku": "P-1", "quantity": 2}])
        result = self.s.return_sale_items(sale["id"],
                                          [{"sku": "P-1"}])
        self.assertEqual(result["balance_cents"], 5000)
        self.assertEqual(result["refund_cents"], 0)
        result = self.s.return_sale_items(sale["id"],
                                          [{"sku": "P-1"}])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.s.record_payment("sale", sale["id"], 100)
        self.assertEqual(
            Reports(self.s).outstanding_balances(), [])

    def test_partially_paid_return_refunds_only_excess(self):
        self.s.add_product("P-1", "x", stock=10, price_cents=5000)
        sale = self.s.create_sale([{"sku": "P-1", "quantity": 2}])
        self.s.record_payment("sale", sale["id"], 7000)
        result = self.s.return_sale_items(sale["id"],
                                          [{"sku": "P-1"}])
        self.assertEqual(result["refund_cents"], 2000)
        self.assertEqual(result["balance_cents"], 0)
        self.assertEqual(result["paid_cents"], 5000)

    def test_fully_returned_discounted_sale_nets_zero(self):
        # C3 rounding: 3x333 - 500 discount = 499, returned singly.
        self.s.add_product("P-1", "x", stock=10, price_cents=333)
        sale = self.s.create_sale(
            [{"sku": "P-1", "quantity": 3}], discount_cents=500,
            discount_reason="promo")
        self.assertEqual(sale["total_cents"], 499)
        self.s.record_payment("sale", sale["id"], 499)
        refunds = 0
        for _ in range(3):
            result = self.s.return_sale_items(sale["id"],
                                              [{"sku": "P-1"}])
            refunds += result["refund_cents"]
        self.assertEqual(refunds, 499)
        self.assertEqual(result["paid_cents"], 0)
        self.assertEqual(result["balance_cents"], 0)

    def test_gift_paid_return_refunds_to_card_not_cash(self):
        # C4
        self.s.add_product("P-1", "x", stock=10, price_cents=5000)
        sale = self.s.create_sale([{"sku": "P-1"}])
        card = self.s.issue_gift_card(5000)
        self.s.redeem_gift_card(card["code"], "sale", sale["id"],
                                5000)
        result = self.s.return_sale_items(sale["id"],
                                          [{"sku": "P-1"}])
        self.assertEqual(result["refund_gift_card_cents"], 5000)
        self.assertEqual(result["refund_cash_cents"], 0)
        self.assertEqual(
            self.s.get_gift_card(card["code"])["balance_cents"],
            5000)
        self.assertEqual(result["paid_cents"], 0)
        with self.assertRaises(ConflictError):
            self.s.refund_to_gift_card(card["code"], "sale",
                                       sale["id"], 5000)
        with self.assertRaises(ConflictError):
            self.s.refund_payment("sale", sale["id"], 1)

    def test_cash_refund_cannot_cash_out_gift_money(self):
        # C4, direct refund path
        self.s.add_product("P-1", "x", stock=10, price_cents=5000)
        sale = self.s.create_sale([{"sku": "P-1"}])
        card = self.s.issue_gift_card(3000)
        self.s.redeem_gift_card(card["code"], "sale", sale["id"],
                                3000)
        self.s.record_payment("sale", sale["id"], 2000)
        with self.assertRaises(ConflictError):
            self.s.refund_payment("sale", sale["id"], 2001)
        self.s.refund_payment("sale", sale["id"], 2000)
        self.s.refund_to_gift_card(card["code"], "sale", sale["id"],
                                   3000)
        self.assertEqual(self.s.get_sale(sale["id"])["paid_cents"],
                         0)

    def test_mixed_tender_return_allocates_gift_first(self):
        self.s.add_product("P-1", "x", stock=10, price_cents=5000)
        sale = self.s.create_sale([{"sku": "P-1", "quantity": 2}])
        card = self.s.issue_gift_card(4000)
        self.s.redeem_gift_card(card["code"], "sale", sale["id"],
                                4000)
        self.s.record_payment("sale", sale["id"], 6000)
        result = self.s.return_sale_items(sale["id"],
                                          [{"sku": "P-1"}])
        self.assertEqual(result["refund_cents"], 5000)
        self.assertEqual(result["refund_gift_card_cents"], 4000)
        self.assertEqual(result["refund_cash_cents"], 1000)
        self.assertEqual(result["balance_cents"], 0)


class BackupValidationFixTests(unittest.TestCase):
    """C5: a re-hashed backup must still be rejected when it holds
    data the live service could never have produced."""

    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)
        rental = checked_out_rental(self.s, self.customer["id"],
                                    self.fleet["skis"]["id"])
        self.s.record_payment("rental", rental["id"], 4000)
        self.s.create_invoice("rental", rental["id"])
        self.s.add_product("P-1", "x", stock=5, price_cents=100)
        self.s.issue_gift_card(1000)
        self.backup = io_csv.export_backup(self.s)

    @staticmethod
    def rehash(backup):
        backup["checksum"] = hashlib.sha256(
            io_csv._canonical(backup["payload"])
            .encode("utf-8")).hexdigest()
        return backup

    def assert_rejected(self, mutate):
        backup = copy.deepcopy(self.backup)
        mutate(backup["payload"]["tables"])
        self.rehash(backup)
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(make_service(), backup)

    def test_valid_backup_still_restores(self):
        fresh = make_service()
        result = io_csv.restore_backup(
            fresh, copy.deepcopy(self.backup))
        self.assertTrue(result["restored"])

    def test_missing_app_marker_rejected(self):
        self.assert_rejected(lambda t: t.update(settings=[
            r for r in t["settings"] if r["key"] != "app_marker"]))

    def test_invalid_tax_setting_rejected(self):
        for value in ("not-a-number", "999999", "-5"):
            with self.subTest(value=value):
                self.assert_rejected(lambda t, v=value: [
                    r.update(value=v) for r in t["settings"]
                    if r["key"] == "tax_bps"])

    def test_dangling_references_rejected(self):
        cases = {
            "payment ref": lambda t: t["payments"].append({
                "id": 99, "ref_type": "sale", "ref_id": 999,
                "kind": "charge", "method": "cash",
                "amount_cents": 500, "gift_card_code": "",
                "notes": "",
                "created_at": "2026-12-20T09:00:00+00:00"}),
            "invoice ref": lambda t: t["invoices"][0].update(
                ref_id=999),
            "invoice customer": lambda t: t["invoices"][0].update(
                customer_id=999),
            "rental customer": lambda t: t["rentals"][0].update(
                customer_id=999),
            "stock move product": lambda t: t["stock_moves"][0]
                .update(product_id=999),
            "gift ledger card": lambda t: t["gift_ledger"][0]
                .update(gift_card_id=999),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                self.assert_rejected(mutate)

    def test_sale_customer_and_job_refs_rejected(self):
        s = make_service()
        customer = seed_customer(s)
        s.seed_service_catalog()
        product = s.add_product("P-1", "x", stock=5,
                                price_cents=100)
        s.create_sale([{"sku": "P-1"}], customer_id=customer["id"])
        tech, _ = seed_staff(s)
        s.create_job(customer_id=customer["id"],
                     customer_equipment="x",
                     services=[{"code": "WAX"}],
                     parts=[{"product_id": product["id"]}],
                     technician_id=tech["id"])
        backup = io_csv.export_backup(s)
        for label, mutate in {
                "sale customer": lambda t: t["sales"][0].update(
                    customer_id=999),
                "job technician": lambda t: t["service_jobs"][0]
                    .update(technician_id=999),
                "job service": lambda t: t["job_services"][0]
                    .update(service_id=999)}.items():
            with self.subTest(label=label):
                mutated = copy.deepcopy(backup)
                mutate(mutated["payload"]["tables"])
                self.rehash(mutated)
                with self.assertRaises(ValidationError):
                    io_csv.restore_backup(make_service(), mutated)

    def test_impossible_values_rejected(self):
        cases = {
            "gift balance over face": lambda t:
                t["gift_cards"][0].update(balance_cents=999999),
            "negative stock": lambda t:
                t["products"][0].update(stock=-50),
            "negative counter": lambda t: [
                r.update(value=-5) for r in t["counters"]
                if r["name"] == "invoice"],
            "counter behind issued": lambda t: [
                r.update(value=0) for r in t["counters"]
                if r["name"] == "invoice"],
            "duplicate asset_code": lambda t:
                t["equipment"].append(
                    dict(t["equipment"][0], id=99)),
            "bad enum": lambda t:
                t["equipment"][0].update(status="flying"),
            "negative price": lambda t:
                t["products"][0].update(price_cents=-1),
            "float money": lambda t:
                t["products"][0].update(price_cents=1.5),
            "unknown setting": lambda t: t["settings"].append(
                {"key": "evil", "value": "1"}),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                self.assert_rejected(mutate)

    def test_v1_backup_restores(self):
        backup = copy.deepcopy(self.backup)
        backup["payload"]["schema_version"] = 1
        for row in backup["payload"]["tables"]["settings"]:
            if row["key"] == "schema_version":
                row["value"] = "1"
        for row in backup["payload"]["tables"]["invoices"]:
            row.pop("lines_json", None)
        self.rehash(backup)
        fresh = make_service()
        result = io_csv.restore_backup(fresh, backup)
        self.assertTrue(result["restored"])
        invoice = fresh.list_invoices()[0]
        self.assertIn("TOTAL:", fresh.invoice_text(invoice["id"]))


class RentalFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)

    def test_extend_does_not_reprice_returned_items(self):
        # C6
        other = seed_equipment(self.s, "SKI-002")
        rental = self.s.create_rental(
            self.customer["id"],
            [{"equipment_id": self.fleet["skis"]["id"]},
             {"equipment_id": other["id"]}],
            self.s.now(), self.s.now() + timedelta(hours=24))
        self.s.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit")
        self.s.checkout_rental(rental["id"])
        self.s.return_items(
            rental["id"],
            [{"equipment_id": self.fleet["skis"]["id"]}])
        extended = self.s.extend_rental(
            rental["id"], self.s.now() + timedelta(hours=72))
        # Returned item frozen at 4000, kept item 3 days = 12000.
        self.assertEqual(extended["subtotal_cents"], 16000)

    def test_deposit_refund_rules(self):
        # M2
        rental = checked_out_rental(self.s, self.customer["id"],
                                    self.fleet["skis"]["id"])
        with self.assertRaises(ConflictError):
            self.s.refund_payment("rental", rental["id"], 20000,
                                  kind="deposit")
        self.s.return_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.s.refund_payment("rental", rental["id"], 20000,
                                  kind="deposit")
        self.s.record_payment("rental", rental["id"], 4000)
        self.s.release_deposit(rental["id"])
        # No re-collect / re-release loop on a closed contract.
        with self.assertRaises(ConflictError):
            self.s.record_payment("rental", rental["id"], 20000,
                                  kind="deposit")

    def test_release_deposit_method_validated(self):
        rental = checked_out_rental(self.s, self.customer["id"],
                                    self.fleet["skis"]["id"])
        self.s.return_rental(rental["id"])
        with self.assertRaises(ValidationError):
            self.s.release_deposit(rental["id"],
                                   method="bogus-method")
        with self.assertRaises(ValidationError):
            self.s.release_deposit(rental["id"], method="gift_card")

    def test_inactive_customer_cannot_checkout(self):
        # M9
        rental = make_rental(self.s, self.customer["id"],
                             self.fleet["skis"]["id"])
        self.s.record_payment("rental", rental["id"], 20000,
                              kind="deposit")
        self.s.update_customer(self.customer["id"], active=False)
        with self.assertRaises(ConflictError):
            self.s.checkout_rental(rental["id"])

    def test_checkout_timing_warning(self):
        early = make_rental(
            self.s, self.customer["id"], self.fleet["skis"]["id"],
            start=self.s.now() + timedelta(days=30))
        self.s.record_payment("rental", early["id"], 20000,
                              kind="deposit")
        result = self.s.checkout_rental(early["id"])
        self.assertIn("timing_warning", result)
        self.s.return_rental(early["id"])
        on_time = checked_out_rental(self.s, self.customer["id"],
                                     self.fleet["boots"]["id"])
        self.assertNotIn("timing_warning", on_time)


class WorkshopFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)
        self.s.seed_service_catalog()
        self.tech, _ = seed_staff(self.s)

    def test_second_open_job_on_equipment_rejected(self):
        # M4
        job = self.s.create_job(
            customer_id=self.customer["id"],
            equipment_id=self.fleet["skis"]["id"],
            services=[{"code": "WAX"}],
            technician_id=self.tech["id"])
        with self.assertRaises(ConflictError):
            self.s.create_job(
                customer_id=self.customer["id"],
                equipment_id=self.fleet["skis"]["id"],
                services=[{"code": "EDGE"}],
                technician_id=self.tech["id"])
        # Manual status flip and renting are blocked while open.
        with self.assertRaises(ConflictError):
            self.s.set_equipment_status(self.fleet["skis"]["id"],
                                        "available")
        with self.assertRaises(ConflictError):
            make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])
        self.s.record_payment("job", job["id"], job["total_cents"])
        for status in ("in_progress", "quality_check", "ready",
                       "picked_up"):
            self.s.advance_job(job["id"], status)
        self.assertEqual(
            self.s.get_equipment(self.fleet["skis"]["id"])
            ["status"], "available")

    def test_job_on_lost_or_retired_equipment_rejected(self):
        for status in ("lost", "retired", "rented"):
            with self.subTest(status=status):
                equip = seed_equipment(
                    self.s, f"EQ-{status.upper()}", status=status
                    if status != "rented" else "available")
                if status == "rented":
                    checked_out_rental(self.s, self.customer["id"],
                                       equip["id"])
                with self.assertRaises(ConflictError):
                    self.s.create_job(
                        customer_id=self.customer["id"],
                        equipment_id=equip["id"],
                        services=[{"code": "WAX"}])

    def test_add_job_part_inactive_product_rejected(self):
        product = self.s.add_product("P-1", "x", stock=5,
                                     price_cents=100)
        job = self.s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="x", services=[{"code": "WAX"}])
        self.s.store.conn.execute(
            "UPDATE products SET active=0 WHERE id=?",
            (product["id"],))
        with self.assertRaises(ConflictError):
            self.s.add_job_part(job["id"],
                                product_id=product["id"])


class InvoiceFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)

    def test_invoice_text_frozen_after_late_and_damage(self):
        # M1
        rental = checked_out_rental(self.s, self.customer["id"],
                                    self.fleet["skis"]["id"])
        invoice = self.s.create_invoice("rental", rental["id"])
        self.s.clock.advance(days=2)
        self.s.return_rental(rental["id"], condition="damaged",
                             damage_cents=1000,
                             damage_notes="core shot")
        text = self.s.invoice_text(invoice["id"])
        self.assertNotIn("Late fee", text)
        self.assertNotIn("Damage", text)
        self.assertIn("TOTAL: $40.00", text)

    def test_invoice_text_frozen_after_job_part_added(self):
        self.s.seed_service_catalog()
        self.s.add_product("P-1", "x", stock=5, price_cents=1000)
        job = self.s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="x", services=[{"code": "WAX"}])
        invoice = self.s.create_invoice("job", job["id"])
        self.s.add_job_part(job["id"], sku="P-1")
        text = self.s.invoice_text(invoice["id"])
        self.assertIn("TOTAL: $25.00", text)
        self.assertNotIn("$10.00", text)

    def test_invoice_for_cancelled_records_rejected(self):
        rental = make_rental(self.s, self.customer["id"],
                             self.fleet["skis"]["id"])
        self.s.cancel_rental(rental["id"])
        with self.assertRaises(ConflictError):
            self.s.create_invoice("rental", rental["id"])
        self.s.seed_service_catalog()
        job = self.s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="x", services=[{"code": "WAX"}])
        self.s.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.s.create_invoice("job", job["id"])

    def test_sale_invoice_after_unpaid_partial_return(self):
        # C3 + M1: totals reflect kept goods and lines sum up.
        self.s.add_product("P-1", "x", stock=10, price_cents=5000)
        sale = self.s.create_sale([{"sku": "P-1", "quantity": 2}])
        self.s.return_sale_items(sale["id"], [{"sku": "P-1"}])
        invoice = self.s.create_invoice("sale", sale["id"])
        self.assertEqual(invoice["total_cents"], 5000)
        self.assertEqual(
            invoice["subtotal_cents"] - invoice["discount_cents"]
            + invoice["tax_cents"], invoice["total_cents"])
        text = self.s.invoice_text(invoice["id"])
        self.assertIn("TOTAL: $50.00", text)


class GiftCardFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)

    def test_redeem_against_cancelled_rental_rejected(self):
        # M3
        rental = make_rental(self.s, self.customer["id"],
                             self.fleet["skis"]["id"])
        self.s.cancel_rental(rental["id"])
        card = self.s.issue_gift_card(10000)
        with self.assertRaises(ConflictError):
            self.s.redeem_gift_card(card["code"], "rental",
                                    rental["id"], 4000)
        self.assertEqual(
            self.s.get_gift_card(card["code"])["balance_cents"],
            10000)

    def test_redeem_against_cancelled_job_and_returned_sale(self):
        self.s.seed_service_catalog()
        job = self.s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="x", services=[{"code": "WAX"}])
        self.s.cancel_job(job["id"])
        card = self.s.issue_gift_card(10000)
        with self.assertRaises(ConflictError):
            self.s.redeem_gift_card(card["code"], "job", job["id"],
                                    100)
        self.s.add_product("P-1", "x", stock=5, price_cents=1000)
        sale = self.s.create_sale([{"sku": "P-1"}])
        self.s.return_sale_items(sale["id"], [{"sku": "P-1"}])
        with self.assertRaises(ConflictError):
            self.s.redeem_gift_card(card["code"], "sale",
                                    sale["id"], 100)

    def test_auto_code_skips_custom_code(self):
        # M7
        self.s.issue_gift_card(100, code="GIFT-000001")
        card = self.s.issue_gift_card(100)
        self.assertEqual(card["code"], "GIFT-000002")
        card = self.s.issue_gift_card(100)
        self.assertEqual(card["code"], "GIFT-000003")


class ReportFixTests(unittest.TestCase):
    def test_top_customers_not_multiplied_by_rentals(self):
        # M5
        s = make_service()
        customer = seed_customer(s)
        for code in ("SKI-1", "SKI-2"):
            equip = seed_equipment(s, code)
            rental = make_rental(s, customer["id"], equip["id"])
            s.record_payment("rental", rental["id"], 4000)
        top = Reports(s).top_customers()
        self.assertEqual(top[0]["spent"], 8000)
        self.assertEqual(top[0]["rentals"], 2)

    def test_report_days_validated(self):
        s = make_service()
        seed_equipment(s)
        reports = Reports(s)
        for days in (0, -1, "7", 1.5, True):
            with self.subTest(days=days):
                with self.assertRaises(ValidationError):
                    reports.fleet_utilization(days=days)
                with self.assertRaises(ValidationError):
                    reports.daily_revenue(days=days)

    def test_gift_liability_excludes_expired(self):
        s = make_service()
        s.issue_gift_card(1000, expires_on="2026-12-20")
        s.issue_gift_card(2000)
        s.clock.advance(days=2)
        liability = Reports(s).gift_card_liability()
        self.assertEqual(liability["outstanding_cents"], 2000)
        self.assertEqual(liability["active_cards"], 1)
        self.assertEqual(liability["expired_cents"], 1000)
        self.assertEqual(liability["expired_cards"], 1)


class WebFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_customer(self.s)
        self.server = make_server(self.s, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        conn.request(method, path, body=body,
                     headers=headers or {})
        response = conn.getresponse()
        data = response.read().decode()
        conn.close()
        return response.status, data

    def test_cross_site_post_blocked(self):
        # M6 CSRF
        for headers in (
                {"Origin": "https://evil.example"},
                {"Referer": "https://evil.example/form"},
                {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                status, _ = self.request(
                    "POST", "/customers",
                    "name=Attacker&waiver_signed=1",
                    {"Content-Type":
                     "application/x-www-form-urlencoded",
                     **headers})
                self.assertEqual(status, 403)
        names = [c["name"] for c in self.s.list_customers()]
        self.assertNotIn("Attacker", names)

    def test_same_origin_post_allowed(self):
        status, _ = self.request(
            "POST", "/customers", "name=Local+User&waiver_signed=1",
            {"Content-Type": "application/x-www-form-urlencoded",
             "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)
        names = [c["name"] for c in self.s.list_customers()]
        self.assertIn("Local User", names)

    def test_malformed_content_length_gets_response(self):
        for raw, expected in (
                (b"Content-Length: abc", b"400"),
                (b"Content-Length: -5", b"400"),
                (b"Content-Length: 99999999", b"413")):
            with self.subTest(raw=raw):
                sock = socket.create_connection(
                    ("127.0.0.1", self.port), timeout=3)
                sock.sendall(
                    b"POST /customers HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n" + raw + b"\r\n\r\n")
                sock.settimeout(2)
                data = sock.recv(200)
                sock.close()
                self.assertIn(expected, data)

    def test_currency_symbol_cannot_inject_markup(self):
        # M6 XSS / invoice forgery via settings
        for value in ("<script>alert(1)</script>", "$\nTOTAL: $0",
                      "a b", "123", ""):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.s.set_setting("currency_symbol", value)
        self.s.set_setting("currency_symbol", "€")
        page = render_page(self.s, "/")
        self.assertIn("€", page)
        self.assertNotIn("<script>alert", page)


class CsvFixTests(unittest.TestCase):
    def test_formula_injection_neutralized_and_round_trips(self):
        # M8
        s = make_service()
        s.add_customer("=2+5+cmd|' /C calc'!A0", waiver_signed=True,
                       phone="+1 555-0100")
        s.add_customer("+SUM(A1:A9)", waiver_signed=True)
        s.add_customer("@evil", waiver_signed=True)
        exported = io_csv.export_customers_csv(s)
        for dangerous in ("\n=2+5", "\n+SUM", "\n@evil"):
            self.assertNotIn(dangerous, exported)
        fresh = make_service()
        io_csv.import_customers_csv(fresh, exported)
        names = sorted(c["name"] for c in fresh.list_customers())
        self.assertEqual(names, sorted(
            ["=2+5+cmd|' /C calc'!A0", "+SUM(A1:A9)", "@evil"]))
        phones = [c["phone"] for c in fresh.list_customers()]
        self.assertIn("+1 555-0100", phones)

    def test_bom_and_minimal_columns_import(self):
        s = make_service()
        created = io_csv.import_customers_csv(
            s, "\ufeffname,phone\nBob,555-1\n")
        self.assertEqual(created[0]["ability_level"], "unknown")
        created = io_csv.import_equipment_csv(
            s, "\ufeffasset_code,equip_type\nSKI-9,skis\n")
        self.assertEqual(created[0]["condition"], "good")
        self.assertEqual(created[0]["status"], "available")
        created = io_csv.import_products_csv(
            s, "sku,name\nP-9,Thing\n")
        self.assertEqual(created[0]["category"], "other")

    def test_rented_status_import_rejected_not_rewritten(self):
        s = make_service()
        with self.assertRaises(ValidationError):
            io_csv.import_equipment_csv(
                s, "asset_code,equip_type,condition,status\n"
                   "SKI-9,skis,good,rented\n")
        self.assertEqual(s.list_equipment(), [])

    def test_extra_fields_row_rejected(self):
        s = make_service()
        with self.assertRaises(ValidationError):
            io_csv.import_customers_csv(s, "name,phone\nBob,1,X\n")


class CliAndMiscFixTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli_main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_cli_foreign_db_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            foreign = os.path.join(tmp, "foreign.db")
            with open(foreign, "w") as handle:
                handle.write("not a database")
            code, _out, err = self.run_cli("--db", foreign,
                                           "settings")
            self.assertEqual(code, 1)
            self.assertIn("error [VALIDATION]", err)
            self.assertNotIn("Traceback", err)

    def test_cli_numeric_shop_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            code, out, _err = self.run_cli(
                "--db", db, "set-setting", "shop_name", "123")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["shop_name"], "123")
            code, out, _err = self.run_cli(
                "--db", db, "set-setting", "tax_bps", "500")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["tax_bps"], "500")

    def test_inactive_customer_cannot_buy(self):
        # M9
        s = make_service()
        customer = seed_customer(s)
        seed_products(s)
        s.update_customer(customer["id"], active=False)
        with self.assertRaises(ConflictError):
            s.create_sale([{"sku": "WAX-ALL"}],
                          customer_id=customer["id"])

    def test_update_customer_field_validation(self):
        s = make_service()
        customer = seed_customer(s)
        for fields in ({"phone": 12345}, {"boot_size": 27},
                       {"notes": 42}, {"height_cm": 400},
                       {"weight_kg": 9999}):
            with self.subTest(fields=fields):
                with self.assertRaises(SkiDeskError):
                    s.update_customer(customer["id"], **fields)
        updated = s.update_customer(customer["id"], height_cm=300,
                                    phone="555-2")
        self.assertEqual(updated["height_cm"], 300)


if __name__ == "__main__":
    unittest.main()
