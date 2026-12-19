import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from realtydesk import io_csv  # noqa: E402
from realtydesk.cli import main  # noqa: E402
from realtydesk.domain import Client, Property  # noqa: E402
from realtydesk.errors import ValidationError  # noqa: E402
from realtydesk.store import Store, seed_demo  # noqa: E402


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_init(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("ready", out)

    def test_seed_demo_and_dashboard(self):
        code, out, _ = self.run_cli("seed-demo")
        self.assertEqual(code, 0)
        self.assertIn("fictional", out)
        code, out, _ = self.run_cli("dashboard")
        self.assertIn("לוח בקרה", out)

    def test_dashboard_json(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("dashboard", "--json")
        data = json.loads(out)
        self.assertGreater(data["matches_total"], 0)

    def test_add_client_shows_matches(self):
        self.run_cli("add-property", "--address", "Herzl 10",
                     "--city", "Ramat Gan", "--price", "1900000",
                     "--rooms", "4", "--features", "parking,elevator")
        code, out, _ = self.run_cli(
            "add-client", "--name", "Dana Test", "--phone", "050-1234567",
            "--budget-max", "2000000", "--areas", "Ramat Gan",
            "--rooms-min", "4", "--requirements", "parking")
        self.assertEqual(code, 0)
        self.assertIn("התאמות", out)
        self.assertIn("ציון", out)

    def test_add_property_shows_matching_clients(self):
        self.run_cli("add-client", "--name", "Dana Test",
                     "--phone", "050-1234567", "--budget-max", "2000000",
                     "--areas", "Ramat Gan", "--rooms-min", "4")
        code, out, _ = self.run_cli(
            "add-property", "--address", "Herzl 10", "--city", "Ramat Gan",
            "--price", "1900000", "--rooms", "4")
        self.assertIn("Dana Test", out)

    def test_add_client_invalid_phone_fails(self):
        code, _, err = self.run_cli(
            "add-client", "--name", "X", "--phone", "abc",
            "--budget-max", "1000")
        self.assertEqual(code, 1)
        self.assertIn("error", err)

    def test_list_clients_and_properties(self):
        self.run_cli("seed-demo")
        _, out, _ = self.run_cli("list-clients")
        self.assertIn("לקוחות", out)
        _, out, _ = self.run_cli("list-properties")
        self.assertIn("נכסים", out)

    def test_list_filter(self):
        self.run_cli("seed-demo")
        _, out, _ = self.run_cli("list-clients", "--status", "closed")
        self.assertIn("סך הכל: 1", out)

    def test_due_command(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("due")
        self.assertEqual(code, 0)
        self.assertIn("להתקשר", out)

    def test_matches_command_and_whatsapp_flag(self):
        self.run_cli("seed-demo")
        _, out, _ = self.run_cli("matches", "--whatsapp")
        self.assertIn("WhatsApp", out)
        self.assertIn("שלום", out)

    def test_whatsapp_command(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("whatsapp", "--client", "1",
                                    "--property", "1")
        self.assertEqual(code, 0)
        self.assertIn("שלום", out)

    def test_whatsapp_no_match_returns_1(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("whatsapp", "--client", "3",
                                    "--property", "1")
        self.assertEqual(code, 1)

    def test_set_status_and_follow_up(self):
        self.run_cli("seed-demo")
        code, _, _ = self.run_cli("set-client-status", "1", "negotiating")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("set-follow-up", "1", "2026-12-25")
        self.assertIn("2026-12-25", out)
        code, out, _ = self.run_cli("set-follow-up", "1", "none")
        self.assertIn("none", out)

    def test_set_property_status_removes_match(self):
        self.run_cli("seed-demo")
        _, before, _ = self.run_cli("matches")
        self.run_cli("set-property-status", "1", "sold")
        _, after, _ = self.run_cli("matches")
        self.assertNotEqual(before, after)

    def test_delete_commands(self):
        self.run_cli("seed-demo")
        code, _, _ = self.run_cli("delete-client", "5")
        self.assertEqual(code, 0)
        code, _, err = self.run_cli("delete-client", "999")
        self.assertEqual(code, 1)

    def test_report_to_file(self):
        self.run_cli("seed-demo")
        out_path = str(Path(self.tmp.name) / "report.txt")
        code, _, _ = self.run_cli("report", "--out", out_path)
        self.assertEqual(code, 0)
        self.assertIn("לוח בקרה", Path(out_path).read_text(encoding="utf-8"))

    def test_export_import_round_trip_cli(self):
        self.run_cli("seed-demo")
        clients_csv = str(Path(self.tmp.name) / "clients.csv")
        props_csv = str(Path(self.tmp.name) / "props.csv")
        code, _, _ = self.run_cli("export", "--clients", clients_csv,
                                  "--properties", props_csv)
        self.assertEqual(code, 0)
        other_db = str(Path(self.tmp.name) / "other.db")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--db", other_db, "import",
                         "--clients", clients_csv,
                         "--properties", props_csv])
        self.assertEqual(code, 0)
        self.assertIn("imported 5", out.getvalue())
        self.assertIn("imported 6", out.getvalue())

    def test_export_without_files_is_usage_error(self):
        code, _, _ = self.run_cli("export")
        self.assertEqual(code, 2)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        seed_demo(self.store)

    def tearDown(self):
        self.store.close()

    def test_export_clients_header_and_rows(self):
        text = io_csv.export_clients_csv(self.store)
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertIn("budget_max", lines[0])

    def test_export_properties_header_and_rows(self):
        text = io_csv.export_properties_csv(self.store)
        self.assertEqual(len(text.strip().splitlines()), 7)

    def test_round_trip_clients(self):
        text = io_csv.export_clients_csv(self.store)
        other = Store(":memory:")
        imported, errors = io_csv.import_clients_csv(other, text)
        self.assertEqual((imported, errors), (5, []))
        original = self.store.list_clients()[0]
        copied = other.list_clients()[0]
        self.assertEqual(copied.name, original.name)
        self.assertEqual(copied.areas, original.areas)
        self.assertEqual(copied.requirements, original.requirements)
        self.assertEqual(copied.follow_up_date, original.follow_up_date)
        other.close()

    def test_round_trip_properties(self):
        text = io_csv.export_properties_csv(self.store)
        other = Store(":memory:")
        imported, errors = io_csv.import_properties_csv(other, text)
        self.assertEqual((imported, errors), (6, []))
        self.assertEqual(other.list_properties()[0].features,
                         self.store.list_properties()[0].features)
        other.close()

    def test_import_bad_row_reported_not_fatal(self):
        text = ("name,phone,budget_max\n"
                "Good,050-1234567,1000000\n"
                "Bad,notaphone,1000000\n")
        imported, errors = io_csv.import_clients_csv(self.store, text)
        self.assertEqual(imported, 1)
        self.assertEqual(len(errors), 1)
        self.assertIn("line 3", errors[0])

    def test_import_missing_columns_raises(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients_csv(self.store, "name,phone\nX,050-1\n")

    def test_import_empty_raises(self):
        with self.assertRaises(ValidationError):
            io_csv.import_properties_csv(self.store, "")

    def test_import_bom_tolerated(self):
        text = "\ufeff" + io_csv.export_clients_csv(self.store)
        other = Store(":memory:")
        imported, errors = io_csv.import_clients_csv(other, text)
        self.assertEqual(imported, 5)
        other.close()

    def test_import_minimal_property(self):
        text = "address,price,rooms\nHerzl 1,1500000,3.5\n"
        imported, errors = io_csv.import_properties_csv(self.store, text)
        self.assertEqual((imported, errors), (1, []))


if __name__ == "__main__":
    unittest.main()
