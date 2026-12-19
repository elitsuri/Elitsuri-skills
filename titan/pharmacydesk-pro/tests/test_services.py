"""Tests for pharmacydesk.services (fictional data only)."""

import os
import sys
import unittest

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "src"),
)

from pharmacydesk.domain import add_days, today_iso  # noqa: E402
from pharmacydesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    ValidationError,
)
from pharmacydesk.services import PharmacyService  # noqa: E402
from pharmacydesk.store import Store  # noqa: E402

TODAY = today_iso()


def day(offset):
    return add_days(TODAY, offset)


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = PharmacyService(self.store)
        self._sku_counter = 0

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------
    def product(self, name="Paracetamol 500mg", price="10.00", stock=100,
                expiry_offset=365, lot="LOT-1", **kwargs):
        self._sku_counter += 1
        sku = kwargs.pop("sku", "SKU-%03d" % self._sku_counter)
        product = self.svc.add_product(sku, name, price, **kwargs)
        batch = None
        if stock:
            batch = self.svc.receive_batch(
                product["id"], lot, day(expiry_offset), stock,
                received_date=day(-30))
        return product, batch

    def customer(self, name="Demo Customer", **kwargs):
        return self.svc.add_customer(name, **kwargs)

    def prescription(self, customer_id, product_id, quantity=30, refills=0,
                     issued_offset=-1, valid_offset=90):
        return self.svc.create_prescription(
            customer_id, "Dr Demo", day(issued_offset), day(valid_offset),
            [{"product_id": product_id, "quantity": quantity,
              "dosage_instructions": "One daily",
              "refills_allowed": refills}])

    def movements(self, movement_type=None):
        if movement_type:
            rows = self.store.all(
                "SELECT * FROM stock_movements WHERE movement_type = ?"
                " ORDER BY id", (movement_type,))
        else:
            rows = self.store.all(
                "SELECT * FROM stock_movements ORDER BY id")
        return [dict(row) for row in rows]


