"""Regression tests for the audit findings fixed in PhysioDesk Pro.

Covers multi-process races, CSV formula (DDE) protection, partial
snapshots, import cross-field validation, one claim per plan,
revenue-by-month union months, web hardening, overflow inputs and
the assorted lifecycle/report guards.
"""

import csv
import io
import json
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(__file__), "..", "..", "..",
        "software-upload", "physiodesk-pro", "src"))

from physiodesk import PhysioService, Store, reports  # noqa: E402
from physiodesk.cli import main as cli_main  # noqa: E402
from physiodesk.errors import (  # noqa: E402
    ConflictError,
    PhysioError,
    ValidationError,
)
from physiodesk.io_csv import (  # noqa: E402
    _protect,
    _unprotect,
    export_csv,
    export_snapshot,
    import_csv,
    import_snapshot,
)
from physiodesk.web import make_server, serve  # noqa: E402

MONDAY = "2026-12-07"  # a past Monday: appointments can be completed
HUGE = 10**30


def make_clinic(store=None):
    store = store or Store(":memory:")
    svc = PhysioService(store)
    ids = {
        "therapist": svc.add_therapist("Therapist A"),
        "room": svc.add_room("Room 1"),
        "treatment": svc.add_treatment_type("Session", 45, 25000),
        "patient": svc.add_patient("Patient One", insurer="Demo HMO"),
        "patient2": svc.add_patient("Patient Two"),
    }
    return store, svc, ids


def book(svc, ids, start=f"{MONDAY} 09:00", **kwargs):
    kwargs.setdefault("room_id", ids["room"])
    return svc.book_appointment(
        ids["patient"], ids["therapist"], ids["treatment"], start,
        **kwargs)


# -- multi-process race workers (top level for multiprocessing) ------

def _mp_worker(db_path, action, args, barrier, queue):
    store = Store(db_path)
    svc = PhysioService(store)
    try:
        barrier.wait(timeout=15)
        if action == "complete":
            result = svc.complete_appointment(
                args[0], package_id=args[1] if len(args) > 1 else None)
        elif action == "no_show":
            result = svc.mark_no_show(args[0])
        elif action == "pay":
            result = svc.record_payment(args[0], args[1])
        elif action == "refund":
            result = svc.record_refund(args[0], args[1])
        elif action == "book":
            result = svc.book_appointment(*args)
        elif action == "cancel":
            result = svc.cancel_appointment(args[0], at=args[1])
        elif action == "void":
            result = svc.void_charge(args[0])
        elif action == "claim":
            result = svc.create_claim(args[0], 5)
        else:  # pragma: no cover
            raise AssertionError(action)
        queue.put(("ok", str(result)))
    except Exception as exc:  # report type name back to the parent
        queue.put((type(exc).__name__, str(exc)))
    finally:
        store.close()


