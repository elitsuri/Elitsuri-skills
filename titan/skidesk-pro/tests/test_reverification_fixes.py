"""Regression tests for the 2026-12-25 re-verification residuals
(docs/REVIEW.md): backup-restore validation must tie gift
payments to the gift ledger, invoices to their record, and
equipment/rental/job state together, plus the minor live-service
and CSV items.  Every mutation below re-hashes the backup, so the
checksum passes and only validation can reject it."""
import copy
import hashlib
import json
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from skidesk import io_csv
from skidesk.errors import ConflictError, ValidationError

NOW = "2026-12-20T09:00:00+00:00"


def rehash(backup):
    backup["checksum"] = hashlib.sha256(
        io_csv._canonical(backup["payload"])
        .encode("utf-8")).hexdigest()
    return backup


class RichBackupBase(unittest.TestCase):
    """A shop state touching every entity the mutations target."""

    def setUp(self):
        s = make_service()
        self.s = s
        self.customer = seed_customer(s)
        self.other = seed_customer(s, name="Bob Martin",
                                   email="bob@example.com")
        self.fleet = seed_fleet(s)
        self.tech, _senior = seed_staff(s)
        s.seed_service_catalog()
        # Checked-out rental, paid cash, invoiced.
        self.rental = checked_out_rental(
            s, self.customer["id"], self.fleet["skis"]["id"])
        s.record_payment("rental", self.rental["id"], 4000)
        self.rental_invoice = s.create_invoice(
            "rental", self.rental["id"])
        # Future reservation on the boots.
        self.reserved = make_rental(
            s, self.customer["id"], self.fleet["boots"]["id"],
            start=s.now() + timedelta(days=2))
        # Cancelled helmet rental (no payments, no invoice).
        cancelled = make_rental(s, self.customer["id"],
                                self.fleet["helmet"]["id"],
                                start=s.now() + timedelta(days=5))
        self.cancelled = s.cancel_rental(cancelled["id"])
        # Open fleet job on the board (equipment -> maintenance).
        self.open_job = s.create_job(
            customer_id=self.customer["id"],
            equipment_id=self.fleet["board"]["id"],
            services=[{"code": "WAX"}],
            technician_id=self.tech["id"])
        # Customer job paid partly by gift card.
        self.job = s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Customer skis",
            services=[{"code": "FULL-TUNE"}],
            technician_id=self.tech["id"])
        self.card = s.issue_gift_card(5000)
        s.redeem_gift_card(self.card["code"], "job",
                           self.job["id"], 1000)
        # Picked-up job.
        picked = s.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Customer board",
            services=[{"code": "EDGE"}],
            technician_id=self.tech["id"])
        s.record_payment("job", picked["id"], picked["total_cents"])
        for status in ("in_progress", "quality_check", "ready",
                       "picked_up"):
            picked = s.advance_job(picked["id"], status)
        self.picked_job = picked
        # Sale paid by card, half returned (refund to card).
        s.add_product("P-1", "Wax block", stock=10,
                      price_cents=5000)
        self.sale = s.create_sale(
            [{"sku": "P-1", "quantity": 2}],
            customer_id=self.customer["id"])
        s.record_payment("sale", self.sale["id"], 10000,
                         method="card")
        s.return_sale_items(self.sale["id"], [{"sku": "P-1"}])
        self.sale_invoice = s.create_invoice("sale",
                                             self.sale["id"])
        self.backup = io_csv.export_backup(s)

    def assert_rejected(self, mutate):
        backup = copy.deepcopy(self.backup)
        mutate(backup["payload"]["tables"])
        rehash(backup)
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(make_service(), backup)

    def assert_restores(self, mutate=lambda tables: None):
        backup = copy.deepcopy(self.backup)
        mutate(backup["payload"]["tables"])
        rehash(backup)
        fresh = make_service()
        result = io_csv.restore_backup(fresh, backup)
        self.assertTrue(result["restored"])
        return fresh


