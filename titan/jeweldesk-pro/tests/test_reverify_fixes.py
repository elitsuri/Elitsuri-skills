"""Regression tests for the round-2 re-verification residuals.

Covers historical qc readings, post-disposal and
post-collection money moves, frozen disposal parameters,
stranded retail returns, frozen-threshold consistency, and
the minor findings (zero-value studio piece, phone country
codes, backup-dict mutation, duplicate Host headers).
"""
import copy
import http.client
import threading
import unittest

from helpers import (advance_to_ready, advance_to_studio, make_job,
                     make_service, pay_in_full, seed_catalog,
                     seed_piece, seed_customer, seed_inventory)
from jeweldesk import Reports
from jeweldesk.errors import (ConflictError, JewelDeskError,
                              ValidationError)
from jeweldesk.io_csv import backup, restore, validate_backup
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

    def disposed_job(self, pay=0, invoice=False, supp=0,
                     credit=0):
        advance_to_ready(self.svc, self.job["id"])
        inv = None
        if invoice:
            inv = self.svc.issue_invoice(job_id=self.job["id"])
            if supp:
                self.svc.supplementary_invoice(inv["id"], supp)
            if credit:
                self.svc.credit_invoice(inv["id"], credit)
        if pay:
            self.svc.add_payment(pay, job_id=self.job["id"])
        self.svc.clock.advance_days(200)
        self.svc.accrue_storage(self.job["id"])
        for _ in range(3):
            self.svc.record_warning(self.job["id"])
        self.svc.clock.advance_days(31)
        self.svc.accrue_storage(self.job["id"])
        detail = self.svc.dispose_job(
            self.job["id"], write_off_balance=True,
            write_off_reason="untraceable")
        return inv, detail

    def retail_sale(self, **kwargs):
        seed_inventory(self.svc)
        return self.svc.create_retail_sale(
            [{"sku": "AU18-WIRE", "quantity": 1}],
            customer_id=self.customer["id"], **kwargs)

    def return_line(self, sale, **kwargs):
        return self.svc.return_retail_items(
            sale["id"],
            [{"line_id": sale["lines"][0]["id"], "quantity": 1}],
            **kwargs)


class HistoricalReadingsTests(Base):
    def test_bench_qc_blocked_backup_restores_gate_unpassed(self):
        advance_to_studio(self.svc, self.job["id"])
        with self.assertRaises(ConflictError):
            self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.svc.advance_job(self.job["id"], "quality_check")
        self.assertFalse(
            self.svc.qc_status(self.job["id"])["passed"])
        validate_backup(backup(self.svc))
        other = make_service()
        restore(other, backup(self.svc))
        self.assertFalse(other.qc_status(1)["passed"])

    def test_rework_loop_backup_restores(self):
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        for i in range(3):
            if i:
                self.svc.clock.advance_days(1)
            self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.svc.advance_job(self.job["id"], "bench_work")
        self.svc.clock.advance_days(1)
        self.svc.advance_job(self.job["id"], "quality_check")
        self.assertFalse(
            self.svc.qc_status(self.job["id"])["passed"])
        validate_backup(backup(self.svc))

    def test_ready_after_latest_good_check(self):
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        self.svc.log_qc(self.job["id"], 10, 95, 5)
        self.svc.log_qc(self.job["id"], 10, 95, 0)
        self.svc.advance_job(self.job["id"], "ready")
        validate_backup(backup(self.svc))

    def test_reading_before_intake_rejected(self):
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        self.svc.log_qc(self.job["id"], 10, 95, 0)
        data = backup(self.svc)
        data["tables"]["qc_logs"][0]["logged_on"] = \
            "2026-03-01"
        with self.assertRaises(ValidationError):
            validate_backup(data)