class TestMultiProcessRaces(unittest.TestCase):
    """Two processes racing the same write: exactly one may win."""

    def run_race(self, setup, action, args):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "race.db")
            store, svc, ids = make_clinic(Store(db_path))
            context = setup(svc, ids)
            store.close()
            ctx = multiprocessing.get_context("fork")
            barrier = ctx.Barrier(2)
            queue = ctx.Queue()
            processes = [
                ctx.Process(target=_mp_worker,
                            args=(db_path, action, args(context, ids),
                                  barrier, queue))
                for _ in range(2)]
            for process in processes:
                process.start()
            results = [queue.get(timeout=30) for _ in processes]
            for process in processes:
                process.join(timeout=30)
                if process.is_alive():  # pragma: no cover
                    process.terminate()
                    self.fail("race worker did not finish")
            store = Store(db_path)
            try:
                return results, store, PhysioService(store), ids, context
            except Exception:
                store.close()
                raise

    def assert_one_winner(self, results):
        outcomes = sorted(result[0] for result in results)
        self.assertEqual(outcomes, ["ConflictError", "ok"], results)

    def test_complete_race_charges_and_consumes_once(self):
        def setup(svc, ids):
            plan = svc.add_plan(ids["patient"], "Back", 5)
            return {"plan": plan,
                    "appt": book(svc, ids, plan_id=plan)}
        results, store, svc, ids, ctx = self.run_race(
            setup, "complete", lambda c, i: (c["appt"],))
        try:
            self.assert_one_winner(results)
            self.assertEqual(svc.get_appointment(ctx["appt"])["status"],
                             "completed")
            self.assertEqual(svc.get_plan(ctx["plan"])["used_sessions"], 1)
            self.assertEqual(len(svc.list_charges(ids["patient"])), 1)
        finally:
            store.close()

    def test_complete_with_package_race_consumes_once(self):
        def setup(svc, ids):
            bought = svc.buy_package(ids["patient"], "Pack", 5, 50000,
                                     expires_on="2027-12-31")
            return {"appt": book(svc, ids),
                    "package": bought["package_id"]}
        results, store, svc, ids, ctx = self.run_race(
            setup, "complete", lambda c, i: (c["appt"], c["package"]))
        try:
            self.assert_one_winner(results)
            self.assertEqual(
                svc.get_package(ctx["package"])["used_sessions"], 1)
        finally:
            store.close()

    def test_no_show_race_charges_fee_once(self):
        def setup(svc, ids):
            return {"appt": book(svc, ids)}
        results, store, svc, ids, ctx = self.run_race(
            setup, "no_show", lambda c, i: (c["appt"],))
        try:
            self.assert_one_winner(results)
            self.assertEqual(svc.get_appointment(ctx["appt"])["status"],
                             "no_show")
            self.assertEqual(len(svc.list_charges(ids["patient"])), 1)
        finally:
            store.close()

    def test_pay_race_cannot_overpay(self):
        def setup(svc, ids):
            return {"charge": svc.create_charge(ids["patient"], "X", 10000)}
        results, store, svc, ids, ctx = self.run_race(
            setup, "pay", lambda c, i: (c["charge"], 6000))
        try:
            self.assert_one_winner(results)
            charge = svc.get_charge(ctx["charge"])
            self.assertEqual(charge["paid_agorot"], 6000)
            self.assertEqual(len(svc.list_payments(ctx["charge"])), 1)
        finally:
            store.close()

    def test_refund_race_cannot_over_refund(self):
        def setup(svc, ids):
            charge = svc.create_charge(ids["patient"], "X", 10000)
            svc.record_payment(charge, 10000)
            return {"charge": charge}
        results, store, svc, ids, ctx = self.run_race(
            setup, "refund", lambda c, i: (c["charge"], 10000))
        try:
            self.assert_one_winner(results)
            self.assertEqual(svc.get_charge(ctx["charge"])["paid_agorot"], 0)
            self.assertEqual(len(svc.list_payments(ctx["charge"])), 2)
        finally:
            store.close()

    def test_book_race_cannot_double_book(self):
        results, store, svc, ids, _ctx = self.run_race(
            lambda svc, ids: {},
            "book",
            lambda c, i: (i["patient"], i["therapist"], i["treatment"],
                          f"{MONDAY} 09:00", i["room"]))
        try:
            self.assert_one_winner(results)
            self.assertEqual(len(svc.list_appointments()), 1)
        finally:
            store.close()

    def test_cancel_race_charges_fee_once(self):
        def setup(svc, ids):
            return {"appt": book(svc, ids)}
        results, store, svc, ids, ctx = self.run_race(
            setup, "cancel", lambda c, i: (c["appt"], f"{MONDAY} 08:00"))
        try:
            self.assert_one_winner(results)
            self.assertEqual(svc.get_appointment(ctx["appt"])["status"],
                             "late_cancel")
            self.assertEqual(len(svc.list_charges(ids["patient"])), 1)
        finally:
            store.close()

    def test_void_and_claim_races(self):
        def setup_void(svc, ids):
            return {"charge": svc.create_charge(ids["patient"], "X", 10000)}
        results, store, svc, ids, ctx = self.run_race(
            setup_void, "void", lambda c, i: (c["charge"],))
        try:
            self.assert_one_winner(results)
            self.assertEqual(svc.get_charge(ctx["charge"])["status"], "void")
        finally:
            store.close()

        def setup_claim(svc, ids):
            return {"plan": svc.add_plan(ids["patient"], "Back", 5)}
        results, store, svc, ids, ctx = self.run_race(
            setup_claim, "claim", lambda c, i: (c["plan"],))
        try:
            self.assert_one_winner(results)
            self.assertEqual(len(svc.list_claims(plan_id=ctx["plan"])), 1)
        finally:
            store.close()

    def test_transaction_takes_write_lock_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "lock.db")
            first, second = Store(db_path), Store(db_path)
            try:
                second.conn.execute("PRAGMA busy_timeout = 100")
                with first.transaction():
                    with self.assertRaises(sqlite3.OperationalError):
                        with second.transaction():
                            pass
            finally:
                first.close()
                second.close()

    def test_nested_transaction_savepoint_rolls_back_inner_only(self):
        store = Store(":memory:")
        try:
            with store.transaction() as conn:
                conn.execute("INSERT INTO rooms (name) VALUES ('A')")
                with self.assertRaises(RuntimeError):
                    with store.transaction() as inner:
                        inner.execute(
                            "INSERT INTO rooms (name) VALUES ('B')")
                        raise RuntimeError("boom")
                conn.execute("INSERT INTO rooms (name) VALUES ('C')")
            names = [row[0] for row in store.conn.execute(
                "SELECT name FROM rooms ORDER BY id")]
            self.assertEqual(names, ["A", "C"])
        finally:
            store.close()


