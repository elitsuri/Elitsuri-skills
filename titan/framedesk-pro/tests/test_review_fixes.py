"""Regression tests replaying the independent review findings.

Each test drives the public service API the way the reviewer's
probes did (fake clock 2026-01-05, FRAME = 12,000 cents, job with
materials = 18,646 cents, 50% deposit = 9,323 cents).
"""
import copy
import http.client
import json
import threading

from helpers import FrameTestCase
from framedesk.errors import FrameDeskError, ValidationError
from framedesk.io_csv import (backup, escape_cell, import_csv,
                              restore)
from framedesk.services import FrameService
from framedesk.web import serve


class RestoreTamperTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def rich_backup(self):
        """Job 18,646, deposit 9,323 cash, gift card 20,000 with
        5,000 redeemed, standard invoice, claim approved 10,000."""
        s = self.service
        job = self.job(items=self.items)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        card = s.issue_gift_card(20000)
        s.add_payment(5000, job_id=job["id"], method="gift_card",
                      gift_card_id=card["id"])
        s.issue_invoice(job_id=job["id"])
        claim = s.add_claim(job["id"], 10000)
        s.approve_claim(claim["id"], 10000)
        return backup(s), job, card

    def restore_fresh(self, data):
        other = FrameService(":memory:", clock=self.clock)
        try:
            return restore(other, copy.deepcopy(data)), other
        except Exception:
            other.close()
            raise

    def assertRestoreFails(self, data):
        other = FrameService(":memory:", clock=self.clock)
        try:
            with self.assertRaises(FrameDeskError):
                restore(other, copy.deepcopy(data))
        finally:
            other.close()

    def test_clean_rich_backup_restores(self):
        data, job, card = self.rich_backup()
        result, other = self.restore_fresh(data)
        try:
            self.assertEqual(result["restored"]["jobs"], 1)
            detail = other.job_detail(job["id"])
            self.assertEqual(detail["paid_cents"], 14323)
            self.assertEqual(
                other.get_gift_card(card["id"])["balance_cents"],
                15000)
        finally:
            other.close()

    def test_gift_double_spend_rejected(self):
        data, job, card = self.rich_backup()
        extra = dict(data["tables"]["payments"][-1])
        extra.update(id=999, kind="payment", amount_cents=4000,
                     method="gift_card", gift_card_id=card["id"],
                     job_id=job["id"])
        data["tables"]["payments"].append(extra)
        self.assertRestoreFails(data)

    def test_claim_cap_tamper_rejected(self):
        data, job, _ = self.rich_backup()
        data["tables"]["jobs"][0]["claim_cap_cents"] = 999999
        claim = data["tables"]["claims"][0]
        claim.update(cap_cents=999999, claimed_cents=999999,
                     approved_cents=999999)
        self.assertRestoreFails(data)

    def test_invoice_gross_tamper_rejected(self):
        data, _, _ = self.rich_backup()
        invoice = data["tables"]["invoices"][0]
        invoice["gross_cents"] += 50000
        invoice["net_cents"] += 50000
        data["tables"]["invoice_lines"][0]["line_total_cents"] \
            += 50000
        data["tables"]["invoice_lines"][0]["unit_price_cents"] \
            += 50000
        self.assertRestoreFails(data)

    def test_fake_gift_adjust_without_reason_rejected(self):
        data, _, card = self.rich_backup()
        data["tables"]["gift_cards"][0]["balance_cents"] = 65000
        data["tables"]["gift_card_ledger"].append({
            "id": 999, "gift_card_id": card["id"], "kind": "adjust",
            "delta_cents": 50000, "balance_after_cents": 65000,
            "job_id": 0, "retail_sale_id": 0, "notes": "",
            "created_at": "2026-01-05T09:00:00+00:00"})
        self.assertRestoreFails(data)

    def test_status_date_incoherence_rejected(self):
        cases = []

        def delivered_no_date(data):
            data["tables"]["jobs"][0].update(
                status="delivered", delivered_on="",
                ready_on="2026-01-05")
        cases.append(delivered_no_date)

        def ready_future(data):
            data["tables"]["jobs"][0].update(
                status="ready", ready_on="2030-01-01")
        cases.append(ready_future)

        def cancelled_with_payments(data):
            data["tables"]["jobs"][0].update(
                status="cancelled", cancelled_on="2026-01-05")
        cases.append(cancelled_with_payments)

        def expired_card_live_balance(data):
            data["tables"]["gift_cards"][0]["status"] = "expired"
        cases.append(expired_card_live_balance)

        def paid_claim_no_money(data):
            data["tables"]["claims"][0].update(
                status="paid", paid_cents=0)
        cases.append(paid_claim_no_money)

        def duplicate_phone_dashes(data):
            clone = dict(data["tables"]["customers"][0])
            clone.update(id=999, name="Clone",
                         phone=clone["phone"].replace("-", " "),
                         email="clone@example.com",
                         account_balance_cents=0,
                         account_currency="")
            data["tables"]["customers"].append(clone)
        cases.append(duplicate_phone_dashes)

        def fake_account_balance(data):
            customer = data["tables"]["customers"][0]
            customer["account_balance_cents"] = 12345
            customer["account_currency"] = "USD"
        cases.append(fake_account_balance)

        for mutate in cases:
            data, _, _ = self.rich_backup()
            mutate(data)
            with self.subTest(mutate=mutate.__name__):
                self.assertRestoreFails(data)

    def test_retired_identifiers_merge_on_restore(self):
        data, _, _ = self.rich_backup()
        for table in data["tables"]:
            if table not in ("settings", "retired_identifiers"):
                data["tables"][table] = []
        data["tables"]["retired_identifiers"] = [{
            "id": 1, "kind": "gift_card", "value": "MYCODE"}]
        _, other = self.restore_fresh(data)
        try:
            self.assertFails(other.issue_gift_card, 1000,
                             code="MYCODE")
            self.assertFails(other.issue_gift_card, 1000,
                             code="mycode")
        finally:
            other.close()

    def test_invoice_sequence_never_reused_after_tamper(self):
        data, job, _ = self.rich_backup()
        data["tables"]["invoices"] = []
        data["tables"]["invoice_lines"] = []
        for counter in data["tables"]["counters"]:
            if counter["name"] == "invoice":
                counter["value"] = 0
        data["tables"]["retired_identifiers"].append({
            "id": 999, "kind": "invoice", "value": "INV-000001"})
        _, other = self.restore_fresh(data)
        try:
            invoice = other.issue_invoice(job_id=job["id"])
            self.assertEqual(invoice["number"], "INV-000002")
        finally:
            other.close()

    def test_missing_settings_do_not_leak_from_target(self):
        data, _, _ = self.rich_backup()
        data["tables"]["settings"] = [
            row for row in data["tables"]["settings"]
            if row["key"] not in ("currency", "vat_bps",
                                  "deposit_percent")]
        other = FrameService(":memory:", clock=self.clock)
        try:
            other.update_settings(currency="EUR", vat_bps=0,
                                  deposit_percent=99)
            restore(other, copy.deepcopy(data))
            settings = other.settings()
            self.assertEqual(settings["currency"], "USD")
            self.assertEqual(settings["vat_bps"], "2000")
            self.assertEqual(settings["deposit_percent"], "50")
        finally:
            other.close()


class FutureDateTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_future_expire_gift_cards_rejected(self):
        card = self.service.issue_gift_card(10000)
        self.assertFails(self.service.expire_gift_cards,
                         as_of="2030-01-01")
        self.assertEqual(
            self.service.get_gift_card(card["id"])["balance_cents"],
            10000)

    def test_future_storage_accrual_rejected(self):
        job = self.ready_job(items=self.items)
        self.assertFails(self.service.accrue_storage, job["id"],
                         as_of="2027-01-01")
        self.assertEqual(
            self.service.job_detail(job["id"])["total_cents"],
            job["total_cents"])

    def test_future_mark_unclaimed_rejected(self):
        job = self.ready_job(items=self.items)
        self.assertFails(self.service.mark_unclaimed, job["id"],
                         as_of="2027-06-01")
        self.assertEqual(
            self.service.get_job(job["id"])["status"], "ready")

    def test_future_as_of_reads_rejected(self):
        self.assertFails(self.service.unclaimed_jobs,
                         as_of="2030-01-01")
        self.assertFails(self.service.staff_expiry_warnings,
                         as_of="2030-01-01")
        self.assertFails(
            self.service.artwork_insurance_warnings,
            as_of="2030-01-01")

    def test_future_expense_rejected(self):
        self.assertFails(self.service.add_expense, "rent",
                         "Studio rent", 1000,
                         spent_on="2030-01-01")


class PipelineGateTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def cutting_job(self):
        s = self.service
        job = self.job(items=self.items)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        s.advance_job(job["id"], "cutting")
        return job

    def test_stale_qc_pass_after_rework_blocked(self):
        s = self.service
        job = self.cutting_job()
        s.cut_materials(job["id"])
        s.advance_job(job["id"], "assembly")
        s.advance_job(job["id"], "quality_check")
        s.log_qc(job["id"], 1)
        s.advance_job(job["id"], "assembly")
        s.advance_job(job["id"], "quality_check")
        self.assertFails(s.advance_job, job["id"], "ready")
        self.assertTrue(s.qc_status(job["id"])["stale_pass"])
        s.log_qc(job["id"], 1)
        self.assertEqual(
            s.advance_job(job["id"], "ready")["status"], "ready")

    def test_cutting_cannot_be_skipped(self):
        s = self.service
        self.service.adjust_stock(
            self.items["glass"]["id"], -15, reason="damage")
        job = self.cutting_job()
        self.assertFails(s.cut_materials, job["id"])
        self.assertFails(s.advance_job, job["id"], "assembly")
        self.assertEqual(s.list_cut_records(job["id"]), [])

    def test_no_cut_kind_needs_no_cut_records(self):
        s = self.service
        job = self.job(kind="mount_only")
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        s.advance_job(job["id"], "cutting")
        self.assertEqual(
            s.advance_job(job["id"], "assembly")["status"],
            "assembly")

    def test_cut_materials_on_no_cut_kind_rejected(self):
        self.assertFails(
            self.job, kind="installation",
            site_address="1 Example Street",
            moulding_item_id=self.items["moulding"]["id"])

    def test_deposit_refund_after_cutting_blocks_assembly(self):
        s = self.service
        job = self.cutting_job()
        s.cut_materials(job["id"])
        deposits = [p for p in s.list_payments(job_id=job["id"])
                    if p["kind"] == "deposit"]
        s.refund_payment(deposits[0]["id"], 4661)
        self.assertFails(s.advance_job, job["id"], "assembly")
        # Top-up in production reopens the gate.
        top_up = s.collect_deposit(job["id"])
        self.assertEqual(top_up["amount_cents"], 4661)
        self.assertEqual(
            s.advance_job(job["id"], "assembly")["status"],
            "assembly")

    def test_hardware_after_approval_blocked(self):
        s = self.service
        job = self.job()
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        expensive = s.add_inventory_item(
            "HW-GOLD", "Gold hardware", "hardware", "piece",
            "per_piece", quantity=5, retail_price_cents=50000)
        self.assertFails(s.add_material_to_job, job["id"],
                         expensive["id"], 1)
        detail = s.job_detail(job["id"])
        self.assertEqual(detail["total_cents"], 12000)
        self.assertEqual(detail["deposit_due_cents"], 6000)
        s.advance_job(job["id"], "cutting")
        self.assertFails(s.add_material_to_job, job["id"],
                         expensive["id"], 1)

    def test_kerf_waste_frozen_into_job_plan(self):
        s = self.service
        job = self.job(items=self.items)
        self.assertEqual(job["materials_cents"], 6646)
        s.update_settings(default_waste_bps=10000,
                          default_kerf_mm=20)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        s.advance_job(job["id"], "cutting")
        records = s.cut_materials(job["id"])
        moulding = [r for r in records
                    if r["material_kind"] == "moulding"][0]
        self.assertEqual(moulding["required_mm"], 2346)
        self.assertEqual(
            s.job_detail(job["id"])["total_cents"], 18646)


class MoneyInvoiceTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_retail_return_auto_credits_invoice(self):
        s = self.service
        item = s.add_inventory_item(
            "PRINT-1", "Print", "print", "piece", "per_piece",
            quantity=3, retail_price_cents=10000)
        sale = s.create_retail_sale(
            [{"item_id": item["id"], "quantity": 1}])
        invoice = s.issue_invoice(retail_sale_id=sale["id"])
        self.assertEqual(invoice["gross_cents"], 10000)
        result = s.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["refund_cents"], 10000)
        live = [i for i in s.list_invoices()
                if i["status"] != "void"]
        self.assertEqual(sum(i["gross_cents"] for i in live), 0)
        credits = [i for i in live if i["kind"] == "credit"]
        self.assertEqual(len(credits), 1)
        self.assertEqual(credits[0]["gross_cents"], -10000)
        # The auto-credit mirrors the return and cannot be voided
        # back into divergence.
        self.assertFails(s.void_invoice, credits[0]["id"])

    def test_storage_supplementary_cannot_be_voided(self):
        s = self.service
        job = self.ready_job(items=self.items)
        s.issue_invoice(job_id=job["id"])
        self.clock.advance(days=40)
        detail = s.accrue_storage(job["id"])
        self.assertEqual(detail["accrued_cents"], 2500)
        supplementary = [i for i in s.list_invoices()
                         if i["kind"] == "supplementary"][0]
        self.assertFails(s.void_invoice, supplementary["id"])
        live = [i for i in s.list_invoices()
                if i["status"] != "void"]
        self.assertEqual(
            sum(i["gross_cents"] for i in live),
            s.job_detail(job["id"])["total_cents"])

    def test_credit_floor_at_net_paid(self):
        s = self.service
        job = self.ready_job(items=self.items)
        invoice = s.issue_invoice(job_id=job["id"])
        self.assertFails(s.credit_invoice, invoice["id"],
                         job["total_cents"])
        self.assertEqual(
            s.job_detail(job["id"])["balance_cents"], 0)
        self.assertEqual(
            self.reports.summary()["receivable_by_currency"], {})

    def test_credit_up_to_unpaid_room_allowed(self):
        s = self.service
        job = self.job(items=self.items)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"])
        invoice = s.issue_invoice(job_id=job["id"])
        credit = s.credit_invoice(invoice["id"], 9323)
        self.assertEqual(credit["gross_cents"], -9323)
        self.assertEqual(
            s.job_detail(job["id"])["balance_cents"], 0)

    def test_direct_retail_refund_blocked(self):
        s = self.service
        sale = s.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 1}])
        payment = s.list_payments()[0]
        self.assertFails(s.refund_payment, payment["id"])
        result = s.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(
            s.get_inventory_by_sku("HW-KIT")["quantity"], 50)

    def test_refund_after_delivery_is_receivable(self):
        s = self.service
        job = self.ready_job(items=self.items)
        s.deliver_job(job["id"])
        payment = [p for p in s.list_payments(job_id=job["id"])
                   if p["amount_cents"] >= 5000][0]
        s.refund_payment(payment["id"], 5000)
        summary = self.reports.summary()
        self.assertEqual(
            summary["receivable_by_currency"]["USD"], 5000)
        wip = self.reports.wip_report()["jobs"]
        self.assertTrue(any(
            row["ticket_number"] == job["ticket_number"]
            and row["balance_cents"] == 5000 for row in wip))

    def test_preapproval_deposit_uses_current_total(self):
        s = self.service
        job = self.job()
        s.add_job_line(job["id"], {
            "description": "Extra work", "quantity": 1,
            "unit_price_cents": 100000})
        deposit = s.collect_deposit(job["id"])
        self.assertEqual(deposit["amount_cents"], 56000)


class ClaimCurrencyTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_declared_currency_mismatch_excluded_from_cap(self):
        customer = self.customer()
        art = self.artwork(customer["id"], currency="EUR",
                           declared_value_cents=80000)
        job = self.job(customer, art)
        # Cap comes from the job total in USD, never from the
        # EUR declared value relabelled as USD.
        self.assertEqual(job["claim_cap_cents"], 120000)
        self.assertEqual(job["declared_currency"], "EUR")
        claim = self.service.add_claim(job["id"], 80000)
        self.assertEqual(claim["currency"], "USD")
        self.assertEqual(claim["cap_cents"], 120000)

    def test_retail_declared_currency_default_price_blocked(self):
        art = self.artwork(status="for_sale", currency="EUR",
                           declared_value_cents=80000)
        self.assertFails(self.service.create_retail_sale,
                         [{"artwork_id": art["id"]}],
                         currency="USD")
        sale = self.service.create_retail_sale(
            [{"artwork_id": art["id"], "unit_price_cents": 90000}],
            currency="USD")
        self.assertEqual(sale["total_cents"], 90000)

    def test_zero_cap_stays_frozen(self):
        s = self.service
        s.update_settings(claim_cap_multiplier=0)
        customer = self.customer()
        art = self.artwork(customer["id"],
                           declared_value_cents=0)
        job = self.job(customer, art)
        self.assertEqual(job["claim_cap_cents"], 0)
        s.update_settings(claim_cap_multiplier=100)
        claim = s.add_claim(job["id"], 1000000)
        self.assertEqual(claim["cap_cents"], 0)
        self.assertFails(s.approve_claim, claim["id"], 1)

    def test_partially_paid_claim_cannot_be_rejected(self):
        s = self.service
        job = self.job(items=self.items)
        claim = s.add_claim(job["id"], 10000)
        s.approve_claim(claim["id"], 10000)
        s.pay_claim(claim["id"], 4000)
        self.assertFails(s.investigate_claim, claim["id"])
        self.assertFails(s.reject_claim, claim["id"])
        fresh = s.get_claim(claim["id"])
        self.assertEqual(fresh["status"], "approved")
        self.assertEqual(fresh["paid_cents"], 4000)
        # And the state restores cleanly.
        other = FrameService(":memory:", clock=self.clock)
        try:
            restore(other, backup(s))
        finally:
            other.close()

    def test_investigating_clears_approved(self):
        s = self.service
        job = self.job(items=self.items)
        claim = s.add_claim(job["id"], 10000)
        s.approve_claim(claim["id"], 10000)
        investigated = s.investigate_claim(claim["id"])
        self.assertEqual(investigated["approved_cents"], 0)

    def test_shop_currency_change_blocked_with_balances(self):
        s = self.service
        customer = self.customer()
        job = self.job(customer)
        s.approve_estimate(job["id"])
        s.collect_deposit(job["id"], method="account")
        statement = s.customer_statement(customer["id"])
        self.assertEqual(statement["account_currency"], "USD")
        self.assertEqual(statement["account_balance_cents"], 6000)
        self.assertFails(s.update_settings, currency="EUR")
        settlement = s.settle_account(customer["id"], 6000)
        self.assertEqual(settlement["currency"], "USD")

    def test_shop_currency_change_on_empty_studio(self):
        fresh = FrameService(":memory:", clock=self.clock)
        try:
            settings = fresh.update_settings(currency="EUR")
            self.assertEqual(settings["currency"], "EUR")
        finally:
            fresh.close()


class PayrollTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_double_piece_blocked(self):
        s = self.service
        member = self.staff(piece_rate_bps=500)
        job = self.job()
        first = s.assign_job(job["id"], member["id"],
                             stage="cutting")
        self.assertFails(s.assign_job, job["id"], member["id"],
                         stage="cutting")
        s.start_assignment(first["id"])
        s.finish_assignment(first["id"])
        payroll = s.payroll(member["id"])
        self.assertEqual(
            payroll["by_currency"]["USD"]["piece_cents"], 600)
        # Extra work is recorded as rework with no piece pay.
        rework = s.assign_job(job["id"], member["id"],
                              stage="cutting", rework=True)
        s.start_assignment(rework["id"])
        finished = s.finish_assignment(rework["id"])
        self.assertEqual(finished["piece_cents"], 0)

    def test_commission_net_of_refunds(self):
        s = self.service
        member = self.staff(commission_bps=1000)
        job = self.job()
        payment = s.add_payment(10000, job_id=job["id"],
                                staff_id=member["id"])
        s.refund_payment(payment["id"], 10000)
        payroll = s.payroll(member["id"])
        self.assertEqual(
            payroll["by_currency"]["USD"]["commission_cents"], 0)

    def test_future_assignment_and_shift_rejected(self):
        s = self.service
        member = self.staff()
        job = self.job()
        assignment = s.assign_job(job["id"], member["id"])
        self.assertFails(
            s.start_assignment, assignment["id"],
            at="2030-01-01T09:00:00+00:00")
        s.start_assignment(assignment["id"])
        self.assertFails(
            s.finish_assignment, assignment["id"],
            at="2030-01-01T10:00:00+00:00")
        self.assertFails(
            s.add_shift, member["id"], "2030-01-02T09:00:00",
            "2030-01-02T17:00:00")
        payroll = s.payroll(member["id"])
        self.assertEqual(payroll["by_currency"], {})

    def test_finish_on_cancelled_job_pays_nothing(self):
        s = self.service
        member = self.staff(piece_rate_bps=500)
        job = self.job()
        assignment = s.assign_job(job["id"], member["id"])
        s.start_assignment(assignment["id"])
        s.cancel_job(job["id"])
        self.assertFails(s.finish_assignment, assignment["id"])
        payroll = s.payroll(member["id"])
        self.assertEqual(payroll["by_currency"], {})


class ArtworkSaleTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_for_sale_artwork_cannot_take_customer_job(self):
        customer = self.customer()
        art = self.artwork(status="for_sale")
        self.assertFails(self.job, customer, art)
        self.assertFails(
            self.job, customer, art, kind="installation",
            site_address="1 Example Street")

    def test_artwork_sold_then_owner_job_allowed(self):
        s = self.service
        customer = self.customer()
        art = self.artwork(status="for_sale",
                           declared_value_cents=50000)
        sale = s.create_retail_sale(
            [{"artwork_id": art["id"]}],
            customer_id=customer["id"])
        self.assertEqual(sale["total_cents"], 50000)
        sold = s.get_artwork(art["id"])
        self.assertEqual(sold["status"], "sold")
        self.assertEqual(sold["customer_id"], customer["id"])
        job = self.job(customer, sold)
        self.assertEqual(job["status"], "intake")
        # It cannot be sold again while the job is open.
        self.assertFails(s.create_retail_sale,
                         [{"artwork_id": art["id"]}])

    def test_sale_blocked_during_open_installation(self):
        s = self.service
        customer = self.customer()
        art = self.artwork(customer["id"], status="with_owner")
        job = self.job(customer, art, kind="installation",
                       site_address="1 Example Street")
        self.assertEqual(job["status"], "intake")
        self.assertFails(s.create_retail_sale,
                         [{"artwork_id": art["id"]}])


