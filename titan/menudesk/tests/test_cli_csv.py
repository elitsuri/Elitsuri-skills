import contextlib
import csv
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from menudesk.cli import main
from menudesk.errors import CsvError
from menudesk.io_csv import export_csv, import_csv
from menudesk.services import seed_demo
from menudesk.store import Store

D = Decimal


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cli.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def seed(self):
        code, _, _ = self.run_cli("seed-demo")
        self.assertEqual(code, 0)


class TestCli(CliCase):
    def test_init(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("Database ready", out)

    def test_seed_and_dashboard(self):
        self.seed()
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("Dishes over target:", out)
        self.assertIn("Classic burger", out)

    def test_seed_twice_fails_cleanly(self):
        self.seed()
        code, _, err = self.run_cli("seed-demo")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_report(self):
        self.seed()
        code, out, _ = self.run_cli("report")
        self.assertEqual(code, 0)
        self.assertIn("OVER TARGET", out)
        # Most profitable first
        self.assertLess(out.index("Grilled chicken"), out.index("Cappuccino"))

    def test_report_sort_margin(self):
        self.seed()
        code, out, _ = self.run_cli("report", "--sort", "margin")
        self.assertEqual(code, 0)
        self.assertIn("Cream pasta", out)

    def test_alerts(self):
        self.seed()
        code, out, _ = self.run_cli("alerts")
        self.assertEqual(code, 0)
        self.assertIn("ALERTS: 1", out)

    def test_ingredient_add_list_show(self):
        code, out, _ = self.run_cli("ingredient", "add", "Quinoa",
                                    "--unit", "kg", "--price", "22",
                                    "--waste", "5")
        self.assertEqual(code, 0)
        self.assertIn("Quinoa", out)
        code, out, _ = self.run_cli("ingredient", "list")
        self.assertIn("effective 23.16", out)
        code, out, _ = self.run_cli("ingredient", "show", "quinoa")
        self.assertEqual(code, 0)

    def test_ingredient_add_bad_waste(self):
        code, _, err = self.run_cli("ingredient", "add", "X", "--unit", "kg",
                                    "--price", "1", "--waste", "100")
        self.assertEqual(code, 1)
        self.assertIn("waste", err)

    def test_ingredient_price_propagation_output(self):
        self.seed()
        code, out, _ = self.run_cli("ingredient", "price", "Ground beef", "75")
        self.assertEqual(code, 0)
        self.assertIn("Classic burger", out)
        self.assertIn("OVER TARGET", out)

    def test_ingredient_update_and_delete(self):
        self.run_cli("ingredient", "add", "Herbs", "--unit", "kg", "--price", "30")
        code, out, _ = self.run_cli("ingredient", "update", "Herbs",
                                    "--price", "36", "--waste", "10")
        self.assertEqual(code, 0)
        self.assertIn("36.00", out)
        code, out, _ = self.run_cli("ingredient", "delete", "Herbs")
        self.assertEqual(code, 0)
        self.assertIn("Deleted", out)

    def test_delete_used_ingredient_fails(self):
        self.seed()
        code, _, err = self.run_cli("ingredient", "delete", "Rice")
        self.assertEqual(code, 1)
        self.assertIn("used by", err)

    def test_dish_add_with_incl_vat_price(self):
        code, out, _ = self.run_cli("dish", "add", "Soup", "--category",
                                    "Starters", "--price-incl-vat", "59")
        self.assertEqual(code, 0)
        self.assertIn("50.00 ex-VAT", out)
        self.assertIn("59.00 incl", out)

    def test_dish_recipe_flow(self):
        self.run_cli("ingredient", "add", "Rice", "--unit", "kg", "--price", "10")
        self.run_cli("dish", "add", "Bowl", "--price", "30")
        code, out, _ = self.run_cli("dish", "add-line", "Bowl", "Rice", "0.9")
        self.assertEqual(code, 0)
        self.assertIn("Food cost:  30.0%", out)
        code, out, _ = self.run_cli("dish", "remove-line", "Bowl", "Rice")
        self.assertEqual(code, 0)
        self.assertIn("(empty)", out)

    def test_dish_show_recommended(self):
        self.seed()
        code, out, _ = self.run_cli("dish", "show", "Classic burger")
        self.assertIn("Recommended price at target:", out)
        self.assertIn("incl-VAT", out)

    def test_dish_update_target_none(self):
        self.run_cli("dish", "add", "Soup", "--price", "30", "--target", "40")
        code, out, _ = self.run_cli("dish", "update", "Soup", "--target", "none")
        self.assertEqual(code, 0)
        self.assertIn("(target 30.0%)", out)

    def test_dish_delete(self):
        self.run_cli("dish", "add", "Soup", "--price", "30")
        code, out, _ = self.run_cli("dish", "delete", "Soup")
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli("dish", "show", "Soup")
        self.assertEqual(code, 1)

    def test_settings_set_target(self):
        code, out, _ = self.run_cli("settings", "--set-target", "28")
        self.assertEqual(code, 0)
        self.assertIn("28.0%", out)
        code, out, _ = self.run_cli("settings")
        self.assertIn("28.0%", out)

    def test_missing_dish_error(self):
        code, _, err = self.run_cli("dish", "show", "Ghost")
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

    def test_token_command(self):
        code, out, _ = self.run_cli("token")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(out.strip()), 20)