class SettingsSupplierTests(ServiceTestCase):
    def test_settings_defaults(self):
        settings = self.svc.get_settings()
        self.assertEqual(settings["pharmacy_name"], "My Pharmacy")
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["tax_bp"], 0)
        self.assertEqual(settings["expiry_warn_days"], 90)

    def test_update_settings(self):
        settings = self.svc.update_settings(
            pharmacy_name="Demo Pharmacy", currency="EUR", tax_bp=825,
            expiry_warn_days=30)
        self.assertEqual(settings["currency"], "EUR")
        self.assertEqual(settings["tax_bp"], 825)
        self.assertEqual(self.svc.get_settings()["pharmacy_name"],
                         "Demo Pharmacy")

    def test_update_settings_partial_keeps_others(self):
        self.svc.update_settings(tax_bp=500)
        settings = self.svc.update_settings(pharmacy_name="Renamed")
        self.assertEqual(settings["tax_bp"], 500)

    def test_invalid_currency_rejected(self):
        for bad in ("usd", "US", "USDD", "U1D"):
            with self.assertRaises(ValidationError):
                self.svc.update_settings(currency=bad)

    def test_invalid_tax_bp_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(tax_bp=10001)
        with self.assertRaises(ValidationError):
            self.svc.update_settings(tax_bp=-1)

    def test_invalid_warn_days_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(expiry_warn_days=3651)

    def test_add_and_get_supplier(self):
        supplier = self.svc.add_supplier(
            "DemoMed", email="orders@demomed.example", lead_days=4)
        self.assertEqual(supplier["lead_days"], 4)
        self.assertEqual(supplier["active"], 1)
        self.assertEqual(self.svc.get_supplier(supplier["id"])["name"],
                         "DemoMed")

    def test_supplier_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_supplier("DemoMed", email="not-an-email")

    def test_supplier_active_filter_and_toggle(self):
        first = self.svc.add_supplier("Alpha Supplies")
        self.svc.add_supplier("Beta Supplies")
        self.svc.set_supplier_active(first["id"], False)
        self.assertEqual(len(self.svc.list_suppliers()), 2)
        active = self.svc.list_suppliers(active_only=True)
        self.assertEqual([s["name"] for s in active], ["Beta Supplies"])
        self.svc.set_supplier_active(first["id"], True)
        self.assertEqual(len(self.svc.list_suppliers(active_only=True)), 2)

    def test_get_missing_supplier(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_supplier(9999)


class ProductBatchTests(ServiceTestCase):
    def test_add_product_defaults(self):
        product, _ = self.product(stock=0)
        self.assertEqual(product["category"], "otc")
        self.assertEqual(product["price_cents"], 1000)
        self.assertEqual(product["taxable"], 1)
        self.assertEqual(product["active"], 1)

    def test_controlled_implies_prescription(self):
        product, _ = self.product(stock=0, category="controlled",
                                  controlled=True)
        self.assertEqual(product["controlled"], 1)
        self.assertEqual(product["requires_prescription"], 1)

    def test_duplicate_sku_case_insensitive(self):
        self.svc.add_product("ABC-1", "One", "1.00")
        with self.assertRaises(ConflictError):
            self.svc.add_product("abc-1", "Two", "2.00")

    def test_invalid_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X-1", "One", "1.00", category="food")

    def test_float_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X-1", "One", 1.50)

    def test_list_products_search_and_category(self):
        self.product(name="Paracetamol 500mg")
        self.product(name="Vitamin D", category="vitamin")
        self.assertEqual(len(self.svc.list_products(search="para")), 1)
        self.assertEqual(
            len(self.svc.list_products(category="vitamin")), 1)
        self.assertEqual(len(self.svc.list_products(search="nope")), 0)

    def test_list_products_active_only(self):
        product, _ = self.product()
        self.product(name="Other")
        self.svc.set_product_active(product["id"], False)
        self.assertEqual(len(self.svc.list_products(active_only=True)), 1)
        self.assertEqual(len(self.svc.list_products()), 2)

    def test_get_product_by_sku_case_insensitive(self):
        product, _ = self.product(sku="MixedCase-1")
        found = self.svc.get_product_by_sku("mixedcase-1")
        self.assertEqual(found["id"], product["id"])

    def test_get_product_by_sku_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_product_by_sku("NOPE-1")

    def test_update_product_price(self):
        product, _ = self.product()
        updated = self.svc.update_product_price(product["id"], "12.34")
        self.assertEqual(updated["price_cents"], 1234)

    def test_receive_batch_and_stock_on_hand(self):
        product, batch = self.product(stock=40)
        self.assertEqual(batch["quantity_on_hand"], 40)
        self.assertEqual(batch["status"], "active")
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 40)

    def test_receive_batch_merges_same_lot_and_expiry(self):
        product, batch = self.product(stock=10)
        merged = self.svc.receive_batch(product["id"], "LOT-1", day(365), 15,
                                        received_date=day(-1))
        self.assertEqual(merged["id"], batch["id"])
        self.assertEqual(merged["quantity_received"], 25)
        self.assertEqual(merged["quantity_on_hand"], 25)
        self.assertEqual(len(self.svc.list_batches(product["id"])), 1)

    def test_receive_batch_different_lot_is_new_batch(self):
        product, _ = self.product(stock=10)
        self.svc.receive_batch(product["id"], "LOT-2", day(365), 5,
                               received_date=day(-1))
        self.assertEqual(len(self.svc.list_batches(product["id"])), 2)

    def test_receive_batch_expiry_before_received_rejected(self):
        product, _ = self.product(stock=0)
        with self.assertRaises(ValidationError):
            self.svc.receive_batch(product["id"], "LOT-X", day(-5), 10,
                                   received_date=day(0))

    def test_receive_batch_writes_receive_movement(self):
        self.product(stock=10)
        moves = self.movements("receive")
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["quantity_delta"], 10)

    def test_receive_batch_unknown_supplier(self):
        product, _ = self.product(stock=0)
        with self.assertRaises(NotFoundError):
            self.svc.receive_batch(product["id"], "LOT-1", day(365), 10,
                                   supplier_id=9999)

    def test_stock_on_hand_excludes_expired(self):
        product, _ = self.product(stock=10, expiry_offset=-1)
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 0)
        # But it was sellable the day before it expired.
        self.assertEqual(
            self.svc.stock_on_hand(product["id"], on_date=day(-1)), 10)

    def test_stock_on_hand_expiring_today_is_sellable(self):
        product, _ = self.product(stock=10, expiry_offset=0)
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 10)

    def test_stock_on_hand_excludes_quarantined_and_recalled(self):
        product, batch = self.product(stock=10)
        other = self.svc.receive_batch(product["id"], "LOT-2", day(365), 10,
                                       received_date=day(-1))
        self.svc.quarantine_batch(batch["id"], "suspect")
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 10)
        self.svc.create_recall(other["id"], "demo recall")
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 0)

    def test_quarantine_and_release(self):
        _, batch = self.product(stock=10)
        quarantined = self.svc.quarantine_batch(batch["id"], "check")
        self.assertEqual(quarantined["status"], "quarantined")
        moves = self.movements("quarantine")
        self.assertEqual(moves[0]["quantity_delta"], 0)
        released = self.svc.release_batch(batch["id"])
        self.assertEqual(released["status"], "active")

    def test_quarantine_twice_conflicts(self):
        _, batch = self.product(stock=10)
        self.svc.quarantine_batch(batch["id"])
        with self.assertRaises(ConflictError):
            self.svc.quarantine_batch(batch["id"])

    def test_release_active_batch_conflicts(self):
        _, batch = self.product(stock=10)
        with self.assertRaises(ConflictError):
            self.svc.release_batch(batch["id"])

    def test_list_batches_status_filter(self):
        product, batch = self.product(stock=10)
        self.svc.quarantine_batch(batch["id"])
        self.assertEqual(
            len(self.svc.list_batches(product["id"], status="active")), 0)
        self.assertEqual(
            len(self.svc.list_batches(status="quarantined")), 1)


