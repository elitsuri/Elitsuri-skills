"""Regression tests for the independent-review fixes (fictional data)."""

import contextlib
import http.client
import io
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pharmacydesk import cli, web  # noqa: E402
from pharmacydesk.domain import (  # noqa: E402
    add_days,
    parse_money_to_cents,
    today_iso,
    validate_date,
    validate_int,
    validate_text,
)
from pharmacydesk.errors import ConflictError, ValidationError  # noqa: E402
from pharmacydesk.io_csv import export_csv, guard_formula_cell, import_csv  # noqa: E402
from pharmacydesk.reports import Reports  # noqa: E402
from pharmacydesk.services import PharmacyService  # noqa: E402
from pharmacydesk.store import Store  # noqa: E402

TODAY = today_iso()
ARABIC_2026 = "٢٠٢٦-١٢-١٩"  # Arabic-Indic digits for 2026-12-19


def day(offset):
    return add_days(TODAY, offset)


class RegressionCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.svc = PharmacyService(self.store)
        self._sku = 0

    def product(self, name="Paracetamol 500mg", price="10.00", stock=100,
                received_offset=-30, expiry_offset=365, lot="LOT-1", **kw):
        self._sku += 1
        product = self.svc.add_product(
            "SKU-%03d" % self._sku, name, price, **kw)
        batch = None
        if stock:
            batch = self.svc.receive_batch(
                product["id"], lot, day(expiry_offset), stock,
                received_date=day(received_offset))
        return product, batch

    def customer(self, name="Demo Customer", **kw):
        return self.svc.add_customer(name, **kw)

    def prescription(self, customer_id, product_id, quantity=10, refills=0,
                     issued_offset=-1, valid_offset=90):
        return self.svc.create_prescription(
            customer_id, "Dr Demo", day(issued_offset), day(valid_offset),
            [{"product_id": product_id, "quantity": quantity,
              "refills_allowed": refills}])