class GiftLedgerTieTests(RichBackupBase):
    """Major 1: gift payments must reconcile with the ledger."""

    def test_valid_backup_restores(self):
        self.assert_restores()

    def test_fake_gift_payment_without_ledger_delta_rejected(self):
        # The reviewer's money-creation case: +2000 gift payment
        # on the job, no ledger delta, balance unchanged.
        def mutate(t):
            t["payments"].append({
                "id": 900, "ref_type": "job",
                "ref_id": self.job["id"], "kind": "charge",
                "method": "gift_card", "amount_cents": 2000,
                "gift_card_code": self.card["code"], "notes": "",
                "created_at": NOW})
        self.assert_rejected(mutate)

    def test_fake_ledger_refund_without_payment_rejected(self):
        def mutate(t):
            card = t["gift_cards"][0]
            card["balance_cents"] = 5000
            t["gift_ledger"].append({
                "id": 900, "gift_card_id": card["id"],
                "delta_cents": 1000, "balance_after": 5000,
                "reason": "refund", "ref_type": "job",
                "ref_id": self.job["id"], "created_at": NOW})
        self.assert_rejected(mutate)

    def test_deleted_gift_payment_rejected(self):
        self.assert_rejected(lambda t: t.update(payments=[
            p for p in t["payments"]
            if p["method"] != "gift_card"]))

    def test_shrunk_gift_payment_rejected(self):
        def mutate(t):
            for payment in t["payments"]:
                if payment["method"] == "gift_card":
                    payment["amount_cents"] = 500
        self.assert_rejected(mutate)

    def test_orphan_gift_ledger_ref_rejected(self):
        def mutate(t):
            for entry in t["gift_ledger"]:
                if entry["reason"] == "redeem":
                    entry["ref_id"] = 999
        self.assert_rejected(mutate)

    def test_forged_gift_ledger_reason_rejected(self):
        def mutate(t):
            for entry in t["gift_ledger"]:
                if entry["reason"] == "redeem":
                    entry["reason"] = "adjust"
        self.assert_rejected(mutate)


class InvoiceTieTests(RichBackupBase):
    """Major 2: invoices must tie to their underlying record."""

    def invoice(self, tables, invoice_id=None):
        invoice_id = invoice_id or self.rental_invoice["id"]
        return next(i for i in tables["invoices"]
                    if i["id"] == invoice_id)

    def test_forged_tax_and_total_rejected(self):
        def mutate(t):
            invoice = self.invoice(t)
            invoice["tax_cents"] = 9999
            invoice["total_cents"] = 13999
        self.assert_rejected(mutate)

    def test_wrong_customer_rejected(self):
        self.assert_rejected(lambda t: self.invoice(t).update(
            customer_id=self.other["id"]))

    def test_invoice_for_cancelled_rental_rejected(self):
        def mutate(t):
            t["invoices"].append({
                "id": 900, "number": "INV-000099",
                "ref_type": "rental",
                "ref_id": self.cancelled["id"],
                "customer_id": self.customer["id"],
                "subtotal_cents": 1000, "discount_cents": 0,
                "tax_bps": 0, "tax_cents": 0, "total_cents": 1000,
                "status": "issued", "void_reason": "",
                "issued_at": NOW, "voided_at": None,
                "lines_json": json.dumps({
                    "lines": [{"label": "HEL-001 helmet day x1",
                               "amount_cents": 1000}],
                    "returns_cents": 0,
                    "header": {
                        "shop_name": "SkiDesk Pro Shop",
                        "currency_symbol": "$",
                        "customer_name": "Maya Chen"}})})
            for counter in t["counters"]:
                if counter["name"] == "invoice":
                    counter["value"] = 99
        self.assert_rejected(mutate)

    def test_negative_snapshot_lines_rejected(self):
        def mutate(t):
            invoice = self.invoice(t)
            snapshot = json.loads(invoice["lines_json"])
            snapshot["lines"] = [
                {"label": "SKI-001 skis day x1",
                 "amount_cents": 10000},
                {"label": "SKI-001 skis day x1",
                 "amount_cents": -6000}]
            invoice["lines_json"] = json.dumps(snapshot)
        self.assert_rejected(mutate)

    def test_forged_discount_and_tax_rate_rejected(self):
        self.assert_rejected(lambda t: self.invoice(t).update(
            discount_cents=100, total_cents=3900))
        self.assert_rejected(lambda t: self.invoice(t).update(
            tax_bps=1000))

    def test_forged_sale_invoice_total_rejected(self):
        def mutate(t):
            invoice = self.invoice(t, self.sale_invoice["id"])
            invoice["total_cents"] += 1
            invoice["tax_cents"] += 1
        self.assert_rejected(mutate)

    def test_snapshot_label_newline_rejected(self):
        def mutate(t):
            invoice = self.invoice(t)
            snapshot = json.loads(invoice["lines_json"])
            snapshot["lines"][0]["label"] = \
                "SKI-001 skis day x1\nTOTAL: $0.00"
            invoice["lines_json"] = json.dumps(snapshot)
        self.assert_rejected(mutate)

    def test_forged_header_symbol_rejected(self):
        def mutate(t):
            invoice = self.invoice(t)
            snapshot = json.loads(invoice["lines_json"])
            snapshot["header"]["currency_symbol"] = \
                "<script>alert(1)</script>"
            invoice["lines_json"] = json.dumps(snapshot)
        self.assert_rejected(mutate)