class CustomerPrescriptionTests(ServiceTestCase):
    def test_add_customer_and_search(self):
        self.customer("Demo One", email="one@demo.example")
        self.customer("Demo Two")
        self.assertEqual(len(self.svc.list_customers(search="one@")), 1)
        self.assertEqual(len(self.svc.list_customers()), 2)

    def test_customer_future_dob_rejected(self):
        with self.assertRaises(ValidationError):
            self.customer(date_of_birth=day(1))

    def test_customer_valid_dob(self):
        customer = self.customer(date_of_birth="1990-05-01")
        self.assertEqual(customer["date_of_birth"], "1990-05-01")

    def test_create_prescription_with_items(self):
        product, _ = self.product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=21,
                               refills=2)
        self.assertEqual(rx["status"], "active")
        self.assertEqual(rx["items"][0]["quantity_prescribed"], 21)
        self.assertEqual(rx["items"][0]["refills_allowed"], 2)

    def test_prescription_needs_item(self):
        customer = self.customer()
        with self.assertRaises(ValidationError):
            self.svc.create_prescription(customer["id"], "Dr Demo", day(0),
                                         day(90), [])

    def test_prescription_duplicate_product_rejected(self):
        product, _ = self.product()
        customer = self.customer()
        item = {"product_id": product["id"], "quantity": 10}
        with self.assertRaises(ValidationError):
            self.svc.create_prescription(customer["id"], "Dr Demo", day(0),
                                         day(90), [item, dict(item)])

    def test_prescription_valid_until_before_issued_rejected(self):
        product, _ = self.product()
        customer = self.customer()
        with self.assertRaises(ValidationError):
            self.prescription(customer["id"], product["id"],
                              issued_offset=10, valid_offset=5)

    def test_prescription_unknown_customer(self):
        product, _ = self.product()
        with self.assertRaises(NotFoundError):
            self.prescription(9999, product["id"])

    def test_list_prescriptions_filters(self):
        product, _ = self.product()
        one, two = self.customer("One"), self.customer("Two")
        self.prescription(one["id"], product["id"])
        self.prescription(two["id"], product["id"])
        self.assertEqual(
            len(self.svc.list_prescriptions(customer_id=one["id"])), 1)
        self.assertEqual(
            len(self.svc.list_prescriptions(status="active")), 2)
        self.assertEqual(
            len(self.svc.list_prescriptions(status="dispensed")), 0)

    def test_cancel_prescription_active(self):
        product, _ = self.product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"])
        cancelled = self.svc.cancel_prescription(rx["id"])
        self.assertEqual(cancelled["status"], "cancelled")

    def test_cancel_prescription_after_dispense_conflicts(self):
        product, _ = self.product(requires_prescription=True)
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 1}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_prescription(rx["id"])

    def test_cancel_cancelled_prescription_conflicts(self):
        product, _ = self.product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"])
        self.svc.cancel_prescription(rx["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_prescription(rx["id"])

    def test_expire_prescriptions(self):
        product, _ = self.product()
        customer = self.customer()
        old = self.prescription(customer["id"], product["id"],
                                issued_offset=-100, valid_offset=-1)
        self.prescription(customer["id"], product["id"])
        self.assertEqual(self.svc.expire_prescriptions(), 1)
        self.assertEqual(self.svc.get_prescription(old["id"])["status"],
                         "expired")
        self.assertEqual(self.svc.expire_prescriptions(), 0)


class SaleTests(ServiceTestCase):
    def test_simple_sale_totals_and_stock(self):
        product, batch = self.product(price="10.00", stock=50)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 3}])
        self.assertEqual(sale["subtotal_cents"], 3000)
        self.assertEqual(sale["tax_cents"], 0)
        self.assertEqual(sale["total_cents"], 3000)
        self.assertEqual(sale["items"][0]["quantity"], 3)
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         47)
        self.assertEqual(self.movements("sale")[0]["quantity_delta"], -3)

    def test_sale_duplicate_items_merged(self):
        product, _ = self.product(stock=50)
        sale = self.svc.create_sale([
            {"product_id": product["id"], "quantity": 2},
            {"product_id": product["id"], "quantity": 3},
        ])
        self.assertEqual(sale["total_cents"], 5000)
        self.assertEqual(len(sale["items"]), 1)
        self.assertEqual(sale["items"][0]["quantity"], 5)

    def test_sale_empty_items_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_sale([])

    def test_sale_zero_quantity_rejected(self):
        product, _ = self.product()
        with self.assertRaises(ValidationError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 0}])

    def test_sale_unknown_product(self):
        with self.assertRaises(NotFoundError):
            self.svc.create_sale([{"product_id": 9999, "quantity": 1}])

    def test_sale_inactive_product_conflicts(self):
        product, _ = self.product()
        self.svc.set_product_active(product["id"], False)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}])

    def test_fefo_allocation_order(self):
        product, later = self.product(stock=5, expiry_offset=100,
                                      lot="LATER")
        sooner = self.svc.receive_batch(product["id"], "SOONER", day(10), 5,
                                        received_date=day(-1))
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 7}])
        self.assertEqual([item["batch_id"] for item in sale["items"]],
                         [sooner["id"], later["id"]])
        self.assertEqual([item["quantity"] for item in sale["items"]], [5, 2])
        self.assertEqual(self.svc.get_batch(sooner["id"])["quantity_on_hand"],
                         0)
        self.assertEqual(self.svc.get_batch(later["id"])["quantity_on_hand"],
                         3)

    def test_fefo_tie_breaks_by_batch_id(self):
        product, first = self.product(stock=5, lot="A")
        second = self.svc.receive_batch(product["id"], "B", day(365), 5,
                                        received_date=day(-1))
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 6}])
        self.assertEqual([item["batch_id"] for item in sale["items"]],
                         [first["id"], second["id"]])

    def test_expired_batch_never_sold(self):
        product, _ = self.product(stock=10, expiry_offset=-1)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}])

    def test_batch_expiring_on_sale_date_sold(self):
        product, _ = self.product(stock=10, expiry_offset=0)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 4}])
        self.assertEqual(sale["total_cents"], 4000)

    def test_quarantined_batch_never_sold(self):
        product, batch = self.product(stock=10)
        self.svc.quarantine_batch(batch["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}])

    def test_recalled_batch_never_sold(self):
        product, batch = self.product(stock=10)
        self.svc.create_recall(batch["id"], "demo recall")
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}])

    def test_insufficient_stock_rolls_back_whole_sale(self):
        plenty, plenty_batch = self.product(name="Plenty", stock=50)
        scarce, _ = self.product(name="Scarce", stock=1)
        with self.assertRaises(ConflictError):
            self.svc.create_sale([
                {"product_id": plenty["id"], "quantity": 5},
                {"product_id": scarce["id"], "quantity": 2},
            ])
        self.assertEqual(
            self.svc.get_batch(plenty_batch["id"])["quantity_on_hand"], 50)
        self.assertEqual(self.svc.list_sales(), [])
        self.assertEqual(self.movements("sale"), [])

    def test_tax_applies_to_taxable_subtotal_only(self):
        self.svc.update_settings(tax_bp=1000)  # 10%
        taxable, _ = self.product(name="Taxable", price="10.00")
        exempt, _ = self.product(name="Exempt", price="10.00", taxable=False)
        sale = self.svc.create_sale([
            {"product_id": taxable["id"], "quantity": 1},
            {"product_id": exempt["id"], "quantity": 1},
        ])
        self.assertEqual(sale["subtotal_cents"], 2000)
        self.assertEqual(sale["tax_cents"], 100)
        self.assertEqual(sale["total_cents"], 2100)

    def test_tax_rounds_half_up(self):
        self.svc.update_settings(tax_bp=825)  # 8.25% of 10.00 = 82.5c
        product, _ = self.product(price="10.00")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        self.assertEqual(sale["tax_cents"], 83)

    def test_sale_with_payment(self):
        product, _ = self.product(price="10.00")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 2}],
            payment={"amount": "20.00", "method": "card",
                     "reference": "DEMO-1"})
        self.assertEqual(len(sale["payments"]), 1)
        self.assertEqual(sale["balance_cents"], 0)
        self.assertEqual(self.svc.sale_balance_cents(sale["id"]), 0)

    def test_sale_partial_payment_balance(self):
        product, _ = self.product(price="10.00")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 2}],
            payment={"amount": "5.00"})
        self.assertEqual(self.svc.sale_balance_cents(sale["id"]), 1500)

    def test_sale_payment_over_total_rolls_back(self):
        product, batch = self.product(price="10.00", stock=10)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                payment={"amount": "10.01"})
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         10)
        self.assertEqual(self.svc.list_sales(), [])

    def test_list_sales_filters(self):
        product, _ = self.product()
        self.svc.create_sale([{"product_id": product["id"], "quantity": 1}],
                             sale_date=day(-5))
        today_sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        self.assertEqual(len(self.svc.list_sales()), 2)
        self.assertEqual(
            len(self.svc.list_sales(from_date=day(-1), to_date=day(0))), 1)
        self.svc.void_sale(today_sale["id"])
        self.assertEqual(len(self.svc.list_sales(status="voided")), 1)
        self.assertEqual(len(self.svc.list_sales(status="completed")), 1)