class CategoryFlagTests(RegressionCase):
    def test_controlled_category_derives_flags(self):
        product, _ = self.product(stock=0, category="controlled")
        self.assertEqual(product["controlled"], 1)
        self.assertEqual(product["requires_prescription"], 1)

    def test_prescription_category_derives_flag_and_blocks_otc_sale(self):
        product, _ = self.product(stock=10, category="prescription")
        self.assertEqual(product["requires_prescription"], 1)
        self.assertEqual(product["controlled"], 0)
        with self.assertRaises(ConflictError):
            self.svc.create_sale([{"product_id": product["id"],
                                   "quantity": 1}])

    def test_csv_category_derives_flags(self):
        header = ("sku,name,category,manufacturer,unit,price_cents,"
                  "cost_cents,taxable,requires_prescription,controlled,"
                  "reorder_point,active,notes\n")
        import_csv(self.store, "products", header
                   + "C-1,Controlled Thing,controlled,,unit,100,0,1,0,0,0,1,\n"
                   + "P-1,Rx Thing,prescription,,unit,100,0,1,0,0,0,1,\n")
        rows = {r["sku"]: r for r in self.svc.list_products()}
        self.assertEqual((rows["C-1"]["controlled"],
                          rows["C-1"]["requires_prescription"]), (1, 1))
        self.assertEqual(rows["P-1"]["requires_prescription"], 1)

    def test_database_check_rejects_inconsistent_category(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.execute(
                "INSERT INTO products (sku, name, category, price_cents,"
                " requires_prescription, controlled)"
                " VALUES ('X-1', 'X', 'controlled', 100, 0, 0)")


class NonAsciiDigitTests(RegressionCase):
    def test_domain_rejects_non_ascii_digits(self):
        with self.assertRaises(ValidationError):
            parse_money_to_cents("١٢.٥٠")
        with self.assertRaises(ValidationError):
            validate_date(ARABIC_2026)
        with self.assertRaises(ValidationError):
            validate_int("٥", "quantity", minimum=0)
        with self.assertRaises(ValidationError):
            self.customer(date_of_birth="١٩٩٠-٠٥-٠١")

    def test_csv_and_cli_reject_non_ascii_digits(self):
        header = ("sku,name,category,manufacturer,unit,price_cents,"
                  "cost_cents,taxable,requires_prescription,controlled,"
                  "reorder_point,active,notes\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "products", header
                       + "A-1,Thing,otc,,unit,١٠٠,0,1,0,0,0,1,\n")
        with self.assertRaises(ValidationError):
            cli.parse_items(["١:2"], "sale")
        with self.assertRaises(Exception):
            cli._cli_int("٥")


class RefillCycleVoidTests(RegressionCase):
    def test_voiding_pre_refill_sale_does_not_steal_new_cycle(self):
        product, _ = self.product(stock=100, category="prescription")
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10,
                               refills=1)
        sale_a = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 10}],
            customer_id=customer["id"], prescription_id=rx["id"])
        self.svc.refill_prescription(rx["id"])
        sale_b = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 10}],
            customer_id=customer["id"], prescription_id=rx["id"])
        self.svc.void_sale(sale_a["id"])
        item = self.svc.get_prescription(rx["id"])["items"][0]
        self.assertEqual(item["quantity_dispensed"], 10)
        self.assertEqual(item["refill_cycle"], 1)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                customer_id=customer["id"], prescription_id=rx["id"])
        # Voiding the current-cycle sale does restore quantity.
        self.svc.void_sale(sale_b["id"])
        item = self.svc.get_prescription(rx["id"])["items"][0]
        self.assertEqual(item["quantity_dispensed"], 0)

    def test_cycle_columns_round_trip_through_csv(self):
        product, _ = self.product(stock=100, category="prescription")
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10,
                               refills=1)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 10}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        self.svc.refill_prescription(rx["id"])
        self.svc.create_sale([{"product_id": product["id"], "quantity": 3}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        other = Store(":memory:")
        self.addCleanup(other.close)
        for table in ("products", "batches", "customers", "prescriptions",
                      "prescription_items", "sales", "sale_items"):
            import_csv(other, table, export_csv(self.store, table))
        item = other.one("SELECT * FROM prescription_items")
        self.assertEqual(item["refill_cycle"], 1)
        cycles = [r["rx_cycle"] for r in
                  other.all("SELECT rx_cycle FROM sale_items ORDER BY id")]
        self.assertEqual(cycles, [0, 1])

    def test_additive_migration_on_old_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE prescription_items (id INTEGER PRIMARY KEY,"
                " prescription_id INTEGER, product_id INTEGER,"
                " quantity_prescribed INTEGER, quantity_dispensed INTEGER"
                " DEFAULT 0, dosage_instructions TEXT DEFAULT '',"
                " refills_allowed INTEGER DEFAULT 0,"
                " refills_used INTEGER DEFAULT 0,"
                " created_at TEXT DEFAULT (datetime('now')));"
                "CREATE TABLE sale_items (id INTEGER PRIMARY KEY,"
                " sale_id INTEGER, product_id INTEGER, batch_id INTEGER,"
                " quantity INTEGER, unit_price_cents INTEGER,"
                " line_total_cents INTEGER,"
                " created_at TEXT DEFAULT (datetime('now')));"
                "PRAGMA user_version = 1;")
            conn.commit()
            conn.close()
            store = Store(path)
            try:
                rx_cols = {r["name"] for r in
                           store.all("PRAGMA table_info(prescription_items)")}
                sale_cols = {r["name"] for r in
                             store.all("PRAGMA table_info(sale_items)")}
                self.assertIn("refill_cycle", rx_cols)
                self.assertIn("rx_cycle", sale_cols)
                version = store.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(version, 2)
            finally:
                store.close()


class OperationalDateTests(RegressionCase):
    def test_sale_date_bounds(self):
        product, _ = self.product(stock=10)
        for bad in (day(2), day(-367)):
            with self.assertRaises(ValidationError, msg=bad):
                self.svc.create_sale(
                    [{"product_id": product["id"], "quantity": 1}],
                    sale_date=bad)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}], sale_date=day(1))
        self.assertEqual(sale["sale_date"], day(1))

    def test_sale_366_days_ago_allowed(self):
        product, _ = self.product(stock=10, received_offset=-400)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}],
            sale_date=day(-366))
        self.assertEqual(sale["sale_date"], day(-366))

    def test_payment_date_bounds(self):
        product, _ = self.product(stock=10)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])
        for bad in (day(2), day(-367)):
            with self.assertRaises(ValidationError, msg=bad):
                self.svc.add_payment(sale["id"], "1.00", paid_date=bad)
        payment = self.svc.add_payment(sale["id"], "1.00", paid_date=day(1))
        self.assertEqual(payment["paid_date"], day(1))

    def test_refill_date_bounds_and_valid_until(self):
        product, _ = self.product(stock=100, category="prescription")
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10,
                               refills=1, valid_offset=0)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 10}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        with self.assertRaises(ValidationError):
            self.svc.refill_prescription(rx["id"], refill_date=day(2))
        with self.assertRaises(ConflictError):
            self.svc.refill_prescription(rx["id"], refill_date=day(1))
        refilled = self.svc.refill_prescription(rx["id"], refill_date=TODAY)
        self.assertEqual(refilled["status"], "active")

    def test_fefo_requires_batch_received_by_sale_date(self):
        product, _ = self.product(stock=10, received_offset=1)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}],
                sale_date=TODAY)
        self.assertEqual(self.svc.stock_on_hand(product["id"]), 0)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}],
            sale_date=day(1))
        self.assertEqual(sale["status"], "completed")


