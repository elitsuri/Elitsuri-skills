"""Regression tests for the QA and independent-review findings.

Each test class names the finding it pins down (Q1-Q4 from QA,
R1-R9 from review).  No network beyond localhost, no sleeps: lock
tests shorten the busy timeout instead of waiting out the default.
"""

import csv
import http.client
import io
import os
import socket
import sqlite3
import stat
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from cleaningdesk import domain, io_csv, reports, services
from cleaningdesk.cli import main
from cleaningdesk.errors import ConflictError, LockedError, ValidationError
from cleaningdesk.store import TABLES, Store
from cleaningdesk.web import _Handler, make_server

TOKEN = "regression-token-0123456789"
TS = "2026-01-01T00:00:00+00:00"


def run_cli(db, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--db", str(db), *argv])
    return code, out.getvalue(), err.getvalue()


def mutate_csv(text, table, **changes):
    """Rewrite the first data row of a table CSV with field changes."""
    rows = list(csv.reader(io.StringIO(text, newline="")))
    header = rows[0]
    assert header == TABLES[table]
    for column, value in changes.items():
        rows[1][header.index(column)] = str(value)
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue()


class CliCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "test.db"

    def cli(self, *argv, db=None):
        return run_cli(db or self.db, *argv)

    def cli_ok(self, *argv, db=None):
        code, out, err = self.cli(*argv, db=db)
        self.assertEqual(code, 0, f"{argv} failed: {err}\n{out}")
        return out

    def seed_client_site(self, db=None):
        self.cli_ok("client-add", "--name", "Acme", db=db)
        self.cli_ok("site-add", "--client-id", "1", "--name", "HQ", db=db)


class TestQ1SnapshotCli(CliCase):
    def test_export_all_then_import_all_round_trip(self):
        self.cli_ok("demo")
        dump = Path(self.tmp.name) / "dump"
        self.cli_ok("export", "--all", "--dir", str(dump))
        self.assertEqual(
            sorted(p.name for p in dump.iterdir()),
            sorted(f"{table}.csv" for table in TABLES))
        restored = Path(self.tmp.name) / "restored.db"
        out = self.cli_ok("import", "--all", "--dir", str(dump),
                          db=restored)
        self.assertIn("imported 3 rows into clients", out)
        self.assertIn("snapshot restored", out)
        self.assertIn("Northwind Offices",
                      self.cli_ok("client-list", db=restored))

    def test_import_all_into_non_empty_db_fails_cleanly(self):
        self.cli_ok("demo")
        dump = Path(self.tmp.name) / "dump"
        self.cli_ok("export", "--all", "--dir", str(dump))
        code, _, err = self.cli("import", "--all", "--dir", str(dump))
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("error:"), err)
        self.assertNotIn("Traceback", err)
        # Original data untouched.
        self.assertIn("clients: 3", self.cli_ok("dashboard"))

    def test_import_all_missing_files(self):
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        code, _, err = self.cli("import", "--all", "--dir", str(empty_dir))
        self.assertEqual(code, 1)
        self.assertIn("missing", err)

    def test_table_out_in_forms_and_conflicts(self):
        self.seed_client_site()
        target = Path(self.tmp.name) / "clients.csv"
        self.cli_ok("export", "--table", "clients", "--out", str(target))
        other = Path(self.tmp.name) / "other.db"
        out = self.cli_ok("import", "--table", "clients",
                          "--in", str(target), db=other)
        self.assertIn("imported 1 rows into clients", out)
        # Positional and option forms must agree when both are given.
        code, _, err = self.cli("export", "clients", "--table", "sites")
        self.assertEqual(code, 1)
        self.assertIn("conflicting", err)
        code, _, err = self.cli("import", "clients", str(target),
                                "--in", str(target) + ".other")
        self.assertEqual(code, 1)
        self.assertIn("conflicting", err)