class TestCsvFormulaProtection(unittest.TestCase):
    def test_protect_unprotect_cases(self):
        protected = [
            "=SUM(A1:A2)", "+SUM(A1:A2)", "@SUM(A1:A2)", "|cmd", "%cmd",
            "-2+3+cmd|' /C calc'!A0", "+2+3", "-", "+",
            "  =cmd", " -5", "\t=cmd", "\r=cmd", " @cmd", "-5%",
        ]
        for value in protected:
            with self.subTest(value=value):
                self.assertEqual(_protect(value), "'" + value)
                self.assertEqual(_unprotect(_protect(value)), value)
        numeric = ["-5", "+3.25", "-1e3", "+.5", "-.5e-2", "42"]
        for value in numeric:
            with self.subTest(value=value):
                self.assertEqual(_protect(value), value)
        literals = ["'=name", "'hello", "'-5", "''=x", "hello",
                    "  hello", "'=SUM(A1)"]
        for value in literals:
            with self.subTest(value=value):
                self.assertEqual(_unprotect(_protect(value)), value)
        self.assertEqual(_protect("'=name"), "''=name")
        self.assertEqual(_protect("'hello"), "'hello")
        self.assertEqual(_protect("'-5"), "'-5")

    def test_export_import_round_trip_lossless(self):
        store, svc, ids = make_clinic()
        names = ["=SUM(A1:A2)", "-2+3+cmd|' /C calc'!A0", "'=name",
                 "'hello", "-5", "+3.25", "@handle"]
        for name in names:
            svc.add_patient(name)
        text = export_csv(store, "patients")
        raw_cells = [row["name"] for row in
                     csv.DictReader(io.StringIO(text))]
        self.assertIn("'=SUM(A1:A2)", raw_cells)
        self.assertIn("'-2+3+cmd|' /C calc'!A0", raw_cells)
        self.assertIn("''=name", raw_cells)
        self.assertIn("'hello", raw_cells)
        self.assertIn("-5", raw_cells)
        self.assertNotIn("'-5", raw_cells)
        other = Store(":memory:")
        try:
            import_csv(other, "patients", text)
            imported = [row["name"] for row in
                        PhysioService(other).list_patients()]
            for name in names + ["Patient One", "Patient Two"]:
                self.assertIn(name, imported)
        finally:
            other.close()
            store.close()

    def test_leading_whitespace_payload_round_trip(self):
        # Stored leading-whitespace values arrive via import; export
        # must protect them and re-import must restore them exactly.
        # Row 3 is the exported form of the literal name '=name.
        text = "id,name\n1,\"  =cmd\"\n2,\" -5\"\n3,\"''=name\"\n"
        store = Store(":memory:")
        try:
            import_csv(store, "patients", text)
            names = {row["id"]: row["name"] for row in
                     PhysioService(store).list_patients()}
            self.assertEqual(names[1], "  =cmd")
            self.assertEqual(names[2], " -5")
            self.assertEqual(names[3], "'=name")
            exported = export_csv(store, "patients")
            raw = {int(row["id"]): row["name"] for row in
                   csv.DictReader(io.StringIO(exported))}
            self.assertEqual(raw[1], "'  =cmd")
            self.assertEqual(raw[2], "' -5")
            self.assertEqual(raw[3], "''=name")
            other = Store(":memory:")
            try:
                import_csv(other, "patients", exported)
                again = {row["id"]: row["name"] for row in
                         PhysioService(other).list_patients()}
                self.assertEqual(again, names)
            finally:
                other.close()
        finally:
            store.close()

    def test_third_party_protected_cells(self):
        store = Store(":memory:")
        try:
            import_csv(store, "patients",
                       "id,name\n1,'=SUM(A1:A2)\n2,'-5\n3,'hello\n")
            names = {row["id"]: row["name"] for row in
                     PhysioService(store).list_patients()}
            self.assertEqual(names[1], "=SUM(A1:A2)")
            self.assertEqual(names[2], "'-5")
            self.assertEqual(names[3], "'hello")
        finally:
            store.close()


