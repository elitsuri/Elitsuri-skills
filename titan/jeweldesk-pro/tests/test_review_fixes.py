"""Regression tests for the independent review (docs/REVIEW.md).

One or more tests per finding M1-M12 and minor 1-9. Each test
reproduces the reviewer's scenario and asserts the fixed
behaviour.
"""
import copy
import http.client
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import timedelta

from helpers import (advance_to_ready, advance_to_studio, make_job,
                     make_service, pay_in_full, seed_catalog,
                     seed_piece, seed_customer, seed_inventory,
                     seed_staff)
from jeweldesk import JewelService, Reports
from jeweldesk.errors import ConflictError, ValidationError
from jeweldesk.io_csv import backup, escape_cell, restore, \
    validate_backup
from jeweldesk.web import serve


class Base(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(
            self.svc, credit_limit_cents=1000000)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])


class M1DepositTests(Base):
    def test_refunded_deposit_opens_no_gate_and_recollects(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        deposit = self.svc.collect_deposit(self.job["id"])
        self.svc.refund_payment(deposit["id"])
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["deposits_cents"], 0)
        self.assertEqual(detail["paid_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "bench_work")
        again = self.svc.collect_deposit(self.job["id"])
        self.assertEqual(again["amount_cents"], 42500)
        self.svc.advance_job(self.job["id"], "bench_work")


class M2QCTests(Base):
    def setUp(self):
        super().setUp()
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")

    def test_fail_breaks_qualifying_run(self):
        self.svc.update_settings(qc_min_checks=3)
        self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.svc.log_qc(self.job["id"], 10, 95, 3)
        self.svc.log_qc(self.job["id"], 10, 95, 0)
        status = self.svc.qc_status(self.job["id"])
        self.assertEqual(status["qualifying_checks"], 1)
        self.assertFalse(status["passed"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")

    def test_reading_predating_job_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.log_qc(self.job["id"], 10, 95, 0,
                                    logged_on="2020-01-01")
        with self.assertRaises(ValidationError):
            self.svc.log_qc(self.job["id"], 10, 95, 0,
                                    logged_on="2021-06-15")

    def test_latest_check_decides(self):
        self.svc.log_qc(self.job["id"], 10, 95, 3)
        self.assertFalse(
            self.svc.qc_status(self.job["id"])["passed"])
        self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])
        # And a later failing check closes the gate again.
        self.svc.log_qc(self.job["id"], 10, 95, 0,
                        sizing_ok=False)
        self.assertFalse(
            self.svc.qc_status(self.job["id"])["passed"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")


class M3StorageFutureTests(Base):
    def test_future_accrual_and_unclaimed_rejected(self):
        advance_to_ready(self.svc, self.job["id"])
        with self.assertRaises(ValidationError):
            self.svc.accrue_storage(self.job["id"],
                                    as_of="2030-01-01")
        with self.assertRaises(ValidationError):
            self.svc.mark_unclaimed(self.job["id"],
                                    as_of="2030-01-01")
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["status"], "ready")
        self.assertEqual(detail["storage_fee_cents"], 0)
        self.assertEqual(detail["total_cents"], 85000)

    def test_advance_to_unclaimed_respects_free_period(self):
        advance_to_ready(self.svc, self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "unclaimed")


class M4GiftRefundTests(Base):
    def test_refund_to_other_currency_card_rejected(self):
        usd = self.svc.issue_gift_card(5000)
        eur = self.svc.issue_gift_card(5000, currency="EUR")
        payment = self.svc.add_payment(
            5000, job_id=self.job["id"], method="gift_card",
            gift_card_id=usd["id"])
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"],
                                    gift_card_id=eur["id"])
        self.assertEqual(
            self.svc.get_gift_card(eur["id"])["balance_cents"], 5000)
        self.svc.refund_payment(payment["id"])
        self.assertEqual(
            self.svc.get_gift_card(usd["id"])["balance_cents"], 5000)

    def test_refund_to_expired_card_rejected_live_card_ok(self):
        card = self.svc.issue_gift_card(
            5000, expires_on="2026-03-10")
        payment = self.svc.add_payment(
            5000, job_id=self.job["id"], method="gift_card",
            gift_card_id=card["id"])
        self.svc.clock.advance_days(30)  # 2026-04-01
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(payment["id"])
        live = self.svc.issue_gift_card(1000)
        self.svc.refund_payment(payment["id"],
                                gift_card_id=live["id"])
        self.assertEqual(
            self.svc.get_gift_card(live["id"])["balance_cents"],
            6000)


class M5AccountCurrencyTests(Base):
    def test_foreign_currency_job_cannot_charge_account(self):
        eur_piece = seed_piece(self.svc, self.customer["id"],
                               piece_type="necklace", currency="EUR")
        eur_job = make_job(self.svc, self.customer["id"],
                           eur_piece["id"], currency="EUR")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(85000, job_id=eur_job["id"],
                                 method="account")
        self.assertEqual(self.svc.get_customer(
            self.customer["id"])["account_balance_cents"], 0)

    def test_foreign_currency_sale_cannot_charge_account(self):
        seed_inventory(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"sku": "AU18-WIRE", "quantity": 1}],
                customer_id=self.customer["id"], currency="EUR",
                method="account")

    def test_shop_currency_change_blocked_with_balance(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        with self.assertRaises(ConflictError):
            self.svc.update_settings(currency="EUR")
        payment = self.svc.settle_account(self.customer["id"],
                                          10000)
        self.assertEqual(payment["currency"], "USD")


class M6InvoiceIntegrityTests(Base):
    def test_remove_line_and_discount_blocked_after_invoice(self):
        self.svc.add_job_line(self.job["id"],
                              {"service_code": "ENGRAVE",
                               "quantity": 1})
        line_id = self.svc.job_detail(self.job["id"])["lines"][-1][
            "id"]
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["gross_cents"], 113000)
        with self.assertRaises(ConflictError):
            self.svc.remove_job_line(self.job["id"], line_id)
        with self.assertRaises(ConflictError):
            self.svc.set_job_discount(self.job["id"],
                                      discount_cents=10000)
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["total_cents"], 113000)

    def test_storage_accrual_supplementary_reopens_invoice(self):
        advance_to_ready(self.svc, self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        self.assertEqual(invoice["status"], "paid")
        self.svc.clock.advance_days(60)
        detail = self.svc.accrue_storage(self.job["id"])
        self.assertEqual(detail["balance_cents"], 7500)
        parent = self.svc.invoice_detail(invoice["id"])
        self.assertEqual(parent["status"], "open")
        children = [c for c in parent["children"]
                    if c["status"] != "void"]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["kind"], "supplementary")
        self.assertEqual(children[0]["gross_cents"], 7500)
        self.svc.add_payment(7500, job_id=self.job["id"])
        self.assertEqual(self.svc.invoice_detail(
            invoice["id"])["status"], "paid")