class TestCsv(CliCase):
    def open_store(self):
        store = Store(self.db)
        store.init()
        return store

    def test_export_writes_four_files(self):
        with self.open_store() as store:
            seed_demo(store)
            out = Path(self.tmp.name) / "out"
            result = export_csv(store, out)
        self.assertEqual(result["dishes"], 8)
        for name in ("ingredients.csv", "dishes.csv", "recipes.csv",
                     "menu-report.csv"):
            self.assertTrue((out / name).exists(), name)

    def test_export_report_content(self):
        with self.open_store() as store:
            seed_demo(store)
            out = Path(self.tmp.name) / "out"
            export_csv(store, out)
        with (out / "menu-report.csv").open(newline="", encoding="utf-8") as fh:
            rows = {r["dish"]: r for r in csv.DictReader(fh)}
        burger = rows["Classic burger"]
        self.assertEqual(burger["over_target"], "yes")
        self.assertEqual(burger["sale_price_incl_vat"], "56.64")

    def test_round_trip(self):
        with self.open_store() as store:
            seed_demo(store)
            out = Path(self.tmp.name) / "out"
            export_csv(store, out)
        other = str(Path(self.tmp.name) / "other.db")
        with Store(other) as store:
            store.init()
            result = import_csv(store, out)
            self.assertEqual(result["ingredients"], 16)
            self.assertEqual(result["dishes"], 8)
            burger = store.get_dish("Classic burger")
            self.assertEqual(burger.sale_price, D("48.00"))
            self.assertGreater(burger.cost, D("16"))

    def test_import_upserts_price_change(self):
        with self.open_store() as store:
            seed_demo(store)
            out = Path(self.tmp.name) / "out"
            export_csv(store, out)
            # Edit the exported beef price, then re-import.
            path = out / "ingredients.csv"
            text = path.read_text(encoding="utf-8").replace(
                "Ground beef,kg,62.00,8", "Ground beef,kg,80.00,8")
            path.write_text(text, encoding="utf-8")
            import_csv(store, out)
            self.assertEqual(store.get_ingredient("Ground beef").price_per_unit,
                             D("80.00"))
            self.assertEqual(store.counts()["ingredients"], 16)

    def test_import_missing_file(self):
        with self.open_store() as store:
            with self.assertRaises(CsvError):
                import_csv(store, Path(self.tmp.name) / "nope")

    def test_import_unknown_ingredient_in_recipe(self):
        out = Path(self.tmp.name) / "bad"
        out.mkdir()
        (out / "ingredients.csv").write_text(
            "name,unit,price_per_unit,waste_percent\nRice,kg,10,0\n")
        (out / "dishes.csv").write_text(
            "name,category,sale_price_ex_vat,target_percent\nBowl,Mains,30,\n")
        (out / "recipes.csv").write_text(
            "dish,ingredient,quantity\nBowl,Ghost,1\n")
        with self.open_store() as store:
            with self.assertRaises(CsvError):
                import_csv(store, out)
            # Nothing was imported (validation happens first).
            self.assertEqual(store.counts()["ingredients"], 0)

    def test_import_bad_number(self):
        out = Path(self.tmp.name) / "bad2"
        out.mkdir()
        (out / "ingredients.csv").write_text(
            "name,unit,price_per_unit,waste_percent\nRice,kg,abc,0\n")
        (out / "dishes.csv").write_text(
            "name,category,sale_price_ex_vat,target_percent\n")
        (out / "recipes.csv").write_text("dish,ingredient,quantity\n")
        with self.open_store() as store:
            with self.assertRaises(CsvError):
                import_csv(store, out)

    def test_import_duplicate_names_rejected(self):
        out = Path(self.tmp.name) / "bad3"
        out.mkdir()
        (out / "ingredients.csv").write_text(
            "name,unit,price_per_unit,waste_percent\nRice,kg,10,0\nrice,kg,11,0\n")
        (out / "dishes.csv").write_text(
            "name,category,sale_price_ex_vat,target_percent\n")
        (out / "recipes.csv").write_text("dish,ingredient,quantity\n")
        with self.open_store() as store:
            with self.assertRaises(CsvError):
                import_csv(store, out)

    def test_cli_export_import(self):
        self.seed()
        out = str(Path(self.tmp.name) / "cli-out")
        code, stdout, _ = self.run_cli("export", out)
        self.assertEqual(code, 0)
        self.assertIn("Exported", stdout)
        code, stdout, _ = self.run_cli("import", out)
        self.assertEqual(code, 0)
        self.assertIn("Imported", stdout)


if __name__ == "__main__":
    unittest.main()
