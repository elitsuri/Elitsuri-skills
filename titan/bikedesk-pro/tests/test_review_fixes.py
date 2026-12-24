"""Regression tests for the independent adversarial review.

Each test names the review finding it pins (C1/C2 critical,
M1-M11 major, plus the minor findings) so a future change that
reopens a finding fails here first.
"""
import copy
import http.client
import os
import sqlite3
import tempfile
import threading
import unittest

from helpers import (Clock, advance_to_ready, advance_to_repair,
                     make_job, make_service, seed_bike, seed_catalog,
                     seed_customer, seed_parts, seed_staff)
from bikedesk import BikeService, Reports
from bikedesk.domain import normalize_identifier
from bikedesk.errors import BikeDeskError
from bikedesk.io_csv import (backup_dict, backup_json, export_csv,
                             import_csv, restore)
from bikedesk.web import serve


class ReviewBase(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        self.senior, self.mechanic, self.sales = seed_staff(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])

    def restore_into_fresh(self, payload=None, advance_days=0):
        target = make_service()
        if advance_days:
            target.clock.advance_days(advance_days)
        return restore(target, payload or backup_json(self.s))

    def tampered(self, mutate, advance_days=0):
        data = copy.deepcopy(backup_dict(self.s))
        mutate(data)
        target = make_service()
        if advance_days:
            target.clock.advance_days(advance_days)
        with self.assertRaises(BikeDeskError):
            restore(target, data)


