import contextlib
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from profitdesk.cli import main
from profitdesk.domain import BusinessType, Product, Settings
from profitdesk.errors import ValidationError
from profitdesk.io_csv import export_csv, import_csv, parse_csv, render_csv
from profitdesk.services import seed_demo
from profitdesk.store import Store

D = Decimal


def run_cli(db, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["--db", str(db), *argv])
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_init(self):
        code, out, _ = run_cli(self.db, "init")
        self.assertEqual(code, 0)
        self.assertIn("authorized dealer", out)

    def test_seed_demo_and_dashboard(self):
        code, out, _ = run_cli(self.db, "seed-demo")
        self.assertEqual(code, 0)
        self.assertIn("Seeded 4 demo products", out)
        code, out, _ = run_cli(self.db, "dashboard")
        self.assertEqual(code, 0)
        self.assertIn("DEMO-CANDLE", out)
        self.assertIn("Projected monthly profit", out)

    def test_seed_demo_twice_needs_replace(self):
        run_cli(self.db, "seed-demo")
        code, _out, err = run_cli(self.db, "seed-demo")
        self.assertEqual(code, 1)
        self.assertIn("already has products", err)
        code, _out, _err = run_cli(self.db, "seed-demo", "--replace")
        self.assertEqual(code, 0)

    def test_add_show_list_delete(self):
        code, out, _ = run_cli(
            self.db, "add", "--sku", "MUG-1", "--name", "Mug",
            "--sale-price", "118", "--product-cost", "59",
            "--shipping-cost", "11.80", "--packaging-cost", "5.90",
            "--ad-cost", "11.80", "--monthly-units", "10")
        self.assertEqual(code, 0)
        self.assertIn("25.00 ₪", out)  # hand-verified authorized profit
        code, out, _ = run_cli(self.db, "show", "MUG-1")
        self.assertEqual(code, 0)
        self.assertIn("Minimum ROAS", out)
        code, out, _ = run_cli(self.db, "list")
        self.assertIn("MUG-1", out)
        code, out, _ = run_cli(self.db, "delete", "MUG-1")
        self.assertEqual(code, 0)
        code, _out, err = run_cli(self.db, "show", "MUG-1")
        self.assertEqual(code, 1)
        self.assertIn("no product", err)

    def test_add_duplicate_fails(self):
        run_cli(self.db, "add", "--sku", "A", "--name", "A",
                "--sale-price", "10")
        code, _out, err = run_cli(self.db, "add", "--sku", "A",
                                  "--name", "A2", "--sale-price", "10")
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

    def test_add_invalid_price_fails(self):
        code, _out, err = run_cli(self.db, "add", "--sku", "A",
                                  "--name", "A", "--sale-price", "-5")
        self.assertEqual(code, 1)
        self.assertIn("Error", err)

    def test_update_product(self):
        run_cli(self.db, "add", "--sku", "A", "--name", "A",
                "--sale-price", "118", "--product-cost", "59")
        code, out, _ = run_cli(self.db, "update", "--sku", "A",
                               "--sale-price", "236")
        self.assertEqual(code, 0)
        self.assertIn("236.00 ₪", out)

    def test_update_without_fields_fails(self):
        run_cli(self.db, "add", "--sku", "A", "--name", "A",
                "--sale-price", "10")
        code, _out, _err = run_cli(self.db, "update", "--sku", "A")
        self.assertEqual(code, 1)

    def test_what_if_cli_does_not_save(self):
        run_cli(self.db, "seed-demo")
        code, out, _ = run_cli(self.db, "what-if", "--sku", "DEMO-MUG",
                               "--sale-price", "69")
        self.assertEqual(code, 0)
        self.assertIn("nothing saved", out)
        code, out, _ = run_cli(self.db, "show", "DEMO-MUG")
        self.assertIn("59.00 ₪", out)

    def test_settings_show_and_set_exempt(self):
        code, out, _ = run_cli(self.db, "settings", "show")
        self.assertIn("osek murshe", out)
        code, out, _ = run_cli(self.db, "settings", "set",
                               "--business-type", "exempt")
        self.assertEqual(code, 0)
        self.assertIn("osek patur", out)

    def test_settings_platform_fee(self):
        code, out, _ = run_cli(
            self.db, "settings", "set", "--platform-monthly-fee", "118",
            "--platform-monthly-orders", "100")
        self.assertEqual(code, 0)
        self.assertIn("1.18 ₪ per order", out)

    def test_settings_fee_without_orders_fails(self):
        code, _out, _err = run_cli(self.db, "settings", "set",
                                   "--platform-monthly-fee", "118")
        self.assertEqual(code, 1)

    def test_report(self):
        run_cli(self.db, "seed-demo")
        code, out, _ = run_cli(self.db, "report")
        self.assertEqual(code, 0)
        self.assertIn("Per-product breakdown", out)
        self.assertIn("not tax advice", out)

    def test_export_import_cli_round_trip(self):
        run_cli(self.db, "seed-demo")
        backup = Path(self.tmp.name) / "backup.csv"
        code, _out, _err = run_cli(self.db, "export", str(backup))
        self.assertEqual(code, 0)
        other = Path(self.tmp.name) / "other.db"
        code, out, _err = run_cli(other, "import", str(backup))
        self.assertEqual(code, 0)
        self.assertIn("Imported 4 products", out)
        code, out, _err = run_cli(other, "dashboard")
        self.assertIn("DEMO-BAG", out)

    def test_export_stdout(self):
        run_cli(self.db, "seed-demo")
        code, out, _err = run_cli(self.db, "export", "-")
        self.assertEqual(code, 0)
        self.assertIn("#profitdesk-settings:", out)
        self.assertIn("sku,name,sale_price_incl_vat", out)

    def test_serve_without_token_fails(self):
        import os
        old = os.environ.pop("PROFITDESK_TOKEN", None)
        try:
            code, _out, err = run_cli(self.db, "serve", "--port", "0")
        finally:
            if old is not None:
                os.environ["PROFITDESK_TOKEN"] = old
        self.assertEqual(code, 1)
        self.assertIn("token", err)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        seed_demo(self.store)

    def tearDown(self):
        self.store.close()

    def test_round_trip_products_and_settings(self):
        text = export_csv(self.store)
        other = Store(":memory:")
        try:
            self.assertEqual(import_csv(other, text), 4)
            self.assertEqual(other.list_products(),
                             self.store.list_products())
            self.assertEqual(other.get_settings(),
                             self.store.get_settings())
        finally:
            other.close()

    def test_export_without_settings_import_keeps_current(self):
        text = render_csv(self.store.list_products(), None)
        other = Store(":memory:")
        try:
            other.save_settings(Settings(
                business_type=BusinessType.EXEMPT))
            import_csv(other, text)
            self.assertIs(other.get_settings().business_type,
                          BusinessType.EXEMPT)
        finally:
            other.close()

    def test_name_with_comma_and_quotes(self):
        product = Product(sku="Q-1", name='Mug, "large"',
                          sale_price_incl_vat=D("59.00"))
        text = render_csv([product], None)
        products, settings = parse_csv(text)
        self.assertEqual(products[0].name, 'Mug, "large"')
        self.assertIsNone(settings)

    def test_bom_tolerated(self):
        text = "\ufeff" + export_csv(self.store)
        products, _settings = parse_csv(text)
        self.assertEqual(len(products), 4)

    def test_bad_row_reports_line_and_imports_nothing(self):
        text = (
            "sku,name,sale_price_incl_vat\n"
            "OK-1,Fine,10\n"
            "BAD-1,Broken,-3\n"
        )
        other = Store(":memory:")
        try:
            with self.assertRaises(ValidationError) as ctx:
                import_csv(other, text)
            self.assertIn("line 3", str(ctx.exception))
            self.assertEqual(other.count_products(), 0)
        finally:
            other.close()

    def test_missing_header_column(self):
        with self.assertRaises(ValidationError):
            parse_csv("sku,name\nA,Widget\n")

    def test_unknown_header_column(self):
        with self.assertRaises(ValidationError):
            parse_csv("sku,name,sale_price_incl_vat,color\nA,W,10,red\n")

    def test_duplicate_sku_in_csv(self):
        text = ("sku,name,sale_price_incl_vat\n"
                "A,One,10\nA,Two,20\n")
        with self.assertRaises(ValidationError):
            parse_csv(text)

    def test_empty_csv(self):
        with self.assertRaises(ValidationError):
            parse_csv("")

    def test_bad_settings_metadata(self):
        with self.assertRaises(ValidationError):
            parse_csv("#profitdesk-settings:not-json\n"
                      "sku,name,sale_price_incl_vat\n")

    def test_minimal_columns_use_defaults(self):
        products, _ = parse_csv("sku,name,sale_price_incl_vat\nA,Widget,10\n")
        self.assertEqual(products[0].product_cost, D("0.00"))
        self.assertEqual(products[0].monthly_units, 0)

    def test_append_mode(self):
        text = render_csv(
            [Product(sku="NEW-1", name="New",
                     sale_price_incl_vat=D("10.00"))], None)
        self.assertEqual(import_csv(self.store, text, mode="append"), 1)
        self.assertEqual(self.store.count_products(), 5)


if __name__ == "__main__":
    unittest.main()
