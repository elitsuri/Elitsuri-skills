import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

from helpers import (completed_appointment, future_date, make_appointment,
                     make_customer, make_groom_service, make_groomer,
                     make_pet, make_product, make_service)
from petdesk import io_csv
from petdesk.cli import main as cli_main
from petdesk.errors import ValidationError
from petdesk.reports import Reports
from petdesk.web import render


def seed(s):
    customer = make_customer(s, credit_limit_cents=100000,
                             payment_terms_days=30)
    pet = make_pet(s, customer=customer)
    groomer = make_groomer(s)
    svc = make_groom_service(s, price=11800)
    appt = completed_appointment(s, pet=pet, groom=groomer, groom_service=svc)
    s.checkout_appointment(appt["id"])
    product = make_product(s, stock=20, price=5900, low_stock_qty=25)
    s.pos_sale([{"product_id": product["id"], "qty": 2}],
               customer_id=customer["id"], payment_cents=0)
    return customer, pet, groomer, svc, product


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.r = Reports(self.s)
        (self.customer, self.pet, self.groomer, self.svc,
         self.product) = seed(self.s)

    def test_summary(self):
        summary = self.r.summary()
        self.assertEqual(summary["revenue_today_cents"], 11800 + 11800)
        self.assertEqual(summary["customers"], 1)
        self.assertEqual(summary["pets"], 1)
        self.assertEqual(summary["open_balance_cents"], 11800)
        self.assertEqual(summary["low_stock_products"], 1)

    def test_revenue_by_kind_and_totals(self):
        revenue = self.r.revenue()
        self.assertEqual(revenue["by_kind"]["grooming"]["gross_cents"], 11800)
        self.assertEqual(revenue["by_kind"]["retail"]["gross_cents"], 11800)
        totals = revenue["totals"]
        self.assertEqual(totals["net_cents"] + totals["vat_cents"],
                         totals["gross_cents"])
        self.assertEqual(len(revenue["daily"]), 1)

    def test_revenue_by_service_and_product(self):
        by_service = self.r.revenue_by_service()
        self.assertEqual(by_service[0]["service_name"], self.svc["name"])
        self.assertEqual(by_service[0]["gross_cents"], 11800)
        by_product = self.r.revenue_by_product()
        self.assertEqual(by_product[0]["qty"], 2)
        self.assertEqual(by_product[0]["gross_cents"], 11800)

    def test_groomer_utilization(self):
        day = future_date(10)
        self.s.add_shift(self.groomer["id"], day.isoformat(), "09:00",
                         "17:00")
        rows = self.r.groomer_utilization(future_date(9), future_date(11))
        row = [r for r in rows if r["staff_id"] == self.groomer["id"]][0]
        self.assertEqual(row["appointments"], 1)
        self.assertEqual(row["booked_minutes"], 60)
        self.assertEqual(row["shift_minutes"], 480)
        self.assertEqual(row["utilization_percent_x100"], 1250)
        self.assertEqual(row["completed_gross_cents"], 11800)

    def test_arrears_buckets(self):
        arrears = self.r.arrears()
        self.assertEqual(arrears["total_cents"], 11800)
        self.assertEqual(arrears["buckets_cents"]["not_due"], 11800)
        later = self.r.arrears(on=date.today() + timedelta(days=100))
        self.assertEqual(later["buckets_cents"]["61_90"], 11800)
        self.assertEqual(later["invoices"][0]["days_overdue"], 70)

    def test_top_customers_and_pets(self):
        top = self.r.top_customers()
        self.assertEqual(top[0]["customer_id"], self.customer["id"])
        self.assertEqual(top[0]["gross_cents"], 23600)
        pets = self.r.top_pets()
        self.assertEqual(pets[0]["pet_id"], self.pet["id"])
        self.assertEqual(pets[0]["grooming_gross_cents"], 11800)

    def test_inventory_health(self):
        health = self.r.inventory_health()
        self.assertEqual(health["products"], 1)
        self.assertEqual(health["sellable_units"], 18)
        self.assertEqual(len(health["low_stock"]), 1)
        self.assertGreater(health["stock_cost_value_cents"], 0)

    def test_vaccination_report(self):
        make_pet(self.s, rabies_days=-2)
        make_pet(self.s, rabies_days=10)
        report = self.r.vaccination_report(30)
        self.assertEqual(len(report["overdue"]), 1)
        self.assertEqual(len(report["expiring_soon"]), 1)

    def test_appointment_outcomes(self):
        appt = make_appointment(self.s, days=3)
        self.s.mark_no_show(appt["id"])
        outcomes = self.r.appointment_outcomes(future_date(0), future_date(30))
        self.assertEqual(outcomes["by_status"]["checked_out"]["count"], 1)
        self.assertEqual(outcomes["by_status"]["no_show"]["count"], 1)
        self.assertEqual(outcomes["no_show_rate_percent_x100"], 5000)

    def test_boarding_report(self):
        kennel = self.s.add_kennel("K1", size_class="XL",
                                   nightly_rate_cents=10000)
        self.s.book_boarding(self.pet["id"], kennel["id"], future_date(2),
                             future_date(4))
        report = self.r.boarding_report(future_date(0), future_date(30))
        self.assertEqual(report["by_status"]["booked"]["nights"], 2)
        self.assertEqual(report["by_status"]["booked"]["gross_cents"], 20000)

    def test_report_range_validation(self):
        with self.assertRaises(ValidationError):
            self.r.revenue(future_date(10), future_date(1))


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed(self.s)

    def test_export_customers_and_pets(self):
        text = io_csv.export_csv(self.s, "customers")
        self.assertIn("name,phone", text)
        self.assertIn("Owner", text)
        pets = io_csv.export_csv(self.s, "pets")
        self.assertIn("weight_grams", pets)

    def test_export_unknown_kind(self):
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.s, "secrets")

    def test_import_customers_round_trip(self):
        text = io_csv.export_csv(self.s, "customers")
        other = make_service()
        result = io_csv.import_csv(other, "customers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.list_customers()[0]["name"],
                         self.s.list_customers()[0]["name"])

    def test_import_products_and_pets(self):
        other = make_service()
        result = io_csv.import_csv(
            other, "products",
            "name,sku,category,species,cost_cents,price_cents\n"
            "Cat food,CF1,wet_food,cat,3000,4500\n")
        self.assertEqual(result["imported"], 1)
        customer = make_customer(other)
        result = io_csv.import_csv(
            other, "pets",
            "customer_id,name,species,weight_grams\n"
            f"{customer['id']},Milo,cat,4200\n")
        pet = other.get_pet(result["ids"][0])
        self.assertEqual(pet["species"], "cat")
        self.assertEqual(pet["size_class"], "S")

    def test_import_services_and_staff(self):
        other = make_service()
        io_csv.import_csv(
            other, "services",
            "name,category,base_minutes,price_s_cents,price_m_cents\n"
            "Bath,bath,45,8000,10000\n")
        svc = other.list_services()[0]
        self.assertEqual(svc["prices_by_size"]["M"], 10000)
        io_csv.import_csv(other, "staff",
                          "name,role,skills\nMaya,groomer,bathing;nails\n")
        self.assertEqual(other.list_staff()[0]["skills"],
                         ["bathing", "nails"])

    def test_import_bad_row_reports_row_number(self):
        other = make_service()
        with self.assertRaises(ValidationError) as ctx:
            io_csv.import_csv(
                other, "customers",
                "name,email\nGood,good@example.com\nBad,not-an-email\n")
        self.assertIn("row 3", str(ctx.exception))
        self.assertEqual(len(other.list_customers()), 1)

    def test_import_unsupported_and_empty(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.s, "invoices", "id\n1\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.s, "customers", "")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed(self.s)

    def test_snapshot_restore_round_trip(self):
        snapshot = self.s.snapshot()
        other = make_service()
        counts = other.restore_snapshot(snapshot)
        self.assertEqual(counts["customers"], 1)
        self.assertEqual(counts["pets"], 1)
        self.assertEqual(len(other.list_invoices()), 2)
        self.assertEqual(other.list_customers()[0]["name"],
                         self.s.list_customers()[0]["name"])

    def test_restore_replaces_existing(self):
        other = make_service()
        make_customer(other, name="Someone Else")
        other.restore_snapshot(self.s.snapshot())
        names = [c["name"] for c in other.list_customers()]
        self.assertNotIn("Someone Else", names)

    def test_restore_validation(self):
        with self.assertRaises(ValidationError):
            self.s.restore_snapshot({"app": "other", "version": 1,
                                     "tables": {}})
        with self.assertRaises(ValidationError):
            self.s.restore_snapshot({"app": "petdesk-pro", "version": 99,
                                     "tables": {}})
        bad = self.s.snapshot()
        bad["tables"]["customers"][0]["hax"] = 1
        with self.assertRaises(ValidationError):
            make_service().restore_snapshot(bad)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed(self.s)

    def test_dashboard_pages(self):
        for path in ("/", "/appointments", "/pets", "/inventory",
                     "/reports"):
            status, content_type, body = render(self.s, path)
            self.assertEqual(status, 200, path)
            self.assertIn("PetDesk Pro", body)
            self.assertIn("text/html", content_type)

    def test_api_summary_json(self):
        status, content_type, body = render(self.s, "/api/summary")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["customers"], 1)
        self.assertEqual(data["pets"], 1)

    def test_unknown_page_404(self):
        status, _, _ = render(self.s, "/nope")
        self.assertEqual(status, 404)

    def test_html_escaping(self):
        make_customer(self.s, name="<script>alert(1)</script>")
        pet = make_pet(self.s, name="<b>Rex</b>")
        _, _, body = render(self.s, "/pets")
        self.assertNotIn("<b>Rex</b>", body)
        self.assertIn("&lt;b&gt;Rex", body)