class DisposedFinalTests(Base):
    def test_refund_after_disposal_blocked(self):
        self.disposed_job(pay=42500, invoice=True)
        payment = [p for p in self.svc.list_payments(
            job_id=self.job["id"])
            if p["amount_cents"] == 42500][-1]
        with self.assertRaises(JewelDeskError):
            self.svc.refund_payment(payment["id"], 10000)
        validate_backup(backup(self.svc))

    def test_void_supplementary_after_disposal_blocked(self):
        inv, _ = self.disposed_job(invoice=True, supp=5000)
        supp = [c for c in self.svc.invoice_detail(
            inv["id"])["children"]
            if c["kind"] == "supplementary"
            and c["total_delta_cents"]][0]
        with self.assertRaises(JewelDeskError):
            self.svc.void_invoice(supp["id"])
        validate_backup(backup(self.svc))

    def test_void_credit_after_disposal_blocked(self):
        inv, _ = self.disposed_job(invoice=True, credit=5000)
        cred = [c for c in self.svc.invoice_detail(
            inv["id"])["children"]
            if c["kind"] == "credit"
            and c["total_delta_cents"]][0]
        with self.assertRaises(JewelDeskError):
            self.svc.void_invoice(cred["id"])
        validate_backup(backup(self.svc))

    def test_void_childless_standard_after_disposal_blocked(self):
        advance_to_ready(self.svc, self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        self.svc.clock.advance_days(200)
        self.svc.accrue_storage(self.job["id"])
        for _ in range(3):
            self.svc.record_warning(self.job["id"])
        self.svc.clock.advance_days(31)
        self.svc.accrue_storage(self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        inv = self.svc.issue_invoice(job_id=self.job["id"])
        self.svc.dispose_job(self.job["id"])
        with self.assertRaises(JewelDeskError):
            self.svc.void_invoice(inv["id"])
        validate_backup(backup(self.svc))

    def test_credit_and_supplementary_after_disposal_blocked(self):
        inv, _ = self.disposed_job(invoice=True)
        with self.assertRaises(JewelDeskError):
            self.svc.credit_invoice(inv["id"], 100)
        with self.assertRaises(JewelDeskError):
            self.svc.supplementary_invoice(inv["id"], 100)
        validate_backup(backup(self.svc))


class CollectedVoidTests(Base):
    def test_void_credit_after_collection_receivable_and_backup(self):
        advance_to_ready(self.svc, self.job["id"])
        inv = self.svc.issue_invoice(job_id=self.job["id"])
        cred = self.svc.credit_invoice(inv["id"], 10000)
        pay_in_full(self.svc, self.job["id"])
        self.svc.collect_job(self.job["id"])
        self.svc.void_invoice(cred["id"])
        self.assertEqual(
            Reports(self.svc).summary()["receivable_by_currency"],
            {"USD": 10000})
        validate_backup(backup(self.svc))
        other = make_service()
        restore(other, backup(self.svc))
        self.assertEqual(other.job_detail(1)["balance_cents"],
                         10000)

    def test_void_supplementary_after_collection_backup_ok(self):
        advance_to_ready(self.svc, self.job["id"])
        inv = self.svc.issue_invoice(job_id=self.job["id"])
        pay_in_full(self.svc, self.job["id"])
        self.svc.collect_job(self.job["id"])
        supp = self.svc.supplementary_invoice(inv["id"], 5000)
        self.svc.void_invoice(supp["id"])
        self.assertEqual(
            self.svc.job_detail(self.job["id"])["balance_cents"],
            0)
        validate_backup(backup(self.svc))

    def test_collected_never_paid_tamper_rejected(self):
        advance_to_ready(self.svc, self.job["id"])
        data = backup(self.svc)
        row = data["tables"]["jobs"][0]
        row["status"] = "collected"
        row["collected_on"] = row["ready_on"]
        with self.assertRaises(ValidationError):
            validate_backup(data)


class FrozenDisposalTests(Base):
    def test_settings_raised_after_disposal_backup_restores(self):
        _, detail = self.disposed_job(invoice=True)
        self.assertEqual(detail["frozen_disposal_after_days"],
                         180)
        self.assertEqual(detail["frozen_free_storage_days"], 30)
        self.assertEqual(detail["frozen_disposal_min_warnings"],
                         3)
        self.svc.update_settings(
            disposal_after_days=3650, free_storage_days=3650,
            disposal_min_warnings=50)
        validate_backup(backup(self.svc))
        other = make_service()
        restore(other, backup(self.svc))
        other.clock.moment = self.svc.clock.moment
        validate_backup(backup(other))

    def test_frozen_disposal_on_non_disposed_rejected(self):
        advance_to_ready(self.svc, self.job["id"])
        data = backup(self.svc)
        data["tables"]["jobs"][0][
            "frozen_disposal_after_days"] = 180
        data["tables"]["jobs"][0][
            "frozen_free_storage_days"] = 30
        data["tables"]["jobs"][0][
            "frozen_disposal_min_warnings"] = 3
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_disposed_without_frozen_params_rejected(self):
        self.disposed_job(invoice=True)
        for value in (-1, 0, 99999):
            data = backup(self.svc)
            data["tables"]["jobs"][0][
                "frozen_disposal_after_days"] = value
            with self.assertRaises(ValidationError):
                validate_backup(data)

    def test_legacy_v3_disposed_restores_and_freezes(self):
        self.disposed_job(invoice=True)
        data = backup(self.svc)
        data["schema_version"] = 3
        for row in data["tables"]["jobs"]:
            for column in ("frozen_disposal_after_days",
                           "frozen_free_storage_days",
                           "frozen_disposal_min_warnings"):
                row.pop(column, None)
        other = make_service()
        restore(other, data)
        other.clock.moment = self.svc.clock.moment
        other.update_settings(disposal_after_days=3650,
                              free_storage_days=3650,
                              disposal_min_warnings=50)
        validate_backup(backup(other))

    def test_legacy_v2_disposed_restores_and_rebackups(self):
        self.disposed_job(invoice=True)
        data = backup(self.svc)
        data["schema_version"] = 2
        for row in data["tables"]["jobs"]:
            for column in (
                    "qc_started_on", "declared_currency",
                    "claim_cap_basis_cents",
                    "claim_cap_multiplier", "write_off_cents",
                    "frozen_qc_checks",
                    "frozen_weight_tolerance_mg",
                    "frozen_max_stone_variance",
                    "frozen_min_finish_score",
                    "frozen_disposal_after_days",
                    "frozen_free_storage_days",
                    "frozen_disposal_min_warnings"):
                row.pop(column, None)
        other = make_service()
        restore(other, data)
        other.clock.moment = self.svc.clock.moment
        validate_backup(backup(other))


class RetailReturnRoutingTests(Base):
    def test_return_after_gift_card_expires_refunds_cash(self):
        card = self.svc.issue_gift_card(
            5000, expires_on="2026-03-10")
        sale = self.retail_sale(method="gift_card",
                                gift_card_id=card["id"])
        self.svc.clock.advance_days(30)
        detail = self.return_line(sale)
        self.assertEqual(detail["status"], "returned")
        self.assertEqual(detail["refund_routes"], [{
            "method": "cash", "amount_cents": 3200,
            "gift_card_id": 0}])
        validate_backup(backup(self.svc))

    def test_return_after_gift_card_cancelled_to_live_card(self):
        card = self.svc.issue_gift_card(5000)
        sale = self.retail_sale(method="gift_card",
                                gift_card_id=card["id"])
        self.svc.cancel_gift_card(card["id"])
        live = self.svc.issue_gift_card(1000)
        detail = self.return_line(sale, gift_card_id=live["id"])
        self.assertEqual(detail["status"], "returned")
        self.assertEqual(
            self.svc.get_gift_card(live["id"])["balance_cents"],
            4200)
        validate_backup(backup(self.svc))

    def test_return_dead_gift_card_explicit_tender(self):
        card = self.svc.issue_gift_card(5000)
        sale = self.retail_sale(method="gift_card",
                                gift_card_id=card["id"])
        self.svc.cancel_gift_card(card["id"])
        detail = self.return_line(sale, refund_method="card")
        self.assertEqual(detail["refund_routes"][0]["method"],
                         "card")
        validate_backup(backup(self.svc))

    def test_return_to_wrong_currency_card_fails_closed(self):
        card = self.svc.issue_gift_card(5000)
        sale = self.retail_sale(method="gift_card",
                                gift_card_id=card["id"])
        self.svc.cancel_gift_card(card["id"])
        eur = self.svc.issue_gift_card(1000, currency="EUR")
        with self.assertRaises(JewelDeskError):
            self.return_line(sale, gift_card_id=eur["id"])
        self.assertEqual(
            self.svc.retail_sale_detail(sale["id"])["status"],
            "completed")

    def test_return_after_account_settled_uses_settlement_tender(
            self):
        sale = self.retail_sale(method="account")
        self.svc.settle_account(self.customer["id"], 3200,
                                method="card")
        detail = self.return_line(sale)
        self.assertEqual(detail["status"], "returned")
        self.assertEqual(detail["refund_routes"], [{
            "method": "card", "amount_cents": 3200,
            "gift_card_id": 0}])
        self.assertEqual(self.svc.get_customer(
            self.customer["id"])["account_balance_cents"], 0)
        validate_backup(backup(self.svc))

    def test_return_partly_settled_account_splits(self):
        sale = self.retail_sale(method="account")
        self.svc.settle_account(self.customer["id"], 2000,
                                method="bank_transfer")
        detail = self.return_line(sale)
        self.assertEqual(
            [(r["method"], r["amount_cents"])
             for r in detail["refund_routes"]],
            [("account", 1200), ("bank_transfer", 2000)])
        self.assertEqual(self.svc.get_customer(
            self.customer["id"])["account_balance_cents"], 0)
        validate_backup(backup(self.svc))

    def test_return_settled_account_explicit_tender(self):
        sale = self.retail_sale(method="account")
        self.svc.settle_account(self.customer["id"], 3200)
        detail = self.return_line(sale, refund_method="card")
        self.assertEqual(detail["refund_routes"][0]["method"],
                         "card")
        validate_backup(backup(self.svc))

    def test_invoiced_return_after_settlement_backup_ok(self):
        sale = self.retail_sale(method="account")
        inv = self.svc.issue_invoice(retail_sale_id=sale["id"])
        self.svc.settle_account(self.customer["id"], 3200,
                                method="card")
        self.return_line(sale)
        detail = self.svc.invoice_detail(inv["id"])
        net = detail["gross_cents"] + sum(
            c["gross_cents"] for c in detail["children"]
            if c["status"] != "void")
        self.assertEqual(net, 0)
        validate_backup(backup(self.svc))


class FrozenQCConsistencyTests(Base):
    def test_frozen_tamper_on_quality_check_job_rejected(self):
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        data = backup(self.svc)
        data["tables"]["jobs"][0].update(
            frozen_qc_checks=0,
            frozen_weight_tolerance_mg=86400,
            frozen_max_stone_variance=100000,
            frozen_min_finish_score=0)
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_frozen_tamper_on_intake_job_rejected(self):
        data = backup(self.svc)
        data["tables"]["jobs"][0]["frozen_qc_checks"] = 1
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_ready_frozen_zero_or_unfrozen_rejected(self):
        advance_to_ready(self.svc, self.job["id"])
        for value in (0, -1, 366):
            data = backup(self.svc)
            data["tables"]["jobs"][0][
                "frozen_qc_checks"] = value
            if value == -1:
                data["tables"]["jobs"][0][
                    "frozen_weight_tolerance_mg"] = 0
                data["tables"]["jobs"][0][
                    "frozen_max_stone_variance"] = 0
                data["tables"]["jobs"][0][
                    "frozen_min_finish_score"] = 0
            data["tables"]["qc_logs"] = []
            with self.assertRaises(ValidationError):
                validate_backup(data)

    def test_zero_day_setting_ready_backup_survives_tightening(
            self):
        self.svc.update_settings(qc_min_checks=0)
        advance_to_studio(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")
        self.svc.advance_job(self.job["id"], "ready")
        self.assertEqual(self.svc.get_job(
            self.job["id"])["frozen_qc_checks"], -2)
        self.svc.update_settings(qc_min_checks=3)
        validate_backup(backup(self.svc))
        other = make_service()
        restore(other, backup(self.svc))
        self.assertTrue(other.qc_status(1)["passed"])


class MinorFixTests(Base):
    def test_zero_declared_studio_piece_needs_explicit_price(self):
        free = self.svc.add_piece(
            piece_type="necklace", declared_value_cents=0,
            currency="EUR", status="for_sale", brand="Studio")
        with self.assertRaises(JewelDeskError):
            self.svc.create_retail_sale(
                [{"piece_id": free["id"]}])
        with self.assertRaises(JewelDeskError):
            self.svc.create_retail_sale(
                [{"piece_id": free["id"],
                  "unit_price_cents": 0}])
        sale = self.svc.create_retail_sale(
            [{"piece_id": free["id"], "unit_price_cents": 25000}])
        self.assertEqual(sale["total_cents"], 25000)
        validate_backup(backup(self.svc))

    def test_phone_distinct_country_codes_do_not_collide(self):
        svc = make_service()
        svc.add_customer("A", phone="+44 20 7946 0958",
                         email="a@example.com")
        svc.add_customer("B", phone="+1 207-946-0958",
                         email="b@example.com")
        svc.add_customer("C", phone="+49 20 7946 0958",
                         email="c@example.com")
        validate_backup(backup(svc))

    def test_phone_same_country_trunk_form_collides(self):
        svc = make_service()
        svc.add_customer("A", phone="+44 20 7946 0958",
                         email="a@example.com")
        with self.assertRaises(JewelDeskError):
            svc.add_customer("B", phone="+44 020 7946 0958",
                             email="b@example.com")
        with self.assertRaises(JewelDeskError):
            svc.add_customer("B", phone="0044 20 7946 0958",
                             email="b@example.com")

    def test_phone_nanp_local_forms_still_collide(self):
        svc = make_service()
        svc.add_customer("A", phone="555-0141",
                         email="a@example.com")
        for variant in ("5550141", "+1 (555) 0141",
                        "800-555-0141", "001 555 0141",
                        "1-800-555-0141"):
            with self.assertRaises(JewelDeskError):
                svc.add_customer("B", phone=variant,
                                 email="b@example.com")

    def test_validate_then_restore_same_legacy_dict(self):
        data = backup(self.svc)
        data["schema_version"] = 2
        for column in ("qc_started_on", "declared_currency",
                       "claim_cap_basis_cents",
                       "claim_cap_multiplier", "write_off_cents",
                       "frozen_qc_checks",
                       "frozen_weight_tolerance_mg",
                       "frozen_max_stone_variance",
                       "frozen_min_finish_score",
                       "frozen_disposal_after_days",
                       "frozen_free_storage_days",
                       "frozen_disposal_min_warnings"):
            data["tables"]["jobs"][0].pop(column, None)
        snapshot = copy.deepcopy(data)
        validate_backup(data)
        self.assertEqual(data, snapshot)
        other = make_service()
        restore(other, data)
        self.assertEqual(data, snapshot)
        self.assertEqual(other.get_job(1)["claim_cap_cents"],
                         850000)

    def test_duplicate_host_headers_rejected(self):
        server = serve(self.svc, host="127.0.0.1", port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever,
                         daemon=True).start()
        try:
            for hosts in (["evil.example.com", "localhost"],
                          ["localhost", "evil.example.com"],
                          ["localhost", "localhost"]):
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=5)
                conn.putrequest("GET", "/api/customers",
                                skip_host=True)
                for host in hosts:
                    conn.putheader("Host", host)
                conn.endheaders()
                response = conn.getresponse()
                response.read()
                conn.close()
                self.assertEqual(response.status, 403, hosts)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