class PrescriptionSaleGuardTests(ServiceTestCase):
    def rx_product(self, **kwargs):
        kwargs.setdefault("requires_prescription", True)
        kwargs.setdefault("category", "prescription")
        return self.product(name="Amoxicillin 250mg", **kwargs)

    def test_prescription_product_without_prescription_refused(self):
        product, _ = self.rx_product()
        customer = self.customer()
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"])

    def test_controlled_without_customer_refused(self):
        product, _ = self.product(name="Codeine 30mg", category="controlled",
                                  controlled=True)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}])

    def test_prescription_sale_dispenses_and_updates_status(self):
        product, _ = self.rx_product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 4}],
            customer_id=customer["id"], prescription_id=rx["id"])
        self.assertEqual(sale["prescription_id"], rx["id"])
        updated = self.svc.get_prescription(rx["id"])
        self.assertEqual(updated["status"], "partially_dispensed")
        self.assertEqual(updated["items"][0]["quantity_dispensed"], 4)
        self.assertEqual(len(self.movements("dispense")), 1)
        self.assertEqual(self.movements("sale"), [])

    def test_prescription_fully_dispensed_status(self):
        product, _ = self.rx_product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 10}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        self.assertEqual(self.svc.get_prescription(rx["id"])["status"],
                         "dispensed")

    def test_prescription_quantity_over_remaining_refused(self):
        product, batch = self.rx_product(stock=100)
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 8}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 3}],
                customer_id=customer["id"], prescription_id=rx["id"])
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         92)

    def test_prescription_wrong_customer_refused(self):
        product, _ = self.rx_product()
        owner, other = self.customer("Owner"), self.customer("Other")
        rx = self.prescription(owner["id"], product["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=other["id"], prescription_id=rx["id"])

    def test_prescription_without_customer_refused(self):
        product, _ = self.rx_product()
        owner = self.customer()
        rx = self.prescription(owner["id"], product["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                prescription_id=rx["id"])

    def test_prescription_not_containing_product_refused(self):
        rx_product, _ = self.rx_product()
        other_rx, _ = self.product(name="Other Rx", category="prescription",
                                   requires_prescription=True)
        customer = self.customer()
        rx = self.prescription(customer["id"], rx_product["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": other_rx["id"], "quantity": 1}],
                customer_id=customer["id"], prescription_id=rx["id"])

    def test_prescription_not_valid_on_sale_date_refused(self):
        product, _ = self.rx_product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"],
                               issued_offset=-100, valid_offset=-1)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"], prescription_id=rx["id"])

    def test_prescription_before_issued_date_refused(self):
        product, _ = self.rx_product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"],
                               issued_offset=5, valid_offset=90)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"], prescription_id=rx["id"])

    def test_cancelled_prescription_cannot_dispense(self):
        product, _ = self.rx_product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"])
        self.svc.cancel_prescription(rx["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"], prescription_id=rx["id"])

    def test_otc_item_alongside_prescription_item(self):
        rx_product, _ = self.rx_product()
        otc, _ = self.product(name="Bandages")
        customer = self.customer()
        rx = self.prescription(customer["id"], rx_product["id"], quantity=10)
        sale = self.svc.create_sale([
            {"product_id": rx_product["id"], "quantity": 10},
            {"product_id": otc["id"], "quantity": 1},
        ], customer_id=customer["id"], prescription_id=rx["id"])
        self.assertEqual(len(sale["items"]), 2)
        self.assertEqual(self.svc.get_prescription(rx["id"])["status"],
                         "dispensed")

    def test_allergy_guard_product_name(self):
        product, _ = self.product(name="Ibuprofen 200mg")
        customer = self.customer(allergies="Ibuprofen, dust")
        with self.assertRaises(ConflictError) as ctx:
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"])
        self.assertIn("Ibuprofen", str(ctx.exception))

    def test_allergy_guard_manufacturer(self):
        product, _ = self.product(name="Pain Relief",
                                  manufacturer="DemoPharma")
        customer = self.customer(allergies="demopharma")
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"])

    def test_allergy_guard_whole_word_only(self):
        # "Penicillin" must not block a different whole word that merely
        # contains it as a substring.
        product, _ = self.product(name="Penicillinase Enzyme",
                                  manufacturer="OtherCo")
        customer = self.customer(allergies="Penicillin")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}],
            customer_id=customer["id"])
        self.assertEqual(sale["status"], "completed")

    def test_allergy_guard_plural_matches_singular(self):
        product, _ = self.product(name="Peanut Oil Cream")
        customer = self.customer(allergies="Peanuts")
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"])

    def test_allergy_guard_anonymous_sale_unaffected(self):
        product, _ = self.product(name="Ibuprofen 200mg")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        self.assertEqual(sale["status"], "completed")

    def test_allergy_guard_rolls_back(self):
        safe, safe_batch = self.product(name="Bandages", stock=10)
        risky, _ = self.product(name="Ibuprofen 200mg", stock=10)
        customer = self.customer(allergies="Ibuprofen")
        with self.assertRaises(ConflictError):
            self.svc.create_sale([
                {"product_id": safe["id"], "quantity": 1},
                {"product_id": risky["id"], "quantity": 1},
            ], customer_id=customer["id"])
        self.assertEqual(
            self.svc.get_batch(safe_batch["id"])["quantity_on_hand"], 10)
        self.assertEqual(self.svc.list_sales(), [])