class TestQ2ChecklistSplit(CliCase):
    def test_plan_checklist_comma_split_and_repeatable(self):
        self.seed_client_site()
        out = self.cli_ok(
            "plan-add", "--site-id", "1", "--name", "Weekly",
            "--frequency-days", "7", "--start-date", "2026-01-05",
            "--start-time", "09:00", "--duration-minutes", "60",
            "--price", "100",
            "--checklist", "Empty bins, Kitchen ,Bathrooms",
            "--checklist", "Floors,, Windows ")
        self.assertIn(
            "checklist: Empty bins, Kitchen, Bathrooms, Floors, Windows",
            out)
        self.cli_ok("generate", "--plan-id", "1",
                    "--from-date", "2026-01-05", "--to-date", "2026-01-05")
        show = self.cli_ok("job-show", "--job-id", "1")
        for label in ("Empty bins", "Kitchen", "Bathrooms", "Floors",
                      "Windows"):
            self.assertIn(label, show)

    def test_job_checklist_comma_split(self):
        self.seed_client_site()
        out = self.cli_ok(
            "job-add", "--site-id", "1", "--scheduled-date", "2026-01-06",
            "--start-time", "09:00", "--duration-minutes", "60",
            "--price", "100", "--checklist", "A,B, C")
        for label in ("A", "B", "C"):
            self.assertIn(label, out)


class TestQ3UserGuideSequence(CliCase):
    """The USER_GUIDE examples, in order, on a fresh database."""

    def test_guide_sequence_ids(self):
        steps = [
            ("init",),
            ("dashboard",),
            ("client-add", "--name", "Acme Offices Ltd", "--email",
             "ops@acme.example", "--phone", "050-1234567"),
            ("site-add", "--client-id", "1", "--name", "Head office",
             "--address", "12 Industrial Way", "--area-sqm", "420",
             "--access-notes", "Key at guard desk"),
            ("cleaner-add", "--name", "Dana Levi", "--hourly-rate", "45",
             "--max-daily-minutes", "480"),
            ("plan-add", "--site-id", "1", "--name", "Office clean",
             "--frequency-days", "2", "--start-date", "2026-12-21",
             "--start-time", "18:00", "--duration-minutes", "120",
             "--price", "350", "--checklist",
             "Empty bins,Kitchen,Bathrooms,Floors"),
            ("generate", "--plan-id", "1", "--from-date", "2026-12-21",
             "--to-date", "2027-01-31"),
            ("schedule", "--date-from", "2026-12-21",
             "--date-to", "2026-12-28"),
            ("job-assign", "--job-id", "5", "--cleaner-id", "1"),
            ("job-start", "--job-id", "5"),
            ("job-show", "--job-id", "5"),
            ("checklist-done", "--item-id", "17"),
            ("checklist-done", "--item-id", "18"),
            ("checklist-done", "--item-id", "19"),
            ("checklist-done", "--item-id", "20"),
            ("job-complete", "--job-id", "5"),
            ("inspect-add", "--job-id", "5", "--inspector", "Ops manager",
             "--score", "92"),
            ("job-add", "--site-id", "1", "--scheduled-date", "2026-12-24",
             "--start-time", "09:00", "--duration-minutes", "180",
             "--price", "500", "--cleaner-id", "1"),
            ("supply-add", "--name", "Floor detergent 5L", "--unit",
             "bottle", "--stock-qty", "10", "--reorder-level", "3",
             "--unit-cost", "38"),
            ("supply-consume", "--job-id", "5", "--supply-id", "1",
             "--qty", "1"),
            ("low-stock",),
            ("bill-job", "--job-id", "5"),
            ("charge-list", "--status", "open"),
            ("pay", "--charge-id", "1", "--amount", "413", "--method",
             "transfer", "--reference", "FT-991"),
            ("arrears",),
            ("statement", "--client-id", "1"),
            ("dashboard",),
            ("workload", "--date-from", "2026-12-01",
             "--date-to", "2026-12-31"),
            ("revenue", "--months", "12"),
            ("profitability", "--date-from", "2026-12-01",
             "--date-to", "2026-12-31"),
            ("quality", "--date-from", "2026-12-01",
             "--date-to", "2026-12-31"),
        ]
        outputs = {}
        for argv in steps:
            outputs[argv[0]] = self.cli_ok(*argv)
        self.assertIn("created: 21", outputs["generate"])
        self.assertIn("charge 1 created", outputs["bill-job"])
        self.assertIn("total_cents: 413.00", outputs["bill-job"])
        # Profitability revenue is net of VAT: 350.00, not 413.00.
        self.assertIn("350.00", outputs["profitability"])
        self.assertIn("222.00", outputs["profitability"])
        dump = Path(self.tmp.name) / "backup-2026-12-19"
        self.cli_ok("export", "--all", "--dir", str(dump))
        restored = Path(self.tmp.name) / "new.db"
        self.cli_ok("import", "--all", "--dir", str(dump), db=restored)
        clients_csv = Path(self.tmp.name) / "clients.csv"
        self.cli_ok("export", "--table", "clients",
                    "--out", str(clients_csv))
        other = Path(self.tmp.name) / "other.db"
        self.cli_ok("import", "--table", "clients",
                    "--in", str(clients_csv), db=other)