class M7ClaimCapTests(Base):
    def test_cap_frozen_against_declared_and_line_changes(self):
        claim1 = self.svc.add_claim(self.job["id"], 850000)
        self.assertEqual(claim1["cap_cents"], 850000)
        self.svc.approve_claim(claim1["id"], 850000)
        self.svc.update_piece(self.piece["id"],
                              declared_value_cents=100000000)
        for _ in range(5):
            self.svc.add_job_line(self.job["id"],
                                  {"service_code": "COMMISSION",
                                   "quantity": 1})
        claim2 = self.svc.add_claim(self.job["id"], 5000000)
        self.assertEqual(claim2["cap_cents"], 850000)
        self.assertEqual(claim2["frozen_declared_cents"], 1200000)
        with self.assertRaises(ValidationError):
            self.svc.approve_claim(claim2["id"], 1)

    def test_cap_not_lowered_by_declared_drop(self):
        self.svc.update_piece(self.piece["id"],
                              declared_value_cents=100)
        claim = self.svc.add_claim(self.job["id"], 1000)
        self.assertEqual(claim["cap_cents"], 850000)
        self.assertEqual(claim["frozen_declared_cents"], 1200000)


class M8PieceSaleTests(Base):
    def test_customer_piece_cannot_go_for_sale_or_be_sold(self):
        with self.assertRaises(ConflictError):
            self.svc.update_piece(self.piece["id"],
                                  status="for_sale")
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"piece_id": self.piece["id"],
                  "unit_price_cents": 1000}])
        self.assertEqual(self.svc.get_piece(
            self.piece["id"])["status"], "in_studio")

    def test_studio_piece_with_open_job_cannot_be_sold(self):
        studio = self.svc.add_piece(status="for_sale",
                                    brand="Studio piece")
        job = make_job(self.svc, self.customer["id"], studio["id"])
        self.assertEqual(job["status"], "intake")
        with self.assertRaises(ConflictError):
            self.svc.update_piece(studio["id"], status="for_sale")
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"piece_id": studio["id"],
                  "unit_price_cents": 1000}])


