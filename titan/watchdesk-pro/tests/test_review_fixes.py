"""Regression tests for the independent adversarial review.

One test (or more) per finding in docs/REVIEW.md: C1-C4 critical,
M1-M14 major, and the minor list. Each reproduces the reviewer's
scenario and asserts the fixed behavior.
"""
import copy
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import (advance_to, make_job, make_service, pay_in_full,
                     seed_catalog, seed_customer, seed_inventory,
                     seed_staff)
from watchdesk import (ConflictError, Reports, ValidationError,
                       WatchService)
from watchdesk import domain as d
from watchdesk.cli import main
from watchdesk.io_csv import (_checksum, escape_cell, export_backup,
                              export_csv, import_csv,
                              restore_backup, unescape_cell,
                              validate_backup)
from watchdesk.web import make_handler


def uncoded_job(svc, customer_id, amount=10000, **kwargs):
    return make_job(
        svc, customer_id,
        lines=[{"description": "Work", "unit_cents": amount}],
        **kwargs)


class CriticalTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        seed_inventory(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=100000)

    def test_c1_refund_then_settle_cannot_refund_twice(self):
        svc, cid = self.svc, self.customer["id"]
        job_a = uncoded_job(svc, cid)
        svc.add_payment(10000, job_id=job_a["id"], method="account")
        svc.add_refund(job_a["id"], 10000, method="account")
        job_b = uncoded_job(svc, cid)
        svc.add_payment(10000, job_id=job_b["id"], method="account")
        svc.settle_account(cid, 10000, method="cash")
        with self.assertRaises(ValidationError):
            svc.add_refund(job_a["id"], 10000, method="cash")
        # The settlement belongs to job B, which can refund by cash.
        svc.add_refund(job_b["id"], 10000, method="cash")
        validate_backup(export_backup(svc))

    def test_c2_duplicate_return_lines_aggregated(self):
        svc = self.svc
        sale = svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 10}],
            customer_id=self.customer["id"])
        line_id = sale["lines"][0]["id"]
        stock_before = svc.find_inventory_by_sku(
            "STRAP-20")["quantity"]
        with self.assertRaises(ValidationError):
            svc.return_retail_items(sale["id"], [
                {"line_id": line_id, "quantity": 6},
                {"sku": "STRAP-20", "quantity": 6}])
        self.assertEqual(
            svc.find_inventory_by_sku("STRAP-20")["quantity"],
            stock_before)
        result = svc.return_retail_items(sale["id"], [
            {"line_id": line_id, "quantity": 3},
            {"sku": "STRAP-20", "quantity": 3}])
        self.assertEqual(result["refund_cents"], 27000)
        self.assertEqual(result["lines"][0]["returned_quantity"], 6)
        self.assertEqual(
            svc.find_inventory_by_sku("STRAP-20")["quantity"],
            stock_before + 6)

    def test_c3_discounted_invoice_backup_round_trips(self):
        svc = self.svc
        job = make_job(svc, self.customer["id"],
                       discount_bps=3000)
        invoice = svc.create_invoice(job_id=job["id"])
        self.assertTrue(any(
            line["unit_cents"] < 0 for line in invoice["lines"]))
        payload = export_backup(svc)
        validate_backup(payload)
        fresh = make_service()
        restore_backup(fresh, copy.deepcopy(payload))
        restored = fresh.invoice_detail(invoice["id"])
        self.assertEqual(restored["total_cents"],
                         invoice["total_cents"])

    def test_c4_retail_return_after_settlement_refunds_cash(self):
        svc, cid = self.svc, self.customer["id"]
        sale = svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}], customer_id=cid,
            method="account")
        svc.settle_account(cid, 4500, method="cash")
        result = svc.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        self.assertEqual(result["refund_cents"], 4500)
        self.assertEqual(result["refund_method"], "cash")
        self.assertEqual(
            svc.get_customer(cid)["account_balance_cents"], 0)
        validate_backup(export_backup(svc))

    def test_c4_partial_settlement_return_splits(self):
        svc, cid = self.svc, self.customer["id"]
        sale = svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 2}], customer_id=cid,
            method="account")
        svc.settle_account(cid, 4500, method="cash")
        result = svc.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 2}])
        self.assertEqual(result["refund_method"], "mixed")
        self.assertEqual(
            {row["method"]: row["amount_cents"]
             for row in result["refund_split"]},
            {"cash": 4500, "account": 4500})
        self.assertEqual(
            svc.get_customer(cid)["account_balance_cents"], 0)
        validate_backup(export_backup(svc))


class MajorTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        seed_inventory(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=100000)

    def test_m1_warranty_rework_does_not_renew_warranty(self):
        svc, cid = self.svc, self.customer["id"]
        job = make_job(svc, cid)  # overhaul, 730-day warranty
        advance_to(svc, job["id"], "ready")
        pay_in_full(svc, job["id"])
        original = svc.pickup_job(job["id"])
        svc.clock.advance_days(700)
        rework = svc.create_warranty_rework(job["id"])
        self.assertLessEqual(rework["warranty_days"], 30)
        advance_to(svc, rework["id"], "ready")
        picked = svc.pickup_job(rework["id"])
        self.assertEqual(picked["warranty_until"],
                         original["warranty_until"])

    def test_m2_single_lost_item_job_can_close(self):
        svc, cid = self.svc, self.customer["id"]
        job = make_job(svc, cid, code="BATTERY")
        advance_to(svc, job["id"], "ready")
        pay_in_full(svc, job["id"])
        item_id = svc.job_detail(job["id"])["items"][0]["id"]
        svc.mark_item_lost(item_id)
        claim = svc.add_claim(job["id"], "loss", "Lost piece",
                              5000, item_id=item_id)
        svc.set_claim_status(claim["id"], "rejected")
        closed = svc.pickup_job(job["id"])
        self.assertEqual(closed["status"], "picked_up")

    def test_m2_rework_excludes_lost_piece(self):
        svc, cid = self.svc, self.customer["id"]
        items = []
        for serial in ("LOST-1", "KEPT-1"):
            items.append({
                "kind": "wristwatch", "brand": "Generic",
                "serial": serial, "condition": "worn",
                "lines": [{"service_code": "BATTERY"}]})
        job = svc.create_job(cid, items)
        advance_to(svc, job["id"], "ready")
        pay_in_full(svc, job["id"])
        detail = svc.job_detail(job["id"])
        lost = detail["items"][0]
        kept = detail["items"][1]
        svc.mark_item_lost(lost["id"])
        claim = svc.add_claim(job["id"], "loss", "Lost piece",
                              5000, item_id=lost["id"])
        svc.set_claim_status(claim["id"], "rejected")
        closed = svc.pickup_job(job["id"], item_ids=[kept["id"]])
        self.assertEqual(closed["status"], "picked_up")
        rework = svc.create_warranty_rework(job["id"])
        self.assertEqual(len(rework["items"]), 1)
        self.assertEqual(rework["items"][0]["watch_id"],
                         kept["watch_id"])

    def test_m3_storage_rise_not_retroactive(self):
        svc, cid = self.svc, self.customer["id"]
        job = make_job(svc, cid, code="BATTERY")
        advance_to(svc, job["id"], "ready")
        pay_in_full(svc, job["id"])
        svc.clock.advance_days(40)
        svc.accrue_storage_fees()
        self.assertEqual(svc.job_detail(job["id"])
                         ["storage_fee_cents"], 1000)
        svc.update_settings(storage_fee_cents_per_day="200")
        svc.clock.advance_days(1)
        svc.accrue_storage_fees()
        self.assertEqual(svc.job_detail(job["id"])
                         ["storage_fee_cents"], 1200)

    def test_m3_zero_rate_days_not_repriced_later(self):
        svc, cid = self.svc, self.customer["id"]
        svc.update_settings(storage_fee_cents_per_day="0")
        job = make_job(svc, cid, code="BATTERY")
        advance_to(svc, job["id"], "ready")
        pay_in_full(svc, job["id"])
        svc.clock.advance_days(40)
        svc.accrue_storage_fees()
        svc.update_settings(storage_fee_cents_per_day="100")
        svc.clock.advance_days(1)
        svc.accrue_storage_fees()
        self.assertEqual(svc.job_detail(job["id"])
                         ["storage_fee_cents"], 100)

    def test_m4_reports_count_gift_and_account_once(self):
        svc, cid = self.svc, self.customer["id"]
        reports = Reports(svc)
        card = svc.issue_gift_card(10000, customer_id=cid)
        job = make_job(svc, cid, code="BATTERY")
        svc.add_payment(2500, job_id=job["id"], method="gift_card",
                        gift_card_code=card["code"])
        month = reports.revenue_by_month()["by_month"][0]
        self.assertEqual(month["collected_cents"], 10000)
        profit = reports.profit_summary()["by_currency"][0]
        self.assertEqual(profit["collected_cents"], 10000)
        eod = reports.end_of_day()["by_method"]
        self.assertNotIn("gift_card",
                         {row["method"] for row in eod})
        job2 = make_job(svc, cid, code="BATTERY")
        svc.add_payment(2500, job_id=job2["id"], method="account")
        svc.settle_account(cid, 2500, method="cash")
        month = reports.revenue_by_month()["by_month"][0]
        self.assertEqual(month["collected_cents"], 12500)

    def test_m5_account_tender_shop_currency_only(self):
        svc, cid = self.svc, self.customer["id"]
        eur_job = make_job(svc, cid, code="BATTERY",
                           currency="EUR")
        with self.assertRaises(ValidationError):
            svc.add_payment(2500, job_id=eur_job["id"],
                            method="account")
        with self.assertRaises(ValidationError):
            svc.create_retail_sale(
                [{"sku": "STRAP-20", "quantity": 1}],
                customer_id=cid, method="account", currency="EUR")
        advance_to(svc, eur_job["id"], "ready")
        with self.assertRaises(ValidationError):
            svc.pickup_job(eur_job["id"], allow_account=True)
        summary = Reports(svc).summary()
        self.assertEqual(summary["account_receivable_currency"],
                         "USD")

    def test_m6_watch_frozen_under_open_job(self):
        svc, cid = self.svc, self.customer["id"]
        other = svc.add_customer("Other", phone="555-7777")
        job = make_job(svc, cid, code="BATTERY",
                       item={"insurance_value_cents": 1000})
        watch_id = job["items"][0]["watch_id"]
        with self.assertRaises(ConflictError):
            svc.update_watch(watch_id,
                             insurance_value_cents=9000000,
                             acknowledged=True)
        with self.assertRaises(ConflictError):
            svc.update_watch(watch_id, customer_id=other["id"])
        with self.assertRaises(ConflictError):
            svc.update_watch(watch_id, serial="NEW-1")
        updated = svc.update_watch(watch_id, brand="Renamed")
        self.assertEqual(updated["brand"], "Renamed")
        self.assertEqual(svc.claim_cap_cents(svc.get_job(job["id"])),
                         25000)

    def test_m7_ack_rechecked_for_registered_watch(self):
        svc, cid = self.svc, self.customer["id"]
        watch = svc.add_watch(
            customer_id=cid, kind="wristwatch", brand="Generic",
            serial="HV-1", condition="good",
            insurance_value_cents=400000)
        svc.update_settings(high_value_threshold_cents="100000")
        spec = {"watch_id": watch["id"],
                "lines": [{"service_code": "BATTERY"}]}
        with self.assertRaises(ValidationError):
            svc.create_job(cid, [spec])
        job = svc.create_job(cid, [dict(spec, acknowledged=True)])
        self.assertEqual(job["items"][0]["watch"]["acknowledged"],
                         1)
        self.assertEqual(job["items"][0]["watch"]["high_value"], 1)

    def test_m8_same_watch_twice_on_ticket_rejected(self):
        svc, cid = self.svc, self.customer["id"]
        watch = svc.add_watch(customer_id=cid, serial="DUP-1")
        spec = {"watch_id": watch["id"],
                "lines": [{"service_code": "BATTERY"}]}
        with self.assertRaises(ValidationError):
            svc.create_job(cid, [spec, dict(spec)])
        with self.assertRaises(ValidationError):
            svc.create_job(cid, [
                {"kind": "wristwatch", "serial": "same-1",
                 "lines": [{"service_code": "BATTERY"}]},
                {"kind": "wristwatch", "serial": "SAME-1",
                 "lines": [{"service_code": "BATTERY"}]}])
        with self.assertRaises(ValidationError):
            svc.create_job(cid, [
                {"kind": "wristwatch", "serial": "TAG-1",
                 "tag_code": "WD-TAGX",
                 "lines": [{"service_code": "BATTERY"}]},
                {"kind": "wristwatch", "serial": "TAG-2",
                 "tag_code": "WD-TAGX",
                 "lines": [{"service_code": "BATTERY"}]}])

    # -- M9: backup validator semantic mutations --------------------
    def _backup_base(self):
        svc = make_service()
        seed_catalog(svc)
        seed_inventory(svc)
        seed_staff(svc)
        customer = seed_customer(svc, credit_limit_cents=100000)
        svc.add_customer("Second", phone="555-8888")
        job = make_job(svc, customer["id"], code="BATTERY")
        advance_to(svc, job["id"], "ready")
        pay_in_full(svc, job["id"])
        svc.create_invoice(job_id=job["id"])
        svc.add_refund(job["id"], 500, method="cash")
        claim = svc.add_claim(job["id"], "damage", "Scratch", 5000)
        svc.set_claim_status(claim["id"], "approved",
                             approved_cents=1000)
        svc.issue_gift_card(10000, customer_id=customer["id"])
        svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}],
            customer_id=customer["id"])
        svc.add_expense("rent", 1000)
        return export_backup(svc)

    def _mutated(self, base, mutate):
        payload = copy.deepcopy(base)
        mutate(payload["tables"])
        payload["checksum"] = _checksum({
            "format": payload["format"],
            "version": payload["version"],
            "tables": payload["tables"]})
        return payload

    def test_m9_backup_validator_semantic_mutations(self):
        base = self._backup_base()
        validate_backup(copy.deepcopy(base))

        def second_invoice(t):
            invoice = dict(t["invoices"][0])
            invoice["id"] = 999
            invoice["number"] = "INV-999999"
            t["invoices"].append(invoice)
            line = dict(t["invoice_lines"][0])
            line["id"] = 999
            line["invoice_id"] = 999
            t["invoice_lines"].append(line)

        def picked_job_no_items(t):
            job = t["jobs"][0]
            job.update(status="picked_up",
                       picked_up_on=job["ready_on"],
                       subtotal_cents=0, rush_cents=0,
                       discount_cents=0, total_cents=0,
                       deposit_due_cents=0)
            t["job_items"] = []
            t["job_lines"] = []
            t["payments"] = [p for p in t["payments"]
                             if p["job_id"] != job["id"]]
            t["refunds"] = []
            t["invoices"] = []
            t["invoice_lines"] = []
            t["claims"] = []

        mutations = {
            "card refund on cash job":
                lambda t: t["refunds"][0].update(method="card"),
            "second standard invoice": second_invoice,
            "invoice customer mismatch":
                lambda t: t["invoices"][0].update(customer_id=2),
            "invoice currency mismatch":
                lambda t: t["invoices"][0].update(currency="EUR"),
            "claim approved over claimed":
                lambda t: t["claims"][0].update(
                    approved_cents=6000),
            "claim customer mismatch":
                lambda t: t["claims"][0].update(customer_id=2),
            "gift cancelled with balance":
                lambda t: t["gift_cards"][0].update(
                    status="cancelled"),
            "gift initial unrelated":
                lambda t: t["gift_cards"][0].update(
                    initial_cents=12345),
            "active not boolean":
                lambda t: t["customers"][0].update(active=999),
            "fragile not boolean":
                lambda t: t["watches"][0].update(fragile=-5),
            "commission bps huge":
                lambda t: t["staff"][0].update(
                    commission_bps=999999),
            "empty intake date":
                lambda t: t["jobs"][0].update(intake_on=""),
            "approval before intake":
                lambda t: t["jobs"][0].update(
                    estimate_approved_on="2020-01-01"),
            "fragile without ack":
                lambda t: t["watches"][0].update(
                    fragile=1, acknowledged=0),
            "retail line unit inconsistent":
                lambda t: t["retail_sale_lines"][0].update(
                    unit_cents=1),
            "bogus job currency":
                lambda t: t["jobs"][0].update(
                    currency="<script>"),
            "bogus payment currency":
                lambda t: t["payments"][0].update(currency="XXX"),
            "duplicate settings key":
                lambda t: t["settings"].append(
                    dict(t["settings"][0])),
            "duplicate counter":
                lambda t: t["counters"].append(
                    dict(t["counters"][0])),
            "negative counter":
                lambda t: t["counters"][0].update(value=-1),
            "gift sale attached to job":
                lambda t: [p.update(job_id=t["jobs"][0]["id"])
                           for p in t["payments"]
                           if p["kind"] == "gift_card_sale"],
            "zero expense bogus currency":
                lambda t: t["expenses"][0].update(
                    amount_cents=0, currency="XXX"),
            "picked job without items": picked_job_no_items,
            "huge tag number":
                lambda t: t["watches"][0].update(
                    tag_code="WD-99999999999999999999"),
        }
        for name, mutate in mutations.items():
            with self.subTest(mutation=name):
                with self.assertRaises(ValidationError):
                    validate_backup(self._mutated(base, mutate))

    def test_m10_payroll_commission_once_and_clawback(self):
        svc, cid = self.svc, self.customer["id"]
        master, _counter = seed_staff(svc)
        job = uncoded_job(svc, cid)
        svc.add_payment(10000, job_id=job["id"], method="account",
                        staff_id=master["id"])
        svc.settle_account(cid, 10000, method="cash",
                           staff_id=master["id"])
        bucket = svc.payroll(staff_id=master["id"])[0][
            "by_currency"][0]
        self.assertEqual(bucket["commission_cents"], 300)
        card = svc.issue_gift_card(10000, customer_id=cid,
                                   staff_id=master["id"])
        job2 = uncoded_job(svc, cid)
        svc.add_payment(10000, job_id=job2["id"],
                        method="gift_card",
                        gift_card_code=card["code"],
                        staff_id=master["id"])
        svc.add_refund(job2["id"], 10000, method="gift_card")
        bucket = svc.payroll(staff_id=master["id"])[0][
            "by_currency"][0]
        self.assertEqual(bucket["commission_cents"], 600)

    def test_m10_refund_clawback_attributed_to_collector(self):
        svc, cid = self.svc, self.customer["id"]
        master, _counter = seed_staff(svc)
        job = uncoded_job(svc, cid)
        svc.add_payment(10000, job_id=job["id"], method="cash",
                        staff_id=master["id"])
        svc.add_refund(job["id"], 10000, method="cash")
        bucket = svc.payroll(staff_id=master["id"])[0][
            "by_currency"][0]
        self.assertEqual(bucket["commission_cents"], 0)

    def test_m11_cli_money_uses_shop_currency_jpy(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")

            def run(*args):
                out = io.StringIO()
                with redirect_stdout(out), \
                        redirect_stderr(io.StringIO()):
                    code = main(["--db", db, *args])
                return code, out.getvalue()

            code, _ = run("settings-set", "currency=JPY")
            self.assertEqual(code, 0)
            code, out = run("customer-add", "--name", "Yen Shop",
                            "--phone", "555-0100",
                            "--credit-limit", "1200")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["credit_limit_cents"],
                             1200)

    def test_m12_foreign_and_empty_db_refused_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            foreign = os.path.join(tmp, "foreign.db")
            conn = sqlite3.connect(foreign)
            conn.execute(
                "CREATE TABLE settings(key TEXT, value TEXT)")
            conn.execute(
                "INSERT INTO settings VALUES ('other', 'app')")
            conn.commit()
            conn.close()
            with self.assertRaises(ValidationError):
                WatchService(foreign)
            conn = sqlite3.connect(foreign)
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table'")}
            rows = conn.execute(
                "SELECT key, value FROM settings").fetchall()
            conn.close()
            self.assertEqual(tables, {"settings"})
            self.assertEqual(rows, [("other", "app")])
            empty = os.path.join(tmp, "empty.db")
            open(empty, "w").close()
            with self.assertRaises(ValidationError):
                WatchService(empty)

    def test_m13_idempotency_replay_verifies_request(self):
        svc, cid = self.svc, self.customer["id"]
        job = make_job(svc, cid)  # deposit due 14000
        first = svc.collect_deposit(job["id"], 5000,
                                    idempotency_key="K1")
        again = svc.collect_deposit(job["id"], 5000,
                                    idempotency_key="K1")
        self.assertEqual(first["id"], again["id"])
        with self.assertRaises(ConflictError):
            svc.collect_deposit(job["id"], 9999,
                                idempotency_key="K1")
        card = svc.issue_gift_card(5000, customer_id=cid,
                                   idempotency_key="G1")
        with self.assertRaises(ConflictError):
            svc.issue_gift_card(99999, idempotency_key="G1")
        other_card = svc.issue_gift_card(5000, customer_id=cid)
        job2 = make_job(svc, cid, code="BATTERY")
        svc.add_payment(2500, job_id=job2["id"],
                        method="gift_card",
                        gift_card_code=card["code"],
                        idempotency_key="P1")
        with self.assertRaises(ConflictError):
            svc.add_payment(2500, job_id=job2["id"],
                            method="gift_card",
                            gift_card_code=other_card["code"],
                            idempotency_key="P1")
        job3 = uncoded_job(svc, cid)
        svc.add_payment(10000, job_id=job3["id"], method="account")
        settled = svc.settle_account(cid, 10000,
                                     idempotency_key="S1")
        replay = svc.settle_account(cid,
                                    idempotency_key="S1")
        self.assertEqual(settled["id"], replay["id"])
        with self.assertRaises(ConflictError):
            svc.settle_account(cid, 5000, idempotency_key="S1")

    def test_m14_gift_refund_currency_must_match(self):
        svc, cid = self.svc, self.customer["id"]
        usd_card = svc.issue_gift_card(10000, customer_id=cid)
        eur_card = svc.issue_gift_card(10000, customer_id=cid,
                                       currency="EUR")
        job = uncoded_job(svc, cid, amount=5000)
        svc.add_payment(5000, job_id=job["id"], method="gift_card",
                        gift_card_code=usd_card["code"])
        with self.assertRaises(ValidationError):
            svc.add_refund(job["id"], 5000, method="gift_card",
                           gift_card_code=eur_card["code"])
        self.assertEqual(svc.gift_card_balance(
            eur_card["code"])["balance_cents"], 10000)
        sale = svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}], customer_id=cid,
            method="gift_card", gift_card_code=usd_card["code"])
        with self.assertRaises(ValidationError):
            svc.return_retail_items(
                sale["id"],
                [{"line_id": sale["lines"][0]["id"],
                  "quantity": 1}],
                gift_card_code=eur_card["code"])


class MinorTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        seed_inventory(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=100000)

    def test_bare_qc_to_bench_advance_rejected(self):
        svc, cid = self.svc, self.customer["id"]
        job = make_job(svc, cid, code="BATTERY")
        advance_to(svc, job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            svc.advance_job(job["id"], "in_progress")
        detail = svc.job_detail(job["id"])
        self.assertEqual(detail["status"], "quality_check")
        self.assertEqual(detail["rework_count"], 0)
        self.assertEqual(svc.list_qc_records(job["id"]), [])

    def test_serial_case_insensitive(self):
        svc, cid = self.svc, self.customer["id"]
        watch = svc.add_watch(customer_id=cid, serial="abc-1")
        self.assertEqual(watch["serial"], "ABC-1")
        with self.assertRaises(ConflictError):
            svc.add_watch(customer_id=cid, serial="ABC-1")
        found = svc.find_watch_by_serial("aBc-1")
        self.assertEqual(found["id"], watch["id"])
        history = svc.watch_service_history(serial="abc-1")
        self.assertEqual(history["watch"]["id"], watch["id"])

    def test_csv_bom_import(self):
        text = ("\ufeffname,phone,email\n"
                "Bom Customer,555-0101,bom@example.com\n")
        result = import_csv(self.svc, "customers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"], [])

    def test_csv_active_and_status_round_trip(self):
        svc = self.svc
        inactive = svc.add_customer("Inactive", phone="555-0102")
        svc.deactivate_customer(inactive["id"])
        service = svc.add_service("OLD-SVC", "Old service")
        svc.deactivate_service(service["id"])
        staff = svc.add_staff("Old Staff")
        svc.deactivate_staff(staff["id"])
        item = svc.add_inventory_item("OLD-ITEM", "Old item")
        svc.deactivate_inventory_item(item["id"])
        watch = svc.add_watch(serial="RT-1")
        svc.store.update("watches", watch["id"],
                         {"status": "returned"})
        fresh = make_service()
        for entity in ("customers", "services", "staff",
                       "inventory", "watches"):
            result = import_csv(fresh, entity,
                                export_csv(svc, entity))
            self.assertEqual(result["errors"], [], entity)
        customers = {c["name"]: c for c in
                     fresh.list_customers(include_inactive=True)}
        self.assertEqual(customers["Inactive"]["active"], 0)
        services = {s["code"]: s for s in
                    fresh.list_services(include_inactive=True)}
        self.assertEqual(services["OLD-SVC"]["active"], 0)
        staff_rows = {s["name"]: s for s in
                      fresh.list_staff(include_inactive=True)}
        self.assertEqual(staff_rows["Old Staff"]["active"], 0)
        items = {i["sku"]: i for i in
                 fresh.list_inventory(include_inactive=True)}
        self.assertEqual(items["OLD-ITEM"]["active"], 0)
        self.assertEqual(
            fresh.find_watch_by_serial("rt-1")["status"],
            "returned")

    def test_csv_extra_fields_reported_not_discarded(self):
        text = ("name,phone\n"
                "Extra Fields,555-0103,surprise\n")
        result = import_csv(self.svc, "customers", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_formula_escaping_leading_space_and_pipe(self):
        for raw in (" =2+2", " \t=2+2", "|calc", "=2+2"):
            escaped = escape_cell(raw)
            self.assertTrue(escaped.startswith("'"), raw)
            self.assertEqual(unescape_cell(escaped), raw)

    def test_cli_job_create_deposit_is_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            svc = WatchService(db)
            seed_catalog(svc)
            customer = seed_customer(svc)
            svc.close()
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main([
                    "--db", db, "job-create",
                    "--customer", str(customer["id"]),
                    "--service", "BATTERY", "--serial", "ATOMIC-1",
                    "--deposit-percent", "0", "--deposit"])
            self.assertEqual(code, 1)
            svc = WatchService(db)
            self.assertEqual(svc.list_jobs(), [])
            self.assertEqual(svc.list_watches(), [])
            svc.close()

    def test_assignment_minutes_cannot_exceed_elapsed(self):
        svc, cid = self.svc, self.customer["id"]
        master, _counter = seed_staff(svc)
        job = make_job(svc, cid, code="BATTERY")
        assignment = svc.assign_staff(job["id"], master["id"])
        svc.start_assignment(assignment["id"])
        with self.assertRaises(ValidationError):
            svc.finish_assignment(assignment["id"], minutes=10080)

    def test_inventory_sign_and_inactive_guards(self):
        svc, cid = self.svc, self.customer["id"]
        straps = svc.find_inventory_by_sku("STRAP-20")
        with self.assertRaises(ValidationError):
            svc.adjust_stock(straps["id"], 5, reason="damage")
        svc.adjust_stock(straps["id"], -5, reason="damage")
        job = make_job(svc, cid, code="BATTERY")
        advance_to(svc, job["id"], "assessed")
        batteries = svc.find_inventory_by_sku("BAT-377")
        svc.deactivate_inventory_item(batteries["id"])
        with self.assertRaises(ConflictError):
            svc.consume_material(job["id"], batteries["id"], 1)

    def test_deactivation_after_disposal(self):
        svc, cid = self.svc, self.customer["id"]
        job = make_job(svc, cid, code="BATTERY")
        advance_to(svc, job["id"], "ready")
        svc.clock.advance_days(40)
        svc.accrue_storage_fees()
        svc.record_warning(job["id"], method="phone")
        svc.clock.advance_days(10)
        svc.record_warning(job["id"], method="letter")
        svc.clock.advance_days(140)
        disposed = svc.dispose_unclaimed(job["id"])
        self.assertGreater(disposed["balance_cents"], 0)
        customer = svc.deactivate_customer(cid)
        self.assertEqual(customer["active"], 0)

    def test_gift_refund_onto_expired_card_reactivates(self):
        svc, cid = self.svc, self.customer["id"]
        card = svc.issue_gift_card(10000, customer_id=cid,
                                   expires_on="2026-03-03")
        job = uncoded_job(svc, cid, amount=5000)
        svc.add_payment(5000, job_id=job["id"], method="gift_card",
                        gift_card_code=card["code"])
        svc.clock.advance_days(2)
        svc.expire_gift_cards()
        self.assertEqual(svc.get_gift_card(card["id"])["status"],
                         "expired")
        svc.add_refund(job["id"], 5000, method="gift_card")
        fresh = svc.get_gift_card(card["id"])
        self.assertEqual(fresh["status"], "active")
        self.assertEqual(fresh["balance_cents"], 10000)
        self.assertGreater(fresh["expires_on"],
                           svc.today().isoformat())

    def test_overflow_hygiene(self):
        svc, cid = self.svc, self.customer["id"]
        with self.assertRaises(ValidationError):
            make_job(svc, cid, lines=[{
                "description": "Huge", "quantity": 1000000,
                "unit_cents": 10 ** 12}])
        self.assertEqual(svc.list_jobs(), [])

    def test_currency_codes_restricted(self):
        with self.assertRaises(ValidationError):
            d.validate_currency("XXX")
        with self.assertRaises(ValidationError):
            self.svc.update_settings(currency="XXX")
        self.assertEqual(d.validate_currency("eur"), "EUR")

    def test_zero_total_account_retail_sale(self):
        svc, cid = self.svc, self.customer["id"]
        svc.update_settings(max_discount_bps="10000")
        sale = svc.create_retail_sale(
            [{"sku": "STRAP-20", "quantity": 1}], customer_id=cid,
            discount_bps=10000, method="account")
        self.assertEqual(sale["total_cents"], 0)
        self.assertEqual(svc.list_payments(customer_id=cid), [])
        validate_backup(export_backup(svc))
        result = svc.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        self.assertEqual(result["refund_cents"], 0)
        self.assertEqual(result["status"], "returned")
        validate_backup(export_backup(svc))

    def test_dashboard_trace_and_exact_host(self):
        handler_class = make_handler(self.svc, 8774)

        class FakeHandler(handler_class):
            def __init__(self, command, host):
                self.command = command
                self.path = "/"
                self.headers = {"Host": host}
                self.wfile = io.BytesIO()
                self._status = None

            def send_response(self, status):
                self._status = status

            def send_header(self, key, value):
                pass

            def end_headers(self):
                pass

        trace = FakeHandler("TRACE", "127.0.0.1:8774")
        trace.do_TRACE()
        self.assertEqual(trace._status, 405)
        for host in ("[::1]evil", "127.0.0.1.evil.com",
                     "localhost@evil.com", "", "localhost:99999"):
            handler = FakeHandler("GET", host)
            handler._handle()
            self.assertEqual(handler._status, 403, host)
        ok = FakeHandler("GET", "[::1]:8774")
        ok._handle()
        self.assertEqual(ok._status, 200)


if __name__ == "__main__":
    unittest.main()