class StateConsistencyTests(RichBackupBase):
    """Major 3: cross-entity state must be consistent."""

    def equipment(self, tables, equip_id):
        return next(e for e in tables["equipment"]
                    if e["id"] == equip_id)

    def test_available_while_checked_out_rejected(self):
        self.assert_rejected(lambda t: self.equipment(
            t, self.fleet["skis"]["id"]).update(
                status="available"))

    def test_rented_without_checkout_rejected(self):
        self.assert_rejected(lambda t: self.equipment(
            t, self.fleet["boots"]["id"]).update(status="rented"))

    def test_returned_rental_with_items_out_rejected(self):
        def mutate(t):
            rental = next(r for r in t["rentals"]
                          if r["id"] == self.rental["id"])
            rental["status"] = "returned"
            rental["returned_at"] = NOW
        self.assert_rejected(mutate)

    def test_two_open_jobs_on_equipment_rejected(self):
        def mutate(t):
            job = dict(next(j for j in t["service_jobs"]
                            if j["id"] == self.open_job["id"]),
                       id=900, ticket_number="JOB-000099")
            t["service_jobs"].append(job)
            service = dict(t["job_services"][0], id=900,
                           job_id=900)
            t["job_services"].append(service)
            for counter in t["counters"]:
                if counter["name"] == "job":
                    counter["value"] = 99
        self.assert_rejected(mutate)

    def test_open_job_equipment_not_maintenance_rejected(self):
        self.assert_rejected(lambda t: self.equipment(
            t, self.fleet["board"]["id"]).update(
                status="available"))

    def test_overlapping_rentals_rejected(self):
        def mutate(t):
            rental = dict(next(r for r in t["rentals"]
                               if r["id"] == self.rental["id"]),
                          id=900, contract_number="RNT-000099",
                          status="reserved", checked_out_at=None)
            t["rentals"].append(rental)
            item = dict(next(i for i in t["rental_items"]
                             if i["rental_id"]
                             == self.rental["id"]),
                        id=900, rental_id=900)
            t["rental_items"].append(item)
            for counter in t["counters"]:
                if counter["name"] == "rental":
                    counter["value"] = 99
        self.assert_rejected(mutate)

    def test_picked_up_without_timestamp_rejected(self):
        def mutate(t):
            job = next(j for j in t["service_jobs"]
                       if j["id"] == self.picked_job["id"])
            job["picked_up_at"] = None
        self.assert_rejected(mutate)

    def test_forged_rental_count_rejected(self):
        self.assert_rejected(lambda t: self.equipment(
            t, self.fleet["skis"]["id"]).update(rental_count=7))