class TestSnapshotAndImportValidation(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()
        self.plan = self.svc.add_plan(self.ids["patient"], "Back", 5)
        self.package = self.svc.buy_package(
            self.ids["patient"], "Pack", 5, 50000)
        self.appt = book(self.svc, self.ids, plan_id=self.plan)
        self.charge = self.svc.create_charge(
            self.ids["patient"], "X", 11800)
        self.claim = self.svc.create_claim(self.plan, 5)

    def tearDown(self):
        self.store.close()

    def snapshot(self):
        return json.loads(export_snapshot(self.store))

    def assert_snapshot_rejected(self, payload):
        other, _svc, _ids = make_clinic()
        try:
            before = other.counts()
            with self.assertRaises(ValidationError):
                import_snapshot(other, json.dumps(payload))
            self.assertEqual(other.counts(), before)
        finally:
            other.close()

    def test_partial_or_empty_snapshot_rejected(self):
        payload = self.snapshot()
        del payload["tables"]["patients"]
        self.assert_snapshot_rejected(payload)
        payload = self.snapshot()
        payload["tables"] = {}
        self.assert_snapshot_rejected(payload)
        payload = self.snapshot()
        payload["tables"]["secrets"] = []
        self.assert_snapshot_rejected(payload)
        # And against the populated store itself: nothing is wiped.
        before = self.store.counts()
        payload = self.snapshot()
        del payload["tables"]["charges"]
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(payload))
        self.assertEqual(self.store.counts(), before)

    def test_snapshot_row_column_set_exact(self):
        payload = self.snapshot()
        del payload["tables"]["patients"][0]["name"]
        self.assert_snapshot_rejected(payload)
        payload = self.snapshot()
        payload["tables"]["patients"][0]["password"] = "x"
        self.assert_snapshot_rejected(payload)
        payload = self.snapshot()
        payload["tables"]["patients"][0]["id"] = None
        self.assert_snapshot_rejected(payload)

    def test_snapshot_fk_violation_rolls_back_and_stays_usable(self):
        payload = self.snapshot()
        payload["tables"]["plans"][0]["patient_id"] = 999
        before = self.store.counts()
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(payload))
        self.assertEqual(self.store.counts(), before)
        # Connection is not left inside a transaction.
        self.svc.add_patient("Still Works")

    def test_snapshot_cross_field_validation(self):
        mutations = [
            ("charges", "net_agorot", 9999),
            ("charges", "paid_agorot", 11801),
            ("charges", "paid_agorot", -1),
            ("plans", "used_sessions", 6),
            ("packages", "used_sessions", 6),
            ("appointments", "end_at", f"{MONDAY}T09:00:00"),
            ("appointments", "duration_min", 30),
            ("therapists", "working_hours", "not json"),
            ("therapists", "working_hours", '{"9": "08:00-18:00"}'),
            ("therapists", "working_hours", '{"0": "18:00-08:00"}'),
            ("therapists", "working_hours", "[]"),
            ("patients", "id", 0),
            ("patients", "id", -3),
            ("patients", "id", HUGE),
            ("plans", "patient_id", 0),
            ("claims", "sessions_approved", 0),
            ("patients", "name", "Bad\x01Name"),
            ("patients", "name", "Bad\tName"),
            ("patients", "name", "   "),
            ("patients", "birth_year", HUGE),
        ]
        for table, column, value in mutations:
            with self.subTest(table=table, column=column, value=value):
                payload = self.snapshot()
                payload["tables"][table][0][column] = value
                self.assert_snapshot_rejected(payload)

    def test_snapshot_charge_status_consistency(self):
        for status, paid in [("partial", 0), ("open", 100),
                             ("void", 100), ("paid", 100)]:
            with self.subTest(status=status, paid=paid):
                payload = self.snapshot()
                row = payload["tables"]["charges"][0]
                row["status"], row["paid_agorot"] = status, paid
                self.assert_snapshot_rejected(payload)

    def test_snapshot_duplicate_ids_and_claim_plans(self):
        payload = self.snapshot()
        payload["tables"]["patients"].append(
            dict(payload["tables"]["patients"][0]))
        self.assert_snapshot_rejected(payload)
        payload = self.snapshot()
        duplicate = dict(payload["tables"]["claims"][0])
        duplicate["id"] = 99
        payload["tables"]["claims"].append(duplicate)
        self.assert_snapshot_rejected(payload)

    def test_snapshot_bom_accepted(self):
        other = Store(":memory:")
        try:
            counts = import_snapshot(
                other, "\ufeff" + export_snapshot(self.store))
            self.assertEqual(counts["patients"], 2)
        finally:
            other.close()

    def test_csv_structural_validation(self):
        store = Store(":memory:")
        try:
            # UTF-8 BOM accepted.
            self.assertEqual(
                import_csv(store, "patients",
                           "\ufeffid,name\n1,Bom Patient\n"), 1)
            bad_inputs = [
                ("patients", "id,name,name\n2,X,Y\n"),          # dup header
                ("patients", "id,name\n2,X,extra\n"),           # extra field
                ("patients", "id,name,phone\n2,X\n"),           # missing field
                ("plans", "id,diagnosis,prescribed_sessions\n"
                          "1,Back,5\n"),                        # missing required
                ("patients", "id,name\n0,Zero\n"),              # id < 1
                ("patients", f"id,name\n{HUGE},Huge\n"),        # overflow id
                ("patients", "id,name\n2,Bad\x01Name\n"),       # control char
                ("patients", "id,name,notes\n2,Ok,Bad\x02Note\n"),
                ("patients", "id,name\n2,\n"),                  # empty name
                ("patients", "id,name\n2,A\n2,B\n"),            # duplicate id
                ("treatment_types",
                 f"id,name,duration_min,price_agorot\n1,X,{HUGE},100\n"),
                ("charges",
                 "id,patient_id,description,gross_agorot,net_agorot,"
                 "vat_agorot,paid_agorot,status\n"
                 "1,1,X,11800,9999,1800,0,open\n"),             # net+vat
                ("charges",
                 "id,patient_id,description,gross_agorot,net_agorot,"
                 "vat_agorot,paid_agorot,status\n"
                 "1,1,X,11800,10000,1800,11801,paid\n"),        # paid>gross
                ("therapists",
                 'id,name,working_hours\n1,T,"{bad json}"\n'),
                ("appointments",
                 "id,patient_id,therapist_id,treatment_type_id,start_at,"
                 "end_at,duration_min,price_agorot\n"
                 f"1,1,1,1,{MONDAY}T10:00:00,{MONDAY}T09:00:00,45,100\n"),
                ("adherence_logs",
                 "id,program_item_id,log_date,done_sessions,"
                 "prescribed_sessions\n1,1,2026-12-07,6,5\n"),
                ("payments",
                 "id,charge_id,amount_agorot,method\n1,1,0,cash\n"),
                ("payments",
                 "id,charge_id,amount_agorot,method\n1,1,100,gold\n"),
            ]
            for table, text in bad_inputs:
                with self.subTest(table=table, text=text[:40]):
                    with self.assertRaises(ValidationError):
                        import_csv(store, table, text)
            self.assertEqual(store.counts()["patients"], 1)
        finally:
            store.close()

    def test_csv_defaults_and_working_hours(self):
        store = Store(":memory:")
        try:
            import_csv(store, "therapists", "id,name,working_hours\n1,T,\n")
            therapist = PhysioService(store).get_therapist(1)
            self.assertEqual(therapist["working_hours"], {})
            import_csv(store, "therapists",
                       'id,name,working_hours\n2,U,'
                       '"{""0"": ""08:00-12:00""}"\n')
            therapist = PhysioService(store).get_therapist(2)
            self.assertEqual(therapist["working_hours"],
                             {"0": "08:00-12:00"})
        finally:
            store.close()

    def test_csv_duplicate_claim_plan(self):
        with self.assertRaises(ValidationError):
            import_csv(self.store, "claims",
                       "id,plan_id,sessions_approved\n"
                       f"50,{self.plan},5\n")
        other, svc, ids = make_clinic()
        try:
            plan = svc.add_plan(ids["patient"], "Back", 5)
            with self.assertRaises(ValidationError):
                import_csv(other, "claims",
                           "id,plan_id,sessions_approved\n"
                           f"1,{plan},5\n2,{plan},5\n")
            self.assertEqual(other.counts()["claims"], 0)
        finally:
            other.close()