class DraftCountBlockTests(RegressionCase):
    def test_sell_receive_adjust_void_blocked_during_count(self):
        product, batch = self.product(stock=10)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 2}])
        count = self.svc.start_count()
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 1}])
        with self.assertRaises(ConflictError):
            self.svc.receive_batch(product["id"], "LOT-1", day(365), 5,
                                   received_date=TODAY)
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(batch["id"], -1, "damage")
        with self.assertRaises(ConflictError):
            self.svc.void_sale(sale["id"])
        self.assertEqual(
            self.svc.get_batch(batch["id"])["quantity_on_hand"], 8)
        self.svc.complete_count(count["id"])
        self.svc.create_sale([{"product_id": product["id"], "quantity": 1}])
        self.assertEqual(
            self.svc.get_batch(batch["id"])["quantity_on_hand"], 7)


class CsvConsistencyTests(RegressionCase):
    def test_open_recall_import_marks_batch_recalled(self):
        product, batch = self.product(stock=10)
        header = ("batch_id,reason,announced_date,status,"
                  "affected_quantity,closed_date\n")
        import_csv(self.store, "recalls", header
                   + "%d,demo recall,%s,open,10,\n" % (batch["id"], TODAY))
        self.assertEqual(self.svc.get_batch(batch["id"])["status"],
                         "recalled")

    def test_batch_on_hand_must_not_exceed_received(self):
        product, _ = self.product(stock=0)
        header = ("product_id,supplier_id,lot,expiry_date,received_date,"
                  "quantity_received,quantity_on_hand,cost_cents,status\n")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "batches", header
                       + "%d,,L1,%s,%s,10,11,100,active\n"
                       % (product["id"], day(365), TODAY))

    def test_payments_must_not_exceed_sale_total(self):
        product, _ = self.product(stock=10)
        sale = self.svc.create_sale(
            [{"product_id": product["id"], "quantity": 1}])  # total 1000
        self.svc.add_payment(sale["id"], "6.00")
        header = "sale_id,amount_cents,method,paid_date,reference,voided\n"
        with self.assertRaises(ValidationError):
            import_csv(self.store, "payments", header
                       + "%d,300,cash,%s,,0\n%d,200,cash,%s,,0\n"
                       % (sale["id"], TODAY, sale["id"], TODAY))
        # Voided payments do not count toward the total.
        import_csv(self.store, "payments", header
                   + "%d,900,cash,%s,,1\n" % (sale["id"], TODAY))

    def test_adjusted_batch_still_round_trips(self):
        # Positive adjustments keep on_hand <= quantity_received, so the
        # exported batch passes the import consistency check.
        _product, batch = self.product(stock=10)
        adjusted = self.svc.adjust_stock(batch["id"], 5, "found stock")
        self.assertEqual(adjusted["quantity_on_hand"], 15)
        self.assertGreaterEqual(adjusted["quantity_received"], 15)
        other = Store(":memory:")
        self.addCleanup(other.close)
        for table in ("products", "batches"):
            import_csv(other, table, export_csv(self.store, table))

    def test_prescription_items_unique_product(self):
        product, _ = self.product(stock=0)
        customer = self.customer()
        rx = self.prescription(customer["id"], product["id"], quantity=10)
        header = ("prescription_id,product_id,quantity_prescribed,"
                  "quantity_dispensed,dosage_instructions,refills_allowed,"
                  "refills_used\n")
        row = "%d,%d,5,0,,0,0\n" % (rx["id"], product["id"])
        with self.assertRaises(ValidationError):
            import_csv(self.store, "prescription_items", header + row)
        other, _ = self.product(name="Other", stock=0)
        dup = "%d,%d,5,0,,0,0\n" % (rx["id"], other["id"])
        with self.assertRaises(ValidationError):
            import_csv(self.store, "prescription_items",
                       header + dup + dup)