class CriticalTests(ReviewBase):
    def test_c1_discount_allocation_sums_exactly(self):
        for index in range(3):
            self.s.add_part(f"DISC{index}", f"disc {index}", stock=5,
                            price_cents=100)
        sale = self.s.create_sale(
            [{"sku": f"DISC{index}", "quantity": 1}
             for index in range(3)],
            customer_id=self.customer["id"], discount_cents=100)
        nets = [line["net_cents"] for line in sale["lines"]]
        self.assertEqual(sum(nets), 200)
        self.assertEqual(sale["total_cents"], 200)
        self.s.record_payment("sale", sale["id"], 200)
        refunded = 0
        for line in sale["lines"]:
            result = self.s.return_sale_line(sale["id"], line["id"], 1)
            refunded += result["refund_cents"]
        self.assertEqual(refunded, 200)
        self.assertEqual(self.s.get_sale(sale["id"])["total_cents"], 0)
        # The sale's own backup restores.
        self.restore_into_fresh()

    def test_c1_bps_discount_allocation_sums_exactly(self):
        for index in range(3):
            self.s.add_part(f"BPS{index}", f"bps {index}", stock=5,
                            price_cents=333)
        sale = self.s.create_sale(
            [{"sku": f"BPS{index}", "quantity": 1}
             for index in range(3)],
            customer_id=self.customer["id"], discount_bps=1000)
        self.assertEqual(
            sum(line["net_cents"] for line in sale["lines"]),
            sale["total_cents"])
        self.restore_into_fresh()

    def test_c1_allocation_exact_across_combinations(self):
        prices = [1, 7, 99, 333, 1000, 3499]
        for index, price in enumerate(prices):
            self.s.add_part(f"COMBO{index}", f"combo {index}",
                            stock=50, price_cents=price)
        for discount in (1, 13, 100, 999, 2500):
            sale = self.s.create_sale(
                [{"sku": f"COMBO{index}", "quantity": index + 1}
                 for index in range(len(prices))],
                customer_id=self.customer["id"],
                discount_cents=discount)
            self.assertEqual(
                sum(line["net_cents"] for line in sale["lines"]),
                sale["subtotal_cents"] - discount)

    def test_c2_storage_fee_backup_restores(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.clock.advance_days(20)
        result = self.s.accrue_storage(self.job["id"])
        self.assertEqual(result["accrued_cents"], 3000)
        fee = self.s.store.all("storage_fees")[0]
        self.assertIsInstance(fee["fee_cents_per_day"], int)
        self.assertEqual(fee["fee_cents_per_day"], 500)
        self.restore_into_fresh(advance_days=20)

    def test_c2_legacy_text_fee_and_schema1_backup_restores(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.clock.advance_days(20)
        self.s.accrue_storage(self.job["id"])
        data = backup_dict(self.s)
        # Simulate a schema-1 backup: text fee rate, no frozen
        # policy columns on jobs, schema version 1 throughout.
        data["schema_version"] = 1
        for row in data["tables"]["settings"]:
            if row["key"] == "schema_version":
                row["value"] = "1"
        for fee in data["tables"]["storage_fees"]:
            fee["fee_cents_per_day"] = str(fee["fee_cents_per_day"])
        for job in data["tables"]["jobs"]:
            for column in ("free_storage_days",
                           "disposal_notice_days",
                           "disposal_min_warnings",
                           "disposal_grace_days", "qc_min_checks",
                           "estimate_approved_by"):
                del job[column]
        target = make_service()
        target.clock.advance_days(20)
        restore(target, data)
        self.assertEqual(
            target.store.all("storage_fees")[0]["fee_cents_per_day"],
            500)

    def test_c2_legacy_database_file_is_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "legacy.db")
            clock = Clock()
            service = BikeService(path, clock=clock)
            seed_catalog(service)
            customer = seed_customer(service)
            bike = seed_bike(service, customer["id"],
                             serial="WTU0123456A")
            job = make_job(service, customer["id"], bike["id"])
            advance_to_ready(service, job["id"])
            clock.advance_days(20)
            service.accrue_storage(job["id"])
            service.close()
            # Roll the file back to schema-1 shape.
            conn = sqlite3.connect(path)
            for column in ("free_storage_days",
                           "disposal_notice_days",
                           "disposal_min_warnings",
                           "disposal_grace_days", "qc_min_checks",
                           "estimate_approved_by"):
                conn.execute(
                    f"ALTER TABLE jobs DROP COLUMN {column}")
            conn.executescript(
                "CREATE TABLE fees_old (id INTEGER PRIMARY KEY, "
                "job_id INTEGER, as_of TEXT, days_charged INTEGER, "
                "fee_cents_per_day TEXT, amount_cents INTEGER, "
                "created_at TEXT);"
                "INSERT INTO fees_old SELECT id, job_id, as_of, "
                "days_charged, CAST(fee_cents_per_day AS TEXT), "
                "amount_cents, created_at FROM storage_fees;"
                "DROP TABLE storage_fees;"
                "ALTER TABLE fees_old RENAME TO storage_fees;")
            conn.execute(
                "UPDATE bikes SET serial_norm = 'WTU0123456A'")
            conn.execute(
                "UPDATE settings SET value = '1' WHERE "
                "key = 'schema_version'")
            conn.commit()
            conn.close()
            reopened = BikeService(path, clock=clock)
            try:
                fee = reopened.store.all("storage_fees")[0]
                self.assertIsInstance(fee["fee_cents_per_day"], int)
                self.assertEqual(
                    reopened.get_bike(bike["id"])["serial_norm"],
                    "WTU123456A")
                self.assertEqual(
                    reopened.get_job(job["id"])["free_storage_days"],
                    14)
                target = make_service()
                target.clock.advance_days(20)
                restore(target, backup_json(reopened))
            finally:
                reopened.close()


class MajorDateAndMoneyTests(ReviewBase):
    def test_m1_event_dates_cannot_be_backdated(self):
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "diagnosed",
                               as_of="2026-02-01")
        advance_to_repair(self.s, self.job["id"])
        self.s.advance_job(self.job["id"], "quality_check")
        self.s.log_qc(self.job["id"], True, True, True, True, True, 95)
        with self.assertRaises(BikeDeskError):
            self.s.advance_job(self.job["id"], "ready",
                               as_of="2025-11-22")
        self.s.advance_job(self.job["id"], "ready")
        self.assertEqual(self.s.storage_status(self.job["id"])
                         ["due_days_as_of"], 0)
        with self.assertRaises(BikeDeskError):
            self.s.warn_customer(self.job["id"],
                                 warned_on="2026-03-01")
        balance = self.s.get_job(self.job["id"])["balance_cents"]
        self.s.record_payment("job", self.job["id"], balance)
        with self.assertRaises(BikeDeskError):
            self.s.deliver_job(self.job["id"], as_of="2020-01-01")

    def test_m1_unclaimed_and_dispose_cannot_be_backdated(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.clock.advance_days(20)
        with self.assertRaises(BikeDeskError):
            self.s.mark_unclaimed(self.job["id"], as_of="2026-03-21")
        self.s.mark_unclaimed(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.dispose_job(self.job["id"], as_of="2026-03-21")

    def test_m1_restore_rejects_incoherent_event_dates(self):
        advance_to_ready(self.s, self.job["id"])
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            diagnosed_on="2026-03-01"))
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            status="delivered", delivered_on="2026-03-01"))

    def test_m2_expired_gift_card_cannot_settle_account(self):
        self.s.update_settings(gift_card_expiry_days=1)
        card = self.s.issue_gift_card(5000)
        self.s.record_payment("job", self.job["id"], 3000,
                              method="account")
        self.s.clock.advance_days(2)
        with self.assertRaises(BikeDeskError):
            self.s.settle_account(self.customer["id"], 3000,
                                  method="gift_card",
                                  gift_card_id=card["id"])
        self.assertEqual(self.s.get_gift_card(card["id"])
                         ["balance_cents"], 5000)

    def test_m3_stray_gift_card_id_rejected(self):
        card = self.s.issue_gift_card(5000)
        self.s.record_payment("job", self.job["id"], 1000)
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 500, method="cash",
                          gift_card_id=card["id"])
        self.s.record_payment("job", self.job["id"], 1000,
                              method="account")
        with self.assertRaises(BikeDeskError):
            self.s.settle_account(self.customer["id"], 500,
                                  method="cash",
                                  gift_card_id=card["id"])
        # The genuine records still back up and restore.
        self.restore_into_fresh()

    def test_m4_serial_padding_folded_before_trailing_letter(self):
        self.assertEqual(normalize_identifier("WTU123456A"),
                         normalize_identifier("WTU0123456A"))
        self.assertEqual(normalize_identifier("A1B2"),
                         normalize_identifier("A01B2"))
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      serial="WTU0123456A")
        self.assertEqual(
            self.s.get_bike_by_serial("wtu-0123456-a")["id"],
            self.bike["id"])

    def test_m4_retired_padded_letter_serial_never_reused(self):
        bike = seed_bike(self.s, self.customer["id"],
                         serial="ABC123Z")
        self.s.deactivate_bike(bike["id"])
        with self.assertRaises(BikeDeskError):
            seed_bike(self.s, self.customer["id"],
                      serial="ABC0123Z")

    def test_m5_bike_not_sold_mid_job_or_to_inactive(self):
        with self.assertRaises(BikeDeskError):
            self.s.update_bike(self.bike["id"], status="sold")
        other = self.s.add_customer("Ina Active", phone="555-9999",
                                    email="ina@example.com")
        self.s.deactivate_customer(other["id"])
        # Transfer is frozen mid-job anyway; use a second bike.
        bike2 = seed_bike(self.s, self.customer["id"], serial="XYZ9")
        with self.assertRaises(BikeDeskError):
            self.s.update_bike(bike2["id"], customer_id=other["id"])