class M9RestoreTests(Base):
    def setUp(self):
        super().setUp()
        self.svc.issue_invoice(job_id=self.job["id"])
        self.card = self.svc.issue_gift_card(5000)
        self.data = backup(self.svc)

    def tampered(self, mutate):
        data = copy.deepcopy(self.data)
        mutate(data["tables"])
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_tampered_totals_and_fields_rejected(self):
        cases = [
            lambda t: t["jobs"][0].update(total_cents=1),
            lambda t: t["invoices"][0].update(
                gross_cents=999999, net_cents=1, vat_cents=1),
            lambda t: t["gift_cards"][0].update(
                balance_cents=10 ** 12),
            lambda t: t["customers"][0].update(
                account_balance_cents=10 ** 9),
            lambda t: t["customers"][0].update(name=""),
            lambda t: t["jobs"][0].update(
                currency="XXX-notacurrency"),
            lambda t: t["jobs"][0].update(intake_on="not-a-date"),
            lambda t: t["jobs"][0].update(claim_cap_cents=10 ** 12),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                self.tampered(mutate)

    def test_huge_payment_and_refund_rejected(self):
        payment = self.svc.add_payment(1000, job_id=self.job["id"])
        data = backup(self.svc)
        bad = copy.deepcopy(data)
        bad["tables"]["payments"][-1]["amount_cents"] = 10 ** 9
        with self.assertRaises(ValidationError):
            validate_backup(bad)
        self.svc.refund_payment(payment["id"], 1000)
        data = backup(self.svc)
        bad = copy.deepcopy(data)
        bad["tables"]["refunds"][0]["amount_cents"] = 10 ** 9
        with self.assertRaises(ValidationError):
            validate_backup(bad)

    def test_v1_backup_restores_with_filled_snapshots(self):
        data = copy.deepcopy(self.data)
        data["schema_version"] = 1
        for table, columns in (
                ("jobs", ("supplementary_cents",
                          "claim_cap_cents",
                          "qc_started_on",
                          "declared_currency",
                          "claim_cap_basis_cents",
                          "claim_cap_multiplier",
                          "write_off_cents",
                          "frozen_qc_checks",
                          "frozen_weight_tolerance_mg",
                          "frozen_max_stone_variance",
                          "frozen_min_finish_score")),
                ("retail_sales", ("supplementary_cents",)),
                ("assignments", ("piece_cents", "rework")),
                ("invoices", ("total_delta_cents",))):
            for row in data["tables"][table]:
                for column in columns:
                    row.pop(column, None)
        other = make_service()
        restore(other, data)
        self.assertEqual(other.get_job(1)["claim_cap_cents"],
                         850000)

    def test_v1_database_migrates_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE settings "
                         "(key TEXT, value TEXT)")
            conn.execute("INSERT INTO settings VALUES "
                         "('app', 'jeweldesk-pro')")
            conn.execute("INSERT INTO settings VALUES "
                         "('schema_version', '1')")
            conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY "
                         "KEY, total_cents INTEGER, "
                         "declared_value_cents INTEGER)")
            conn.execute("INSERT INTO jobs VALUES (1, 85000, "
                         "1200000)")
            conn.execute("CREATE TABLE assignments (id INTEGER "
                         "PRIMARY KEY, job_id INTEGER, "
                         "status TEXT, piece_rate_bps INTEGER)")
            conn.execute("INSERT INTO assignments VALUES "
                         "(1, 1, 'done', 2000)")
            conn.commit()
            conn.close()
            service = JewelService(path)
            try:
                self.assertEqual(
                    service.get_job(1)["claim_cap_cents"], 850000)
                assignment = service.list_assignments()[0]
                self.assertEqual(assignment["piece_cents"], 17000)
            finally:
                service.close()


