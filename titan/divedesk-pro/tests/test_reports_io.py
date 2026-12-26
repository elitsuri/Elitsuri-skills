"""Reports, CSV import/export, backup/restore validation."""
import hashlib
import json
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from divedesk import Reports
from divedesk.errors import ValidationError
from divedesk.io_csv import (
    backup_to_json, export_backup, export_customers_csv,
    export_equipment_csv, export_products_csv, import_customers_csv,
    import_equipment_csv, import_products_csv, restore_backup,
)


def _reseal(payload):
    payload = {k: v for k, v in payload.items() if k != "checksum"}
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode()
    payload["checksum"] = hashlib.sha256(canonical).hexdigest()
    return payload


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.reports = Reports(self.svc)
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)
        self.instructor, self.guide, self.tech = seed_staff(self.svc)

    def test_summary_counts(self):
        summary = self.reports.summary()
        self.assertEqual(summary["counts"]["customers"], 1)
        self.assertEqual(summary["counts"]["equipment"], 8)

    def test_revenue_by_category_excludes_deposits(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 2500,
                                method="card")
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        self.svc.record_payment("sale", sale["id"], 999)
        fill = self.svc.create_fill(self.fleet["tank"]["id"])
        self.svc.record_payment("fill", fill["id"], 800)
        revenue = self.reports.revenue_by_category()
        self.assertEqual(revenue["rentals"], 2500)
        self.assertEqual(revenue["retail"], 999)
        self.assertEqual(revenue["tank_fills"], 800)
        self.assertEqual(revenue["total_cents"], 4299)

    def test_daily_revenue(self):
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        self.svc.record_payment("sale", sale["id"], 999)
        days = self.reports.daily_revenue(days=3)
        self.assertEqual(len(days), 3)
        self.assertEqual(days[-1]["total_cents"], 999)
        self.assertEqual(days[-1]["by_category"]["retail"], 999)
        self.assertEqual(days[0]["total_cents"], 0)

    def test_fleet_utilization(self):
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["bcd"]["id"])
        self.svc.clock.advance(days=1)
        result = self.reports.fleet_utilization(days=10)
        self.assertEqual(result["overall"]["equipment"], 8)
        self.assertGreater(result["by_type"]["bcd"]
                           ["utilization_bps"], 0)
        self.assertEqual(result["by_type"]["tank"]
                         ["utilization_bps"], 0)

    def test_overdue_report_with_contact(self):
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["bcd"]["id"])
        self.svc.clock.advance(hours=30)
        overdue = self.reports.overdue_rentals()
        self.assertEqual(len(overdue), 1)
        self.assertEqual(overdue[0]["phone"], "555-0111")
        self.assertEqual(overdue[0]["items_out"], ["BCD-001"])

    def test_service_due_report(self):
        seed_equipment(self.svc, "REG-OLD", "regulator",
                       service_due_on="2026-01-01")
        seed_equipment(self.svc, "REG-NONE", "regulator",
                       last_service_on=None, service_due_on=None)
        due = {row["asset_code"]: row["reasons"]
               for row in self.reports.service_due()}
        self.assertIn("service_overdue", due["REG-OLD"])
        self.assertIn("no_service_record", due["REG-NONE"])

    def test_tank_tests_due_report(self):
        seed_equipment(self.svc, "TNK-OLD", "tank",
                       vip_expires_on="2026-01-01",
                       hydro_expires_on=None)
        rows = {row["asset_code"]: row["issues"]
                for row in self.reports.tank_tests_due()}
        self.assertIn("vip_expired", rows["TNK-OLD"])
        self.assertIn("hydro_unrecorded", rows["TNK-OLD"])

    def test_fill_station_log(self):
        self.svc.create_fill(self.fleet["tank"]["id"])
        self.svc.create_fill(
            self.fleet["tank"]["id"], gas_type="nitrox",
            o2_percent_x10=320, measured_o2_x10=320,
            customer_id=self.customer["id"],
            filled_by_id=self.tech["id"])
        log = self.reports.fill_station_log(days=7)
        self.assertEqual(log["total_fills"], 2)
        self.assertEqual(log["by_gas"]["nitrox"]["total_cents"],
                         1400)

    def test_payroll(self):
        self.svc.seed_service_catalog()
        job = self.svc.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Reg set", services=["REG-ANNUAL"],
            technician_id=self.tech["id"])
        self.svc.log_labor(job["id"], 90)
        payroll = self.reports.payroll()
        tech = next(r for r in payroll["staff"]
                    if r["staff_id"] == self.tech["id"])
        self.assertEqual(tech["labor_minutes"], 90)
        self.assertEqual(tech["labor_pay_cents"], 4800)

    def test_technician_workload(self):
        self.svc.seed_service_catalog()
        self.svc.create_job(
            customer_id=self.customer["id"],
            customer_equipment="Reg set", services=["REG-ANNUAL"],
            technician_id=self.tech["id"])
        workload = self.reports.technician_workload()
        self.assertEqual(workload[0]["open_jobs"], 1)

    def test_outstanding_balances(self):
        make_rental(self.svc, self.customer["id"],
                    self.fleet["bcd"]["id"])
        sale = self.svc.create_sale([{"sku": "MASK-CLR"}])
        outstanding = self.reports.outstanding_balances()
        balances = {(r["ref_type"], r["ref_id"]): r["balance_cents"]
                    for r in outstanding}
        self.assertEqual(balances[("sale", sale["id"])], 8999)
        self.assertEqual(len(outstanding), 2)

    def test_deposits_held(self):
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["bcd"]["id"])
        held = self.reports.deposits_held()
        self.assertEqual(held["total_cents"], 20000)

    def test_gift_card_liability_and_breakage(self):
        self.svc.issue_gift_card(10000)
        expired = self.svc.issue_gift_card(
            5000, code="OLD-1", expires_on="2026-12-21")
        self.svc.clock.advance(days=3)
        result = self.reports.gift_card_liability()
        self.assertEqual(result["liability_cents"], 10000)
        self.assertEqual(result["breakage_cents"], 5000)

    def test_top_customers(self):
        sale = self.svc.create_sale(
            [{"sku": "MASK-CLR"}], customer_id=self.customer["id"])
        self.svc.record_payment("sale", sale["id"], 8999)
        top = self.reports.top_customers()
        self.assertEqual(top[0]["name"], "Maya Chen")
        self.assertEqual(top[0]["spent_cents"], 8999)

    def test_equipment_profitability(self):
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["bcd"]["id"])
        rows = {r["asset_code"]: r
                for r in self.reports.equipment_profitability()}
        self.assertEqual(rows["BCD-001"]["rental_revenue_cents"],
                         2500)
        self.assertEqual(rows["BCD-001"]["net_cents"], 2500 - 42000)

    def test_course_and_trip_occupancy(self):
        course = self.svc.create_course(
            "OW-1", "open_water", self.instructor["id"], capacity=4,
            price_cents=45000, starts_on="2027-01-10")
        student = seed_customer(self.svc, name="Ada",
                                email="ada@example.com",
                                cert_level="none")
        self.svc.enroll(course["id"], student["id"])
        fill = self.reports.course_fill_rates()[0]
        self.assertEqual(fill["fill_bps"], 2500)
        trip = self.svc.create_trip(
            "Reef", self.guide["id"], "2026-12-21T08:00:00+00:00",
            "2026-12-21T12:00:00+00:00", capacity=10,
            price_per_seat_cents=8500)
        passengers = [
            seed_customer(self.svc, name=f"P{i}",
                          email=f"p{i}@example.com")["id"]
            for i in range(4)]
        self.svc.book_trip(trip["id"], self.customer["id"], seats=5,
                           passenger_customer_ids=passengers)
        occupancy = self.reports.trip_occupancy()[0]
        self.assertEqual(occupancy["occupancy_bps"], 5000)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_customer(self.svc)
        seed_fleet(self.svc)
        seed_products(self.svc)

    def test_customers_round_trip(self):
        text = export_customers_csv(self.svc)
        other = make_service()
        result = import_customers_csv(other, text)
        self.assertEqual(result["imported"], 1)
        customer = other.list_customers()[0]
        self.assertEqual(customer["cert_level"],
                         "advanced_open_water")
        self.assertTrue(customer["nitrox_certified"])
        self.assertTrue(customer["waiver_signed"])

    def test_equipment_round_trip(self):
        text = export_equipment_csv(self.svc)
        other = make_service()
        result = import_equipment_csv(other, text)
        self.assertEqual(result["imported"], 8)
        tank = other.find_equipment("TNK-001")
        self.assertEqual(tank["vip_expires_on"], "2027-03-01")
        self.assertEqual(tank["tank_volume_l_x10"], 120)

    def test_products_round_trip(self):
        text = export_products_csv(self.svc)
        other = make_service()
        self.assertEqual(import_products_csv(other, text)["imported"],
                         3)
        self.assertEqual(other.find_product("MASK-CLR")["stock"], 12)

    def test_formula_injection_neutralized(self):
        self.svc.add_customer("=2+5+cmd|' /C calc'!A0",
                              email="evil@example.com")
        text = export_customers_csv(self.svc)
        self.assertIn("'=2+5", text)
        other = make_service()
        import_customers_csv(other, text)
        names = [c["name"] for c in other.list_customers()]
        self.assertIn("=2+5+cmd|' /C calc'!A0", names)

    def test_import_bom_and_minimal_columns(self):
        text = "\ufeffname,cert_level\nAda Novak,none\n"
        result = import_customers_csv(self.svc, text)
        self.assertEqual(result["imported"], 1)

    def test_import_all_or_nothing_with_row_number(self):
        text = ("name,email\nGood,good@example.com\n"
                "Bad,not-an-email\n")
        with self.assertRaises(ValidationError) as ctx:
            import_customers_csv(self.svc, text)
        self.assertIn("row 3", str(ctx.exception))
        self.assertEqual(len(self.svc.list_customers()), 1)

    def test_import_unknown_column_rejected(self):
        with self.assertRaises(ValidationError):
            import_customers_csv(self.svc, "name,password\nAda,x\n")

    def test_import_missing_required_column(self):
        with self.assertRaises(ValidationError):
            import_equipment_csv(self.svc, "asset_code\nBCD-1\n")

    def test_import_bad_integer_row_error(self):
        with self.assertRaises(ValidationError) as ctx:
            import_products_csv(
                self.svc, "sku,name,stock\nX-1,Thing,many\n")
        self.assertIn("row 2", str(ctx.exception))


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        seed_products(self.svc)
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.record_payment("rental", rental["id"], 1000,
                                method="card")
        self.svc.create_invoice("rental", rental["id"])
        card = self.svc.issue_gift_card(10000)
        sale = self.svc.create_sale([{"sku": "DEFOG-30"}])
        self.svc.redeem_gift_card(card["code"], "sale", sale["id"],
                                  999)

    def test_backup_restore_round_trip(self):
        payload = backup_to_json(self.svc)
        other = make_service()
        result = restore_backup(other, payload)
        self.assertTrue(result["restored"])
        self.assertEqual(len(other.list_customers()), 1)
        self.assertEqual(other.list_rentals()[0]["paid_cents"], 1000)
        self.assertEqual(
            other.get_gift_card("GIFT-000001")["balance_cents"],
            9001)

    def test_restore_replaces_existing_data(self):
        payload = export_backup(self.svc)
        other = make_service()
        seed_customer(other, name="Someone Else",
                      email="else@example.com")
        restore_backup(other, payload)
        names = [c["name"] for c in other.list_customers()]
        self.assertEqual(names, ["Maya Chen"])

    def test_checksum_tamper_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["customers"][0]["name"] = "Mallory"
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), payload)

    def test_resealed_money_tamper_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["rentals"][0]["total_cents"] += 100000
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_payment_overpay_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["payments"].append({
            "id": 999, "ref_type": "rental", "ref_id": 1,
            "kind": "charge", "method": "cash",
            "amount_cents": 999999, "gift_card_code": "",
            "notes": "", "created_at": "2026-12-20T10:00:00+00:00"})
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_reference_tamper_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["rentals"][0]["customer_id"] = 999
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_gift_balance_tamper_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["gift_cards"][0]["balance_cents"] = 99999
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_stock_tamper_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["products"][0]["stock"] = 999
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_equipment_state_tamper_rejected(self):
        payload = export_backup(self.svc)
        for row in payload["tables"]["equipment"]:
            if row["asset_code"] == "BCD-001":
                row["status"] = "available"  # but it is checked out
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_counter_behind_rejected(self):
        payload = export_backup(self.svc)
        for row in payload["tables"]["counters"]:
            if row["name"] == "invoice":
                row["value"] = 0
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_resealed_enum_tamper_rejected(self):
        payload = export_backup(self.svc)
        payload["tables"]["equipment"][0]["equip_type"] = "scooter"
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_counters_never_move_backwards(self):
        payload = export_backup(self.svc)
        other = make_service()
        customer = seed_customer(other)
        fleet = seed_fleet(other)
        # Burn invoice numbers 1..3 in the target database.
        for _ in range(3):
            sale = other.create_sale([{"sku": "DEFOG-30"}]) \
                if other.list_products() else None
            if sale is None:
                seed_products(other)
                sale = other.create_sale([{"sku": "DEFOG-30"}])
            other.create_invoice("sale", sale["id"])
        restore_backup(other, payload)
        sale = other.create_sale([{"sku": "DEFOG-30"}])
        invoice = other.create_invoice("sale", sale["id"])
        self.assertEqual(invoice["number"], "INV-000004")

    def test_wrong_app_rejected(self):
        payload = export_backup(self.svc)
        payload["app"] = "skidesk-pro"
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), _reseal(payload))

    def test_garbage_rejected(self):
        with self.assertRaises(ValidationError):
            restore_backup(make_service(), "not json at all")


if __name__ == "__main__":
    unittest.main()