class TestOneClaimPerPlan(unittest.TestCase):
    def test_service_and_schema_enforce_one_claim(self):
        store, svc, ids = make_clinic()
        try:
            plan = svc.add_plan(ids["patient"], "Back", 5)
            svc.create_claim(plan, 5)
            with self.assertRaises(ConflictError):
                svc.create_claim(plan, 5)
            indexes = store.conn.execute(
                "PRAGMA index_list(claims)").fetchall()
            unique = [row for row in indexes if row[2]]
            self.assertTrue(unique)
            with self.assertRaises(sqlite3.IntegrityError):
                store.conn.execute(
                    "INSERT INTO claims (plan_id, sessions_approved)"
                    " VALUES (?, 5)", (plan,))
        finally:
            store.close()

    def test_existing_duplicate_claims_surface_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(db_path)
            # Pre-UNIQUE claims schema with duplicate plan claims.
            conn.execute(
                "CREATE TABLE claims (id INTEGER PRIMARY KEY,"
                " plan_id INTEGER NOT NULL,"
                " insurer TEXT NOT NULL DEFAULT '',"
                " sessions_approved INTEGER NOT NULL,"
                " rate_agorot INTEGER NOT NULL DEFAULT 0,"
                " copay_agorot INTEGER NOT NULL DEFAULT 0,"
                " status TEXT NOT NULL DEFAULT 'draft',"
                " reference TEXT NOT NULL DEFAULT '',"
                " notes TEXT NOT NULL DEFAULT '',"
                " created_at TEXT NOT NULL DEFAULT '',"
                " updated_at TEXT NOT NULL DEFAULT '')")
            conn.executemany(
                "INSERT INTO claims (id, plan_id, sessions_approved)"
                " VALUES (?, 1, 5)", [(1,), (2,)])
            conn.commit()
            conn.close()
            with self.assertRaises(PhysioError) as ctx:
                Store(db_path)
            self.assertIn("one claim per plan", str(ctx.exception))