class TestQ4ProfitabilityNetOfVat(unittest.TestCase):
    def test_revenue_excludes_vat_and_uncompleted(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        client = services.add_client(store, "Acme")
        site = services.add_site(store, client["id"], "HQ")
        job = services.add_job(store, site["id"], "2026-06-10", "09:00",
                               60, "100.00")
        services.complete_job(store, job["id"], force=True)
        # Net 100.00 - 10.00 discount = 90.00 revenue; total with VAT
        # is 106.20 and must NOT be the revenue figure.
        services.create_charge(store, client["id"], "Clean", "100.00",
                               discount="10.00", job_id=job["id"],
                               issued_date="2026-06-10")
        scheduled = services.add_job(store, site["id"], "2026-06-11",
                                     "09:00", 60, "50.00")
        store.insert("charges", {
            "client_id": client["id"], "job_id": scheduled["id"],
            "description": "Not yet earned", "net_cents": 5000,
            "discount_cents": 0, "tax_rate_bp": 0, "total_cents": 5000,
            "status": "open", "issued_date": "2026-06-11",
            "due_date": "2026-07-11",
            "created_at": TS, "updated_at": TS,
        })
        rows = reports.site_profitability(store, "2026-06-01",
                                          "2026-06-30")
        self.assertEqual(rows[0]["revenue_cents"], 9000)


def build_snapshot():
    """A small consistent database exported as a snapshot dict."""
    store = Store(":memory:")
    client = services.add_client(store, "Acme")
    site = services.add_site(store, client["id"], "HQ")
    plan = services.add_plan(store, site["id"], "Weekly", 7,
                             "2026-06-01", "09:00", 60, "100.00",
                             checklist=["Kitchen"])
    services.generate_jobs(store, plan["id"], "2026-06-01", "2026-06-01")
    job = services.list_jobs(store)[0]
    services.complete_job(store, job["id"], force=True)
    charge = services.bill_job(store, job["id"],
                               issued_date="2026-06-01")
    services.record_payment(store, charge["id"], "18.00",
                            paid_date="2026-06-02")
    snapshot = io_csv.export_snapshot(store)
    store.close()
    return snapshot


class TestR1ImportSemantics(unittest.TestCase):
    def assert_snapshot_rejected(self, snapshot):
        store = Store(":memory:")
        self.addCleanup(store.close)
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(store, snapshot)
        # Nothing committed.
        self.assertEqual(
            store.one("SELECT COUNT(*) AS n FROM clients")["n"], 0)
        self.assertEqual(
            store.one("SELECT COUNT(*) AS n FROM charges")["n"], 0)

    def test_consistent_snapshot_accepted(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        counts = io_csv.import_snapshot(store, build_snapshot())
        self.assertEqual(counts["charges"], 1)
        self.assertEqual(counts["payments"], 1)

    def test_bad_calendar_date_rejected(self):
        snapshot = build_snapshot()
        snapshot["jobs"] = mutate_csv(
            snapshot["jobs"], "jobs", scheduled_date="2026-02-30")
        self.assert_snapshot_rejected(snapshot)

    def test_charge_total_mismatch_rejected(self):
        snapshot = build_snapshot()
        snapshot["charges"] = mutate_csv(
            snapshot["charges"], "charges", total_cents="999999")
        self.assert_snapshot_rejected(snapshot)

    def test_status_paid_without_full_payment_rejected(self):
        snapshot = build_snapshot()  # charge is partial (18 of 118)
        snapshot["charges"] = mutate_csv(
            snapshot["charges"], "charges", status="paid")
        self.assert_snapshot_rejected(snapshot)

    def test_overpayment_rejected(self):
        snapshot = build_snapshot()
        snapshot["payments"] = mutate_csv(
            snapshot["payments"], "payments", amount_cents="999999")
        snapshot["charges"] = mutate_csv(
            snapshot["charges"], "charges", status="paid")
        self.assert_snapshot_rejected(snapshot)

    def test_void_charge_with_payment_rejected(self):
        snapshot = build_snapshot()
        snapshot["charges"] = mutate_csv(
            snapshot["charges"], "charges", status="void")
        self.assert_snapshot_rejected(snapshot)

    def test_bad_checklist_json_rejected(self):
        for bad in ('{"a": 1}', '[""]', '["  "]', "[1]",
                    "[" + ",".join('"x"' for _ in range(51)) + "]",
                    "not json"):
            snapshot = build_snapshot()
            snapshot["plans"] = mutate_csv(
                snapshot["plans"], "plans", checklist=bad)
            with self.subTest(checklist=bad[:30]):
                self.assert_snapshot_rejected(snapshot)

    def test_bad_timestamp_rejected(self):
        snapshot = build_snapshot()
        snapshot["clients"] = mutate_csv(
            snapshot["clients"], "clients",
            created_at="2026-02-30T09:00:00+00:00")
        self.assert_snapshot_rejected(snapshot)

    def test_bad_time_rejected(self):
        snapshot = build_snapshot()
        snapshot["plans"] = mutate_csv(
            snapshot["plans"], "plans", start_time="25:00")
        self.assert_snapshot_rejected(snapshot)

    def test_single_table_charge_status_checked(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        client = services.add_client(store, "Acme")
        header = ",".join(TABLES["charges"])
        row = (f"9,{client['id']},,Clean,10000,0,0,10000,paid,"
               f"2026-06-01,2026-07-01,{TS},{TS}")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(store, "charges", header + "\n" + row + "\n")
        self.assertEqual(
            store.one("SELECT COUNT(*) AS n FROM charges")["n"], 0)

    def test_single_table_payment_status_checked(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        client = services.add_client(store, "Acme")
        charge = services.create_charge(
            store, client["id"], "Clean", "100.00", tax_rate_bp=0,
            issued_date="2026-06-01")
        header = ",".join(TABLES["payments"])
        # Charge is still 'open'; importing a part payment without the
        # status change is inconsistent and must roll back.
        row = (f"9,{charge['id']},5000,transfer,2026-06-02,,{TS},{TS}")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(store, "payments", header + "\n" + row + "\n")
        self.assertEqual(
            store.one("SELECT COUNT(*) AS n FROM payments")["n"], 0)


class TestR2HugeValues(CliCase):
    def test_domain_caps(self):
        for bad in ("9" * 5000, "9" * 5000 + ".99", 10 ** 30,
                    Decimal("1e999999"), 1e308, float("inf")):
            with self.subTest(value=str(bad)[:20]):
                with self.assertRaises(ValidationError):
                    domain.parse_money(bad)
        for bad in ("9" * 5000, Decimal("1e999999"), 10 ** 20):
            with self.assertRaises(ValidationError):
                domain.require_int(bad, "qty")
        self.assertEqual(domain.parse_money("10000000000000.00"),
                         10 ** 15)
        with self.assertRaises(ValidationError):
            domain.parse_money("10000000000000.01")

    def test_unicode_digits_rejected(self):
        arabic = "١٢٣"  # Arabic-Indic digits
        with self.assertRaises(ValidationError):
            domain.parse_money(arabic)
        with self.assertRaises(ValidationError):
            domain.require_int(arabic, "qty")
        with self.assertRaises(ValidationError):
            domain.parse_time("٠٩:٠٠")
        with self.assertRaises(ValidationError):
            domain.parse_date("٢٠٢٦-٠١-٠١")

    def test_csv_huge_int_rejected(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        header = ",".join(TABLES["clients"])
        row = f"{'9' * 5000},Acme,,,,,1,{TS},{TS}"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(store, "clients", header + "\n" + row + "\n")
        row = f"1,Acme,,,,,{10 ** 20},{TS},{TS}"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(store, "clients", header + "\n" + row + "\n")

    def test_cli_huge_values_clean_error(self):
        self.seed_client_site()
        for argv in (
            ("charge-add", "--client-id", "1", "--description", "X",
             "--net", "9" * 5000),
            ("job-show", "--job-id", str(10 ** 30)),
            ("site-add", "--client-id", str(10 ** 30), "--name", "X"),
            ("supply-add", "--name", "Soap", "--stock-qty",
             str(10 ** 20)),
        ):
            code, _, err = self.cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertTrue(err.startswith("error:"), err)
            self.assertNotIn("Traceback", err)


class TestR4StoreLocking(CliCase):
    def test_open_existing_schema_needs_no_write_lock(self):
        Store(str(self.db)).close()
        other = sqlite3.connect(str(self.db), isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        other.execute(
            "INSERT INTO clients (name) VALUES ('Lock Holder')")
        # Opening (and reading) must succeed under the write lock.
        store = Store(str(self.db), busy_timeout_ms=200)
        self.addCleanup(store.close)
        self.assertEqual(
            store.one("SELECT COUNT(*) AS n FROM clients")["n"], 0)
        other.execute("ROLLBACK")

    def test_locked_database_raises_locked_error(self):
        Store(str(self.db)).close()
        other = sqlite3.connect(str(self.db), isolation_level=None)
        self.addCleanup(other.close)
        # In WAL mode readers are never blocked, so use a rollback
        # journal to exercise the locked-on-open mapping; the write
        # path below covers the WAL case.
        other.execute("PRAGMA journal_mode = DELETE").fetchone()
        other.execute("BEGIN EXCLUSIVE")
        with self.assertRaises(LockedError):
            Store(str(self.db), busy_timeout_ms=100)
        other.execute("ROLLBACK")

    def test_write_under_write_lock_raises_locked_error(self):
        Store(str(self.db)).close()
        other = sqlite3.connect(str(self.db), isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        store = Store(str(self.db), busy_timeout_ms=100)
        self.addCleanup(store.close)
        with self.assertRaises(LockedError):
            with store.transaction():
                store.insert("clients", {"name": "Blocked"})
        other.execute("ROLLBACK")

    def test_cli_locked_database_clean_error(self):
        Store(str(self.db)).close()
        other = sqlite3.connect(str(self.db), isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        real_store = Store
        with mock.patch(
                "cleaningdesk.cli.Store",
                lambda path: real_store(path, busy_timeout_ms=100)):
            code, _, err = self.cli("client-add", "--name", "Blocked")
        self.assertEqual(code, 1)
        self.assertIn("locked", err)
        self.assertNotIn("Traceback", err)
        other.execute("ROLLBACK")


class TestR8CliDatabaseHandling(CliCase):
    def test_conflicting_db_values(self):
        other = Path(self.tmp.name) / "other.db"
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", str(self.db), "init",
                         "--db", str(other)])
        self.assertEqual(code, 1)
        self.assertIn("conflicting --db", err.getvalue())
        # Same value twice is fine.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(["--db", str(self.db), "init",
                         "--db", str(self.db)])
        self.assertEqual(code, 0)

    def test_abbreviations_rejected(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", str(self.db), "site-add", "--clien", "1",
                      "--name", "HQ"])
        self.assertEqual(ctx.exception.code, 2)

    def test_export_overwrite_requires_force(self):
        self.seed_client_site()
        target = Path(self.tmp.name) / "clients.csv"
        self.cli_ok("export", "clients", "--out", str(target))
        code, _, err = self.cli("export", "clients", "--out", str(target))
        self.assertEqual(code, 1)
        self.assertIn("--force", err)
        self.cli_ok("export", "clients", "--out", str(target), "--force")
        dump = Path(self.tmp.name) / "dump"
        self.cli_ok("export", "--all", "--dir", str(dump))
        code, _, err = self.cli("export", "--all", "--dir", str(dump))
        self.assertEqual(code, 1)
        self.assertIn("--force", err)
        self.cli_ok("export", "--all", "--dir", str(dump), "--force")

    def test_non_sqlite_file_clean_error(self):
        bogus = Path(self.tmp.name) / "bogus.db"
        bogus.write_bytes(b"this is not a database at all" * 10)
        code, _, err = self.cli("client-list", db=bogus)
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("error:"), err)
        self.assertNotIn("Traceback", err)

    def test_foreign_sqlite_database_refused(self):
        foreign = Path(self.tmp.name) / "foreign.db"
        conn = sqlite3.connect(str(foreign))
        conn.execute("CREATE TABLE widgets (id INTEGER, label TEXT)")
        conn.execute("INSERT INTO widgets VALUES (1, 'keep me')")
        conn.commit()
        conn.close()
        code, _, err = self.cli("client-list", db=foreign)
        self.assertEqual(code, 1)
        self.assertIn("not a CleaningDesk database", err)
        conn = sqlite3.connect(str(foreign))
        try:
            rows = conn.execute("SELECT label FROM widgets").fetchall()
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]
        finally:
            conn.close()
        self.assertEqual(rows, [("keep me",)])
        self.assertEqual(tables, ["widgets"])  # nothing adopted/added

    def test_empty_file_auto_initialises(self):
        empty = Path(self.tmp.name) / "empty.db"
        empty.touch()
        self.assertIn("(none)", self.cli_ok("client-list", db=empty))
        self.cli_ok("client-add", "--name", "Acme", db=empty)


class TestR9AssortedServices(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        client = services.add_client(self.store, "Acme")
        self.site = services.add_site(self.store, client["id"], "HQ")
        self.client = client

    def test_reschedule_onto_cancelled_occurrence_conflict(self):
        plan = services.add_plan(
            self.store, self.site["id"], "Weekly", 7, "2026-06-01",
            "09:00", 60, "100.00")
        services.generate_jobs(self.store, plan["id"], "2026-06-01",
                               "2026-06-15")
        jobs = services.list_jobs(self.store)
        services.cancel_job(self.store, jobs[1]["id"])
        with self.assertRaises(ConflictError):
            services.reschedule_job(
                self.store, jobs[0]["id"],
                jobs[1]["scheduled_date"], jobs[1]["start_time"])

    def test_payment_terms_clamped(self):
        for setting, expected_days in (("99999", 30), ("-5", 30),
                                       ("abc", 30), ("3650", 3650),
                                       ("0", 0)):
            self.store.set_setting("payment_terms_days", setting)
            charge = services.create_charge(
                self.store, self.client["id"], "Clean", "10.00",
                issued_date="2026-01-01")
            from datetime import date, timedelta
            expected = (date(2026, 1, 1)
                        + timedelta(days=expected_days)).isoformat()
            self.assertEqual(charge["due_date"], expected, setting)

    def test_formula_guard_extended_round_trip(self):
        values = ["  =cmd", " =x", "|cmd", "%cmd", "  |x", "'  =x",
                  "''  @x", " %x", "'%x", "  plain", "' plain",
                  "\t=cmd", " \t+cmd"]
        for value in values:
            # Direct insert: services strip surrounding whitespace,
            # but imported/legacy rows may carry it.
            self.store.insert("clients", {
                "name": value, "email": "", "phone": "", "address": "",
                "notes": value, "active": 1,
                "created_at": TS, "updated_at": TS,
            })
        text = io_csv.export_csv(self.store, "clients")
        for dangerous in ("  =cmd", "|cmd", "%cmd"):
            self.assertIn("'" + dangerous, text)
        other = Store(":memory:")
        self.addCleanup(other.close)
        io_csv.import_csv(other, "clients", text)
        self.assertEqual(io_csv.export_csv(other, "clients"), text)
        stored = [r["name"] for r in other.all(
            "SELECT name FROM clients ORDER BY id")]
        self.assertEqual(stored[1:], values)  # [0] is setUp's Acme

    def test_db_file_chmod_600(self):
        if os.name != "posix":
            self.skipTest("POSIX only")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private.db"
            Store(str(path)).close()
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode, 0o600)


class TestR5CliShortToken(CliCase):
    def test_serve_short_token_clean_error(self):
        code, _, err = self.cli("serve", "--token", "short",
                                "--port", "0")
        self.assertEqual(code, 1)
        self.assertIn("at least 16", err)
        self.assertNotIn("Traceback", err)


class TestR9CliAnsiStripping(CliCase):
    def test_ansi_and_control_chars_stripped_from_display(self):
        evil = "\x1b[31mRed\x1b[0m\x07 Co\x1b]8;;http://x\x07link"
        self.cli_ok("client-add", "--name", evil)
        out = self.cli_ok("client-list")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("Red", out)


# ---------------------------------------------------------------------------
# Web regressions (R2/R3/R5/R6/R7/R9)
# ---------------------------------------------------------------------------

class WebCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = str(Path(cls.tmp.name) / "web.db")
        store = Store(cls.db)
        client = services.add_client(store, "Web Client")
        cls.site = services.add_site(store, client["id"], "Web Site")
        store.close()
        cls.server = make_server(cls.db, host="127.0.0.1", port=0,
                                 token=TOKEN)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            data = response.read().decode("utf-8", errors="replace")
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    def raw(self, payload: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=10) as sock:
            sock.sendall(payload)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks)


