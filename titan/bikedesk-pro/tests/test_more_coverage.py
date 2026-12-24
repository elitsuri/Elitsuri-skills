import copy
import json
import unittest

from helpers import (advance_to_ready, advance_to_repair, make_job,
                     make_service, seed_bike, seed_catalog,
                     seed_customer, seed_parts, seed_staff)
from bikedesk import Reports
from bikedesk.errors import BikeDeskError
from bikedesk.io_csv import backup_dict, export_csv, import_csv, restore
from test_io_backup import rich_service


class MoreDomainTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        self.senior, self.mechanic, self.sales = seed_staff(self.s)
        self.customer = seed_customer(self.s)
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])

    def test_zero_deposit_percent_allows_repair(self):
        self.s.update_settings(deposit_percent=0)
        bike = seed_bike(self.s, self.customer["id"], serial="ZD1")
        job = make_job(self.s, self.customer["id"], bike["id"])
        self.s.advance_job(job["id"], "diagnosed")
        self.s.set_estimate(job["id"], 8500)
        approved = self.s.approve_estimate(job["id"])
        self.assertEqual(approved["deposit_due_cents"], 0)
        self.s.advance_job(job["id"], "in_repair")

    def test_full_deposit_percent(self):
        self.s.update_settings(deposit_percent=100)
        bike = seed_bike(self.s, self.customer["id"], serial="FD1")
        job = make_job(self.s, self.customer["id"], bike["id"])
        self.s.advance_job(job["id"], "diagnosed")
        self.s.set_estimate(job["id"], 8500)
        self.assertEqual(
            self.s.approve_estimate(job["id"])["deposit_due_cents"],
            8500)

    def test_estimate_above_total_deposit_basis(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 20000)
        job = self.s.approve_estimate(self.job["id"])
        self.assertEqual(job["deposit_due_cents"], 6000)

    def test_collect_deposit_twice_second_rejected(self):
        self.s.advance_job(self.job["id"], "diagnosed")
        self.s.set_estimate(self.job["id"], 8500)
        self.s.approve_estimate(self.job["id"])
        self.s.collect_deposit(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.collect_deposit(self.job["id"])

    def test_job_list_filters(self):
        self.assertEqual(len(self.s.list_jobs(status="intake")), 1)
        self.assertEqual(len(self.s.list_jobs(
            customer_id=self.customer["id"])), 1)
        with self.assertRaises(BikeDeskError):
            self.s.list_jobs(status="bogus")

    def test_bike_list_filters(self):
        self.s.add_bike(serial_number="SHOP9", status="for_sale")
        self.assertEqual(len(self.s.list_bikes(status="for_sale")), 1)
        self.assertEqual(len(self.s.list_bikes(
            customer_id=self.customer["id"])), 1)

    def test_part_list_category_filter(self):
        brakes = self.s.list_parts(category="brake")
        self.assertTrue(all(p["category"] == "brake" for p in brakes))
        with self.assertRaises(BikeDeskError):
            self.s.list_parts(category="paint")

    def test_assignment_currency_mismatch(self):
        euro = self.s.add_staff("Euro", currency="EUR")
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"], euro["id"])

    def test_assignment_bad_stage(self):
        advance_to_repair(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.assign_mechanic(self.job["id"], self.senior["id"],
                                   stage="painting")

    def test_shift_list_filters_and_delete(self):
        shift = self.s.add_shift(self.senior["id"], "2026-03-02",
                                 540, 600)
        self.assertEqual(len(self.s.list_shifts(
            date_from="2026-03-01", date_to="2026-03-02")), 1)
        self.s.delete_shift(shift["id"])
        self.assertEqual(self.s.list_shifts(), [])

    def test_payroll_future_assignment_excluded(self):
        advance_to_repair(self.s, self.job["id"])
        assignment = self.s.assign_mechanic(
            self.job["id"], self.senior["id"], stage="general")
        self.s.finish_assignment(assignment["id"])
        rows = self.s.payroll("2026-02-01", "2026-02-28")
        self.assertEqual(rows, [])

    def test_sale_return_gift_refund_bucket(self):
        card = self.s.issue_gift_card(10000)
        sale = self.s.create_sale([{"sku": "HELMET-M", "quantity": 1}],
                                  customer_id=self.customer["id"])
        self.s.record_payment("sale", sale["id"], sale["total_cents"],
                              method="gift_card",
                              gift_card_id=card["id"])
        with self.assertRaises(BikeDeskError):
            self.s.return_sale_line(sale["id"], sale["lines"][0]["id"],
                                    1, refund_method="cash")
        result = self.s.return_sale_line(
            sale["id"], sale["lines"][0]["id"], 1,
            refund_method="gift_card", gift_card_id=card["id"])
        self.assertEqual(result["refund_cents"], 7999)
        self.assertEqual(self.s.get_gift_card(card["id"])
                         ["balance_cents"], 10000)

    def test_sale_on_account_and_settle_with_gift(self):
        sale = self.s.create_sale([{"sku": "HELMET-M", "quantity": 1}],
                                  customer_id=self.customer["id"])
        self.s.record_payment("sale", sale["id"], sale["total_cents"],
                              method="account")
        card = self.s.issue_gift_card(10000)
        self.s.settle_account(self.customer["id"], 7999,
                              method="gift_card",
                              gift_card_id=card["id"])
        self.assertEqual(self.s.account_balance(self.customer["id"]),
                         0)

    def test_invoice_partial_then_credit_then_reissue(self):
        self.s.issue_invoice("job", self.job["id"], amount_cents=4000)
        self.s.credit_note("job", self.job["id"], 1000)
        invoice = self.s.issue_invoice("job", self.job["id"])
        self.assertEqual(invoice["gross_cents"], 5500)

    def test_claim_investigate_then_approve(self):
        claim = self.s.file_claim(self.job["id"], "damage", 5000)
        self.s.investigate_claim(claim["id"])
        approved = self.s.approve_claim(claim["id"], 4000)
        self.assertEqual(approved["status"], "approved")

    def test_storage_fee_rate_frozen_per_accrual(self):
        advance_to_ready(self.s, self.job["id"])
        self.s.clock.advance_days(20)
        self.s.accrue_storage(self.job["id"])
        self.s.update_settings(storage_fee_cents_per_day=900)
        self.s.clock.advance_days(2)
        result = self.s.accrue_storage(self.job["id"])
        self.assertEqual(result["accrued_cents"], 1800)
        self.assertEqual(result["storage_cents"], 3000 + 1800)

    def test_warn_before_ready_date_rejected(self):
        advance_to_ready(self.s, self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.warn_customer(self.job["id"],
                                 warned_on="2026-03-01")

    def test_reminder_for_shop_bike(self):
        bike = self.s.add_bike(serial_number="SHOPR", status="for_sale")
        reminder = self.s.create_reminder(bike["id"], "2026-04-01")
        self.assertEqual(reminder["customer_id"], 0)

    def test_expense_report_by_category(self):
        self.s.add_expense("parts", "Chains", 10000)
        self.s.add_expense("parts", "Pads", 5000)
        self.s.add_expense("rent", "Rent", 150000)
        report = Reports(self.s).expenses_report()
        by_category = {r["category"]: r["total_cents"]
                       for r in report["by_category"]}
        self.assertEqual(by_category, {"parts": 15000,
                                       "rent": 150000})

    def test_gift_report_liability(self):
        self.s.issue_gift_card(10000)
        self.s.issue_gift_card(5000, currency="EUR")
        report = Reports(self.s).gift_cards_report()
        self.assertEqual(report["liability_by_currency"],
                         {"USD": 10000, "EUR": 5000})

    def test_qc_report_counts_rework(self):
        advance_to_repair(self.s, self.job["id"])
        self.s.advance_job(self.job["id"], "quality_check")
        self.s.log_qc(self.job["id"], False, True, True, True, True,
                      50)
        self.s.advance_job(self.job["id"], "in_repair")
        report = Reports(self.s).qc_report()
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["total_reworks"], 1)

    def test_csv_round_trip_each_entity(self):
        for entity in ("customers", "staff", "labor", "parts",
                       "expenses"):
            text = export_csv(self.s, entity)
            fresh = make_service()
            if entity == "expenses":
                self.s.add_expense("parts", "X", 100)
                text = export_csv(self.s, entity)
            result = import_csv(fresh, entity, text)
            self.assertGreaterEqual(result["imported"], 1, entity)

    def test_csv_import_wrong_arity_rejected(self):
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "customers",
                       "name,phone,email\nOnly,Two\n")


class MoreBackupTamperTests(unittest.TestCase):
    def setUp(self):
        self.s = rich_service()
        self.backup = backup_dict(self.s)

    def tampered(self, mutate):
        data = copy.deepcopy(self.backup)
        mutate(data)
        with self.assertRaises(BikeDeskError):
            restore(make_service(), json.dumps(data))

    def test_bad_enum_rejected(self):
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            status="flying"))

    def test_bad_currency_rejected(self):
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            currency="US"))

    def test_duplicate_id_rejected(self):
        def mutate(d):
            row = copy.deepcopy(d["tables"]["customers"][0])
            row["email"] = "other@example.com"
            row["phone"] = "555-9999"
            d["tables"]["customers"].append(row)
        self.tampered(mutate)

    def test_unknown_counter_rejected(self):
        self.tampered(lambda d: d["tables"]["counters"].append(
            {"name": "secrets", "value": 1}))

    def test_unknown_retired_kind_rejected(self):
        self.tampered(lambda d: d["tables"]["retired_identifiers"]
                      .append({"id": 99, "kind": "password",
                               "value": "X1"}))

    def test_future_payment_date_rejected(self):
        self.tampered(lambda d: d["tables"]["payments"][0].update(
            created_on="2027-01-01"))

    def test_shift_overlap_tamper_rejected(self):
        def mutate(d):
            shift = copy.deepcopy(d["tables"]["shifts"][0])
            shift["id"] = 99
            d["tables"]["shifts"].append(shift)
        self.tampered(mutate)

    def test_shift_minutes_tamper_rejected(self):
        self.tampered(lambda d: d["tables"]["shifts"][0].update(
            minutes=1))

    def test_reminder_customer_tamper_rejected(self):
        def mutate(d):
            d["tables"]["customers"].append({
                **copy.deepcopy(d["tables"]["customers"][0]),
                "id": 99, "email": "x@example.com",
                "phone": "555-8888"})
            d["tables"]["reminders"][0]["customer_id"] = 99
        self.tampered(mutate)

    def test_expense_zero_amount_rejected(self):
        self.tampered(lambda d: d["tables"]["expenses"][0].update(
            amount_cents=0))

    def test_idempotency_fingerprint_tamper_rejected(self):
        def mutate(d):
            d["tables"]["idempotency_keys"].append({
                "id": 99, "key": "k1", "operation": "payment",
                "fingerprint": "not-hex", "result_id": 1,
                "created_at": "2026-03-02T10:00:00+00:00"})
        self.tampered(mutate)

    def test_account_balance_over_limit_tamper_rejected(self):
        def mutate(d):
            d["tables"]["customers"][0]["credit_limit_cents"] = 0
            d["tables"]["payments"].append({
                **copy.deepcopy(d["tables"]["payments"][0]),
                "id": 999, "kind": "payment", "method": "account",
                "gift_card_id": 0, "amount_cents": 1})
        self.tampered(mutate)

    def test_ready_without_qc_pass_rejected(self):
        def mutate(d):
            d["tables"]["qc_checks"] = []
        self.tampered(mutate)

    def test_delivered_unpaid_tamper_rejected(self):
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            status="delivered", delivered_on="2026-03-02"))

    def test_cancelled_holding_money_rejected(self):
        self.tampered(lambda d: d["tables"]["jobs"][0].update(
            status="cancelled", cancelled_on="2026-03-02"))

    def test_sale_return_share_tamper_rejected(self):
        def mutate(d):
            line = d["tables"]["sale_lines"][0]
            line["returned_quantity"] = 1
            line["returned_cents"] = 1
            sale = d["tables"]["sales"][0]
            sale["returned_cents"] = 1
            sale["total_cents"] -= 1
            sale["status"] = "partially_returned"
        self.tampered(mutate)

    def test_storage_fee_math_tamper_rejected(self):
        def mutate(d):
            d["tables"]["storage_fees"].append({
                "id": 99, "job_id": 1, "as_of": "2026-03-02",
                "days_charged": 2, "fee_cents_per_day": 500,
                "amount_cents": 1,
                "created_at": "2026-03-02T10:00:00+00:00"})
            job = d["tables"]["jobs"][0]
            job["storage_cents"] += 1
            job["total_cents"] += 1
        self.tampered(mutate)

    def test_schema_version_tamper_rejected(self):
        self.tampered(lambda d: d.update(schema_version=99))

    def test_settings_foreign_marker_rejected(self):
        def mutate(d):
            for row in d["tables"]["settings"]:
                if row["key"] == "app_marker":
                    row["value"] = "other-app"
        self.tampered(mutate)


if __name__ == "__main__":
    unittest.main()