class BackupMinorTests(RichBackupBase):
    def test_huge_counter_rejected(self):
        def mutate(t):
            for counter in t["counters"]:
                if counter["name"] == "invoice":
                    counter["value"] = 10 ** 15
        self.assert_rejected(mutate)

    def test_forward_counter_still_restores(self):
        def mutate(t):
            for counter in t["counters"]:
                if counter["name"] == "invoice":
                    counter["value"] = 500
        fresh = self.assert_restores(mutate)
        invoice = fresh.create_invoice("job", self.job["id"])
        self.assertEqual(invoice["number"], "INV-000501")

    def test_refunded_cents_inconsistent_rejected(self):
        self.assert_rejected(lambda t: t["sales"][0].update(
            refunded_cents=4999))

    def test_orphan_stock_move_ref_rejected(self):
        def mutate(t):
            for move in t["stock_moves"]:
                if move["reason"] == "sale":
                    move["ref_id"] = 999
        self.assert_rejected(mutate)

    def test_negative_cash_netting_gift_money_rejected(self):
        def mutate(t):
            t["payments"].append({
                "id": 900, "ref_type": "job",
                "ref_id": self.job["id"], "kind": "charge",
                "method": "cash", "amount_cents": -1000,
                "gift_card_code": "", "notes": "refund",
                "created_at": NOW})
        self.assert_rejected(mutate)

    def test_invalid_email_rejected(self):
        self.assert_rejected(lambda t: t["customers"][0].update(
            email="not-an-email"))

    def test_sale_item_sku_mismatch_rejected(self):
        self.assert_rejected(lambda t: t["sale_items"][0].update(
            sku="OTHER-1"))

    def test_stock_move_quantity_tie_rejected(self):
        def mutate(t):
            # Restock one extra unit on the sale return and keep
            # the ledger chain/product stock consistent: only the
            # quantity tie to the sale can catch this.
            for move in t["stock_moves"]:
                if move["reason"] == "sale_return":
                    move["delta"] += 1
                    move["balance_after"] += 1
            t["products"][0]["stock"] += 1
        self.assert_rejected(mutate)


class LiveMinorFixTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)

    def test_refund_to_expired_card_falls_through_to_cash(self):
        s = self.s
        s.add_product("P-1", "x", stock=5, price_cents=5000)
        sale = s.create_sale([{"sku": "P-1"}])
        card = s.issue_gift_card(5000, expires_on="2026-12-21")
        s.redeem_gift_card(card["code"], "sale", sale["id"], 5000)
        s.clock.advance(days=3)  # card now expired
        with self.assertRaises(ConflictError):
            s.refund_to_gift_card(card["code"], "sale",
                                  sale["id"], 5000)
        self.assertEqual(
            s.get_gift_card(card["code"])["balance_cents"], 0)
        # The share falls through to cash, exactly once.
        s.refund_payment("sale", sale["id"], 5000, method="cash")
        self.assertEqual(s.get_sale(sale["id"])["paid_cents"], 0)
        with self.assertRaises(ConflictError):
            s.refund_payment("sale", sale["id"], 1, method="cash")

    def test_refund_method_must_match_tender(self):
        s = self.s
        rental = make_rental(s, self.customer["id"],
                             self.fleet["skis"]["id"])
        s.record_payment("rental", rental["id"], 4000,
                         method="card")
        with self.assertRaises(ConflictError):
            s.refund_payment("rental", rental["id"], 1000,
                             method="cash")
        s.refund_payment("rental", rental["id"], 1000,
                         method="card")
        # Deposit tender too.
        s.record_payment("rental", rental["id"], 20000,
                         kind="deposit", method="card")
        with self.assertRaises(ConflictError):
            s.refund_payment("rental", rental["id"], 20000,
                             kind="deposit", method="cash")
        s.refund_payment("rental", rental["id"], 20000,
                         kind="deposit", method="card")

    def test_sale_return_refunds_original_tender(self):
        s = self.s
        s.add_product("P-1", "x", stock=5, price_cents=5000)
        sale = s.create_sale([{"sku": "P-1", "quantity": 2}])
        s.record_payment("sale", sale["id"], 10000, method="card")
        result = s.return_sale_items(sale["id"], [{"sku": "P-1"}])
        self.assertEqual(result["refund_cents"], 5000)
        self.assertEqual(result["refund_cash_cents"], 0)
        self.assertEqual(result["refund_by_method"]["card"], 5000)
        payments = s.list_payments("sale", sale["id"])
        self.assertEqual(payments[-1]["method"], "card")
        self.assertEqual(payments[-1]["amount_cents"], -5000)

    def test_invoice_header_snapshot(self):
        s = self.s
        s.set_setting("shop_name", "Powder House")
        rental = make_rental(s, self.customer["id"],
                             self.fleet["skis"]["id"])
        invoice = s.create_invoice("rental", rental["id"])
        s.set_setting("shop_name", "Renamed Shop")
        s.set_setting("currency_symbol", "€")
        s.update_customer(self.customer["id"], name="New Name")
        text = s.invoice_text(invoice["id"])
        self.assertIn("Powder House", text)
        self.assertNotIn("Renamed Shop", text)
        self.assertIn("Customer: Maya Chen", text)
        self.assertIn("TOTAL: $40.00", text)

    def test_fully_returned_sale_cannot_be_invoiced(self):
        s = self.s
        s.add_product("P-1", "x", stock=5, price_cents=5000)
        sale = s.create_sale([{"sku": "P-1"}])
        s.return_sale_items(sale["id"], [{"sku": "P-1"}])
        with self.assertRaises(ConflictError):
            s.create_invoice("sale", sale["id"])

    def test_cancel_with_live_invoice_blocked(self):
        s = self.s
        rental = make_rental(s, self.customer["id"],
                             self.fleet["skis"]["id"])
        invoice = s.create_invoice("rental", rental["id"])
        with self.assertRaises(ConflictError):
            s.cancel_rental(rental["id"])
        s.void_invoice(invoice["id"], "entered in error")
        self.assertEqual(s.cancel_rental(rental["id"])["status"],
                         "cancelled")
        s.seed_service_catalog()
        job = s.create_job(customer_id=self.customer["id"],
                           customer_equipment="x",
                           services=[{"code": "WAX"}])
        job_invoice = s.create_invoice("job", job["id"])
        with self.assertRaises(ConflictError):
            s.cancel_job(job["id"])
        s.void_invoice(job_invoice["id"], "entered in error")
        self.assertEqual(s.cancel_job(job["id"])["status"],
                         "cancelled")