class CliTests(unittest.TestCase):
    def run_cli(self, db, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            code, out, _ = self.run_cli(db, "customer-add", "Dana Levi",
                                        "--phone", "050-1234567")
            self.assertEqual(code, 0)
            customer_id = json.loads(out)["id"]
            code, out, _ = self.run_cli(
                db, "pet-add", str(customer_id), "Rex",
                "--weight-grams", "20000")
            pet_id = json.loads(out)["id"]
            code, out, _ = self.run_cli(
                db, "vacc-add", str(pet_id), "--expires-on",
                future_date(300).isoformat())
            self.assertEqual(code, 0)
            code, out, _ = self.run_cli(
                db, "service-add", "Full groom", "--price-s-cents", "10000",
                "--price-m-cents", "13000")
            service_id = json.loads(out)["id"]
            when = future_date(3).isoformat() + " 10:00"
            code, out, _ = self.run_cli(db, "book", str(pet_id),
                                        str(service_id), when)
            appt = json.loads(out)
            self.assertEqual(appt["gross_cents"], 13000)
            for status in ("checked_in", "in_progress", "done"):
                code, _, _ = self.run_cli(db, "appointment-transition",
                                          str(appt["id"]), status)
                self.assertEqual(code, 0)
            code, out, _ = self.run_cli(db, "appointment-checkout",
                                        str(appt["id"]))
            self.assertEqual(json.loads(out)["invoice"]["status"], "paid")
            code, out, _ = self.run_cli(db, "report", "summary")
            self.assertEqual(json.loads(out)["revenue_today_cents"], 13000)
            code, out, _ = self.run_cli(db, "product-add", "Dog food",
                                        "--price-cents", "10000")
            product_id = json.loads(out)["id"]
            self.run_cli(db, "receive", str(product_id), "5")
            code, out, _ = self.run_cli(db, "sale", f"{product_id}:2")
            self.assertEqual(json.loads(out)["gross_cents"], 20000)
            backup = os.path.join(tmp, "backup.json")
            code, _, _ = self.run_cli(db, "backup", backup)
            self.assertEqual(code, 0)
            self.assertTrue(os.path.exists(backup))

    def test_cli_error_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            code, _, err = self.run_cli(db, "customer-show", "999")
            self.assertEqual(code, 1)
            self.assertIn("Error", err)

    def test_cli_export_csv_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            self.run_cli(db, "customer-add", "Dana")
            code, out, _ = self.run_cli(db, "export-csv", "customers")
            self.assertEqual(code, 0)
            self.assertIn("Dana", out)


class DemoDataTests(unittest.TestCase):
    def test_demo_data_loads(self):
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "examples", "demo-data.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        s = make_service()
        counts = s.load_demo_data(data)
        self.assertGreaterEqual(counts["customers"], 3)
        self.assertGreaterEqual(counts["pets"], 4)
        self.assertGreaterEqual(counts["services"], 5)
        self.assertGreaterEqual(counts["products"], 5)
        # Every demo pet can be booked or is intentionally flagged.
        for pet in s.list_pets():
            status = s.vaccination_status(pet["id"])
            self.assertIn(status["status"],
                          ("valid", "expiring_soon", "expired", "missing"))


if __name__ == "__main__":
    unittest.main()