class PaymentVoidRefillTests(ServiceTestCase):
    def test_add_payment_until_paid_in_full(self):
        product, _ = self.product(price="10.00")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        self.svc.add_payment(sale["id"], "4.00")
        self.assertEqual(self.svc.sale_balance_cents(sale["id"]), 600)
        self.svc.add_payment(sale["id"], "6.00", method="card")
        self.assertEqual(self.svc.sale_balance_cents(sale["id"]), 0)

    def test_add_payment_over_total_refused(self):
        product, _ = self.product(price="10.00")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}],
            payment={"amount": "9.00"})
        with self.assertRaises(ConflictError):
            self.svc.add_payment(sale["id"], "1.01")

    def test_add_payment_bad_method_rejected(self):
        product, _ = self.product()
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        with self.assertRaises(ValidationError):
            self.svc.add_payment(sale["id"], "1.00", method="barter")

    def test_void_payment_restores_balance(self):
        product, _ = self.product(price="10.00")
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}],
            payment={"amount": "10.00"})
        payment_id = sale["payments"][0]["id"]
        voided = self.svc.void_payment(payment_id)
        self.assertEqual(voided["voided"], 1)
        self.assertEqual(self.svc.sale_balance_cents(sale["id"]), 1000)
        with self.assertRaises(ConflictError):
            self.svc.void_payment(payment_id)

    def test_void_sale_restores_stock_and_refund_owed(self):
        product, batch = self.product(price="10.00", stock=20)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 5}],
            payment={"amount": "50.00"})
        voided = self.svc.void_sale(sale["id"], reason="customer return")
        self.assertEqual(voided["status"], "voided")
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         20)
        # Payments stay, so the balance shows the refund owed.
        self.assertEqual(self.svc.sale_balance_cents(sale["id"]), -5000)
        self.assertEqual(self.movements("return")[0]["quantity_delta"], 5)

    def test_void_sale_without_return_to_stock(self):
        product, batch = self.product(stock=20)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 5}])
        self.svc.void_sale(sale["id"], return_to_stock=False)
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         15)
        self.assertEqual(self.movements("return"), [])
        self.assertEqual(
            self.movements("adjustment")[0]["quantity_delta"], 0)

    def test_void_sale_expired_batch_written_off(self):
        # Sold five days ago from a batch that has since expired.
        product, batch = self.product(stock=20, expiry_offset=-1)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 5}],
            sale_date=day(-5))
        self.svc.void_sale(sale["id"], reason="returned too late")
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         15)
        self.assertEqual(self.movements("return"), [])
        adjustment = self.movements("adjustment")[0]
        self.assertEqual(adjustment["quantity_delta"], 0)
        self.assertEqual(adjustment["reason"], "returned too late")

    def test_void_sale_quarantined_batch_written_off(self):
        product, batch = self.product(stock=20)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 5}])
        self.svc.quarantine_batch(batch["id"], "suspect")
        self.svc.void_sale(sale["id"])
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         15)
        self.assertEqual(self.movements("return"), [])

    def test_void_sale_twice_conflicts(self):
        product, _ = self.product()
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        self.svc.void_sale(sale["id"])
        with self.assertRaises(ConflictError):
            self.svc.void_sale(sale["id"])

    def test_add_payment_to_voided_sale_conflicts(self):
        product, _ = self.product()
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        self.svc.void_sale(sale["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(sale["id"], "1.00")

    def test_void_sale_rewinds_prescription(self):
        product, _ = self.product(name="Amoxicillin 250mg",
                                  category="prescription",
                                  requires_prescription=True)
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 10}],
            customer_id=customer["id"], prescription_id=rx["id"])
        self.assertEqual(self.svc.get_prescription(rx["id"])["status"],
                         "dispensed")
        self.svc.void_sale(sale["id"])
        updated = self.svc.get_prescription(rx["id"])
        self.assertEqual(updated["status"], "active")
        self.assertEqual(updated["items"][0]["quantity_dispensed"], 0)

    def test_refill_resets_dispensed_and_counts_refill(self):
        product, _ = self.product(name="Amoxicillin 250mg",
                                  category="prescription",
                                  requires_prescription=True)
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10,
                               refills=1)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 10}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        refilled = self.svc.refill_prescription(rx["id"])
        self.assertEqual(refilled["status"], "active")
        self.assertEqual(refilled["items"][0]["quantity_dispensed"], 0)
        self.assertEqual(refilled["items"][0]["refills_used"], 1)
        # The refilled quantity can be dispensed again.
        self.svc.create_sale([{"product_id": product["id"], "quantity": 10}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        self.assertEqual(self.svc.get_prescription(rx["id"])["status"],
                         "dispensed")

    def test_refill_without_refills_left_conflicts(self):
        product, _ = self.product(name="Amoxicillin 250mg",
                                  category="prescription",
                                  requires_prescription=True)
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10,
                               refills=0)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 10}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        with self.assertRaises(ConflictError):
            self.svc.refill_prescription(rx["id"])

    def test_refill_not_dispensed_conflicts(self):
        product, _ = self.product()
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], refills=3)
        with self.assertRaises(ConflictError):
            self.svc.refill_prescription(rx["id"])

    def test_refill_mixed_items_leaves_partial(self):
        refillable, _ = self.product(name="Refillable Rx",
                                     category="prescription",
                                     requires_prescription=True)
        one_off, _ = self.product(name="One Off Rx", category="prescription",
                                  requires_prescription=True)
        customer = self.customer()
        rx = self.svc.create_prescription(
            customer["id"], "Dr Demo", day(-1), day(90),
            [{"product_id": refillable["id"], "quantity": 10,
              "refills_allowed": 1},
             {"product_id": one_off["id"], "quantity": 5,
              "refills_allowed": 0}])
        self.svc.create_sale([
            {"product_id": refillable["id"], "quantity": 10},
            {"product_id": one_off["id"], "quantity": 5},
        ], customer_id=customer["id"], prescription_id=rx["id"])
        refilled = self.svc.refill_prescription(rx["id"])
        self.assertEqual(refilled["status"], "partially_dispensed")
        by_product = {item["product_id"]: item
                      for item in refilled["items"]}
        self.assertEqual(by_product[refillable["id"]]["quantity_dispensed"],
                         0)
        self.assertEqual(by_product[one_off["id"]]["quantity_dispensed"], 5)