class M10PayrollTests(Base):
    def setUp(self):
        super().setUp()
        self.master, self.tech, self.counter = seed_staff(self.svc)

    def test_commission_net_of_refunds(self):
        payment = self.svc.add_payment(
            85000, job_id=self.job["id"],
            staff_id=self.master["id"])
        self.svc.refund_payment(payment["id"])
        payroll = self.svc.payroll(self.master["id"])
        self.assertEqual(payroll["by_currency"]["USD"][
            "commission_cents"], 0)

    def test_piece_once_per_stage_and_snapshotted(self):
        # Piece pay requires bench-stage work (review M5).
        advance_to_studio(self.svc, self.job["id"])

        def do_stage(rework=False):
            assignment = self.svc.assign_job(
                self.job["id"], self.master["id"], stage="casting",
                rework=rework)
            self.svc.start_assignment(assignment["id"])
            return self.svc.finish_assignment(assignment["id"])

        done = do_stage()
        self.assertEqual(done["piece_cents"], 17000)
        with self.assertRaises(ConflictError):
            do_stage()
        # Later total changes do not rewrite the snapshot.
        self.svc.add_job_line(self.job["id"],
                              {"service_code": "COMMISSION",
                               "quantity": 1})
        payroll = self.svc.payroll(self.master["id"])
        self.assertEqual(payroll["by_currency"]["USD"][
            "piece_cents"], 17000)
        # Explicit rework pays again, at the then-current total.
        do_stage(rework=True)
        payroll = self.svc.payroll(self.master["id"])
        self.assertEqual(payroll["by_currency"]["USD"][
            "piece_cents"], 17000 + 34000)