class TestReportsGuards(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def test_revenue_by_month_includes_payment_only_months(self):
        charge = self.svc.create_charge(self.ids["patient"], "X", 11800)
        self.svc.record_payment(charge, 11800)
        self.svc.record_refund(charge, 1800)
        conn = self.store.conn
        conn.execute("UPDATE charges SET created_at = '2026-02-10 09:00:00'")
        payments = self.svc.list_payments(charge)
        conn.execute("UPDATE payments SET created_at = '2026-01-15 09:00:00'"
                     " WHERE id = ?", (payments[0]["id"],))
        conn.execute("UPDATE payments SET created_at = '2026-03-15 09:00:00'"
                     " WHERE id = ?", (payments[1]["id"],))
        rows = reports.revenue_by_month(self.store)
        self.assertEqual([row["month"] for row in rows],
                         ["2026-01", "2026-02", "2026-03"])
        january, february, march = rows
        self.assertEqual(
            (january["gross_agorot"], january["charge_count"],
             january["collected_agorot"]), (0, 0, 11800))
        self.assertEqual(
            (february["gross_agorot"], february["collected_agorot"]),
            (11800, 0))
        self.assertEqual(
            (march["gross_agorot"], march["collected_agorot"]), (0, -1800))

    def test_future_due_charges_not_in_arrears(self):
        today = date.today()
        self.svc.create_charge(
            self.ids["patient"], "Future", 10000,
            due_on=(today + timedelta(days=7)).isoformat())
        self.svc.create_charge(
            self.ids["patient"], "Due today", 20000,
            due_on=today.isoformat())
        self.svc.create_charge(self.ids["patient"], "No due date", 30000)
        result = reports.arrears(self.store)
        self.assertEqual(result["total_agorot"], 50000)
        self.assertEqual(
            {item["description"] for item in result["items"]},
            {"Due today", "No due date"})
        dashboard = reports.dashboard(self.store, on_date=today.isoformat())
        self.assertEqual(dashboard["arrears_agorot"], 50000)
        later = reports.arrears(
            self.store, today=(today + timedelta(days=7)).isoformat())
        self.assertEqual(later["total_agorot"], 60000)


class TestLifecycleGuards(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def future_appointment(self, days=2):
        day = date.today() + timedelta(days=days)
        return self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"],
            self.ids["treatment"], f"{day.isoformat()} 09:00",
            room_id=self.ids["room"], enforce_working_hours=False)

    def test_future_complete_and_no_show_blocked(self):
        appt = self.future_appointment()
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt)
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(appt)
        self.assertEqual(self.svc.get_appointment(appt)["status"], "booked")
        self.assertEqual(self.svc.list_charges(self.ids["patient"]), [])

    def test_same_day_early_complete_and_no_show_allowed(self):
        today = date.today().isoformat()
        appt = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"],
            self.ids["treatment"], f"{today} 23:00",
            room_id=self.ids["room"], enforce_working_hours=False)
        self.assertEqual(
            self.svc.complete_appointment(appt)["status"], "completed")
        other = self.svc.book_appointment(
            self.ids["patient2"], self.ids["therapist"],
            self.ids["treatment"], f"{today} 22:00",
            room_id=self.ids["room"], enforce_working_hours=False)
        self.assertEqual(
            self.svc.mark_no_show(other, fee_agorot=0)["status"], "no_show")

    def test_session_note_status_guard(self):
        booked = book(self.svc, self.ids)
        with self.assertRaises(ConflictError):
            self.svc.add_session_note(booked, subjective="Too soon")
        self.svc.check_in(booked)
        self.svc.add_session_note(booked, subjective="Checked in")
        self.svc.complete_appointment(booked)
        self.svc.add_session_note(booked, subjective="Completed")

        cancelled = book(self.svc, self.ids, f"{MONDAY} 11:00")
        self.svc.cancel_appointment(cancelled, at="2026-12-01 09:00")
        with self.assertRaises(ConflictError):
            self.svc.add_session_note(cancelled, subjective="Nope")

        missed = book(self.svc, self.ids, f"{MONDAY} 13:00")
        self.svc.mark_no_show(missed, fee_agorot=0)
        with self.assertRaises(ConflictError):
            self.svc.add_session_note(missed, subjective="Nope")

    def test_completed_plan_is_terminal(self):
        plan = self.svc.add_plan(self.ids["patient"], "Back", 1)
        appt = book(self.svc, self.ids, plan_id=plan)
        self.svc.complete_appointment(appt)
        self.assertEqual(self.svc.get_plan(plan)["status"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.set_plan_status(plan, "active")
        with self.assertRaises(ConflictError):
            self.svc.set_plan_status(plan, "cancelled")

    def test_cancelled_plan_can_reactivate_but_not_complete(self):
        plan = self.svc.add_plan(self.ids["patient"], "Back", 5)
        self.svc.set_plan_status(plan, "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.set_plan_status(plan, "completed")
        self.assertTrue(self.svc.set_plan_status(plan, "active"))

    def test_cannot_complete_beyond_prescribed(self):
        plan = self.svc.add_plan(self.ids["patient"], "Back", 1)
        first = book(self.svc, self.ids, plan_id=plan)
        second = book(self.svc, self.ids, f"{MONDAY} 11:00", plan_id=plan)
        self.svc.complete_appointment(first)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(second)
        self.assertEqual(self.svc.get_appointment(second)["status"],
                         "booked")
        # Even an active plan whose sessions are already used up
        # (e.g. imported) cannot consume another.
        plan2 = self.svc.add_plan(self.ids["patient2"], "Knee", 2)
        appt = self.svc.book_appointment(
            self.ids["patient2"], self.ids["therapist"],
            self.ids["treatment"], f"{MONDAY} 13:00",
            room_id=self.ids["room"], plan_id=plan2)
        self.store.conn.execute(
            "UPDATE plans SET used_sessions = 2 WHERE id = ?", (plan2,))
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt)
        self.assertEqual(self.svc.get_plan(plan2)["used_sessions"], 2)

    def test_void_package_charge_with_consumed_sessions_blocked(self):
        bought = self.svc.buy_package(
            self.ids["patient"], "Pack", 5, 50000,
            expires_on="2027-12-31")
        appt = book(self.svc, self.ids)
        self.svc.complete_appointment(appt, package_id=bought["package_id"])
        with self.assertRaises(ConflictError):
            self.svc.void_charge(bought["charge_id"])
        self.assertEqual(
            self.svc.get_charge(bought["charge_id"])["status"], "open")
        self.assertEqual(
            self.svc.get_package(bought["package_id"])["active"], 1)

    def test_patient_search_escapes_like_wildcards(self):
        for name in ["100% Match", "1000 Match", "A_B", "AXB",
                     "Back\\Slash"]:
            self.svc.add_patient(name)
        def names(search):
            return [row["name"] for row in
                    self.svc.list_patients(search=search)]
        self.assertEqual(names("%"), ["100% Match"])
        self.assertEqual(names("100%"), ["100% Match"])
        self.assertEqual(names("_"), ["A_B"])
        self.assertEqual(names("\\"), ["Back\\Slash"])
        self.assertEqual(names("100"), ["100% Match", "1000 Match"])


class TestOverflowInputs(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()
        self.plan = self.svc.add_plan(self.ids["patient"], "Back", 5)
        self.charge = self.svc.create_charge(
            self.ids["patient"], "X", 10000)
        self.appt = book(self.svc, self.ids)

    def tearDown(self):
        self.store.close()

    def test_huge_inputs_raise_validation_error(self):
        svc, ids = self.svc, self.ids
        calls = [
            lambda: svc.create_charge(ids["patient"], "X", HUGE),
            lambda: svc.record_payment(self.charge, HUGE),
            lambda: svc.record_refund(self.charge, HUGE),
            lambda: svc.add_patient("X", birth_year=HUGE),
            lambda: svc.add_treatment_type("X", HUGE, 100),
            lambda: svc.add_treatment_type("X", 30, HUGE),
            lambda: svc.add_plan(ids["patient"], "X", HUGE),
            lambda: svc.buy_package(ids["patient"], "X", HUGE, 100),
            lambda: svc.buy_package(ids["patient"], "X", 5, HUGE),
            lambda: svc.create_claim(self.plan, HUGE),
            lambda: svc.create_claim(self.plan, 5, rate_agorot=HUGE),
            lambda: svc.book_appointment(
                HUGE, ids["therapist"], ids["treatment"],
                f"{MONDAY} 11:00", room_id=ids["room"]),
            lambda: svc.complete_appointment(HUGE),
            lambda: svc.complete_appointment(self.appt, package_id=HUGE),
            lambda: svc.cancel_appointment(self.appt, fee_agorot=HUGE),
            lambda: svc.cancel_appointment(
                self.appt, late_cancel_hours=HUGE),
            lambda: svc.mark_no_show(self.appt, fee_agorot=HUGE),
            lambda: svc.record_outcome(self.plan, pain=HUGE),
            lambda: svc.get_patient(HUGE),
            lambda: svc.list_patients(search="x" * 201),
            lambda: reports.patient_statement(self.store, HUGE),
            lambda: reports.adherence_summary(self.store, HUGE),
            lambda: reports.therapist_utilization(
                self.store, "0001-01-01", "9999-12-31"),
            lambda: reports.recall_list(self.store, no_visit_days=HUGE),
        ]
        for call in calls:
            with self.subTest(call=call):
                with self.assertRaises(ValidationError):
                    call()

    def test_cli_huge_inputs_exit_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "clinic.db")
            for argv in [
                ("pay", "--charge-id", "1", "--amount-agorot", str(HUGE)),
                ("serve", "--port", str(HUGE)),
                ("serve", "--port", "70000"),
                ("report", "statement", "--patient-id", str(HUGE)),
                ("add-patient", "--name", "X", "--birth-year", str(HUGE)),
            ]:
                with self.subTest(argv=argv):
                    stdout, stderr = io.StringIO(), io.StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        code = cli_main(["--db", db, *argv])
                    self.assertEqual(code, 1)
                    self.assertIn("Error:", stderr.getvalue())


class TestWebHardening(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()
        self.server = make_server(
            self.store, host="127.0.0.1", port=0,
            token="test-token-123456")
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def test_security_headers_and_non_ascii_token(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                self.base + "/?token=%C3%A9%C3%A9%C3%A9", timeout=5)
        self.assertEqual(ctx.exception.code, 401)
        headers = ctx.exception.headers
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("default-src 'none'",
                      headers["Content-Security-Policy"])
        self.assertIn("style-src 'unsafe-inline'",
                      headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")

        with urllib.request.urlopen(
                self.base + "/?token=test-token-123456",
                timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertIn("default-src 'none'",
                          response.headers["Content-Security-Policy"])

    def test_port_and_token_validation(self):
        for port in (65536, -1, HUGE, "8766", True):
            with self.subTest(port=port):
                with self.assertRaises(ValidationError):
                    make_server(self.store, port=port)
        with self.assertRaises(ValidationError):
            serve(self.store, port=0)
        with self.assertRaises(ValidationError):
            serve(self.store, port=70000)
        for token in ("", "has space in it ok", "semi;colon-token",
                      "tökén-tökén-tökén", 12345):
            with self.subTest(token=token):
                with self.assertRaises(ValidationError):
                    make_server(self.store, port=0, token=token)
        with self.assertRaises(ValidationError):
            make_server(self.store, host="", port=0)

    def test_weak_token_and_non_loopback_rules(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            server = make_server(
                self.store, host="127.0.0.1", port=0, token="short")
        server.server_close()
        self.assertIn("Warning", stderr.getvalue())

        with self.assertRaises(ValidationError):
            make_server(self.store, host="0.0.0.0", port=0, token="short")

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            server = make_server(
                self.store, host="0.0.0.0", port=0,
                token="a-long-enough-token")
        server.server_close()
        self.assertIn("non-loopback", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
