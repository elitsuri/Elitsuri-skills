"""Regression tests for the independent adversarial review.

Each test class maps to review findings C1-C5, M1-M12 and m1-m7
(see docs/REVIEW.md and docs/FIXES.md). The repro steps from the
review are replayed against the fixed service layer.
"""
import copy
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from shoedesk import domain as d
from shoedesk import io_csv
from shoedesk.cli import main as cli_main
from shoedesk.errors import ConflictError, ValidationError
from shoedesk.reports import Reports
from shoedesk.web import make_server

from helpers import advance_to, make_job, make_service, \
    pay_in_full, seed_catalog, seed_customer, seed_inventory, \
    seed_staff


def item_spec(code="RESOLE", **overrides):
    spec = {"kind": "pair", "shoe_type": "boots",
            "brand": "Generic", "size_label": "42",
            "color": "brown", "material": "leather",
            "condition": "worn",
            "lines": [{"service_code": code}]}
    spec.update(overrides)
    return spec


class ReviewFixBase(unittest.TestCase):
    def setUp(self):
        self.svc = seed_catalog(make_service())
        self.customer = seed_customer(
            self.svc, credit_limit_cents=100000)
        self.cobbler, self.counter = seed_staff(self.svc)
        self.soles, self.polish, self.laces = \
            seed_inventory(self.svc)

    def second_customer(self, **kwargs):
        kwargs.setdefault("credit_limit_cents", 100000)
        return seed_customer(self.svc, name="Second Customer",
                             phone="555-0302",
                             email="second@example.com", **kwargs)


class C1TotalShrinkTests(ReviewFixBase):
    def test_c1_remove_line_below_collected_rejected(self):
        job = self.svc.create_job(self.customer["id"], [item_spec(
            lines=[{"service_code": "RESOLE"},
                   {"service_code": "HEEL"}])])
        self.assertEqual(job["total_cents"], 11000)
        pay_in_full(self.svc, job["id"])
        heel = [line for line in job["lines"]
                if line["service_code"] == "HEEL"][0]
        with self.assertRaises(ConflictError):
            self.svc.remove_job_line(job["id"], heel["id"])
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["total_cents"], 11000)
        self.assertEqual(detail["balance_cents"], 0)

    def test_c1_discount_below_invoiced_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        invoice = self.svc.create_invoice(job_id=job["id"])
        self.assertEqual(invoice["total_cents"], 8000)
        with self.assertRaises(ConflictError):
            self.svc.set_job_discount(job["id"],
                                      discount_cents=3000)
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 8000)

    def test_c1_rush_reduction_below_collected_rejected(self):
        job = make_job(self.svc, self.customer["id"],
                       rush_level="express")
        self.assertEqual(job["total_cents"], 12000)
        pay_in_full(self.svc, job["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_job_rush(job["id"], "standard")
        self.assertEqual(
            self.svc.job_detail(job["id"])["total_cents"], 12000)


class C2IdempotencyTests(ReviewFixBase):
    def _account_job(self, customer_id):
        job = make_job(self.svc, customer_id)
        self.svc.add_payment(8000, job_id=job["id"],
                             method="account")
        return job

    def test_c2_key_reuse_for_other_customer_rejected(self):
        self._account_job(self.customer["id"])
        other = self.second_customer()
        self._account_job(other["id"])
        settled = self.svc.add_payment(
            8000, customer_id=self.customer["id"],
            kind="account_settlement", method="cash",
            idempotency_key="K1")
        # Exact retry returns the original row.
        retry = self.svc.add_payment(
            8000, customer_id=self.customer["id"],
            kind="account_settlement", method="cash",
            idempotency_key="K1")
        self.assertEqual(retry["id"], settled["id"])
        # Same key for a different customer is an error, and
        # that customer still owes the full amount.
        with self.assertRaises(ConflictError):
            self.svc.add_payment(
                8000, customer_id=other["id"],
                kind="account_settlement", method="cash",
                idempotency_key="K1")
        self.assertEqual(
            self.svc.get_customer(other["id"])
            ["account_balance_cents"], 8000)

    def test_c2_key_reuse_with_other_tender_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(1000, job_id=job["id"], method="cash",
                             idempotency_key="K2")
        card = self.svc.issue_gift_card(5000)
        with self.assertRaises(ConflictError):
            self.svc.add_payment(
                1000, job_id=job["id"], method="gift_card",
                gift_card_code=card["code"],
                idempotency_key="K2")
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])
            ["balance_cents"], 5000)

    def test_c2_deposit_retry_returns_original(self):
        job = make_job(self.svc, self.customer["id"])
        first = self.svc.collect_deposit(
            job["id"], idempotency_key="D1")
        self.assertEqual(first["amount_cents"], 4000)
        retry = self.svc.collect_deposit(
            job["id"], idempotency_key="D1")
        self.assertEqual(retry["id"], first["id"])
        self.assertEqual(
            self.svc.job_detail(job["id"])["paid_cents"], 4000)
        with self.assertRaises(ConflictError):
            self.svc.collect_deposit(
                job["id"], method="card", idempotency_key="D1")


