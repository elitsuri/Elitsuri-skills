import json
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from skidesk import Reports, ValidationError
from skidesk import io_csv


def busy_shop():
    s = make_service()
    customer = seed_customer(s)
    other = seed_customer(s, "Bob Martin")
    fleet = seed_fleet(s)
    tech, _senior = seed_staff(s)
    seed_products(s)
    s.seed_service_catalog()
    rental = checked_out_rental(s, customer["id"], fleet["skis"]["id"],
                                hours=24)
    s.record_payment("rental", rental["id"], 4000)
    job = s.create_job(customer_id=customer["id"],
                       customer_equipment="Skis",
                       services=[{"code": "WAX"}],
                       technician_id=tech["id"])
    s.log_labor(job["id"], 30)
    s.record_payment("job", job["id"], 2500)
    sale = s.create_sale([{"sku": "GLV-M"}],
                         customer_id=other["id"])
    s.record_payment("sale", sale["id"], sale["total_cents"])
    return s, customer, fleet, tech


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.s, self.customer, self.fleet, self.tech = busy_shop()
        self.reports = Reports(self.s)

    def test_summary(self):
        summary = self.reports.summary()
        self.assertEqual(summary["counts"]["customers"], 2)
        self.assertEqual(summary["counts"]["equipment"], 5)
        self.assertEqual(summary["equipment_by_status"]["rented"], 1)
        self.assertEqual(summary["deposits_held_cents"], 20000)

    def test_daily_revenue(self):
        rows = self.reports.daily_revenue(days=3)
        self.assertEqual(len(rows), 3)
        today = rows[-1]
        self.assertEqual(today["rental_cents"], 4000)
        self.assertEqual(today["job_cents"], 2500)
        self.assertEqual(today["sale_cents"], 4999)
        self.assertEqual(today["total_cents"], 11499)
        self.assertEqual(rows[0]["total_cents"], 0)

    def test_revenue_by_category(self):
        revenue = self.reports.revenue_by_category()
        self.assertEqual(revenue["rental"]["total_cents"], 4000)
        self.assertEqual(revenue["total_cents"], 11499)

    def test_utilization(self):
        self.s.clock.advance(hours=24)
        util = self.reports.fleet_utilization(days=1)
        self.assertEqual(util["fleet_size"], 5)
        # 1 item rented 24h of 5*24 capacity = 20%
        self.assertEqual(util["utilization_pct"], 20.0)
        self.assertEqual(util["by_type"]["skis"]["utilization_pct"],
                         100.0)

    def test_overdue_report(self):
        self.s.clock.advance(hours=30)
        rows = self.reports.overdue_rentals()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["customer"], "Maya Chen")
        self.assertEqual(rows[0]["hours_overdue"], 6.0)

    def test_maintenance_due(self):
        self.s.set_setting("maintenance_after_rentals", 1)
        rows = self.reports.maintenance_due()
        self.assertEqual([r["asset_code"] for r in rows], ["SKI-001"])

    def test_workload_and_payroll(self):
        rows = self.reports.technician_workload()
        tech = next(r for r in rows if r["staff_id"] == self.tech["id"])
        self.assertEqual(tech["open_jobs"], 1)
        self.assertEqual(tech["labor_minutes"], 30)
        self.assertEqual(tech["payroll_cents"], 1500)  # 0.5h * 3000

    def test_top_customers(self):
        rows = self.reports.top_customers()
        self.assertEqual(rows[0]["name"], "Maya Chen")
        self.assertEqual(rows[0]["spent"], 6500)

    def test_low_stock_and_balances_and_deposits(self):
        self.assertEqual(
            [r["sku"] for r in self.reports.low_stock()], ["GOG-1"])
        balances = self.reports.outstanding_balances()
        self.assertEqual(balances, [])  # everything paid
        deposits = self.reports.deposits_held()
        self.assertEqual(deposits["total_cents"], 20000)

    def test_outstanding_balance_appears(self):
        rental = make_rental(self.s, self.customer["id"],
                             self.fleet["boots"]["id"],
                             start=self.s.now() + timedelta(days=7))
        balances = self.reports.outstanding_balances()
        self.assertEqual(balances[0]["label"],
                         rental["contract_number"])
        self.assertEqual(balances[0]["balance_cents"], 1500)

    def test_gift_liability_and_profitability(self):
        self.s.issue_gift_card(7000)
        liability = self.reports.gift_card_liability()
        self.assertEqual(liability["outstanding_cents"], 7000)
        profit = self.reports.equipment_profitability()
        skis = next(r for r in profit
                    if r["asset_code"] == "SKI-001")
        self.assertEqual(skis["revenue_cents"], 4000)
        self.assertEqual(skis["net_cents"], 4000 - 45000)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_customer(self.s)
        seed_fleet(self.s)
        seed_products(self.s)

    def test_customer_round_trip(self):
        text = io_csv.export_customers_csv(self.s)
        fresh = make_service()
        created = io_csv.import_customers_csv(fresh, text)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["name"], "Maya Chen")
        self.assertEqual(created[0]["waiver_signed"], 1)

    def test_equipment_round_trip(self):
        text = io_csv.export_equipment_csv(self.s)
        fresh = make_service()
        created = io_csv.import_equipment_csv(fresh, text)
        self.assertEqual(len(created), 5)
        skis = fresh.find_equipment("SKI-001")
        self.assertEqual(skis["rate_day_cents"], 4000)
        self.assertEqual(skis["din_min_x10"], 30)

    def test_product_round_trip(self):
        text = io_csv.export_products_csv(self.s)
        fresh = make_service()
        created = io_csv.import_products_csv(fresh, text)
        self.assertEqual(len(created), 3)
        self.assertEqual(fresh.find_product("GLV-M")["stock"], 12)

    def test_import_rejects_bad_rows_atomically(self):
        text = ("name,email\nGood,good@example.com\n"
                "Bad,not-an-email\n")
        fresh = make_service()
        with self.assertRaises(ValidationError):
            io_csv.import_customers_csv(fresh, text)
        self.assertEqual(fresh.list_customers(), [])

    def test_import_rejects_unknown_columns_and_empty(self):
        with self.assertRaises(ValidationError):
            io_csv.import_customers_csv(self.s, "name,shoe\nX,9\n")
        with self.assertRaises(ValidationError):
            io_csv.import_customers_csv(self.s, "")
        with self.assertRaises(ValidationError):
            io_csv.import_products_csv(
                self.s, "sku,name,stock\nA-1,Thing,many\n")

    def test_import_duplicate_sku_in_file(self):
        text = "sku,name\nA-1,One\nA-1,Two\n"
        with self.assertRaises(ValidationError):
            io_csv.import_products_csv(make_service(), text)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.s, self.customer, self.fleet, self.tech = busy_shop()

    def test_backup_restore_round_trip(self):
        text = io_csv.backup_to_json(self.s)
        fresh = make_service()
        result = io_csv.restore_backup(fresh, text)
        self.assertTrue(result["restored"])
        self.assertEqual(len(fresh.list_customers()), 2)
        self.assertEqual(len(fresh.list_rentals()), 1)
        self.assertEqual(fresh.list_rentals()[0]["paid_cents"], 4000)

    def test_tampered_backup_rejected(self):
        data = json.loads(io_csv.backup_to_json(self.s))
        data["payload"]["tables"]["customers"][0]["name"] = "Mallory"
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(make_service(), data)

    def test_garbage_backup_rejected(self):
        for bad in ("not json", "{}", '{"checksum": "x"}'):
            with self.assertRaises(ValidationError):
                io_csv.restore_backup(make_service(), bad)

    def test_counters_never_go_backwards(self):
        rental = self.s.list_rentals()[0]
        invoice = self.s.create_invoice("rental", rental["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        text = io_csv.backup_to_json(self.s)
        # A second shop restores, issues, then restores the older
        # backup: the next invoice must not reuse INV-000002.
        fresh = make_service()
        io_csv.restore_backup(fresh, text)
        job = fresh.list_jobs()[0]
        second = fresh.create_invoice("job", job["id"])
        self.assertEqual(second["number"], "INV-000002")
        io_csv.restore_backup(fresh, text)
        job = fresh.list_jobs()[0]
        third = fresh.create_invoice("job", job["id"])
        self.assertEqual(third["number"], "INV-000003")

    def test_restore_replaces_existing_data(self):
        text = io_csv.backup_to_json(self.s)
        other = make_service()
        seed_customer(other, "Someone Else")
        io_csv.restore_backup(other, text)
        names = [c["name"] for c in other.list_customers()]
        self.assertNotIn("Someone Else", names)


class DemoSeedTests(unittest.TestCase):
    def test_seed_demo_dict(self):
        s = make_service()
        data = {
            "settings": {"shop_name": "Powder House", "tax_bps": 500},
            "customers": [{"key": "ada", "name": "Ada",
                           "waiver_signed": True}],
            "staff": [{"key": "sam", "name": "Sam",
                       "hourly_rate_cents": 3000}],
            "equipment": [{"asset_code": "SKI-001",
                           "equip_type": "skis",
                           "rate_day_cents": 4000,
                           "deposit_cents": 10000}],
            "products": [{"sku": "WAX-ALL", "name": "Wax",
                          "stock": 5, "price_cents": 1500}],
            "rentals": [{"customer": "ada",
                         "items": [{"asset_code": "SKI-001"}],
                         "hours": 24, "collect_deposit": True,
                         "checkout": True}],
            "jobs": [{"customer": "ada",
                      "customer_equipment": "Own skis",
                      "services": [{"code": "WAX"}],
                      "technician": "sam", "promised_in_days": 2}],
        }
        result = s.seed_demo(data)
        self.assertTrue(result["seeded"])
        self.assertEqual(s.settings()["shop_name"], "Powder House")
        self.assertEqual(s.list_rentals()[0]["status"], "checked_out")
        self.assertEqual(len(s.list_jobs()), 1)
        again = s.seed_demo(data)
        self.assertFalse(again["seeded"])


if __name__ == "__main__":
    unittest.main()