class AllergyNormalizationTests(RegressionCase):
    def test_diacritic_and_zero_width_allergy_match(self):
        product, _ = self.product(name="Penicillin 250mg", stock=10)
        for allergies in ("Penicillín", "Penicil\u200blin",
                          "PENICILLIN"):
            customer = self.customer(allergies=allergies)
            with self.assertRaises(ConflictError, msg=allergies):
                self.svc.create_sale(
                    [{"product_id": product["id"], "quantity": 1}],
                    customer_id=customer["id"])


class MoneyCapAndCliErrorTests(RegressionCase):
    def test_sale_line_and_subtotal_caps(self):
        product, batch = self.product(price="10000000000.00", stock=10)
        with self.assertRaises(ValidationError):
            self.svc.create_sale(
                [{"product_id": product["id"], "quantity": 2}])
        self.assertEqual(
            self.svc.get_batch(batch["id"])["quantity_on_hand"], 10)
        self.assertEqual(self.svc.list_sales(), [])

    def test_po_total_cap(self):
        supplier = self.svc.add_supplier("Demo Supplier")
        product, _ = self.product(price="1.00", stock=0)
        with self.assertRaises(ValidationError):
            self.svc.create_po(supplier["id"], [{
                "product_id": product["id"], "quantity": 2,
                "unit_cost": "10000000000.00"}])

    def test_cli_database_error_is_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                code = cli.main(["--db", tmp, "init"])
            self.assertEqual(code, 1)
            self.assertTrue(err.getvalue().startswith("Error:"))
            self.assertNotIn("Traceback", err.getvalue())


class WebTokenTests(RegressionCase):
    def test_short_token_refused_for_non_loopback_only(self):
        with self.assertRaises(ValueError):
            web.make_server(self.store, "0.0.0.0", 0, token="short")
        server = web.make_server(self.store, "127.0.0.1", 0, token="short")
        server.server_close()
        server = web.make_server(self.store, "0.0.0.0", 0,
                                 token="x" * 16)
        server.server_close()

    def test_query_token_redirects_stripped_with_cookie_max_age(self):
        token = "t" * 20
        server = web.make_server(self.store, "127.0.0.1", 0, token=token)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/products?token=%s&x=1" % token)
            response = conn.getresponse()
            response.read()
            headers = dict(response.getheaders())
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(response.status, 303)
        self.assertEqual(headers.get("Location"), "/products?x=1")
        self.assertIn("Max-Age=", headers.get("Set-Cookie", ""))


