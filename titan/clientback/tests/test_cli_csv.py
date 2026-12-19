import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path

from clientback import io_csv
from clientback.cli import main
from clientback.errors import ValidationError
from clientback.services import ClientBackService
from clientback.store import Store

TODAY = date.today()


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "cb.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()


class TestCli(CliCase):
    def test_init(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("Initialized", out)

    def test_seed_and_dashboard(self):
        self.assertEqual(self.run_cli("seed-demo")[0], 0)
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn("Invite back today: 4", out)

    def test_seed_twice_fails(self):
        self.run_cli("seed-demo")
        code, _, err = self.run_cli("seed-demo")
        self.assertEqual(code, 1)
        self.assertIn("Error", err)

    def test_add_client_and_list(self):
        code, out, _ = self.run_cli("add-client", "דנה דוגמה",
                                    "--phone", "050-0000001",
                                    "--birthday", "1990-05-01")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("clients")
        self.assertIn("דנה דוגמה", out)

    def test_add_client_bad_phone_fails(self):
        code, _, err = self.run_cli("add-client", "דנה", "--phone", "abc")
        self.assertEqual(code, 1)

    def test_clients_json(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("clients", "--json")
        data = json.loads(out)
        self.assertEqual(len(data), 8)

    def test_add_visit_and_list(self):
        self.run_cli("add-client", "דנה דוגמה")
        code, out, _ = self.run_cli("add-visit", "1", "לק ג'ל", "180.50")
        self.assertEqual(code, 0)
        self.assertIn("180.50", out)
        code, out, _ = self.run_cli("visits", "--client", "1")
        self.assertIn("לק ג'ל", out)

    def test_add_visit_unknown_client_fails(self):
        code, _, _ = self.run_cli("add-visit", "99", "טיפול", "100")
        self.assertEqual(code, 1)

    def test_add_visit_bad_amount_fails(self):
        self.run_cli("add-client", "דנה")
        code, _, _ = self.run_cli("add-visit", "1", "טיפול", "free")
        self.assertEqual(code, 1)

    def test_show_client(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("show-client", "1")
        self.assertEqual(code, 0)
        self.assertIn("typical interval: 21", out)

    def test_due_and_winback_alias(self):
        self.run_cli("seed-demo")
        for cmd in ("due", "winback"):
            code, out, _ = self.run_cli(cmd)
            self.assertEqual(code, 0)
            self.assertIn("Invite back today (4)", out)

    def test_due_json(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("due", "--json")
        data = json.loads(out)
        self.assertEqual(len(data), 4)
        self.assertIn("message", data[0])

    def test_birthdays(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("birthdays")
        self.assertEqual(code, 0)
        self.assertIn("turning", out)

    def test_message_command(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("message", "1")
        self.assertEqual(code, 0)
        self.assertIn("דנה", out)

    def test_mark_sent_removes_from_due(self):
        self.run_cli("seed-demo")
        code, _, _ = self.run_cli("mark-sent", "1")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("due")
        self.assertIn("Invite back today (3)", out)

    def test_mark_sent_duplicate_fails_then_force(self):
        self.run_cli("seed-demo")
        self.run_cli("mark-sent", "1")
        self.assertEqual(self.run_cli("mark-sent", "1")[0], 1)
        self.assertEqual(self.run_cli("mark-sent", "1", "--force")[0], 0)

    def test_report_text_and_json(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("report")
        self.assertIn("Most loyal", out)
        code, out, _ = self.run_cli("report", "--json")
        self.assertIn("return_stats", json.loads(out))

    def test_delete_client_and_visit(self):
        self.run_cli("seed-demo")
        self.assertEqual(self.run_cli("delete-visit", "1")[0], 0)
        self.assertEqual(self.run_cli("delete-client", "1")[0], 0)
        code, out, _ = self.run_cli("clients", "--json")
        self.assertEqual(len(json.loads(out)), 7)

    def test_dashboard_json(self):
        self.run_cli("seed-demo")
        code, out, _ = self.run_cli("dashboard", "--json")
        self.assertEqual(json.loads(out)["due_today"], 4)

    def test_empty_due_message(self):
        self.run_cli("init")
        code, out, _ = self.run_cli("due")
        self.assertIn("Nobody", out)


class TestCsv(CliCase):
    def seeded_store(self):
        store = Store(":memory:")
        store.init_schema()
        ClientBackService(store).seed_demo(TODAY)
        return store

    def test_export_creates_three_files(self):
        store = self.seeded_store()
        counts = io_csv.export_csv(store, self.tmp.name)
        self.assertEqual(counts["clients"], 8)
        for name in ("clients.csv", "visits.csv", "messages.csv"):
            self.assertTrue((Path(self.tmp.name) / name).exists())

    def test_round_trip(self):
        store = self.seeded_store()
        io_csv.export_csv(store, self.tmp.name)
        fresh = Store(":memory:")
        fresh.init_schema()
        counts = io_csv.import_csv(fresh, self.tmp.name)
        self.assertEqual(counts["clients"], 8)
        self.assertEqual(fresh.count_visits(), store.count_visits())
        self.assertEqual(fresh.count_messages(), store.count_messages())
        self.assertEqual([c.name for c in fresh.list_clients()],
                         [c.name for c in store.list_clients()])

    def test_round_trip_preserves_amounts(self):
        store = self.seeded_store()
        io_csv.export_csv(store, self.tmp.name)
        fresh = Store(":memory:")
        fresh.init_schema()
        io_csv.import_csv(fresh, self.tmp.name)
        self.assertEqual(sum(v.amount_cents for v in fresh.list_visits()),
                         sum(v.amount_cents for v in store.list_visits()))

    def test_import_missing_directory(self):
        store = Store(":memory:")
        store.init_schema()
        with self.assertRaises(ValidationError):
            io_csv.import_csv(store, str(Path(self.tmp.name) / "nope"))

    def test_import_bad_row_names_line(self):
        Path(self.tmp.name, "clients.csv").write_text(
            "id,name,phone,birthday\n1,,050-0000001,\n", encoding="utf-8")
        store = Store(":memory:")
        store.init_schema()
        with self.assertRaises(ValidationError) as ctx:
            io_csv.import_csv(store, self.tmp.name)
        self.assertIn("line 2", str(ctx.exception))

    def test_import_missing_column(self):
        Path(self.tmp.name, "clients.csv").write_text(
            "id,phone\n1,050-0000001\n", encoding="utf-8")
        store = Store(":memory:")
        store.init_schema()
        with self.assertRaises(ValidationError):
            io_csv.import_csv(store, self.tmp.name)

    def test_import_without_ids(self):
        Path(self.tmp.name, "clients.csv").write_text(
            "name,phone,birthday\nדנה דוגמה,050-0000001,1990-05-01\n",
            encoding="utf-8")
        store = Store(":memory:")
        store.init_schema()
        counts = io_csv.import_csv(store, self.tmp.name)
        self.assertEqual(counts["clients"], 1)

    def test_cli_export_import(self):
        self.run_cli("seed-demo")
        export_dir = str(Path(self.tmp.name) / "out")
        code, out, _ = self.run_cli("export", export_dir)
        self.assertEqual(code, 0)
        self.assertIn("Exported 8 clients", out)
        other_db = str(Path(self.tmp.name) / "other.db")
        out_io = io.StringIO()
        with redirect_stdout(out_io):
            code = main(["--db", other_db, "import", export_dir])
        self.assertEqual(code, 0)
        self.assertIn("Imported 8 clients", out_io.getvalue())


if __name__ == "__main__":
    unittest.main()