class M11RevenueTests(Base):
    def test_gift_card_not_double_counted(self):
        card = self.svc.issue_gift_card(5000)
        self.svc.add_payment(5000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"])
        revenue = Reports(self.svc).revenue()["by_currency"]["USD"]
        self.assertEqual(revenue["payments_cents"], 5000)
        self.assertEqual(revenue["net_cents"], 5000)

    def test_account_not_double_counted(self):
        self.svc.add_payment(10000, job_id=self.job["id"],
                             method="account")
        self.svc.settle_account(self.customer["id"], 10000)
        revenue = Reports(self.svc).revenue()["by_currency"]["USD"]
        self.assertEqual(revenue["payments_cents"], 10000)
        self.assertEqual(revenue["net_cents"], 10000)


class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.server = serve(self.svc, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        if host is None:
            conn.request("GET", path)
        else:
            conn.putrequest("GET", path, skip_host=True)
            conn.putheader("Host", host)
            conn.endheaders()
        response = conn.getresponse()
        body = response.read().decode()
        conn.close()
        return response.status, body

    def test_foreign_host_rejected(self):
        status, _ = self.get("/api/customers",
                             host="evil.example.com")
        self.assertEqual(status, 403)
        status, body = self.get("/api/customers")
        self.assertEqual(status, 200)
        self.assertIn("Eleanor Hart", body)

    def test_unknown_report_kwarg_is_400_not_500(self):
        status, body = self.get(
            "/api/report?name=revenue&bogus=1")
        self.assertEqual(status, 400)
        self.assertNotIn("TypeError", body)

    def test_ipv6_loopback_binds(self):
        try:
            server = serve(self.svc, host="::1", port=0)
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        try:
            self.assertEqual(server.server_address[0], "::1")
        finally:
            server.server_close()


class MinorTests(Base):
    def test_supplementary_capped_and_tied_to_total(self):
        parent = self.svc.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ValidationError):
            self.svc.supplementary_invoice(parent["id"], 850000)
        supp = self.svc.supplementary_invoice(parent["id"], 5000)
        self.assertEqual(supp["gross_cents"], 5000)
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["total_cents"], 90000)
        self.assertEqual(detail["balance_cents"], 90000)
        # Credits are capped at net invoiced (parent + supp).
        with self.assertRaises(ValidationError):
            self.svc.credit_invoice(parent["id"], 90001)
        self.svc.credit_invoice(parent["id"], 90000)
        self.assertEqual(self.svc.job_detail(
            self.job["id"])["total_cents"], 0)

    def test_invoice_and_payment_and_claim_guards(self):
        seed_inventory(self.svc)
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            customer_id=self.customer["id"])
        line_id = sale["lines"][0]["id"]
        self.svc.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        with self.assertRaises(ConflictError):
            self.svc.issue_invoice(retail_sale_id=sale["id"])
        # Cancelled job: no claims.
        self.svc.cancel_job(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_claim(self.job["id"], 1000)

    def test_disposed_job_guards(self):
        advance_to_ready(self.svc, self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        self.svc.clock.advance_days(181)
        self.svc.accrue_storage(self.job["id"])
        for _ in range(3):
            self.svc.record_warning(self.job["id"])
        # Same-day warnings cannot be followed by disposal.
        with self.assertRaises(ConflictError):
            self.svc.dispose_job(self.job["id"])
        self.svc.clock.advance_days(30)
        detail = self.svc.dispose_job(
            self.job["id"], write_off_balance=True,
            write_off_reason="storage fees uncollectable")
        self.assertEqual(detail["status"], "disposed")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(100, job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_claim(self.job["id"], 1000)

    def test_seed_demo_idempotent(self):
        path = os.path.join(os.path.dirname(
            os.path.abspath(__file__)), "..", "examples",
            "demo-data.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        svc = make_service()
        first = svc.seed_demo(copy.deepcopy(data))
        self.assertEqual(first["customers"], 4)
        second = svc.seed_demo(copy.deepcopy(data))
        self.assertTrue(second["already_seeded"])
        self.assertEqual(len(svc.list_customers()), 4)
        self.assertEqual(len(svc.list_jobs()), 3)

    def test_foreign_db_without_marker_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "foreign.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE settings "
                         "(key TEXT, value TEXT)")
            conn.execute("INSERT INTO settings VALUES "
                         "('theme', 'dark')")
            conn.commit()
            conn.close()
            with self.assertRaises(ValidationError):
                JewelService(path)

    def test_csv_escape_leading_space_and_pipe(self):
        self.assertEqual(escape_cell(" =2+2"), "' =2+2")
        self.assertEqual(escape_cell("|calc"), "'|calc")
        self.assertEqual(escape_cell("plain"), "plain")

    def test_phone_format_and_marks_uniqueness(self):
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other Person", phone="5550141")
        piece = seed_piece(self.svc, self.customer["id"],
                           piece_type="necklace",
                           identifying_marks="No. 1234-A")
        self.assertTrue(piece["id"])
        with self.assertRaises(ConflictError):
            seed_piece(self.svc, self.customer["id"],
                       piece_type="bracelet",
                       identifying_marks="no1234a")

    def test_idempotency_fingerprints_cover_all_fields(self):
        card = self.svc.issue_gift_card(
            5000, method="cash", idempotency_key="gc-x")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(
                5000, method="card", idempotency_key="gc-x")
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card(
                5000, expires_on="2027-01-01",
                idempotency_key="gc-x")
        seed_inventory(self.svc)
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}], method="gift_card",
            gift_card_id=card["id"], idempotency_key="sale-x")
        other = self.svc.issue_gift_card(5000)
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"sku": "AU18-WIRE", "quantity": 1}],
                method="gift_card", gift_card_id=other["id"],
                idempotency_key="sale-x")
        self.assertEqual(sale["total_cents"], 3200)