class TestWebRegressions(WebCase):
    def test_non_ascii_secrets_do_not_crash(self):
        # Bearer with raw UTF-8 bytes, cookie with %-encoded UTF-8,
        # login form with a non-ASCII token, CSRF with non-ASCII.
        status, _, _ = self.request(
            "GET", "/clients",
            headers={"Authorization": "Bearer tökén-üñïçødé-123456"})
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "GET", "/clients",
            headers={"Cookie": "cd_token=%C3%B6%C3%A9%C3%A8"})
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "POST", "/login",
            body=urlencode({"token": "tökén-üñïçødé-123456"}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 401)
        status, _, body = self.request("GET", "/clients",
                                       headers=self.bearer())
        self.assertEqual(status, 200)
        import re
        csrf = re.search(r"name='csrf' value='([0-9a-f]+)'", body).group(1)
        status, _, _ = self.request(
            "POST", "/clients",
            body=urlencode({"name": "X", "csrf": "üñïçødé"}),
            headers={**self.bearer(),
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)
        # Server still healthy afterwards.
        status, _, _ = self.request("GET", "/", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertTrue(csrf)

    def test_strict_host_parsing(self):
        for host in ("localhost.evil.example", "localhost:abc",
                     "local_host", "127.0.0.1.evil.example", "[::1",
                     "evil@localhost", "localhost.", "::1",
                     "localhost:8765:9", "-localhost", "local host"):
            status, _, _ = self.request(
                "GET", "/clients",
                headers={**self.bearer(), "Host": host})
            self.assertEqual(status, 403, host)
        for host in (f"localhost:{self.port}", "LOCALHOST",
                     f"[::1]:{self.port}", "127.0.0.1"):
            status, _, _ = self.request(
                "GET", "/clients",
                headers={**self.bearer(), "Host": host})
            self.assertEqual(status, 200, host)

    def test_allowed_hosts_env_strict(self):
        env = {"CLEANINGDESK_ALLOWED_HOSTS":
               "intranet.example:9000, bad_host!, other.example"}
        with mock.patch.dict(os.environ, env):
            cases = (("intranet.example:9000", 200),
                     ("intranet.example:1234", 403),
                     ("other.example:5555", 200),
                     ("bad_host", 403))
            for host, expected in cases:
                status, _, _ = self.request(
                    "GET", "/clients",
                    headers={**self.bearer(), "Host": host})
                self.assertEqual(status, expected, host)

    def test_chunked_body_rejected_and_closed(self):
        response = self.raw(
            b"POST /login HTTP/1.1\r\n"
            + f"Host: 127.0.0.1:{self.port}\r\n".encode()
            + b"Transfer-Encoding: chunked\r\n\r\n"
            + b"5\r\nhello\r\n0\r\n\r\n")
        text = response.decode("utf-8", errors="replace")
        self.assertIn(" 400 ", text.splitlines()[0])
        self.assertIn("connection: close", text.lower())

    def test_unconsumed_body_closes_connection(self):
        # Unauthenticated POST with a body, pipelined with a second
        # request: the server must answer once and close, never parse
        # the leftover body / second request as a new request.
        body = urlencode({"name": "Nope"})
        payload = (
            "POST /clients HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Content-Type: application/x-www-form-urlencoded\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
            f"{body}"
            "GET / HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n\r\n"
        ).encode()
        text = self.raw(payload).decode("utf-8", errors="replace")
        self.assertEqual(text.count("HTTP/1.1"), 1, text)
        self.assertIn(" 401 ", text.splitlines()[0])
        self.assertIn("connection: close", text.lower())

    def test_unsupported_methods_405_with_headers(self):
        for method in ("OPTIONS", "TRACE", "PUT", "DELETE", "PATCH",
                       "FROBNICATE"):
            status, headers, _ = self.request(
                method, "/clients", headers=self.bearer())
            self.assertEqual(status, 405, method)
            self.assertEqual(headers.get("X-Content-Type-Options"),
                             "nosniff", method)

    def test_handler_socket_timeout(self):
        self.assertEqual(_Handler.timeout, 30)

    def test_huge_and_unicode_form_values_400(self):
        status, _, body = self.request("GET", "/jobs",
                                       headers=self.bearer())
        self.assertEqual(status, 200)
        import re
        csrf = re.search(r"name='csrf' value='([0-9a-f]+)'", body).group(1)
        for fields in (
            {"site_id": "9" * 5000},
            {"site_id": "١٢٣"},  # Arabic-Indic digits
            {"site_id": str(self.site["id"]), "price": "9" * 5000},
        ):
            form = {"csrf": csrf, "site_id": str(self.site["id"]),
                    "scheduled_date": "2027-01-01", "start_time": "09:00",
                    "duration_minutes": "60", "price": "10.00",
                    "cleaner_id": "", "notes": "", "checklist": ""}
            form.update(fields)
            status, _, _ = self.request(
                "POST", "/jobs", body=urlencode(form),
                headers={**self.bearer(),
                         "Content-Type":
                         "application/x-www-form-urlencoded"})
            self.assertEqual(status, 400, fields)

    def test_locked_database_503(self):
        import re
        status, _, body = self.request("GET", "/clients",
                                       headers=self.bearer())
        self.assertEqual(status, 200)
        csrf = re.search(r"name='csrf' value='([0-9a-f]+)'", body).group(1)
        other = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        real_store = Store
        try:
            with mock.patch(
                    "cleaningdesk.web.Store",
                    lambda path: real_store(path, busy_timeout_ms=100)):
                status, _, body = self.request(
                    "POST", "/clients",
                    body=urlencode({"name": "Blocked", "csrf": csrf}),
                    headers={**self.bearer(),
                             "Content-Type":
                             "application/x-www-form-urlencoded"})
            self.assertEqual(status, 503)
            self.assertIn("locked", body.lower())
        finally:
            other.execute("ROLLBACK")


class TestWebTokenPolicy(unittest.TestCase):
    def make(self, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = str(Path(tmp.name) / "web.db")
        return make_server(db, host="127.0.0.1", port=0, **kwargs)

    def test_short_token_rejected(self):
        with self.assertRaises(ValidationError):
            self.make(token="short")
        with mock.patch.dict(os.environ,
                             {"CLEANINGDESK_TOKEN": "also-short"}):
            with self.assertRaises(ValidationError):
                self.make()

    def test_generated_token_long_enough(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLEANINGDESK_TOKEN", None)
            server = self.make()
        self.addCleanup(server.server_close)
        self.assertGreaterEqual(len(server.token), 16)

    def test_non_loopback_bind_warns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = str(Path(tmp.name) / "web.db")
        err = io.StringIO()
        with redirect_stderr(err):
            server = make_server(db, host="0.0.0.0", port=0, token=TOKEN)
        self.addCleanup(server.server_close)
        self.assertIn("warning", err.getvalue().lower())
        err = io.StringIO()
        with redirect_stderr(err):
            server = make_server(db, host="127.0.0.1", port=0,
                                 token=TOKEN)
        self.addCleanup(server.server_close)
        self.assertEqual(err.getvalue(), "")

    def test_login_rate_limiting(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = str(Path(tmp.name) / "web.db")
        server = make_server(db, host="127.0.0.1", port=0, token=TOKEN)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def login(token):
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=10)
            try:
                conn.request(
                    "POST", "/login",
                    body=urlencode({"token": token}),
                    headers={"Content-Type":
                             "application/x-www-form-urlencoded"})
                response = conn.getresponse()
                response.read()
                return response.status, dict(response.getheaders())
            finally:
                conn.close()

        for _ in range(5):
            status, _ = login("wrong-token-value")
            self.assertEqual(status, 401)
        # Even the correct token is locked out now.
        status, headers = login(TOKEN)
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", headers)


if __name__ == "__main__":
    unittest.main()