class PurchaseOrderTests(ServiceTestCase):
    def make_po(self, quantity=100, unit_cost="3.00", order=True):
        supplier = self.svc.add_supplier("DemoMed")
        product, _ = self.product(stock=0, cost="3.00")
        po = self.svc.create_po(
            supplier["id"],
            [{"product_id": product["id"], "quantity": quantity,
              "unit_cost": unit_cost}])
        if order:
            po = self.svc.order_po(po["id"])
        return supplier, product, po

    def test_create_po_total_and_draft_status(self):
        _, _, po = self.make_po(quantity=100, unit_cost="3.50", order=False)
        self.assertEqual(po["status"], "draft")
        self.assertEqual(po["total_cents"], 35000)
        self.assertEqual(po["items"][0]["quantity_ordered"], 100)

    def test_create_po_inactive_supplier_refused(self):
        supplier = self.svc.add_supplier("DemoMed")
        self.svc.set_supplier_active(supplier["id"], False)
        product, _ = self.product(stock=0)
        with self.assertRaises(ConflictError):
            self.svc.create_po(
                supplier["id"],
                [{"product_id": product["id"], "quantity": 1,
                  "unit_cost": "1.00"}])

    def test_create_po_empty_items_rejected(self):
        supplier = self.svc.add_supplier("DemoMed")
        with self.assertRaises(ValidationError):
            self.svc.create_po(supplier["id"], [])

    def test_order_po_only_from_draft(self):
        _, _, po = self.make_po()
        self.assertEqual(po["status"], "ordered")
        with self.assertRaises(ConflictError):
            self.svc.order_po(po["id"])

    def test_cancel_draft_and_ordered_po(self):
        _, _, draft = self.make_po(order=False)
        self.assertEqual(self.svc.cancel_po(draft["id"])["status"],
                         "cancelled")
        _, _, ordered = self.make_po()
        self.assertEqual(self.svc.cancel_po(ordered["id"])["status"],
                         "cancelled")

    def test_receive_po_item_partial_then_full(self):
        supplier, product, po = self.make_po(quantity=100)
        result = self.svc.receive_po_item(po["id"], product["id"], 40,
                                          "LOT-PO", day(365))
        self.assertEqual(result["status"], "partially_received")
        self.assertEqual(result["items"][0]["quantity_received"], 40)
        batch = self.svc.get_batch(result["received_batch_id"])
        self.assertEqual(batch["supplier_id"], supplier["id"])
        self.assertEqual(batch["cost_cents"], 300)
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 40)
        result = self.svc.receive_po_item(po["id"], product["id"], 60,
                                          "LOT-PO", day(365))
        self.assertEqual(result["status"], "received")
        # Same lot + expiry merged into one batch.
        self.assertEqual(len(self.svc.list_batches(product["id"])), 1)
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 100)

    def test_receive_po_item_over_remaining_refused(self):
        _, product, po = self.make_po(quantity=10)
        with self.assertRaises(ConflictError):
            self.svc.receive_po_item(po["id"], product["id"], 11, "LOT-PO",
                                     day(365))
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 0)

    def test_receive_po_item_on_draft_refused(self):
        _, product, po = self.make_po(order=False)
        with self.assertRaises(ConflictError):
            self.svc.receive_po_item(po["id"], product["id"], 1, "LOT-PO",
                                     day(365))

    def test_receive_po_item_product_not_on_po(self):
        _, _, po = self.make_po()
        other, _ = self.product(name="Other", stock=0)
        with self.assertRaises(NotFoundError):
            self.svc.receive_po_item(po["id"], other["id"], 1, "LOT-PO",
                                     day(365))

    def test_cancel_po_with_receipts_refused(self):
        _, product, po = self.make_po(quantity=10)
        self.svc.receive_po_item(po["id"], product["id"], 5, "LOT-PO",
                                 day(365))
        with self.assertRaises(ConflictError):
            self.svc.cancel_po(po["id"])

    def test_list_pos_status_filter(self):
        self.make_po(order=False)
        self.make_po()
        self.assertEqual(len(self.svc.list_pos(status="draft")), 1)
        self.assertEqual(len(self.svc.list_pos(status="ordered")), 1)
        self.assertEqual(len(self.svc.list_pos()), 2)