class CsvResidualTests(unittest.TestCase):
    def round_trip_names(self, names):
        s = make_service()
        for name in names:
            s.add_customer(name, waiver_signed=True)
        exported = io_csv.export_customers_csv(s)
        fresh = make_service()
        io_csv.import_customers_csv(fresh, exported)
        return exported, sorted(c["name"]
                                for c in fresh.list_customers())

    def test_bom_formula_neutralized_and_round_trips(self):
        exported, names = self.round_trip_names(["\ufeff=cmd"])
        self.assertNotIn("\n\ufeff=cmd", exported)
        self.assertEqual(names, ["\ufeff=cmd"])

    def test_apostrophe_formula_round_trip_stable(self):
        for name in ("'=cmd", "''=cmd", "'hello", "=cmd",
                     "' =cmd"):
            with self.subTest(name=name):
                _exported, names = self.round_trip_names([name])
                self.assertEqual(names, [name])
                # A second cycle must not grow apostrophes.
                _exported, names = self.round_trip_names(names)
                self.assertEqual(names, [name])


class KitchenSinkRestoreTests(unittest.TestCase):
    """A complex but legitimate state must still restore: the
    stricter validation must not reject anything the live
    service can produce."""

    def test_complex_legitimate_backup_restores(self):
        s = make_service()
        s.set_setting("tax_bps", 1000)
        s.set_setting("shop_name", "Powder House")
        customer = seed_customer(s)
        fleet = seed_fleet(s)
        tech, _senior = seed_staff(s)
        s.seed_service_catalog()
        wax, _gloves, _goggles = seed_products(s)
        # Rental: invoice, extend after partial return, late +
        # damage, gift + card payments, deposit release.
        other = seed_equipment(s, "SKI-002")
        rental = s.create_rental(
            customer["id"],
            [{"equipment_id": fleet["skis"]["id"]},
             {"equipment_id": other["id"]}],
            s.now(), s.now() + timedelta(hours=24),
            discount_cents=400, discount_reason="regular")
        s.record_payment("rental", rental["id"],
                         rental["deposit_required_cents"],
                         kind="deposit", method="card")
        card = s.issue_gift_card(10000)
        s.redeem_gift_card(card["code"], "rental", rental["id"],
                           3000)
        s.checkout_rental(rental["id"])
        invoice = s.create_invoice("rental", rental["id"])
        s.return_items(rental["id"],
                       [{"equipment_id": fleet["skis"]["id"]}])
        s.extend_rental(rental["id"],
                        s.now() + timedelta(hours=72))
        s.clock.advance(days=4)
        s.return_rental(rental["id"], condition="damaged",
                        damage_cents=1000,
                        damage_notes="core shot")
        s.release_deposit(rental["id"])
        # Lost item rental.
        lost = checked_out_rental(s, customer["id"],
                                  fleet["poles"]["id"],
                                  start=s.now())
        s.mark_equipment_lost(lost["id"], fleet["poles"]["id"])
        s.release_deposit(lost["id"])
        # Jobs: fleet job picked up, customer job cancelled with
        # parts restocked, job invoiced before a part is added.
        fleet_job = s.create_job(
            customer_id=customer["id"],
            equipment_id=fleet["board"]["id"],
            services=[{"code": "WAX"}], technician_id=tech["id"])
        s.record_payment("job", fleet_job["id"],
                         fleet_job["total_cents"], method="bank")
        for status in ("in_progress", "quality_check", "ready",
                       "picked_up"):
            s.advance_job(fleet_job["id"], status)
        cancelled_job = s.create_job(
            customer_id=customer["id"],
            customer_equipment="Customer skis",
            services=[{"code": "EDGE"}],
            parts=[{"sku": "WAX-ALL", "quantity": 2}])
        s.cancel_job(cancelled_job["id"])
        open_job = s.create_job(
            customer_id=customer["id"],
            customer_equipment="Customer board",
            services=[{"code": "FULL-TUNE"}],
            rush_fee_cents=1000, discount_bps=1000,
            discount_reason="promo")
        s.create_invoice("job", open_job["id"])
        s.add_job_part(open_job["id"], sku="GLV-M")
        # Sale with tax/discount, mixed tender, partial return,
        # invoice voided and reissued after the return.
        sale = s.create_sale(
            [{"sku": "GLV-M", "quantity": 2},
             {"sku": "WAX-ALL", "quantity": 1}],
            customer_id=customer["id"], discount_cents=500,
            discount_reason="promo")
        s.redeem_gift_card(card["code"], "sale", sale["id"], 2000)
        s.record_payment("sale", sale["id"],
                         sale["total_cents"] - 2000, method="card")
        sale_invoice = s.create_invoice("sale", sale["id"])
        s.return_sale_items(sale["id"], [{"sku": "GLV-M"}])
        s.void_invoice(sale_invoice["id"], "return after issue")
        s.create_invoice("sale", sale["id"])
        # Expired-card fall-through sale return.
        expiring = s.issue_gift_card(4000,
                                     expires_on="2026-12-25")
        sale2 = s.create_sale([{"sku": "WAX-ALL", "quantity": 2}],
                              customer_id=customer["id"])
        s.redeem_gift_card(expiring["code"], "sale", sale2["id"],
                           3000)
        s.record_payment("sale", sale2["id"],
                         sale2["total_cents"] - 3000)
        s.clock.advance(days=3)
        s.return_sale_items(sale2["id"],
                            [{"sku": "WAX-ALL", "quantity": 2}])
        # Voided card, manual stock adjustment, zero-stock
        # product adjusted up, manual maintenance.
        voided = s.issue_gift_card(2500)
        s.void_gift_card(voided["code"], "lost")
        s.adjust_stock(wax["id"], 5, reason="delivery")
        empty = s.add_product("NEW-1", "New thing", stock=0,
                              price_cents=100)
        s.adjust_stock(empty["id"], 3, reason="delivery")
        s.set_equipment_status(fleet["helmet"]["id"],
                               "maintenance")
        # Rename after invoicing: header snapshot must survive.
        s.set_setting("shop_name", "Renamed Shop")
        backup = io_csv.export_backup(s)
        fresh = make_service()
        result = io_csv.restore_backup(fresh, backup)
        self.assertTrue(result["restored"])
        text = fresh.invoice_text(invoice["id"])
        self.assertIn("Powder House", text)
        # Restored state is fully usable.
        self.assertEqual(
            fresh.get_rental(rental["id"])["status"], "returned")
        self.assertEqual(
            fresh.get_gift_card(card["code"])["balance_cents"],
            7000)


if __name__ == "__main__":
    unittest.main()