class MinorFixTests(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def test_gift_cancel_after_expiry_blocked(self):
        s = self.service
        card = s.issue_gift_card(10000, expires_on="2026-01-10")
        self.clock.advance(days=30)
        self.assertFails(s.cancel_gift_card, card["id"])
        self.assertEqual(
            s.get_gift_card(card["id"])["balance_cents"], 10000)
        expired = s.expire_gift_cards()
        self.assertEqual(expired["count"], 1)

    def test_phone_format_holes_closed(self):
        s = self.service
        s.add_customer("First", phone="+1 (555) 014-1000")
        self.assertFails(s.add_customer, "Second",
                         phone="0015550141000")
        self.assertFails(
            s.add_customer, "Third",
            phone="٥٥٥٠١٤١٠٠٠")

    def test_case_variant_codes_and_staff_contacts(self):
        s = self.service
        s.add_service("ABC", "One")
        self.assertFails(s.add_service, "abc", "Two")
        self.assertEqual(s.get_service_by_code("abc")["code"],
                         "ABC")
        s.add_inventory_item("SKU-1", "Thing", "hardware",
                             "piece", "per_piece", quantity=1)
        self.assertFails(
            s.add_inventory_item, "sku-1", "Other", "hardware",
            "piece", "per_piece", quantity=1)
        s.issue_gift_card(1000, code="GiftCard1")
        self.assertFails(s.issue_gift_card, 1000,
                         code="giftcard1")
        self.assertEqual(
            s.get_gift_card_by_code("GIFTCARD1")["code"],
            "GiftCard1")
        s.add_staff("One", email="one@example.com",
                    phone="555-2000")
        self.assertFails(s.add_staff, "Two",
                         email="ONE@example.com",
                         phone="555-2001")
        self.assertFails(s.add_staff, "Three",
                         email="three@example.com",
                         phone="(555) 2000")

    def test_csv_escape_exotic_whitespace(self):
        for prefix in ("\x0b", "\x0c", "\xa0", " ",
                       "﻿", "​"):
            with self.subTest(prefix=repr(prefix)):
                self.assertTrue(
                    escape_cell(prefix + "=2+2").startswith("'"))

    def test_csv_import_hardening(self):
        s = self.service
        result = import_csv(
            s, "customers",
            "﻿name,phone\nBom Customer,555-3000\n")
        self.assertEqual(result["imported"], 1)
        with self.assertRaises(ValidationError):
            import_csv(s, "customers",
                       "name,name,phone\nA,B,555-3001\n")
        with self.assertRaises(ValidationError) as caught:
            import_csv(
                s, "customers",
                "name,phone,credit_limit_cents\n"
                "A,555-3002,1_000\n")
        self.assertIn("CSV line 2", str(caught.exception))
        with self.assertRaises(ValidationError):
            import_csv(
                s, "customers",
                "name,phone,credit_limit_cents\n"
                "A,555-3002,+1000\n")
        with self.assertRaises(ValidationError) as caught:
            import_csv(s, "customers",
                       "name,phone\nDup,555-3000\n")
        self.assertIn("CSV line 2", str(caught.exception))

    def test_web_host_and_methods(self):
        server = serve(self.service, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            def request(method, host):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                conn.request(method, "/", headers={"Host": host})
                response = conn.getresponse()
                body = response.read()
                conn.close()
                return response.status, body

            for host in ("[::1]evil", "127.0.0.1:99999",
                         "127.0.0.1:abc", "127.0.0.1:8765:extra"):
                status, _ = request("GET", host)
                self.assertEqual(status, 403, host)
            status, _ = request("GET", "127.0.0.1")
            self.assertEqual(status, 200)
            for method in ("PUT", "DELETE", "PATCH", "OPTIONS",
                           "HEAD", "POST"):
                status, body = request(method, "127.0.0.1")
                self.assertEqual(status, 405, method)
                if method != "HEAD":
                    self.assertIn(b"read-only", body)
        finally:
            server.shutdown()
            server.server_close()

    def test_demo_seed_guard_covers_all_tables(self):
        s = self.service
        self.staff()
        self.assertFails(s.seed_demo, {"staff": [
            {"name": "Demo", "role": "framer"}]})
        fresh = FrameService(":memory:", clock=self.clock)
        try:
            fresh.seed_demo({"staff": [
                {"name": "Demo", "role": "framer"}]})
            self.assertFails(fresh.seed_demo, {"staff": [
                {"name": "Demo", "role": "framer"}]})
            self.assertEqual(len(fresh.list_staff()), 1)
        finally:
            fresh.close()

    def test_money_overflow_is_validation_error(self):
        s = self.service
        customer = self.customer()
        art = self.artwork(customer["id"])
        with self.assertRaises(ValidationError):
            s.create_job(customer["id"], art["id"],
                         "custom_frame", [{
                             "description": "Huge",
                             "quantity": 10 ** 7,
                             "unit_price_cents": 10 ** 12}])
        self.assertEqual(s.list_jobs(), [])
        sale_item = self.items["hardware"]
        with self.assertRaises(ValidationError):
            s.create_retail_sale([{
                "item_id": sale_item["id"], "quantity": 50,
                "unit_price_cents": 10 ** 12}])
        card = s.issue_gift_card(1000)
        with self.assertRaises(ValidationError):
            s.adjust_gift_card(card["id"], 10 ** 12, "top up")
        self.assertEqual(
            s.get_gift_card(card["id"])["balance_cents"], 1000)

    def test_backup_round_trip_complex_state(self):
        """A state touching most flows must restore cleanly."""
        s = self.service
        job = self.ready_job(items=self.items)
        invoice = s.issue_invoice(job_id=job["id"])
        s.supplementary_invoice(invoice["id"], 1000)
        s.add_payment(1000, job_id=job["id"])
        self.clock.advance(days=40)
        s.accrue_storage(job["id"])
        balance = s.job_detail(job["id"])["balance_cents"]
        s.add_payment(balance, job_id=job["id"])
        member = self.staff()
        assignment = s.assign_job(job["id"], member["id"],
                                  stage="finishing")
        s.start_assignment(assignment["id"])
        s.finish_assignment(assignment["id"])
        s.deliver_job(job["id"])
        sale = s.create_retail_sale(
            [{"item_id": self.items["hardware"]["id"],
              "quantity": 2}])
        s.issue_invoice(retail_sale_id=sale["id"])
        s.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}])
        claim = s.add_claim(job["id"], 5000)
        s.approve_claim(claim["id"], 5000)
        s.pay_claim(claim["id"], 2000)
        data = json.loads(json.dumps(backup(s)))
        other = FrameService(":memory:", clock=self.clock)
        try:
            restore(other, data)
            self.assertEqual(
                other.job_detail(job["id"])["status"],
                "delivered")
        finally:
            other.close()