class C3GiftCardExpiryTests(ReviewFixBase):
    def test_c3_future_expiry_run_rejected(self):
        card = self.svc.issue_gift_card(
            5000, expires_on="2027-03-02")
        with self.assertRaises(ValidationError):
            self.svc.expire_gift_cards(as_of="2099-01-01")
        self.assertEqual(
            self.svc.gift_card_balance(card["code"])["status"],
            "active")

    def test_c3_expired_balance_stays_liability_and_payable(self):
        card = self.svc.issue_gift_card(
            5000, customer_id=self.customer["id"],
            expires_on="2026-03-10")
        self.svc.clock.advance_days(9)  # 2026-03-11
        result = self.svc.expire_gift_cards()
        self.assertEqual(result["expired"], [card["code"]])
        summary = Reports(self.svc).summary()
        self.assertEqual(summary["gift_card_liability_cents"],
                         5000)
        cancelled = self.svc.cancel_gift_card(
            card["id"], refund_unused=True)
        self.assertEqual(cancelled["balance_cents"], 0)
        self.assertEqual(cancelled["status"], "cancelled")
        payouts = self.svc.list_payouts(kind="gift_card_refund")
        self.assertEqual([p["amount_cents"] for p in payouts],
                         [5000])
        ledger = self.svc.gift_card_ledger(card["id"])
        self.assertEqual(
            sum(entry["delta_cents"] for entry in ledger), 0)
        self.assertEqual(
            Reports(self.svc).summary()
            ["gift_card_liability_cents"], 0)


