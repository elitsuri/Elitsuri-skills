"""Regression tests for the independent review findings (C1-C4,
M1-M9, m1-m8 in docs/REVIEW.md)."""
import copy
import json
from datetime import datetime, timezone

from helpers import (ConflictError, TailorTestCase, ValidationError)
from tailordesk import io_csv
from tailordesk.web import _host_is_local, render_clients


class CriticalTests(TailorTestCase):
    def custom_job(self, unit=10000, **kwargs):
        kwargs.setdefault("lines", [{"description": "Work",
                                     "quantity": 1,
                                     "unit_cents": unit}])
        return self.make_job(**kwargs)

    def test_c1_unassessed_storage_blocks_pickup(self):
        job = self.custom_job()
        self.svc.add_payment(job["id"], 10000, label="balance")
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc", "ready")
        self._now = datetime(2026, 6, 1, 9, 0,
                             tzinfo=timezone.utc)
        detail = self.svc.job_detail(job["id"])
        self.assertGreater(detail["storage_unassessed_cents"], 0)
        self.assertEqual(detail["balance_cents"],
                         detail["storage_unassessed_cents"])
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "picked-up")

    def test_c2_paying_assessed_storage_settles_it(self):
        job = self.ready_job(pay=True)
        self.svc.assess_storage_fees(job["id"], as_of="2026-02-22")
        self.assertEqual(
            self.svc.job_detail(job["id"])["balance_cents"], 600)
        self.svc.add_payment(job["id"], 600, label="storage-fee")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["balance_cents"], 0)
        self.assertEqual(detail["storage_fees_cents"], 600)
        # Recording the charge itself also settles, not doubles.
        job2 = self.ready_job(pay=True)
        result = self.svc.assess_storage_fees(
            job2["id"], as_of="2026-02-22")
        self.svc.record_payment(result["payment_id"])
        self.assertEqual(
            self.svc.job_detail(job2["id"])["balance_cents"], 0)

    def test_c2_manual_storage_overpayment_credited(self):
        job = self.ready_job()
        self.svc.add_payment(job["id"], 999999, label="storage-fee")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["balance_cents"], 1800 - 999999)
        # Later assessment must not double-charge the prepaid fee.
        result = self.svc.assess_storage_fees(
            job["id"], as_of="2026-02-22")
        self.assertEqual(result["assessed_cents"], 0)
        self.assertEqual(
            self.svc.job_detail(job["id"])["balance_cents"],
            1800 - 999999)

    def test_c3_ready_job_cannot_be_repriced_or_emptied(self):
        job = self.ready_job()
        line_id = job["line_items"][0]["id"]
        with self.assertRaises(ConflictError):
            self.svc.update_job_line(line_id, unit_cents=1)
        with self.assertRaises(ConflictError):
            self.svc.delete_job_line(line_id)
        with self.assertRaises(ConflictError):
            self.svc.update_job(job["id"], discount_cents=1800)
        with self.assertRaises(ConflictError):
            self.svc.update_job(job["id"], rush_tier="express")
        with self.assertRaises(ConflictError):
            self.svc.set_job_status(job["id"], "picked-up")
        # Notes remain editable.
        self.svc.update_job(job["id"], notes="called client")

    def test_c4_closed_claims_immutable(self):
        garment = self.make_garment()
        claim = self.svc.open_claim(garment["id"], 5000)
        self.svc.settle_claim(claim["id"], 2000,
                              record_payment=True)
        with self.assertRaises(ConflictError):
            self.svc.update_claim(claim["id"], status="settled",
                                  settled_cents=4999)
        with self.assertRaises(ConflictError):
            self.svc.update_claim(claim["id"], settled_cents=1111,
                                  description="changed")
        garment2 = self.make_garment()
        claim2 = self.svc.open_claim(garment2["id"], 5000)
        self.svc.update_claim(claim2["id"], status="rejected")
        with self.assertRaises(ConflictError):
            self.svc.update_claim(claim2["id"],
                                  description="changed")