class CliExportImportGuardTests(unittest.TestCase):
    def run_cli(self, db, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.main(["--db", db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_export_overwrite_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            out_path = os.path.join(tmp, "products.csv")
            self.assertEqual(self.run_cli(db, "init")[0], 0)
            self.assertEqual(
                self.run_cli(db, "export", "products",
                             "--out", out_path)[0], 0)
            code, _out, err = self.run_cli(
                db, "export", "products", "--out", out_path)
            self.assertEqual(code, 1)
            self.assertIn("--force", err)
            self.assertEqual(
                self.run_cli(db, "export", "products", "--out", out_path,
                             "--force")[0], 0)
            code, _out, err = self.run_cli(
                db, "export", "products", "--out", db, "--force")
            self.assertEqual(code, 1)
            self.assertIn("database", err)

    def test_import_size_checked_before_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            big = os.path.join(tmp, "big.csv")
            with open(big, "wb") as handle:
                handle.seek(10 * 1024 * 1024)
                handle.write(b"x")
            code, _out, err = self.run_cli(db, "import", "products", big)
            self.assertEqual(code, 1)
            self.assertIn("10 MB", err)


class QuarantinedStockTests(RegressionCase):
    def test_positive_adjust_and_receive_merge_blocked(self):
        product, batch = self.product(stock=10)
        self.svc.quarantine_batch(batch["id"], "check")
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(batch["id"], 1, "found")
        with self.assertRaises(ConflictError):
            self.svc.receive_batch(product["id"], "LOT-1", day(365), 5,
                                   received_date=TODAY)
        adjusted = self.svc.adjust_stock(batch["id"], -1, "damaged")
        self.assertEqual(adjusted["quantity_on_hand"], 9)
        self.svc.release_batch(batch["id"])
        self.svc.create_recall(batch["id"], "demo recall")
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(batch["id"], 1, "found")
        with self.assertRaises(ConflictError):
            self.svc.receive_batch(product["id"], "LOT-1", day(365), 5,
                                   received_date=TODAY)

    def test_count_increase_into_quarantined_blocked(self):
        _product, batch = self.product(stock=10)
        self.svc.quarantine_batch(batch["id"], "check")
        count = self.svc.start_count()
        with self.assertRaises(ConflictError):
            self.svc.record_count(count["id"], batch["id"], 11)
        self.svc.record_count(count["id"], batch["id"], 9)
        self.svc.complete_count(count["id"])
        self.assertEqual(
            self.svc.get_batch(batch["id"])["quantity_on_hand"], 9)


class PrescriptionRemainingAllItemsTests(RegressionCase):
    def test_otc_item_on_prescription_limited_by_remaining(self):
        otc, _ = self.product(name="Bandages", stock=10)
        customer = self.customer()
        rx = self.prescription(customer["id"], otc["id"], quantity=2)
        with self.assertRaises(ConflictError):
            self.svc.create_sale(
                [{"product_id": otc["id"], "quantity": 3}],
                customer_id=customer["id"], prescription_id=rx["id"])
        self.svc.create_sale([{"product_id": otc["id"], "quantity": 2}],
                             customer_id=customer["id"],
                             prescription_id=rx["id"])
        updated = self.svc.get_prescription(rx["id"])
        self.assertEqual(updated["items"][0]["quantity_dispensed"], 2)
        self.assertEqual(updated["status"], "dispensed")


class LowSeverityTests(RegressionCase):
    def test_formula_guard_space_bom_pipe(self):
        for cell in (" =cmd", "\ufeff=cmd", "|cmd", " |cmd", " @cmd"):
            self.assertEqual(guard_formula_cell(cell), "'" + cell)
        self.assertEqual(guard_formula_cell("-12"), "-12")
        self.assertEqual(guard_formula_cell(" -12"), " -12")
        self.assertEqual(guard_formula_cell("plain"), "plain")

    def test_created_at_strict(self):
        header = ("id,sku,name,category,manufacturer,unit,price_cents,"
                  "cost_cents,taxable,requires_prescription,controlled,"
                  "reorder_point,active,notes,created_at\n")
        row = "%d,SKU-%d,Thing,otc,,unit,100,0,1,0,0,0,1,,%s\n"
        for index, bad in enumerate((
                "2025-01-02", "2025-01-02T03:04:05",
                "2025-01-02 03:04:05junk", "2025-01-02 25:04:05",
                "٢٠٢٥-01-02 03:04:05")):
            with self.assertRaises(ValidationError, msg=bad):
                import_csv(self.store, "products",
                           header + row % (100 + index, index, bad))
        import_csv(self.store, "products",
                   header + row % (200, 200, "2025-01-02 03:04:05"))

    def test_validate_text_rejects_c1_and_bidi(self):
        for value in ("a\x85b", "a\u202eb", "a\u2066b", "a\u200fb"):
            with self.assertRaises(ValidationError, msg=repr(value)):
                validate_text(value, "name")


class MoneyDisplayTests(RegressionCase):
    def test_cents_fields_show_raw_and_formatted(self):
        self.assertEqual(cli._format_value("total_cents", 2000),
                         "2000 (20.00)")
        self.assertEqual(web._format_value("total_cents", 2000),
                         "2000 (20.00)")
        self.assertEqual(cli._format_value("quantity", 2), "2")

    def test_reports_have_no_bare_money_aliases(self):
        product, _ = self.product(stock=10)
        self.svc.create_sale([{"product_id": product["id"], "quantity": 1}])
        reports = Reports(self.store)
        sales = reports.sales_report(day(-1), day(1))
        self.assertEqual(sales["total_cents"], 1000)
        for alias in ("subtotal", "tax", "total", "payments_collected"):
            self.assertNotIn(alias, sales)
        self.assertNotIn("revenue", sales["by_category"][0])
        arrears = reports.arrears()
        self.assertNotIn("balance", arrears[0])
        self.assertEqual(arrears[0]["balance_cents"], 1000)


if __name__ == "__main__":
    unittest.main()


class AllergyFormatCharTests(unittest.TestCase):
    def test_format_chars_do_not_evade_allergy_guard(self):
        for char in ("\u2060", "\u2061", "\u180e", "\u206a", "\ufff9"):
            store = Store(":memory:")
            svc = PharmacyService(store)
            prod = svc.add_product("PEN-250", "Penicillin 250mg", "10.00")
            svc.receive_batch(prod["id"], "L1", "2027-12-31", 10,
                              received_date="2026-12-01")
            cust = svc.add_customer("Demo Person",
                                    allergies="Penicil" + char + "lin")
            with self.assertRaises(ConflictError, msg=repr(char)):
                svc.create_sale([{"product_id": prod["id"], "quantity": 1}],
                                customer_id=cust["id"],
                                sale_date="2026-12-19")
            store.close()