class C4RefundRoutingTests(ReviewFixBase):
    def test_c4_settled_account_job_refundable_as_cash(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        self.svc.pickup_job(job["id"], allow_account=True)
        self.svc.add_payment(
            8000, customer_id=self.customer["id"],
            kind="account_settlement", method="cash")
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 0)
        refund = self.svc.add_refund(job["id"], 8000,
                                     method="cash")
        self.assertEqual(refund["amount_cents"], 8000)

    def test_c4_partial_settlement_splits_refund_routes(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(8000, job_id=job["id"],
                             method="account")
        self.svc.add_payment(
            3000, customer_id=self.customer["id"],
            kind="account_settlement", method="cash")
        self.svc.add_refund(job["id"], 3000, method="cash")
        with self.assertRaises(ConflictError):
            self.svc.add_refund(job["id"], 1, method="cash")
        self.svc.add_refund(job["id"], 5000, method="account")
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 0)

    def test_c4_gift_refund_cannot_land_on_other_customers_card(
            self):
        other = self.second_customer()
        own_card = self.svc.issue_gift_card(
            8000, customer_id=self.customer["id"])
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(8000, job_id=job["id"],
                             method="gift_card",
                             gift_card_code=own_card["code"])
        other_card = self.svc.issue_gift_card(
            100, customer_id=other["id"])
        other_job = make_job(self.svc, other["id"], code="KEY",
                             item={"kind": "key",
                                   "shoe_type": "key"})
        self.svc.add_payment(100, job_id=other_job["id"],
                             method="gift_card",
                             gift_card_code=other_card["code"])
        self.assertEqual(
            self.svc.gift_card_balance(other_card["code"])
            ["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.add_refund(
                job["id"], 8000, method="gift_card",
                gift_card_code=other_card["code"])
        self.assertEqual(
            self.svc.gift_card_balance(other_card["code"])
            ["balance_cents"], 0)
        refund = self.svc.add_refund(
            job["id"], 8000, method="gift_card",
            gift_card_code=own_card["code"])
        self.assertEqual(refund["gift_card"]["balance_cents"],
                         8000)


def backup_base():
    """A rich, internally consistent shop for tamper tests."""
    svc = seed_catalog(make_service())
    customer = seed_customer(svc, credit_limit_cents=100000)
    seed_customer(svc, name="Second Customer", phone="555-0302",
                  email="second@example.com")
    seed_staff(svc)
    seed_inventory(svc)
    job = make_job(svc, customer["id"])
    advance_to(svc, job["id"], "ready")
    svc.add_payment(8000, job_id=job["id"], method="card")
    svc.create_invoice(job_id=job["id"])
    svc.add_refund(job["id"], 1000, method="card")
    svc.issue_gift_card(5000, customer_id=customer["id"])
    svc.create_retail_sale(
        [{"sku": "POLISH-BLK", "quantity": 1}],
        customer_id=customer["id"])
    claim = svc.add_claim(job["id"], "loss", "lost pair", 2000)
    svc.set_claim_status(claim["id"], "approved",
                         approved_cents=1000)
    svc.pay_claim(claim["id"])
    svc.add_expense("rent", 95000)
    return svc


class C5BackupValidationTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(io_csv.backup(backup_base()))

    def assert_tamper_rejected(self, mutate):
        payload = copy.deepcopy(self.payload)
        mutate(payload)
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_c5_untampered_backup_restores(self):
        fresh = make_service()
        io_csv.restore(fresh, json.dumps(self.payload))
        self.assertEqual(len(fresh.list_jobs()), 1)

    def test_c5_refund_tender_and_currency_checked(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["refunds"][0].update(
                method="cash"))
        self.assert_tamper_rejected(
            lambda p: p["tables"]["refunds"][0].update(
                currency="EUR"))

    def test_c5_payment_customer_linkage_checked(self):
        def mutate(p):
            payment = [row for row in p["tables"]["payments"]
                       if row["job_id"]][0]
            payment["customer_id"] = None
        self.assert_tamper_rejected(mutate)

    def test_c5_invoice_linkage_currency_and_vat_checked(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["invoices"][0].update(
                job_id=None, customer_id=None))
        self.assert_tamper_rejected(
            lambda p: p["tables"]["invoices"][0].update(
                currency="EUR"))
        self.assert_tamper_rejected(
            lambda p: p["tables"]["invoices"][0].update(
                vat_bps=99999))

    def test_c5_gift_card_status_and_ledger_checked(self):
        for status in ("exhausted", "cancelled"):
            with self.subTest(status=status):
                self.assert_tamper_rejected(
                    lambda p, s=status:
                    p["tables"]["gift_cards"][0].update(status=s))
        self.assert_tamper_rejected(
            lambda p: p["tables"]["gift_cards"][0].update(
                initial_cents=1))
        self.assert_tamper_rejected(
            lambda p: p["tables"]["gift_card_ledger"][0].update(
                balance_after_cents=999999))

    def test_c5_claim_cap_and_paid_state_checked(self):
        def huge(p):
            p["tables"]["claims"][0].update(
                status="approved", claimed_cents=99999999,
                approved_cents=99999999, paid_cents=0,
                cap_cents=1, resolved_on="")
        self.assert_tamper_rejected(huge)

        def paid_short(p):
            p["tables"]["claims"][0].update(paid_cents=0)
        self.assert_tamper_rejected(paid_short)

    def test_c5_deposit_recomputed_and_percent_bounded(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["jobs"][0].update(
                deposit_due_cents=999999))
        self.assert_tamper_rejected(
            lambda p: p["tables"]["jobs"][0].update(
                deposit_percent=250))

    def test_c5_job_dates_and_item_state_checked(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["jobs"][0].update(
                ready_on="banana"))

        def picked_up_received(p):
            p["tables"]["jobs"][0].update(
                status="picked_up",
                picked_up_on=p["tables"]["jobs"][0]["ready_on"])
            p["tables"]["job_items"][0]["status"] = "received"
        self.assert_tamper_rejected(picked_up_received)

    def test_c5_duplicate_active_phone_rejected(self):
        def mutate(p):
            p["tables"]["customers"][1]["phone"] = \
                p["tables"]["customers"][0]["phone"]
        self.assert_tamper_rejected(mutate)

    def test_c5_account_balance_recomputed(self):
        def mutate(p):
            p["tables"]["customers"][0].update(
                account_balance_cents=50000)
        self.assert_tamper_rejected(mutate)

    def test_c5_retail_refund_rows_checked(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["retail_sales"][0].update(
                refunded_cents=950, status="returned"))

    def test_c5_stock_running_balance_checked(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["stock_moves"][0].update(
                balance_after=999999))

    def test_c5_staff_bps_range_checked(self):
        self.assert_tamper_rejected(
            lambda p: p["tables"]["staff"][0].update(
                commission_bps=999999))

    def test_c5_internal_payment_kind_on_job_rejected(self):
        def mutate(p):
            payment = [row for row in p["tables"]["payments"]
                       if row["job_id"]][0]
            payment["kind"] = "gift_card_sale"
        self.assert_tamper_rejected(mutate)

    def test_c5_settings_normalized_and_complete(self):
        payload = copy.deepcopy(self.payload)
        payload["settings"]["currency"] = "usd"
        fresh = make_service()
        io_csv.restore(fresh, json.dumps(payload))
        self.assertEqual(fresh.settings()["currency"], "USD")
        self.assert_tamper_rejected(
            lambda p: p.update(settings={}))

    def test_c5_schema_version_bool_rejected(self):
        self.assert_tamper_rejected(
            lambda p: p.update(schema_version=True))


class M1PayrollTests(ReviewFixBase):
    def _payroll_row(self):
        rows = self.svc.payroll(staff_id=self.cobbler["id"])
        return rows["staff"][0]

    def test_m1_commission_rate_snapshotted(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(8000, job_id=job["id"], method="cash",
                             staff_id=self.cobbler["id"])
        self.assertEqual(self._payroll_row()["commission_cents"],
                         400)
        self.svc.update_staff(self.cobbler["id"],
                              commission_bps=1000)
        self.assertEqual(self._payroll_row()["commission_cents"],
                         400)

    def test_m1_foreign_currency_not_mixed_into_payroll(self):
        job = make_job(self.svc, self.customer["id"],
                       currency="EUR")
        self.svc.add_payment(8000, job_id=job["id"], method="cash",
                             staff_id=self.cobbler["id"])
        assignment = self.svc.assign_staff(
            job["id"], self.cobbler["id"], stage="resole")
        self.svc.start_assignment(
            assignment["id"], at="2026-03-02T09:00:00+00:00")
        self.svc.finish_assignment(
            assignment["id"], at="2026-03-02T10:00:00+00:00")
        row = self._payroll_row()
        self.assertEqual(row["net_collected_cents"], 0)
        self.assertEqual(row["commission_cents"], 0)
        self.assertEqual(row["piece_cents"], 0)
        self.assertEqual(row["foreign_currency"], [{
            "currency": "EUR", "net_collected_cents": 8000,
            "commission_cents": 400, "piece_cents": 2000}])


class M2PickupLostItemTests(ReviewFixBase):
    def test_m2_pickup_does_not_close_job_with_lost_item(self):
        job = self.svc.create_job(
            self.customer["id"],
            [item_spec("RESOLE"), item_spec("HEEL")])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        lost = job["items"][1]
        self.svc.mark_item_lost(lost["id"])
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["status"], "ready")
        statuses = {i["id"]: i["status"]
                    for i in detail["items"]}
        self.assertEqual(statuses[job["items"][0]["id"]],
                         "picked_up")
        self.assertEqual(statuses[lost["id"]], "lost")
        claim = self.svc.add_claim(job["id"], "loss",
                                   "item lost", 3000,
                                   item_id=lost["id"])
        self.svc.set_claim_status(claim["id"], "rejected")
        detail = self.svc.pickup_job(job["id"])
        self.assertEqual(detail["status"], "picked_up")


class M3DisposalTests(ReviewFixBase):
    def test_m3_disposal_requires_unclaimed_and_spaced_warnings(
            self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        self.svc.clock.advance_days(91)
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(job["id"])
        self.svc.mark_unclaimed(job["id"])
        self.svc.record_warning(job["id"], "phone")
        self.svc.record_warning(job["id"], "sms")
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(job["id"])
        # Backdating warnings in the same sitting cannot
        # fabricate the spaced-out paper trail either.
        self.svc.record_warning(job["id"], "letter",
                                warned_on="2026-05-01")
        self.svc.record_warning(job["id"], "email",
                                warned_on="2026-05-20")
        with self.assertRaises(ConflictError):
            self.svc.dispose_unclaimed(job["id"])
        self.svc.clock.advance_days(8)
        self.svc.record_warning(job["id"], "phone")
        self.svc.clock.advance_days(8)
        detail = self.svc.dispose_unclaimed(job["id"])
        self.assertEqual(detail["status"], "disposed")


class M4AssignmentTests(ReviewFixBase):
    def test_m4_assignment_on_ready_job_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(job["id"], self.cobbler["id"])

    def test_m4_finish_requires_start_and_real_minutes(self):
        job = make_job(self.svc, self.customer["id"])
        assignment = self.svc.assign_staff(
            job["id"], self.cobbler["id"], stage="resole")
        with self.assertRaises(ConflictError):
            self.svc.finish_assignment(assignment["id"],
                                       minutes=1440)
        self.svc.start_assignment(
            assignment["id"], at="2026-03-02T09:00:00+00:00")
        with self.assertRaises(ValidationError):
            self.svc.finish_assignment(
                assignment["id"], at="2026-03-02T10:00:00+00:00",
                minutes=1440)
        with self.assertRaises(ValidationError):
            self.svc.finish_assignment(
                assignment["id"], at="2099-01-01T10:00:00+00:00")
        done = self.svc.finish_assignment(
            assignment["id"], at="2026-03-02T10:00:00+00:00")
        self.assertEqual(done["minutes"], 60)


class M5M6RetailTests(ReviewFixBase):
    def test_m5_sequential_returns_refund_exact_total_paid(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 3,
              "unit_cents": 100}], discount_cents=100)
        self.assertEqual(sale["total_cents"], 200)
        refunds = []
        for _ in range(3):
            detail = self.svc.return_retail_items(
                sale["id"],
                [{"sku": "POLISH-BLK", "quantity": 1}])
            refunds.append(detail["refund_cents"])
        self.assertEqual(sum(refunds), 200)
        self.assertEqual(detail["status"], "returned")
        self.assertEqual(detail["refunded_cents"], 200)

    def test_m6_invoiced_sale_return_blocked_until_void(self):
        sale = self.svc.create_retail_sale(
            [{"sku": "POLISH-BLK", "quantity": 2}])
        invoice = self.svc.create_invoice(
            retail_sale_id=sale["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        with self.assertRaises(ConflictError):
            self.svc.return_retail_items(
                sale["id"],
                [{"sku": "POLISH-BLK", "quantity": 2}])
        self.svc.void_invoice(invoice["id"])
        detail = self.svc.return_retail_items(
            sale["id"], [{"sku": "POLISH-BLK", "quantity": 2}])
        self.assertEqual(detail["refund_cents"], 1900)
        self.assertEqual(detail["status"], "returned")
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(retail_sale_id=sale["id"])


class M7StorageRateTests(ReviewFixBase):
    def _ready_job(self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        return job

    def test_m7_zero_rate_days_never_charged_later(self):
        self.svc.update_settings(storage_fee_cents_per_day=0)
        job = self._ready_job()
        self.svc.clock.advance_days(30)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"], 0)
        self.svc.update_settings(storage_fee_cents_per_day=100)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"], 0)
        self.svc.clock.advance_days(10)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"],
            1000)
        self.assertEqual(
            self.svc.job_detail(job["id"])["storage_fee_cents"],
            1000)

    def test_m7_rate_rise_not_retroactive(self):
        job = self._ready_job()
        self.svc.clock.advance_days(30)
        # Changing the rate first assesses 16 days at the old
        # 100/day rate, not at the new 500/day.
        self.svc.update_settings(storage_fee_cents_per_day=500)
        self.assertEqual(
            self.svc.job_detail(job["id"])["storage_fee_cents"],
            1600)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"], 0)
        self.svc.clock.advance_days(2)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"],
            1000)

    def test_m7_shorter_free_window_not_retroactive(self):
        self._ready_job()
        self.svc.clock.advance_days(10)
        self.svc.update_settings(storage_free_days=7)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"], 0)
        self.svc.clock.advance_days(3)
        self.assertEqual(
            self.svc.accrue_storage_fees()["total_fee_cents"], 300)


class M8CurrencyChangeTests(ReviewFixBase):
    def test_m8_currency_change_blocked_with_live_balance(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.add_payment(8000, job_id=job["id"],
                             method="account")
        with self.assertRaises(ConflictError):
            self.svc.update_settings(currency="EUR")
        self.assertEqual(self.svc.settings()["currency"], "USD")

    def test_m8_currency_change_allowed_before_any_money(self):
        fresh = make_service()
        fresh.update_settings(currency="EUR")
        self.assertEqual(fresh.settings()["currency"], "EUR")


class M9DeactivationTests(ReviewFixBase):
    def test_m9_balance_on_picked_up_job_blocks_deactivation(
            self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        pay_in_full(self.svc, job["id"])
        self.svc.pickup_job(job["id"])
        self.svc.add_refund(job["id"], 8000, method="cash")
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])
        self.svc.add_payment(8000, job_id=job["id"],
                             method="cash")
        deactivated = self.svc.deactivate_customer(
            self.customer["id"])
        self.assertEqual(deactivated["active"], 0)

    def test_m9_balance_on_disposed_job_blocks_deactivation(
            self):
        job = make_job(self.svc, self.customer["id"])
        advance_to(self.svc, job["id"], "ready")
        self.svc.clock.advance_days(100)
        self.svc.mark_unclaimed(job["id"])
        self.svc.record_warning(job["id"], "phone")
        self.svc.clock.advance_days(8)
        self.svc.record_warning(job["id"], "sms")
        self.svc.clock.advance_days(8)
        detail = self.svc.dispose_unclaimed(job["id"])
        self.assertGreater(detail["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])


class M10CancelMaterialsTests(ReviewFixBase):
    def test_m10_cancel_returns_consumed_materials(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.advance_job(job["id"], "assessed")
        self.svc.consume_material(job["id"], self.soles["id"], 2)
        self.assertEqual(
            self.svc.get_item(self.soles["id"])["quantity"], 8)
        self.svc.cancel_job(job["id"])
        self.assertEqual(
            self.svc.get_item(self.soles["id"])["quantity"], 10)
        reasons = [move["reason"] for move in
                   self.svc.list_stock_moves(job_id=job["id"])]
        self.assertIn("job_return", reasons)


class M11CatalogPriceAndKindTests(ReviewFixBase):
    def test_m11_coded_line_cannot_override_catalog_price(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(self.customer["id"], [item_spec(
                lines=[{"service_code": "RESOLE",
                        "unit_cents": 1}])])
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_job_line(
                job["id"], job["items"][0]["id"],
                {"service_code": "HEEL", "unit_cents": 0})
        # One-off work without a code may still be priced inline.
        line = self.svc.add_job_line(
            job["id"], job["items"][0]["id"],
            {"description": "Glue a loose strap",
             "unit_cents": 500})
        self.assertEqual(line["unit_cents"], 500)

    def test_m11_internal_payment_kinds_rejected_on_jobs(self):
        job = make_job(self.svc, self.customer["id"])
        for kind in ("gift_card_sale", "retail"):
            with self.subTest(kind=kind):
                with self.assertRaises(ValidationError):
                    self.svc.add_payment(
                        1000, job_id=job["id"], kind=kind)
        self.assertEqual(
            self.svc.job_detail(job["id"])["paid_cents"], 0)


class M12ClaimTests(ReviewFixBase):
    def test_m12_claim_on_cancelled_job_rejected(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.cancel_job(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_claim(job["id"], "loss", "never held",
                               1000)

    def test_m12_approved_zero_claim_is_terminal(self):
        job = make_job(self.svc, self.customer["id"])
        claim = self.svc.add_claim(job["id"], "delay", "late",
                                   1000)
        resolved = self.svc.set_claim_status(
            claim["id"], "approved", approved_cents=0)
        self.assertEqual(resolved["status"], "paid")
        self.assertTrue(resolved["resolved_on"])
        self.assertEqual(Reports(self.svc).summary()
                         ["open_claims"], 0)


class MinorCsvTests(ReviewFixBase):
    def test_m1_duplicate_header_rejected(self):
        text = ("name,name,phone,email,address,source,"
                "credit_limit_cents,notes,active\n"
                "First,Second,555-1111,, ,walk_in,0,,1\n")
        with self.assertRaises(ValidationError):
            io_csv.import_customers(self.svc, text)

    def test_m1_phone_duplicate_skipped(self):
        text = ("name,phone,email,address,source,"
                "credit_limit_cents,notes,active\n"
                "Other Person,5550201,other@example.com,,"
                "walk_in,0,,1\n")
        result = io_csv.import_customers(
            self.svc, text, skip_duplicates=True)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["errors"], [])

    def test_m1_expense_reimport_skips_duplicates(self):
        self.svc.add_expense("rent", 95000,
                             description="Monthly rent")
        text = io_csv.export_expenses(self.svc)
        result = io_csv.import_expenses(
            self.svc, text, skip_duplicates=True)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(len(self.svc.list_expenses()), 1)

    def test_m2_oversized_money_is_clean_validation_error(self):
        huge = "9" * 5000
        with self.assertRaises(ValidationError) as caught:
            d.parse_money(huge)
        self.assertLess(len(str(caught.exception)), 100)
        text = ("name,phone,email,address,source,"
                "credit_limit_cents,notes,active\n"
                f"Big Spender,555-9999,, ,walk_in,{huge},,1\n")
        result = io_csv.import_customers(self.svc, text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.assertNotIn(huge, result["errors"][0]["error"])

    def test_m2_cli_oversized_amount_is_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")

            def run(*argv):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli_main(["--db", db, *argv])
                return code, out.getvalue(), err.getvalue()

            run("customer-add", "--name", "Emma Wilson",
                "--phone", "555-0201")
            run("service-add", "--code", "RESOLE", "--name",
                "Full resole", "--category", "resole",
                "--price", "80.00")
            _, out, _ = run("job-create", "--customer", "1",
                            "--service", "RESOLE")
            job_id = str(json.loads(out)["id"])
            code, _, err = run("payment-add", "--job", job_id,
                               "--amount", "9" * 5000)
            self.assertEqual(code, 1)
            self.assertIn("unreasonably large", err)
            self.assertNotIn("Exceeds the limit", err)


class MinorWebTests(ReviewFixBase):
    def test_m3_head_and_options_host_validated(self):
        server = make_server(self.svc, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            def request(method, host=None):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                headers = {"Host": host} if host else {}
                conn.request(method, "/", headers=headers)
                response = conn.getresponse()
                body = response.read()
                headers_out = dict(response.getheaders())
                conn.close()
                return response.status, body, headers_out

            for method in ("HEAD", "OPTIONS"):
                with self.subTest(method=method):
                    status, _, headers = request(
                        method, host="evil.example.com")
                    self.assertEqual(status, 403)
                    self.assertEqual(
                        headers.get("X-Content-Type-Options"),
                        "nosniff")
            status, body, _ = request("HEAD")
            self.assertEqual(status, 200)
            self.assertEqual(body, b"")
            status, _, _ = request("OPTIONS")
            self.assertEqual(status, 405)
        finally:
            server.shutdown()
            server.server_close()


class MinorPipelineMoneyTests(ReviewFixBase):
    def test_m4_promised_date_locked_once_ready(self):
        job = make_job(self.svc, self.customer["id"],
                       promised_on="2026-03-03")
        self.svc.clock.advance_days(5)
        advance_to(self.svc, job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.set_job_promised(job["id"], "2026-03-20")
        self.assertEqual(
            self.svc.get_job(job["id"])["promised_on"],
            "2026-03-03")

    def test_m5_payment_and_refund_cannot_predate_intake(self):
        job = make_job(self.svc, self.customer["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, job_id=job["id"],
                                 paid_on="2020-01-01")
        self.svc.add_payment(1000, job_id=job["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_refund(job["id"], 1000,
                                refunded_on="2019-01-01")

    def test_m6_future_shift_not_in_payroll_and_soft_delete(self):
        self.svc.add_shift(self.cobbler["id"],
                           "2099-01-01T09:00:00+00:00",
                           "2099-01-01T17:00:00+00:00")
        row = self.svc.payroll(
            staff_id=self.cobbler["id"])["staff"][0]
        self.assertEqual(row["hourly_cents"], 0)
        shift = self.svc.add_shift(
            self.cobbler["id"], "2026-03-02T01:00:00+00:00",
            "2026-03-02T09:00:00+00:00")
        row = self.svc.payroll(
            staff_id=self.cobbler["id"])["staff"][0]
        self.assertEqual(row["hourly_cents"], 24000)
        self.svc.delete_shift(shift["id"])
        row = self.svc.payroll(
            staff_id=self.cobbler["id"])["staff"][0]
        self.assertEqual(row["hourly_cents"], 0)
        stored = self.svc.store.get("shifts", shift["id"])
        self.assertTrue(stored["deleted_at"])

    def test_m6_expense_delete_keeps_audit_row(self):
        expense = self.svc.add_expense("rent", 95000)
        self.svc.delete_expense(expense["id"])
        self.assertEqual(self.svc.list_expenses(), [])
        stored = self.svc.store.get("expenses", expense["id"])
        self.assertTrue(stored["deleted_at"])

    def test_m7_inactive_parties_and_customer_reactivation(self):
        job = make_job(self.svc, self.customer["id"])
        self.svc.deactivate_staff(self.cobbler["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1000, job_id=job["id"],
                                 staff_id=self.cobbler["id"])
        other = self.second_customer()
        self.svc.deactivate_customer(other["id"])
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(1000,
                                     customer_id=other["id"])
        reactivated = self.svc.update_customer(other["id"],
                                               active=True)
        self.assertEqual(reactivated["active"], 1)
        card = self.svc.issue_gift_card(1000,
                                        customer_id=other["id"])
        self.assertEqual(card["balance_cents"], 1000)


if __name__ == "__main__":
    unittest.main()