class MajorTests(TailorTestCase):
    def test_m1_duplicate_and_cancelled_invoicing(self):
        job = self.make_job()
        self.svc.invoice_for_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.invoice_for_job(job["id"])
        job2 = self.make_job()
        self.svc.cancel_job(job2["id"])
        with self.assertRaises(ConflictError):
            self.svc.invoice_for_job(job2["id"])

    def test_m1_invoice_payment_does_not_recollect_deposit(self):
        job = self.make_job(lines=[{"description": "Work",
                                    "quantity": 1,
                                    "unit_cents": 10000}])
        self.svc.add_payment(job["id"], 5000, label="deposit")
        invoice = self.svc.invoice_for_job(job["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["paid_cents"], 10000)
        self.assertEqual(detail["balance_cents"], 0)

    def test_m2_void_after_refund_blocked(self):
        job = self.make_job(lines=[{"description": "Work",
                                    "quantity": 1,
                                    "unit_cents": 10000}])
        invoice = self.svc.invoice_for_job(job["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.add_payment(job["id"], 10000, label="refund")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "void")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["paid_cents"], 10000)
        self.assertEqual(detail["refunded_cents"], 10000)

    def test_m3_restore_keeps_invoice_and_tag_high_water(self):
        before = io_csv.backup(self.svc)
        job = self.make_job()
        invoice = self.svc.invoice_for_job(job["id"])
        self.assertEqual(invoice["number"], "INV-0001")
        self.make_garment(tag="TAG-KEEP-1")
        io_csv.restore(self.svc, before, confirm_wipe=True)
        job2 = self.make_job()
        invoice2 = self.svc.invoice_for_job(job2["id"])
        self.assertEqual(invoice2["number"], "INV-0002")
        with self.assertRaises(ConflictError):
            self.make_garment(tag="TAG-KEEP-1")

    def populated_payload(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 900, label="deposit")
        self.svc.invoice_for_job(job["id"])
        self.svc.add_measurement_profile(self.client["id"],
                                         waist_mm=800)
        item = self.svc.add_item("FAB-X", "Cloth", category="fabric",
                                 unit="metre", quantity_milli=5000)
        garment = self.make_garment()
        claim = self.svc.open_claim(garment["id"], 5000)
        self.svc.schedule_fitting(job["id"], "2026-02-05T10:00:00",
                                  "2026-02-05T10:30:00",
                                  room="Room 1")
        self.svc.schedule_fitting(job["id"], "2026-02-05T11:00:00",
                                  "2026-02-05T11:30:00",
                                  room="Room 1")
        other = self.make_client()
        return job, item, claim, other, json.loads(
            io_csv.backup(self.svc))

    def test_m4_backup_semantic_validation(self):
        job, item, claim, other, payload = self.populated_payload()

        def mutate_discount(p):
            p["tables"]["jobs"][0]["discount_cents"] = 999999

        def mutate_refund(p):
            payment = p["tables"]["payments"][0]
            payment["label"] = "refund"
            payment["amount_cents"] = 999999

        def mutate_two_live(p):
            clone = copy.deepcopy(p["tables"]["jobs"][0])
            clone["id"] = 999
            p["tables"]["jobs"].append(clone)

        def mutate_invoice_number(p):
            p["tables"]["invoices"][0]["number"] = "GARBAGE"

        def mutate_invoice_vat(p):
            line = p["tables"]["invoice_lines"][0]
            line["line_vat_cents"] = 5000
            line["line_total_cents"] += 5000
            p["tables"]["invoices"][0]["vat_cents"] = 5000
            p["tables"]["invoices"][0]["total_cents"] += 5000

        def mutate_tag(p):
            p["tables"]["garments"][0]["tag"] = "=cmd|evil tag!!"

        def mutate_fittings(p):
            fitting = p["tables"]["fittings"][1]
            fitting["starts_at"] = \
                p["tables"]["fittings"][0]["starts_at"]
            fitting["ends_at"] = "2026-02-07T10:30:00+00:00"

        def mutate_inventory(p):
            move = p["tables"]["inventory_moves"][0]
            move["kind"] = "consumption"
            move["quantity_milli"] = 5000
            move["balance_after_milli"] = 999999

        def mutate_payment_client(p):
            p["tables"]["payments"][0]["client_id"] = other["id"]

        def mutate_measurement(p):
            p["tables"]["measurement_profiles"][0]["neck_mm"] = 1

        def mutate_rejected_claim(p):
            row = p["tables"]["damage_claims"][0]
            row["status"] = "rejected"
            row["settled_cents"] = row["claimed_cents"]
            row["resolved_on"] = "2026-02-02"

        def mutate_picked_up(p):
            row = p["tables"]["jobs"][0]
            row["status"] = "picked-up"
            row["ready_on"] = ""
            row["picked_up_on"] = "2026-02-02"

        mutations = [
            mutate_discount, mutate_refund, mutate_two_live,
            mutate_invoice_number, mutate_invoice_vat, mutate_tag,
            mutate_fittings, mutate_inventory,
            mutate_payment_client, mutate_measurement,
            mutate_rejected_claim, mutate_picked_up]
        for mutate in mutations:
            with self.subTest(mutation=mutate.__name__):
                candidate = copy.deepcopy(payload)
                mutate(candidate)
                with self.assertRaises(ValidationError):
                    io_csv.restore(self.svc, json.dumps(candidate))
        # Live data survived every rejected restore.
        self.assertEqual(len(self.svc.list_jobs()), 1)

    def test_m4_settings_normalised_and_completed(self):
        self.make_job()
        payload = json.loads(io_csv.backup(self.svc))
        for row in payload["tables"]["settings"]:
            if row["key"] == "currency":
                row["value"] = "usd"
        payload["tables"]["settings"] = [
            r for r in payload["tables"]["settings"]
            if r["key"] != "vat_bps"]
        other = type(self.svc)(":memory:")
        try:
            io_csv.restore(other, json.dumps(payload))
            self.assertEqual(other.settings()["currency"], "USD")
            self.assertEqual(other.settings()["vat_bps"], "0")
            restored = json.loads(io_csv.backup(other))
            keys = {r["key"]
                    for r in restored["tables"]["settings"]}
            self.assertIn("vat_bps", keys)
        finally:
            other.close()

    def test_m5_payroll_history_does_not_reprice(self):
        tailor = self.svc.add_tailor(
            "Rate Tester", hourly_rate_cents=1000,
            piece_rate_bps=0)
        job = self.make_job()
        assignment = self.svc.assign_tailor(
            job["id"], tailor["id"], piece_cents=1000)
        self.svc.complete_assignment(assignment["id"],
                                     hours_x100=200)
        self.assertEqual(self.svc.payroll(tailor["id"])[0]
                         ["total_cents"], 3000)
        self.svc.update_tailor(tailor["id"], hourly_rate_cents=5000)
        self.assertEqual(self.svc.payroll(tailor["id"])[0]
                         ["total_cents"], 3000)
        self.svc.mark_payroll_paid(tailor["id"])
        self.svc.update_tailor(tailor["id"], hourly_rate_cents=9000)
        row = self.svc.payroll(tailor["id"])[0]
        self.assertEqual(row["hourly_cents"], 2000)
        self.assertEqual(row["total_cents"], 3000)
        with self.assertRaises(ConflictError):
            self.svc.delete_job(job["id"])

    def test_m6_mixed_currencies_never_summed(self):
        for currency in ("USD", "EUR", "JPY"):
            self.make_job(currency=currency,
                          lines=[{"description": "Work",
                                  "quantity": 1,
                                  "unit_cents": 10000}])
        balance = self.svc.client_balance(self.client["id"])
        self.assertEqual(balance["total_cents"], 10000)  # USD only
        self.assertEqual(
            balance["by_currency"]["EUR"]["total_cents"], 10000)
        self.assertEqual(
            balance["by_currency"]["JPY"]["total_cents"], 10000)
        pipeline = self.reports.pipeline()
        self.assertEqual(
            sorted(r["value_cents"] for r in pipeline),
            [10000, 10000, 10000])
        self.assertEqual(
            {r["currency"] for r in pipeline},
            {"USD", "EUR", "JPY"})
        alteration = self.reports.revenue_by_alteration()
        self.assertEqual(
            {r["currency"] for r in alteration},
            {"USD", "EUR", "JPY"})
        html = render_clients(self.svc)
        self.assertIn("EUR", html)
        self.assertIn("JPY", html)

    def test_m7_cancelled_fitting_assignment_not_resurrected(self):
        job = self.make_job()
        fitting = self.svc.schedule_fitting(
            job["id"], "2026-02-05T10:00:00", "2026-02-05T10:30:00",
            tailor_id=self.tailor["id"], room="Room 1")
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_fitting(fitting["id"],
                                    status="scheduled")
        with self.assertRaises(ConflictError):
            self.svc.complete_assignment(assignment["id"])

    def test_m7_fitting_edit_guards_and_room_whitespace(self):
        job = self.make_job()
        fitting = self.svc.schedule_fitting(
            job["id"], "2026-02-05T10:00:00", "2026-02-05T10:30:00",
            room="Room 1")
        with self.assertRaises(ValidationError):
            self.svc.update_fitting(
                fitting["id"], ends_at="2026-02-06T10:00:00")
        inactive = self.svc.add_tailor("Inactive")
        self.svc.deactivate_tailor(inactive["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_fitting(fitting["id"],
                                    tailor_id=inactive["id"])
        job2 = self.make_job()
        with self.assertRaises(ConflictError):
            self.svc.schedule_fitting(
                job2["id"], "2026-02-05T10:15:00",
                "2026-02-05T10:45:00", room="Room  1")

    def test_m8_backdated_status_dates_rejected(self):
        job = self.make_job(intake_on="2026-01-01",
                            promised_on="2026-01-10")
        self.advance(job["id"], "measured", "cutting", "sewing",
                     "qc")
        with self.assertRaises(ValidationError):
            self.svc.set_job_status(job["id"], "ready",
                                    on="2020-01-01")
        self.svc.set_job_status(job["id"], "ready",
                                on="2026-01-05")
        with self.assertRaises(ValidationError):
            self.svc.set_job_status(job["id"], "unclaimed",
                                    on="2020-01-01")
        self.svc.set_job_status(job["id"], "unclaimed",
                                on="2026-02-01")
        with self.assertRaises(ValidationError):
            self.svc.set_job_status(job["id"], "disposed",
                                    on="2020-06-01")

    def test_m9_cancelled_deposit_held_is_visible(self):
        job = self.make_job(lines=[{"description": "Work",
                                    "quantity": 1,
                                    "unit_cents": 10000}])
        self.svc.add_payment(job["id"], 5000, label="deposit")
        self.svc.cancel_job(job["id"])
        balance = self.svc.client_balance(self.client["id"])
        self.assertEqual(balance["paid_cents"], 5000)
        self.assertEqual(balance["balance_cents"], -5000)
        self.assertEqual(balance["held_on_cancelled_cents"], 5000)
        summary = self.reports.summary()
        self.assertEqual(summary["collected_cents"], 5000)
        self.assertEqual(summary["held_on_cancelled_cents"], 5000)
        revenue = self.reports.revenue_by_month()
        self.assertEqual(revenue[0]["collected_cents"], 5000)


class MinorTests(TailorTestCase):
    def test_m1_invoice_discount_multi_quantity(self):
        job = self.make_job(
            lines=[{"description": "Hems", "quantity": 3,
                    "unit_cents": 100}],
            discount_cents=100)
        invoice = self.svc.invoice_for_job(job["id"])
        self.assertEqual(invoice["total_cents"], 200)

    def test_m2_identity_not_reused_after_delete(self):
        garment = self.make_garment(tag="TD-DEL-1")
        self.svc.delete_garment(garment["id"])
        with self.assertRaises(ConflictError):
            self.make_garment(tag="TD-DEL-1")
        price = self.svc.add_price_item("DEL-CODE", "Temp",
                                        base_cents=100)
        self.svc.delete_price_item(price["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_price_item("DEL-CODE", "Again",
                                    base_cents=200)
        item = self.svc.add_item("DEL-SKU", "Temp")
        self.svc.delete_item(item["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_item("DEL-SKU", "Again")
        first = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=810)
        second = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=820)
        self.assertEqual(second["version"], 2)
        self.svc.delete_measurement_profile(second["id"])
        third = self.svc.add_measurement_profile(
            self.client["id"], waist_mm=999)
        self.assertEqual(third["version"], 3)
        self.assertEqual(first["version"], 1)

    def test_m3_deposit_percent_snapshotted(self):
        job = self.make_job(lines=[{"description": "Work",
                                    "quantity": 1,
                                    "unit_cents": 10000}])
        self.assertEqual(job["deposit_due_cents"], 5000)
        self.svc.update_settings(deposit_percent="10")
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["deposit_due_cents"], 5000)

    def test_m4_stock_signs_and_cancelled_consumption(self):
        item = self.svc.add_item("FAB-SIGN", "Cloth",
                                 category="fabric", unit="metre",
                                 quantity_milli=5000)
        with self.assertRaises(ValidationError):
            self.svc.consume_stock(item["id"], -1000)
        with self.assertRaises(ValidationError):
            self.svc.restock_item(item["id"], -1000)
        job = self.make_job()
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.consume_stock(item["id"], 1000,
                                   job_id=job["id"])
        self.assertEqual(self.svc.get_item(item["id"])
                         ["quantity_milli"], 5000)

    def test_m5_csv_oversized_field_coded_error(self):
        text = "name,email\n" + "x" * 200000 + ",a@example.com\n"
        with self.assertRaises(ValidationError):
            io_csv.import_clients(self.svc, text)

    def test_m5_csv_active_flag_roundtrip(self):
        client = self.make_client(name="Dormant")
        self.svc.deactivate_client(client["id"])
        price = self.svc.add_price_item("DORMANT", "Old",
                                        base_cents=100)
        self.svc.deactivate_price_item(price["id"])
        item = self.svc.add_item("DORMANT-SKU", "Old")
        self.svc.deactivate_item(item["id"])
        other = type(self.svc)(":memory:")
        try:
            io_csv.import_clients(
                other, io_csv.export_clients(self.svc))
            dormant = [c for c in other.list_clients(
                include_inactive=True) if c["name"] == "Dormant"]
            self.assertEqual(dormant[0]["active"], 0)
            io_csv.import_price_list(
                other, io_csv.export_price_list(self.svc))
            self.assertEqual(
                other.find_price_item("DORMANT")["active"], 0)
            io_csv.import_items(other, io_csv.export_items(self.svc))
            imported = [i for i in other.list_items(
                include_inactive=True)
                if i["sku"] == "DORMANT-SKU"]
            self.assertEqual(imported[0]["active"], 0)
        finally:
            other.close()

    def test_m5_csv_apostrophe_formula_roundtrip(self):
        self.svc.add_client("'=legit", email="legit@example.com")
        text = io_csv.export_clients(self.svc)
        other = type(self.svc)(":memory:")
        try:
            io_csv.import_clients(other, text)
            names = [c["name"] for c in other.list_clients()]
            self.assertIn("'=legit", names)
        finally:
            other.close()

    def test_m5_csv_duplicate_key_and_empty_header(self):
        text = ("name,email,phone,source,notes\n"
                f"{self.client['name']},{self.client['email']},"
                f"{self.client['phone']},referral,different\n")
        result = io_csv.import_clients(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["warnings"], [])
        with self.assertRaises(ValidationError):
            io_csv.import_clients(
                self.svc, "name,,email\nX,surprise,x@example.com\n")

    def test_m6_host_validation(self):
        for host in ("localhost", "localhost.", "localhost:8771",
                     "127.0.0.1:8771", "[::1]", "[::1]:8771"):
            self.assertTrue(_host_is_local(host), host)
        for host in ("localhost:8771@evil.com", "[::1]evil.com",
                     "localhost:abc", "evil.com", "localhost:99999",
                     "127.0.0.1.evil.com", ""):
            self.assertFalse(_host_is_local(host), host)

    def test_m7_invoice_money_caps(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [{
                "description": "Huge", "quantity": 10000,
                "unit_cents": 10 ** 12}])
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [{
                "description": "Huge", "quantity": 1,
                "unit_cents": 10 ** 12}] * 1000)

    def test_m8_overdue_refund_settle_zero_profit_month(self):
        job = self.make_job()
        self.svc.add_payment(job["id"], 1800)
        self.svc.add_payment(job["id"], 500, label="refund",
                             paid_on="", due_on="2026-01-01")
        self.assertEqual(self.svc.overdue_payments(), [])
        garment = self.make_garment()
        claim = self.svc.open_claim(garment["id"], 5000)
        with self.assertRaises(ValidationError):
            self.svc.settle_claim(claim["id"], 0,
                                  record_payment=True)
        assignment = self.svc.assign_tailor(job["id"],
                                            self.tailor["id"])
        self.svc.complete_assignment(assignment["id"],
                                     hours_x100=100)
        profit = self.reports.profit_summary(month="1999-01")
        self.assertEqual(profit["payroll_unpaid_cents"], 0)
        current = self.reports.profit_summary(month="2026-02")
        self.assertGreater(current["payroll_unpaid_cents"], 0)