class MajorPayrollTests(ReviewBase):
    def payroll_row(self, staff_id, date_from="2026-03-01",
                    date_to="2026-03-02"):
        rows = self.s.payroll(date_from, date_to)
        for row in rows:
            if row["staff_id"] == staff_id:
                return row
        return {"commission_cents": 0, "piece_cents": 0,
                "total_cents": 0}

    def test_m6_commission_net_of_refund_without_staff(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              staff_id=self.sales["id"])
        self.s.refund("job", self.job["id"], 8500)
        self.assertEqual(
            self.payroll_row(self.sales["id"])["commission_cents"], 0)

    def test_m6_refund_by_other_staff_docks_earner_not_refunder(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              staff_id=self.sales["id"])
        self.s.refund("job", self.job["id"], 8500,
                      staff_id=self.senior["id"])
        self.assertEqual(
            self.payroll_row(self.sales["id"])["commission_cents"], 0)
        self.assertEqual(
            self.payroll_row(self.senior["id"])["commission_cents"],
            0)

    def test_m6_partial_refund_and_multiple_earners(self):
        self.s.record_payment("job", self.job["id"], 4000,
                              staff_id=self.sales["id"])   # 3% = 120
        self.s.record_payment("job", self.job["id"], 4500,
                              staff_id=self.senior["id"])  # 5% = 225
        self.s.refund("job", self.job["id"], 4500)
        self.assertEqual(
            self.payroll_row(self.senior["id"])["commission_cents"],
            0)
        self.assertEqual(
            self.payroll_row(self.sales["id"])["commission_cents"],
            120)

    def test_m7_one_rework_assignment_per_stage_per_cycle(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.advance_job(self.job["id"], "quality_check")
        self.s.advance_job(self.job["id"], "in_repair")  # cycle 1
        self.s.assign_mechanic(self.job["id"], self.mechanic["id"],
                               stage="brakes", is_rework=True)
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"],
                                   self.mechanic["id"],
                                   stage="brakes", is_rework=True)
        # A different stage in the same cycle is fine.
        self.s.assign_mechanic(self.job["id"], self.mechanic["id"],
                               stage="wheels", is_rework=True)
        # A second rework cycle allows a second brakes assignment.
        self.s.advance_job(self.job["id"], "quality_check")
        self.s.advance_job(self.job["id"], "in_repair")  # cycle 2
        self.s.assign_mechanic(self.job["id"], self.senior["id"],
                               stage="brakes", is_rework=True)

    def test_m11_commission_paid_before_piece_finishes(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        balance = self.s.get_job(self.job["id"])["balance_cents"]
        self.s.record_payment("job", self.job["id"], balance,
                              staff_id=self.senior["id"])
        self.s.clock.advance_days(5)  # 2026-03-07
        self.s.finish_assignment(assignment["id"])
        early = self.payroll_row(self.senior["id"],
                                 "2026-03-01", "2026-03-02")
        self.assertEqual(early["commission_cents"], 298)
        self.assertEqual(early["piece_cents"], 0)
        later = self.payroll_row(self.senior["id"],
                                 "2026-03-03", "2026-03-07")
        self.assertEqual(later["piece_cents"], 2500)
        self.assertEqual(later["commission_cents"], -298)
        whole = self.payroll_row(self.senior["id"],
                                 "2026-03-01", "2026-03-07")
        self.assertEqual(whole["commission_cents"], 0)
        self.assertEqual(whole["piece_cents"], 2500)

    def test_m11_refund_after_piece_finish_never_negative(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        balance = self.s.get_job(self.job["id"])["balance_cents"]
        self.s.record_payment("job", self.job["id"], balance,
                              staff_id=self.senior["id"])
        self.s.clock.advance_days(5)
        self.s.finish_assignment(assignment["id"])
        self.s.clock.advance_days(3)  # 2026-03-10
        self.s.refund("job", self.job["id"], balance)
        row = self.payroll_row(self.senior["id"],
                               "2026-03-08", "2026-03-10")
        self.assertEqual(row["commission_cents"], 0)
        whole = self.payroll_row(self.senior["id"],
                                 "2026-03-01", "2026-03-10")
        self.assertEqual(whole["commission_cents"], 0)


class MajorRestoreTests(ReviewBase):
    def test_m8_restore_below_deposit_in_repair_qc_and_hold(self):
        advance_to_repair(self.s, self.job["id"])
        self.tampered(lambda d: d["tables"].update(payments=[]))
        def to_qc(d):
            d["tables"]["payments"] = []
            d["tables"]["jobs"][0]["status"] = "quality_check"
        self.tampered(to_qc)
        def to_hold(d):
            d["tables"]["payments"] = []
            d["tables"]["jobs"][0].update(status="on_hold",
                                          hold_from="in_repair")
        self.tampered(to_hold)

    def test_m9_restore_frozen_value_and_cap_raised_together(self):
        claim = self.s.file_claim(self.job["id"], "damage", 999999)
        self.assertEqual(claim["cap_cents"], 120000)
        def inflate(d):
            d["tables"]["jobs"][0]["frozen_declared_cents"] = 999999
            d["tables"]["claims"][0].update(
                frozen_declared_cents=999999, cap_cents=999999)
        self.tampered(inflate)

    def test_m10a_restore_disposed_without_warnings(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.clock.advance_days(100)
        def dispose(d):
            job = d["tables"]["jobs"][0]
            job.update(status="disposed",
                       unclaimed_on="2026-03-22",
                       disposed_on="2026-06-10",
                       write_off_cents=job["total_cents"]
                       - 2550)  # deposit was collected
            d["tables"]["bikes"][0]["status"] = "disposed"
        self.tampered(dispose, advance_days=100)

    def test_m10a_genuine_disposal_restores(self):
        advance_to_ready(self.s, self.job["id"])
        for advance in (15, 15, 15):
            self.s.clock.advance_days(advance)
            self.s.warn_customer(self.job["id"])
        self.s.mark_unclaimed(self.job["id"])
        self.s.clock.advance_days(29)  # day 74: notice+grace served
        self.s.dispose_job(self.job["id"])
        self.restore_into_fresh(advance_days=74)

    def test_m10b_restore_sale_stock_move_relabelled(self):
        self.s.create_sale([{"sku": "TUBE-700C", "quantity": 2}],
                           customer_id=self.customer["id"])
        def relabel(d):
            for move in d["tables"]["stock_moves"]:
                if move["reason"] == "sale":
                    move.update(reason="adjust", ref_type="",
                                ref_id=0)
        self.tampered(relabel)

    def test_m10c_restore_gift_ledger_target_tampered(self):
        card = self.s.issue_gift_card(10000)
        self.s.record_payment("job", self.job["id"], 2000,
                              method="gift_card",
                              gift_card_id=card["id"])
        def missing(d):
            for entry in d["tables"]["gift_ledger"]:
                if entry["kind"] == "redeem":
                    entry["target_id"] = 999
        self.tampered(missing)
        bike2 = seed_bike(self.s, self.customer["id"], serial="OTH1")
        job2 = make_job(self.s, self.customer["id"], bike2["id"])
        def swapped(d):
            for entry in d["tables"]["gift_ledger"]:
                if entry["kind"] == "redeem":
                    entry["target_id"] = job2["id"]
        self.tampered(swapped)


class MinorTests(ReviewBase):
    def test_minor_idempotency_fingerprints_include_staff_and_ref(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        self.s.settle_account(self.customer["id"], 1000,
                              staff_id=self.sales["id"],
                              reference="till-1",
                              idempotency_key="settle-1")
        with self.assertRaises(BikeDeskError):
            self.s.settle_account(self.customer["id"], 1000,
                                  staff_id=self.senior["id"],
                                  reference="till-1",
                                  idempotency_key="settle-1")
        with self.assertRaises(BikeDeskError):
            self.s.settle_account(self.customer["id"], 1000,
                                  staff_id=self.sales["id"],
                                  reference="till-2",
                                  idempotency_key="settle-1")
        bike2 = seed_bike(self.s, self.customer["id"], serial="IDM1")
        job2 = make_job(self.s, self.customer["id"], bike2["id"])
        self.s.record_payment("job", job2["id"], 1000,
                              reference="card-1",
                              idempotency_key="pay-1")
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", job2["id"], 1000,
                                  reference="card-2",
                                  idempotency_key="pay-1")

    def test_minor_refund_and_settle_reject_inactive_staff(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        self.s.deactivate_staff(self.sales["id"])
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 100,
                          method="account", staff_id=self.sales["id"])
        with self.assertRaises(BikeDeskError):
            self.s.settle_account(self.customer["id"], 100,
                                  staff_id=self.sales["id"])

    def test_minor_collect_deposit_bounds(self):
        with self.assertRaises(BikeDeskError):
            self.s.collect_deposit(self.job["id"], amount_cents=100)
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        self.s.approve_estimate(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.collect_deposit(self.job["id"], amount_cents=2551)
        self.s.collect_deposit(self.job["id"], amount_cents=100)
        self.s.collect_deposit(self.job["id"])  # the remaining 2450
        with self.assertRaises(BikeDeskError):
            self.s.collect_deposit(self.job["id"], amount_cents=1)

    def test_minor_collect_deposit_idempotent_replay(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        self.s.approve_estimate(self.job["id"])
        first = self.s.collect_deposit(self.job["id"],
                                       idempotency_key="dep-1")
        replay = self.s.collect_deposit(self.job["id"],
                                        idempotency_key="dep-1")
        self.assertEqual(replay["id"], first["id"])
        with self.assertRaises(BikeDeskError):
            self.s.collect_deposit(self.job["id"], amount_cents=100,
                                   idempotency_key="dep-1")

    def test_minor_restore_refund_before_payment(self):
        self.s.record_payment("job", self.job["id"], 1000)
        self.s.refund("job", self.job["id"], 1000)
        def swap_dates(d):
            payments = d["tables"]["payments"]
            payments[0]["created_on"] = "2026-03-02"
            payments[1]["created_on"] = "2026-03-01"
        self.tampered(swap_dates)

    def test_minor_gift_refund_returns_to_same_card(self):
        card1 = self.s.issue_gift_card(5000)
        card2 = self.s.issue_gift_card(5000)
        self.s.record_payment("job", self.job["id"], 2000,
                              method="gift_card",
                              gift_card_id=card1["id"])
        with self.assertRaises(BikeDeskError):
            self.s.refund("job", self.job["id"], 2000,
                          method="gift_card",
                          gift_card_id=card2["id"])
        self.s.refund("job", self.job["id"], 2000,
                      method="gift_card", gift_card_id=card1["id"])
        self.assertEqual(self.s.get_gift_card(card1["id"])
                         ["balance_cents"], 5000)

    def test_minor_free_storage_frozen_at_ready(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.update_settings(free_storage_days=365,
                               disposal_notice_days=0)
        self.s.clock.advance_days(20)
        status = self.s.storage_status(self.job["id"])
        self.assertEqual(status["free_storage_days"], 14)
        self.assertEqual(status["due_days_as_of"], 6)
        self.assertEqual(status["disposal_notice_days"], 60)
        self.assertEqual(
            self.s.accrue_storage(self.job["id"])["accrued_cents"],
            3000)

    def test_minor_restore_text_and_owner_coherence(self):
        self.tampered(lambda d: d["tables"]["customers"][0].update(
            name=""))
        self.tampered(lambda d: d["tables"]["customers"][0].update(
            email="not-an-email"))
        self.tampered(lambda d: d["tables"]["customers"][0].update(
            name="Maya\x00Chen"))
        self.tampered(lambda d: d["tables"]["bikes"][0].update(
            status="for_sale"))
        bike2 = seed_bike(self.s, self.customer["id"], serial="OWN1")
        def no_owner(d):
            for bike in d["tables"]["bikes"]:
                if bike["id"] == bike2["id"]:
                    bike["customer_id"] = 0
        self.tampered(no_owner)

    def test_minor_restore_future_ready_and_invoice(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.issue_invoice("job", self.job["id"])
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            ready_on="2027-01-01"))
        self.tampered(lambda d: d["tables"]["invoices"][0].update(
            issued_on="2027-01-01"))

    def test_minor_restore_rework_assignment_without_cycle(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.assign_mechanic(self.job["id"], self.mechanic["id"],
                               stage="brakes")
        self.tampered(lambda d: d["tables"]["assignments"][0].update(
            is_rework=1))

    def test_minor_qc_min_checks_frozen_at_ready(self):
        advance_to_ready(self.s, self.job["id"])  # one passing check
        self.s.update_settings(qc_min_checks=20)
        # Genuine: the gate in force at ready time was 1.
        self.restore_into_fresh()
        # Tampered frozen minimum: the record no longer evidences it.
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            qc_min_checks=20))

    def test_minor_huge_integers_are_clean_errors(self):
        self.tampered(lambda d: d["tables"]["customers"][0].update(
            credit_limit_cents=10 ** 30))
        with self.assertRaises(BikeDeskError):
            self.s.get_customer(10 ** 30)
        with self.assertRaises(BikeDeskError):
            self.s.record_payment("job", self.job["id"], 10 ** 30)

    def test_minor_estimate_approver_recorded(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        job = self.s.approve_estimate(self.job["id"],
                                      approved_by="Maya Chen")
        self.assertEqual(job["estimate_approved_by"], "Maya Chen")
        self.restore_into_fresh()

    def test_minor_report_date_bounds_validated(self):
        reports = Reports(self.s)
        with self.assertRaises(BikeDeskError):
            reports.revenue(date_from="not-a-date")
        with self.assertRaises(BikeDeskError):
            reports.revenue(date_from="2026-03-02",
                            date_to="2026-03-01")
        with self.assertRaises(BikeDeskError):
            reports.expenses_report(date_to="2026-13-01")

    def test_minor_end_of_day_no_account_double_count(self):
        self.s.record_payment("job", self.job["id"], 8500,
                              method="account")
        self.s.settle_account(self.customer["id"], 8500)
        report = Reports(self.s).end_of_day()
        taken = {(row["currency"], row["method"]): row["net_cents"]
                 for row in report["taken_by_currency_method"]}
        self.assertEqual(taken, {("USD", "cash"): 8500})

    def test_minor_csv_formula_escape_round_trips(self):
        self.s.add_customer("=2+5+cmd", phone="555-2222",
                            email="evil@example.com")
        text = export_csv(self.s, "customers")
        self.assertIn("'=2+5+cmd", text)
        fresh = make_service()
        import_csv(fresh, "customers", text)
        names = [c["name"] for c in fresh.list_customers()]
        self.assertIn("=2+5+cmd", names)

    def test_minor_web_csp_and_head_options(self):
        server = serve(self.s, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            for method, expected in (("GET", 200), ("HEAD", 405),
                                     ("OPTIONS", 405)):
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=5)
                conn.request(method, "/")
                response = conn.getresponse()
                response.read()
                self.assertEqual(response.status, expected, method)
                self.assertIn(
                    "default-src 'none'",
                    response.getheader("Content-Security-Policy")
                    or "")
                conn.close()
        finally:
            server.shutdown()
            server.server_close()


class ReverificationTests(ReviewBase):
    """Residual found by independent re-verification: QC and
    assignment dates before intake were accepted by the service
    but rejected by restore, so the shop's own backup broke."""

    def test_qc_and_assignment_dates_cannot_precede_intake(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.mechanic["id"], stage="brakes")
        with self.assertRaises(BikeDeskError):
            self.s.start_assignment(assignment["id"],
                                    started_on="2026-02-01")
        with self.assertRaises(BikeDeskError):
            self.s.finish_assignment(assignment["id"],
                                     finished_on="2026-02-01")
        self.s.advance_job(self.job["id"], "quality_check")
        with self.assertRaises(BikeDeskError):
            self.s.log_qc(self.job["id"], True, True, True, True,
                          True, 95, logged_on="2026-02-01")
        # Intake-day dates remain valid late recording, and the
        # resulting backup restores.
        self.s.finish_assignment(assignment["id"],
                                 finished_on="2026-03-02")
        self.s.log_qc(self.job["id"], True, True, True, True, True,
                      95, logged_on="2026-03-02")
        self.restore_into_fresh()


if __name__ == "__main__":
    unittest.main()