class RecallCountAdjustTests(ServiceTestCase):
    def test_create_recall_records_affected_quantity(self):
        product, batch = self.product(stock=25)
        recall = self.svc.create_recall(batch["id"], "demo recall",
                                        announced_date=day(0))
        self.assertEqual(recall["status"], "open")
        self.assertEqual(recall["affected_quantity"], 25)
        self.assertEqual(self.svc.get_batch(batch["id"])["status"],
                         "recalled")
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 0)
        self.assertEqual(self.movements("recall")[0]["quantity_delta"], 0)

    def test_recall_quarantined_batch_allowed(self):
        _, batch = self.product(stock=10)
        self.svc.quarantine_batch(batch["id"])
        recall = self.svc.create_recall(batch["id"], "demo recall")
        self.assertEqual(recall["status"], "open")

    def test_duplicate_open_recall_conflicts(self):
        _, batch = self.product(stock=10)
        self.svc.create_recall(batch["id"], "first")
        with self.assertRaises(ConflictError):
            self.svc.create_recall(batch["id"], "second")

    def test_close_recall_batch_stays_recalled(self):
        _, batch = self.product(stock=10)
        recall = self.svc.create_recall(batch["id"], "demo recall")
        closed = self.svc.close_recall(recall["id"])
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(closed["closed_date"], TODAY)
        self.assertEqual(self.svc.get_batch(batch["id"])["status"],
                         "recalled")
        with self.assertRaises(ConflictError):
            self.svc.release_batch(batch["id"])
        with self.assertRaises(ConflictError):
            self.svc.close_recall(recall["id"])

    def test_list_recalls_filter(self):
        _, batch = self.product(stock=10)
        recall = self.svc.create_recall(batch["id"], "demo recall")
        self.assertEqual(len(self.svc.list_recalls(status="open")), 1)
        self.svc.close_recall(recall["id"])
        self.assertEqual(len(self.svc.list_recalls(status="open")), 0)
        self.assertEqual(len(self.svc.list_recalls(status="closed")), 1)

    def test_start_count_snapshots_batches(self):
        product, batch = self.product(stock=10)
        empty = self.svc.receive_batch(product["id"], "EMPTY", day(365), 1,
                                       received_date=day(-1))
        self.svc.adjust_stock(empty["id"], -1, "used up")
        quarantined_product, quarantined = self.product(name="Other",
                                                        stock=5)
        self.svc.quarantine_batch(quarantined["id"])
        count = self.svc.start_count()
        batch_ids = {item["batch_id"] for item in count["items"]}
        # Active batches are included even at zero; quarantined stock too.
        self.assertIn(batch["id"], batch_ids)
        self.assertIn(empty["id"], batch_ids)
        self.assertIn(quarantined["id"], batch_ids)
        expected = {item["batch_id"]: item["expected_quantity"]
                    for item in count["items"]}
        self.assertEqual(expected[batch["id"]], 10)
        self.assertEqual(expected[empty["id"]], 0)

    def test_second_draft_count_conflicts(self):
        self.product(stock=10)
        self.svc.start_count()
        with self.assertRaises(ConflictError):
            self.svc.start_count()

    def test_record_and_complete_count_applies_variance(self):
        _, batch = self.product(stock=10)
        count = self.svc.start_count()
        item = self.svc.record_count(count["id"], batch["id"], 7)
        self.assertEqual(item["variance"], -3)
        completed = self.svc.complete_count(count["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         7)
        moves = self.movements("count")
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["quantity_delta"], -3)

    def test_complete_count_unrecorded_items_unchanged(self):
        _, batch = self.product(stock=10)
        count = self.svc.start_count()
        self.svc.complete_count(count["id"])
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         10)
        self.assertEqual(self.movements("count"), [])

    def test_complete_count_positive_variance(self):
        _, batch = self.product(stock=10)
        count = self.svc.start_count()
        self.svc.record_count(count["id"], batch["id"], 13)
        self.svc.complete_count(count["id"])
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         13)

    def test_complete_count_never_below_zero(self):
        product, batch = self.product(stock=10)
        count = self.svc.start_count()
        self.svc.record_count(count["id"], batch["id"], 0)
        # Sales from a counted batch are blocked during a draft count, so
        # simulate a legacy/external stock change directly to prove the
        # completion clamp still never drives on-hand below zero.
        self.store.execute(
            "UPDATE batches SET quantity_on_hand = 2 WHERE id = ?",
            (batch["id"],))
        self.svc.complete_count(count["id"])
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         0)
        self.assertEqual(self.movements("count")[0]["quantity_delta"], -2)

    def test_record_count_unknown_batch(self):
        self.product(stock=10)
        count = self.svc.start_count()
        with self.assertRaises(NotFoundError):
            self.svc.record_count(count["id"], 9999, 1)

    def test_complete_count_twice_conflicts(self):
        self.product(stock=10)
        count = self.svc.start_count()
        self.svc.complete_count(count["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_count(count["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_count(count["id"],
                                  count["items"][0]["batch_id"], 1)

    def test_adjust_stock_up_and_down(self):
        _, batch = self.product(stock=10)
        adjusted = self.svc.adjust_stock(batch["id"], -3, "damaged")
        self.assertEqual(adjusted["quantity_on_hand"], 7)
        adjusted = self.svc.adjust_stock(batch["id"], 2, "found")
        self.assertEqual(adjusted["quantity_on_hand"], 9)
        deltas = [m["quantity_delta"] for m in self.movements("adjustment")]
        self.assertEqual(deltas, [-3, 2])

    def test_adjust_stock_below_zero_refused(self):
        _, batch = self.product(stock=10)
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(batch["id"], -11, "too much")
        self.assertEqual(self.svc.get_batch(batch["id"])["quantity_on_hand"],
                         10)

    def test_adjust_stock_zero_delta_rejected(self):
        _, batch = self.product(stock=10)
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(batch["id"], 0, "nothing")


class SeedDemoTests(ServiceTestCase):
    def test_seed_demo_contents(self):
        result = self.svc.seed_demo()
        self.assertEqual(result["suppliers"], 2)
        self.assertEqual(result["products"], 8)
        self.assertEqual(result["customers"], 3)
        self.assertEqual(len(self.svc.list_products()), 8)
        self.assertEqual(len(self.svc.list_customers()), 3)
        prescription = self.svc.get_prescription(result["prescription_id"])
        self.assertEqual(prescription["status"], "dispensed")
        sale = self.svc.get_sale(result["sale_id"])
        self.assertEqual(sale["balance_cents"], 0)
        po = self.svc.get_po(result["po_id"])
        self.assertEqual(po["status"], "ordered")
        self.assertEqual(self.svc.get_settings()["pharmacy_name"],
                         "Demo Pharmacy")

    def test_seed_demo_has_expired_and_expiring_batches(self):
        self.svc.seed_demo()
        batches = self.svc.list_batches()
        self.assertTrue(any(b["expiry_date"] < TODAY for b in batches))
        self.assertTrue(any(TODAY <= b["expiry_date"] <= day(90)
                            for b in batches))

    def test_seed_demo_twice_conflicts(self):
        self.svc.seed_demo()
        with self.assertRaises(ConflictError):
            self.svc.seed_demo()

    def test_seed_demo_on_nonempty_db_conflicts(self):
        self.product(stock=0)
        with self.assertRaises(ConflictError):
            self.svc.seed_demo()


if __name__ == "__main__":
    unittest.main()
