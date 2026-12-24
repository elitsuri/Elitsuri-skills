import copy
import json
import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     seed_bike, seed_catalog, seed_customer,
                     seed_parts, seed_staff)
from bikedesk.errors import BikeDeskError
from bikedesk.io_csv import (backup_dict, backup_json, export_csv,
                             import_csv, restore)


def rich_service():
    s = make_service()
    seed_catalog(s)
    seed_parts(s)
    senior, _, _ = seed_staff(s)
    customer = seed_customer(s)
    bike = seed_bike(s, customer["id"])
    job = make_job(s, customer["id"], bike["id"])
    from helpers import advance_to_repair
    advance_to_repair(s, job["id"])
    s.consume_parts(job["id"], [{"sku": "CHAIN-11S", "quantity": 1}])
    assignment = s.assign_mechanic(job["id"], senior["id"],
                                   stage="drivetrain")
    s.finish_assignment(assignment["id"], minutes=45)
    # Top up to the raised deposit gate, then QC -> ready.
    shortfall = s.get_job(job["id"])["deposit_shortfall_cents"]
    if shortfall:
        s.record_payment("job", job["id"], shortfall)
    s.advance_job(job["id"], "quality_check")
    s.log_qc(job["id"], True, True, True, True, True, 95)
    s.advance_job(job["id"], "ready")
    card = s.issue_gift_card(10000)
    balance = s.get_job(job["id"])["balance_cents"]
    s.record_payment("job", job["id"], min(balance, 2000),
                     method="gift_card", gift_card_id=card["id"])
    s.issue_invoice("job", job["id"])
    claim = s.file_claim(job["id"], "damage", 5000)
    s.approve_claim(claim["id"], 5000)
    s.create_sale([{"sku": "TUBE-700C", "quantity": 2}],
                  customer_id=customer["id"])
    s.add_shift(senior["id"], "2026-03-02", 540, 1020)
    s.add_expense("parts", "Restock", 10000)
    s.create_reminder(bike["id"], "2026-09-01")
    return s


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        seed_parts(self.s)
        seed_staff(self.s)
        seed_customer(self.s)

    def test_export_customers(self):
        text = export_csv(self.s, "customers")
        self.assertIn("name,phone,email", text)
        self.assertIn("Maya Chen", text)

    def test_export_formula_injection_escaped(self):
        self.s.add_customer("=2+5+cmd", phone="555-2222",
                            email="evil@example.com")
        text = export_csv(self.s, "customers")
        self.assertIn("'=2+5+cmd", text)
        self.assertNotIn("\n=2+5", text)

    def test_export_plus_minus_at_escaped(self):
        for index, name in enumerate(("+plus", "-minus", "@at")):
            self.s.add_customer(name, phone=f"555-333{index}",
                                email=f"c{index}@example.com")
        text = export_csv(self.s, "customers")
        for name in ("'+plus", "'-minus", "'@at"):
            self.assertIn(name, text)

    def test_import_customers_round_trip(self):
        text = export_csv(self.s, "customers")
        fresh = make_service()
        result = import_csv(fresh, "customers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(fresh.list_customers()[0]["name"],
                         "Maya Chen")

    def test_import_all_or_nothing(self):
        text = ("name,phone,email\n"
                "Good One,555-1000,good@example.com\n"
                "Bad One,555-1001,not-an-email\n")
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "customers", text)
        names = [c["name"] for c in self.s.list_customers()]
        self.assertNotIn("Good One", names)

    def test_import_unknown_column_rejected(self):
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "customers",
                       "name,password\nX,secret\n")

    def test_import_duplicate_column_rejected(self):
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "customers", "name,name\nX,Y\n")

    def test_import_non_integer_money_rejected(self):
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "parts",
                       "sku,name,price_cents\nX-1,Thing,10.50\n")

    def test_import_parts_and_bikes(self):
        result = import_csv(
            self.s, "parts",
            "sku,name,category,stock,price_cents\n"
            "NEW-1,New part,brake,5,1000\n")
        self.assertEqual(result["imported"], 1)
        customer = self.s.list_customers()[0]
        result = import_csv(
            self.s, "bikes",
            "customer_id,serial_number,brand\n"
            f"{customer['id']},SER123,Trek\n")
        self.assertEqual(result["imported"], 1)

    def test_import_empty_rejected(self):
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "customers", "")

    def test_unknown_entity_rejected(self):
        with self.assertRaises(BikeDeskError):
            export_csv(self.s, "jobs")
        with self.assertRaises(BikeDeskError):
            import_csv(self.s, "jobs", "a\n1\n")


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.s = rich_service()
        self.backup = backup_dict(self.s)

    def restore_tampered(self, mutate):
        data = copy.deepcopy(self.backup)
        mutate(data)
        fresh = make_service()
        with self.assertRaises(BikeDeskError):
            restore(fresh, json.dumps(data))

    def test_round_trip(self):
        fresh = make_service()
        result = restore(fresh, backup_json(self.s))
        self.assertTrue(result["restored"])
        self.assertEqual(fresh.get_job(1)["status"], "ready")
        self.assertEqual(fresh.get_part(1)["stock"], 23)

    def test_restore_replaces_existing_data(self):
        other = make_service()
        seed_customer(other, name="Someone Else", phone="555-0000",
                      email="else@example.com")
        restore(other, backup_json(self.s))
        names = [c["name"] for c in other.list_customers()]
        self.assertEqual(names, ["Maya Chen"])

    def test_foreign_marker_rejected(self):
        self.restore_tampered(lambda d: d.update(app="other-app"))

    def test_unknown_top_level_field_rejected(self):
        self.restore_tampered(lambda d: d.update(extra=1))

    def test_missing_table_rejected(self):
        self.restore_tampered(lambda d: d["tables"].pop("jobs"))

    def test_unknown_table_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"].update(secrets=[]))

    def test_unknown_row_field_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["customers"][0].update(admin=1))

    def test_missing_row_field_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["customers"][0].pop("email"))

    def test_bool_as_int_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["customers"][0].update(
                credit_limit_cents=True))

    def test_float_money_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["jobs"][0].update(
                total_cents=11999.0))

    def test_nan_rejected(self):
        text = backup_json(self.s).replace('"total_cents": 11999',
                                           '"total_cents": NaN')
        with self.assertRaises(BikeDeskError):
            restore(make_service(), text)

    def test_duplicate_json_key_rejected(self):
        text = '{"app": "bikedesk-pro", "app": "bikedesk-pro"}'
        with self.assertRaises(BikeDeskError):
            restore(make_service(), text)

    def test_negative_money_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["parts"][0].update(price_cents=-1))

    def test_dangling_reference_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["jobs"][0].update(bike_id=999))

    def test_duplicate_serial_variant_rejected(self):
        def mutate(d):
            bike = copy.deepcopy(d["tables"]["bikes"][0])
            bike["id"] = 99
            bike["tag_code"] = "BIK-000099"
            bike["serial_number"] = "wtu 123456a"
            d["tables"]["bikes"].append(bike)
            for counter in d["tables"]["counters"]:
                if counter["name"] == "bike_tag":
                    counter["value"] = 99
        self.restore_tampered(mutate)

    def test_job_total_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["jobs"][0].update(total_cents=1))

    def test_deposit_due_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["jobs"][0].update(
                deposit_due_cents=0))

    def test_gift_balance_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["gift_cards"][0].update(
                balance_cents=999999))

    def test_gift_ledger_tamper_rejected(self):
        def mutate(d):
            for entry in d["tables"]["gift_ledger"]:
                if entry["kind"] == "redeem":
                    entry["delta_cents"] = -1
                    entry["balance_after_cents"] = 9999
        self.restore_tampered(mutate)

    def test_invoice_gross_tamper_rejected(self):
        def mutate(d):
            invoice = d["tables"]["invoices"][0]
            invoice["gross_cents"] += 100
            invoice["net_cents"] += 100
        self.restore_tampered(mutate)

    def test_invoice_vat_split_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["invoices"][0].update(vat_cents=5))

    def test_claim_cap_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["claims"][0].update(
                cap_cents=99999999))

    def test_claim_approved_over_cap_rejected(self):
        def mutate(d):
            claim = d["tables"]["claims"][0]
            claim["claimed_cents"] = 99999999
            claim["approved_cents"] = 99999999
        self.restore_tampered(mutate)

    def test_stock_chain_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["parts"][0].update(stock=100))

    def test_stock_move_balance_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["stock_moves"][0].update(
                balance_after=0))

    def test_qc_verdict_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["qc_checks"][0].update(passed=0))

    def test_qc_epoch_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["jobs"][0].update(qc_epoch=5))

    def test_settings_incomplete_rejected(self):
        def mutate(d):
            d["tables"]["settings"] = [
                r for r in d["tables"]["settings"]
                if r["key"] != "deposit_percent"]
        self.restore_tampered(mutate)

    def test_settings_invalid_value_rejected(self):
        def mutate(d):
            for row in d["tables"]["settings"]:
                if row["key"] == "deposit_percent":
                    row["value"] = "900"
        self.restore_tampered(mutate)

    def test_counter_below_issued_rejected(self):
        def mutate(d):
            for counter in d["tables"]["counters"]:
                if counter["name"] == "invoice":
                    counter["value"] = 0
        self.restore_tampered(mutate)

    def test_payment_over_balance_rejected(self):
        def mutate(d):
            payment = copy.deepcopy(d["tables"]["payments"][0])
            payment["id"] = 999
            payment["amount_cents"] = 999999
            payment["method"] = "cash"
            payment["gift_card_id"] = 0
            d["tables"]["payments"].append(payment)
        self.restore_tampered(mutate)

    def test_sale_total_tamper_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["sales"][0].update(total_cents=1))

    def test_assignment_on_unrepaired_job_rejected(self):
        self.restore_tampered(
            lambda d: d["tables"]["jobs"][0].update(
                reached_repair=0, status="intake"))

    def test_retired_identifier_live_again_rejected(self):
        def mutate(d):
            d["tables"]["retired_identifiers"].append(
                {"id": 999, "kind": "serial", "value": "WTU123456A"})
        self.restore_tampered(mutate)

    def test_restore_merges_counter_high_water(self):
        # Issue an invoice in the target, then restore an older
        # backup: the next invoice number must not be reissued.
        target = rich_service()
        target.issue_invoice("sale", 1)
        numbers_before = {i["number"]
                          for i in target.list_invoices()}
        restore(target, backup_json(self.s))
        # Sale 1 is fully invoiced in the backup? No: backup sale is
        # uninvoiced, so a fresh invoice gets a new number.
        invoice = target.issue_invoice("sale", 1)
        self.assertNotIn(invoice["number"], numbers_before)

    def test_restore_honours_target_retired_identifiers(self):
        target = rich_service()
        card = target.issue_gift_card(500, code="RETIRED1")
        target.cancel_gift_card(card["id"])
        data = copy.deepcopy(self.backup)
        # Sneak the retired code back in as an active card.
        sneaky = copy.deepcopy(data["tables"]["gift_cards"][0])
        sneaky["id"] = 99
        sneaky["code"] = "retired 001"
        sneaky["code_norm"] = "RETIRED1"
        data["tables"]["gift_cards"].append(sneaky)
        ledger = copy.deepcopy(data["tables"]["gift_ledger"][0])
        ledger["id"] = 999
        ledger["gift_card_id"] = 99
        ledger["delta_cents"] = sneaky["initial_cents"]
        ledger["balance_after_cents"] = sneaky["balance_cents"]
        # Make the sneaky card internally consistent.
        sneaky["balance_cents"] = sneaky["initial_cents"]
        ledger["balance_after_cents"] = sneaky["initial_cents"]
        data["tables"]["gift_ledger"].append(ledger)
        with self.assertRaises(BikeDeskError):
            restore(target, json.dumps(data))

    def test_failed_restore_leaves_database_untouched(self):
        target = rich_service()
        before = target.get_job(1)["total_cents"]
        data = copy.deepcopy(self.backup)
        data["tables"]["jobs"][0]["total_cents"] = 1
        with self.assertRaises(BikeDeskError):
            restore(target, json.dumps(data))
        self.assertEqual(target.get_job(1)["total_cents"], before)


if __name__ == "__main__":
    unittest.main()