class ResidualFixTests(Base):
    """Second-round residuals: backdating, currency mixing,
    invoice detachment, restore tampering, piece-pay doubles,
    disposal and retail supplementary charges."""

    # 1. QC backdating
    def test_readings_before_intake_or_quality_check_rejected(self):
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        for day in ("2026-02-28", "2026-03-01"):
            with self.assertRaises(ValidationError):
                self.svc.log_qc(
                    self.job["id"], 10, 95, 0, logged_on=day)
        # One passing check in the current epoch opens ready.
        self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])
        self.assertEqual(
            self.svc.advance_job(self.job["id"], "ready")["status"],
            "ready")

    def test_readings_before_quality_check_period_do_not_qualify(self):
        self.svc.clock.advance_days(10)
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        for day in ("2026-03-10", "2026-03-11"):
            with self.assertRaises(ValidationError):
                self.svc.log_qc(
                    self.job["id"], 10, 95, 0, logged_on=day)
        # Paper-log entry inside the quality_check period still works.
        self.svc.clock.advance_days(2)
        for day in ("2026-03-12", "2026-03-13", "2026-03-14"):
            self.svc.log_qc(
                self.job["id"], 10, 95, 0, logged_on=day)
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])

    def test_rework_restarts_quality_check_period(self):
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        for index in range(3):
            if index:
                self.svc.clock.advance_days(1)
            self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])
        self.svc.advance_job(self.job["id"], "bench_work")
        self.svc.clock.advance_days(1)
        self.svc.advance_job(self.job["id"], "quality_check")
        self.assertFalse(
            self.svc.qc_status(self.job["id"])["passed"])

    # 2. Gift-card expiry in the future
    def test_expire_gift_cards_future_rejected(self):
        card = self.svc.issue_gift_card(5000)
        with self.assertRaises(ValidationError):
            self.svc.expire_gift_cards(as_of="2030-01-01")
        stored = self.svc.get_gift_card(card["id"])
        self.assertEqual(stored["balance_cents"], 5000)
        self.assertEqual(stored["status"], "active")

    # 3. Declared-value currency mixing
    def test_declared_value_currency_mismatch_blocked(self):
        eur_piece = seed_piece(
            self.svc, self.customer["id"], piece_type="necklace",
            currency="EUR", declared_value_cents=100000)
        with self.assertRaises(ConflictError):
            make_job(self.svc, self.customer["id"], eur_piece["id"])
        job = make_job(self.svc, self.customer["id"],
                       eur_piece["id"], currency="EUR")
        self.assertEqual(job["declared_currency"], "EUR")
        claim = self.svc.add_claim(job["id"], 1000)
        self.assertEqual(claim["cap_cents"], 100000)
        self.assertEqual(claim["currency"], "EUR")

    def test_appraisal_revalue_currency_under_open_job_blocked(self):
        with self.assertRaises(ConflictError):
            self.svc.add_appraisal(
                self.piece["id"], 900000, currency="EUR",
                update_declared=True)

    def test_retail_piece_declared_price_currency_blocked(self):
        piece = self.svc.add_piece(
            piece_type="necklace", declared_value_cents=500000,
            currency="EUR", status="for_sale")
        with self.assertRaises(ConflictError):
            self.svc.create_retail_sale(
                [{"piece_id": piece["id"]}])
        sale = self.svc.create_retail_sale(
            [{"piece_id": piece["id"],
              "unit_price_cents": 400000}])
        self.assertEqual(sale["total_cents"], 400000)

    # 4. Retail return after invoice
    def test_retail_return_after_invoice_credits(self):
        seed_inventory(self.svc)
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 2}],
            customer_id=self.customer["id"])
        invoice = self.svc.issue_invoice(retail_sale_id=sale["id"])
        self.assertEqual(
            self.svc.invoice_detail(invoice["id"])["status"],
            "paid")
        line_id = sale["lines"][0]["id"]
        self.svc.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        detail = self.svc.invoice_detail(invoice["id"])
        net = detail["gross_cents"] + sum(
            c["gross_cents"] for c in detail["children"]
            if c["status"] != "void")
        self.assertEqual(net, 3200)
        self.svc.return_retail_items(
            sale["id"], [{"line_id": line_id, "quantity": 1}])
        detail = self.svc.invoice_detail(invoice["id"])
        net = detail["gross_cents"] + sum(
            c["gross_cents"] for c in detail["children"]
            if c["status"] != "void")
        self.assertEqual(net, 0)
        # The return credit cannot be voided away.
        credit = detail["children"][0]
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(credit["id"])
        validate_backup(backup(self.svc))

    # 5. Cancel with a live invoice
    def test_cancel_invoiced_job_blocked_until_void(self):
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(self.job["id"])
        self.assertEqual(self.svc.get_job(self.job["id"])["status"],
                         "intake")
        self.svc.void_invoice(invoice["id"])
        detail = self.svc.cancel_job(self.job["id"])
        self.assertEqual(detail["status"], "cancelled")

    # 6. Credit below amount paid
    def test_credit_below_paid_blocked_refund_first(self):
        pay_in_full(self.svc, self.job["id"])
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.credit_invoice(invoice["id"], 85000)
        payment = self.svc.list_payments(
            job_id=self.job["id"])[-1]
        self.svc.refund_payment(payment["id"])
        credit = self.svc.credit_invoice(invoice["id"], 85000)
        self.assertEqual(credit["gross_cents"], -85000)
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["balance_cents"], 0)

    # 7. Refund after collection stays visible
    def test_refund_after_collection_is_receivable(self):
        advance_to_ready(self.svc, self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        self.svc.collect_job(self.job["id"])
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        payment = [p for p in self.svc.list_payments(
            job_id=self.job["id"])
            if p["amount_cents"] == 42500][-1]
        self.svc.refund_payment(payment["id"])
        summary = Reports(self.svc).summary()
        self.assertEqual(
            summary["receivable_by_currency"], {"USD": 42500})
        self.assertEqual(
            self.svc.invoice_detail(invoice["id"])["status"],
            "open")
        validate_backup(backup(self.svc))

    # 8/9. Restore tampering
    def test_restore_gift_double_spend_rejected(self):
        card = self.svc.issue_gift_card(5000)
        self.svc.add_payment(5000, job_id=self.job["id"],
                             method="gift_card",
                             gift_card_id=card["id"])
        data = backup(self.svc)
        data["tables"]["gift_card_ledger"] = [
            e for e in data["tables"]["gift_card_ledger"]
            if e["kind"] != "redeem"]
        data["tables"]["gift_cards"][0].update(
            balance_cents=5000, status="active")
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_restore_claim_cap_raise_rejected(self):
        data = backup(self.svc)
        data["tables"]["jobs"][0]["claim_cap_cents"] = 1200000
        with self.assertRaises(ValidationError):
            validate_backup(data)
        # A legit backup after lines were added (cap frozen
        # below the new total) still restores.
        self.svc.add_job_line(self.job["id"],
                              {"service_code": "ENGRAVE",
                               "quantity": 1})
        other = make_service()
        restore(other, backup(self.svc))
        self.assertEqual(other.get_job(1)["claim_cap_cents"],
                         850000)

    def test_restore_status_coherence_rejected(self):
        cases = [
            lambda t: t["jobs"][0].update(
                status="collected", ready_on="2026-03-02",
                collected_on="2026-03-02",
                estimate_approved=1,
                approved_estimate_cents=85000,
                deposit_due_cents=42500),
            lambda t: t["jobs"][0].update(
                status="ready", ready_on="2026-03-02",
                estimate_approved=1,
                approved_estimate_cents=85000,
                deposit_due_cents=42500),
            lambda t: t["pieces"][0].update(status="sold"),
            lambda t: t["jobs"][0].update(
                status="ready", intake_on="2999-01-01",
                ready_on="2026-01-01"),
        ]
        for mutate in cases:
            data = backup(self.svc)
            mutate(data["tables"])
            with self.subTest(mutate=mutate):
                with self.assertRaises(ValidationError):
                    validate_backup(data)

    def test_restore_ready_job_round_trip(self):
        advance_to_ready(self.svc, self.job["id"])
        other = make_service()
        restore(other, backup(self.svc))
        self.assertEqual(other.get_job(1)["status"], "ready")

    # 10/11. Piece pay
    def test_parallel_same_stage_assignment_blocked(self):
        master, tech, _ = seed_staff(self.svc)
        self.svc.assign_job(self.job["id"], master["id"],
                            stage="casting")
        with self.assertRaises(ConflictError):
            self.svc.assign_job(self.job["id"], tech["id"],
                                stage="casting")
        # Declared rework may run in parallel.
        rework = self.svc.assign_job(
            self.job["id"], tech["id"], stage="casting",
            rework=True)
        self.assertTrue(rework["rework"])

    def test_future_assignment_timestamps_rejected(self):
        advance_to_studio(self.svc, self.job["id"])
        master, _, _ = seed_staff(self.svc)
        assignment = self.svc.assign_job(
            self.job["id"], master["id"], stage="casting")
        with self.assertRaises(ValidationError):
            self.svc.start_assignment(
                assignment["id"], at="2030-01-01T10:00:00+00:00")
        self.svc.start_assignment(assignment["id"])
        with self.assertRaises(ValidationError):
            self.svc.finish_assignment(
                assignment["id"], at="2030-01-01T11:00:00+00:00")
        payroll = self.svc.payroll(master["id"])
        self.assertEqual(payroll["by_currency"], {})

    # 12. Disposal warnings and balance
    def test_disposal_early_warnings_and_balance_blocked(self):
        advance_to_ready(self.svc, self.job["id"])
        for _ in range(3):
            self.svc.record_warning(self.job["id"])
        self.svc.clock.advance_days(181)
        self.svc.accrue_storage(self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.dispose_job(self.job["id"],
                                 write_off_balance=True)
        for _ in range(3):
            self.svc.record_warning(self.job["id"])
        self.svc.clock.advance_days(30)
        # Qualifying warnings now, but the balance is open.
        with self.assertRaises(ConflictError):
            self.svc.dispose_job(self.job["id"])
        self.svc.accrue_storage(self.job["id"])
        invoice = self.svc.issue_invoice(job_id=self.job["id"])
        detail = self.svc.dispose_job(
            self.job["id"], write_off_balance=True,
            write_off_reason="owner untraceable")
        self.assertEqual(detail["status"], "disposed")
        self.assertGreater(detail["write_off_cents"], 0)
        self.assertEqual(
            Reports(self.svc).summary()
            ["receivable_by_currency"], {})
        children = self.svc.invoice_detail(
            invoice["id"])["children"]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0]["kind"], "credit")
        validate_backup(backup(self.svc))

    # 13. Retail supplementary
    def test_retail_supplementary_and_credit_blocked(self):
        seed_inventory(self.svc)
        sale = self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            customer_id=self.customer["id"])
        invoice = self.svc.issue_invoice(retail_sale_id=sale["id"])
        with self.assertRaises(ConflictError):
            self.svc.supplementary_invoice(invoice["id"], 3200)
        with self.assertRaises(ConflictError):
            self.svc.credit_invoice(invoice["id"], 1000)
        self.assertEqual(
            self.svc.retail_sale_detail(sale["id"])["total_cents"],
            3200)

    # Minors: CSV escape and phone identity
    def test_csv_escape_unicode_whitespace_formulas(self):
        for cell in ("\u00a0=2+2", "\x0b=2+2", "\x0c=2+2",
                     " \r=2+2", "\u200b@SUM(A1)", "%calc",
                     "\u3000+2+2"):
            self.assertTrue(escape_cell(cell).startswith("'"),
                            repr(cell))
        self.assertEqual(escape_cell("plain"), "plain")

    def test_phone_country_and_local_forms_collide(self):
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="+1 (555) 0141")
        with self.assertRaises(ConflictError):
            self.svc.add_customer("Other", phone="800-555-0141")
        # A different area code with the same local part is a
        # different full number once both are on file.
        self.svc.add_customer("Area", phone="212-555-0199",
                              email="area@example.com")
        self.svc.add_customer("Area Two", phone="800-555-0199",
                              email="area2@example.com")

    def test_idempotent_deposit_recollect_after_refund(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        deposit = self.svc.collect_deposit(
            self.job["id"], idempotency_key="dep-1")
        self.svc.refund_payment(deposit["id"])
        again = self.svc.collect_deposit(
            self.job["id"], idempotency_key="dep-1")
        self.assertNotEqual(again["id"], deposit["id"])
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["deposits_cents"],
            42500)

    def test_web_host_parsing_and_methods(self):
        server = serve(self.svc, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()

        def request(method, host=None):
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=5)
            if host is None:
                conn.request(method, "/health")
            else:
                conn.putrequest(method, "/health", skip_host=True)
                conn.putheader("Host", host)
                conn.endheaders()
            response = conn.getresponse()
            response.read()
            conn.close()
            return response.status

        try:
            for host in ("[::1]evil.com", "127.0.0.1:",
                         "localhost:evil", "127.0.0.1:99999",
                         "evil.example.com"):
                self.assertEqual(request("GET", host), 403, host)
            for host in ("localhost.", "localhost:8765",
                         "[::1]:8765", "127.0.0.1"):
                self.assertEqual(request("GET", host), 200, host)
            for method in ("OPTIONS", "TRACE", "PUT", "DELETE",
                           "PATCH", "POST"):
                self.assertEqual(request(method), 405, method)
            self.assertEqual(request("HEAD"), 200)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
