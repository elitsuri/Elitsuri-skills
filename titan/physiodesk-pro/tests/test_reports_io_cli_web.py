"""Tests for reports, CSV/snapshot IO, CLI smoke and web smoke."""

import io
import json
import os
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
from physiodesk.errors import ConflictError, ValidationError  # noqa: E402
from physiodesk.io_csv import (  # noqa: E402
    export_csv,
    export_snapshot,
    import_csv,
    import_snapshot,
)
from physiodesk.web import make_server  # noqa: E402

MONDAY = "2026-12-07"


def make_clinic():
    store = Store(":memory:")
    svc = PhysioService(store)
    ids = {
        "therapist": svc.add_therapist("Therapist A"),
        "room": svc.add_room("Room 1"),
        "treatment": svc.add_treatment_type("Session", 45, 25000),
        "patient": svc.add_patient("Patient One"),
        "patient2": svc.add_patient("Patient Two"),
    }
    return store, svc, ids


def book(svc, ids, start, patient="patient", **kwargs):
    return svc.book_appointment(
        ids[patient], ids["therapist"], ids["treatment"], start,
        room_id=ids["room"], **kwargs)


class TestReports(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def test_revenue_gross_net_vat_collected(self):
        charge = self.svc.create_charge(self.ids["patient"], "X", 11800)
        self.svc.create_charge(self.ids["patient"], "Y", 25000)
        self.svc.record_payment(charge, 11800)
        result = reports.revenue(self.store)
        self.assertEqual(result["gross_agorot"], 36800)
        self.assertEqual(result["net_agorot"] + result["vat_agorot"], 36800)
        self.assertEqual(result["collected_agorot"], 11800)
        self.assertEqual(result["charge_count"], 2)

    def test_revenue_excludes_void(self):
        charge = self.svc.create_charge(self.ids["patient"], "X", 11800)
        self.svc.void_charge(charge)
        self.assertEqual(reports.revenue(self.store)["gross_agorot"], 0)

    def test_arrears_aging_buckets(self):
        today = date.today()
        self.svc.create_charge(
            self.ids["patient"], "Recent", 10000,
            due_on=(today - timedelta(days=10)).isoformat())
        self.svc.create_charge(
            self.ids["patient"], "Old", 20000,
            due_on=(today - timedelta(days=100)).isoformat())
        paid = self.svc.create_charge(self.ids["patient"], "Paid", 5000)
        self.svc.record_payment(paid, 5000)
        result = reports.arrears(self.store)
        self.assertEqual(result["total_agorot"], 30000)
        self.assertEqual(result["buckets_agorot"]["0_30"], 10000)
        self.assertEqual(result["buckets_agorot"]["over_90"], 20000)
        self.assertEqual(len(result["items"]), 2)

    def test_no_show_rate_with_denominator(self):
        done = book(self.svc, self.ids, f"{MONDAY} 09:00")
        self.svc.complete_appointment(done)
        missed = book(self.svc, self.ids, f"{MONDAY} 11:00",
                      patient="patient2")
        self.svc.mark_no_show(missed, fee_agorot=0)
        book(self.svc, self.ids, f"{MONDAY} 13:00")  # still booked, excluded
        result = reports.no_show_report(self.store)
        self.assertEqual(result["denominator"], 2)
        self.assertEqual(result["no_show_rate_pct"], 50.0)

    def test_no_show_empty_denominator(self):
        result = reports.no_show_report(self.store)
        self.assertEqual(result["denominator"], 0)
        self.assertIsNone(result["no_show_rate_pct"])

    def test_utilization(self):
        book(self.svc, self.ids, f"{MONDAY} 09:00")  # 45 of 600 Monday min
        rows = reports.therapist_utilization(self.store, MONDAY, MONDAY)
        row = rows[0]
        self.assertEqual(row["available_minutes"], 600)
        self.assertEqual(row["booked_minutes"], 45)
        self.assertEqual(row["utilization_pct"], 7.5)

    def test_plan_outcomes(self):
        plan = self.svc.add_plan(self.ids["patient"], "Back", 1,
                                 intake_pain=8, goal_pain=2)
        appt = book(self.svc, self.ids, f"{MONDAY} 09:00", plan_id=plan)
        self.svc.complete_appointment(appt, create_charge=False)
        self.svc.record_outcome(plan, pain=3)
        self.svc.add_plan(self.ids["patient2"], "Knee", 5)
        result = reports.plan_outcomes(self.store)
        self.assertEqual(result["completed_plans"], 1)
        self.assertEqual(result["active_plans"], 1)
        self.assertEqual(result["completion_rate_pct"], 100.0)
        self.assertEqual(result["average_pain_improvement"], 5.0)

    def test_package_liability(self):
        bought = self.svc.buy_package(
            self.ids["patient"], "10-pack", 10, 220000,
            expires_on="2099-01-01")
        appt = book(self.svc, self.ids, f"{MONDAY} 09:00")
        self.svc.complete_appointment(appt, package_id=bought["package_id"])
        result = reports.package_liability(self.store)
        self.assertEqual(result["liability_agorot"], 198000)  # 9/10 left
        self.assertEqual(result["items"][0]["remaining_sessions"], 9)

    def test_recall_list(self):
        plan = self.svc.add_plan(
            self.ids["patient"], "Back", 10, started_on="2026-11-01")
        appt = self.svc.book_appointment(
            self.ids["patient"], self.ids["therapist"], self.ids["treatment"],
            "2026-11-02 09:00", room_id=self.ids["room"], plan_id=plan)
        self.svc.complete_appointment(appt, create_charge=False)
        recent_plan = self.svc.add_plan(
            self.ids["patient2"], "Knee", 10, started_on="2026-12-01")
        book(self.svc, self.ids, "2026-12-14 09:00", patient="patient2",
             plan_id=recent_plan)
        result = reports.recall_list(
            self.store, no_visit_days=14, today="2026-12-19")
        self.assertEqual([row["plan_id"] for row in result], [plan])
        self.assertEqual(result[0]["days_since_visit"], 47)

    def test_plans_expiring(self):
        plan = self.svc.add_plan(
            self.ids["patient"], "Back", 10, started_on="2026-12-01",
            expires_on="2026-12-25")
        self.svc.add_plan(
            self.ids["patient2"], "Knee", 10, started_on="2026-12-01",
            expires_on="2027-06-01")
        result = reports.plans_expiring(
            self.store, within_days=14, today="2026-12-19")
        self.assertEqual([row["id"] for row in result], [plan])

    def test_dashboard(self):
        result = reports.dashboard(self.store, on_date=MONDAY)
        self.assertEqual(result["active_patients"], 2)
        self.assertEqual(result["appointments_today"], 0)

    def test_patient_statement(self):
        charge = self.svc.create_charge(self.ids["patient"], "X", 25000)
        self.svc.record_payment(charge, 10000)
        result = reports.patient_statement(self.store, self.ids["patient"])
        self.assertEqual(result["total_charged_agorot"], 25000)
        self.assertEqual(result["balance_agorot"], 15000)


class TestCsvSnapshot(unittest.TestCase):
    def setUp(self):
        self.store, self.svc, self.ids = make_clinic()

    def tearDown(self):
        self.store.close()

    def test_csv_round_trip(self):
        text = export_csv(self.store, "patients")
        other = Store(":memory:")
        try:
            count = import_csv(other, "patients", text)
            self.assertEqual(count, 2)
            rows = PhysioService(other).list_patients()
            self.assertEqual([row["name"] for row in rows],
                             ["Patient One", "Patient Two"])
        finally:
            other.close()

    def test_csv_formula_protection(self):
        self.svc.add_patient("=SUM(A1:A2)")
        text = export_csv(self.store, "patients")
        self.assertIn("'=SUM(A1:A2)", text)
        other = Store(":memory:")
        try:
            import_csv(other, "patients", text)
            names = [row["name"]
                     for row in PhysioService(other).list_patients()]
            self.assertIn("=SUM(A1:A2)", names)
        finally:
            other.close()

    def test_csv_import_bad_row_rolls_back(self):
        text = export_csv(self.store, "patients")
        bad = text + "999,Bad Year,,1800,,,,,1,\n"
        other = Store(":memory:")
        try:
            with self.assertRaises(ValidationError):
                import_csv(other, "patients", bad)
            self.assertEqual(other.counts()["patients"], 0)
        finally:
            other.close()

    def test_csv_unknown_table_and_column(self):
        with self.assertRaises(ValidationError):
            export_csv(self.store, "secrets")
        with self.assertRaises(ValidationError):
            import_csv(self.store, "patients", "id,password\n1,x\n")

    def test_csv_bad_enum_rejected(self):
        plan = self.svc.add_plan(self.ids["patient"], "Back", 5)
        text = export_csv(self.store, "plans").replace("active", "bogus")
        other = Store(":memory:")
        try:
            PhysioService(other).add_patient("P")
            with self.assertRaises(ValidationError):
                import_csv(other, "plans", text)
        finally:
            other.close()
        self.assertEqual(plan, 1)

    def test_snapshot_round_trip(self):
        plan = self.svc.add_plan(self.ids["patient"], "Back", 5)
        appt = book(self.svc, self.ids, f"{MONDAY} 09:00", plan_id=plan)
        self.svc.complete_appointment(appt)
        snapshot = export_snapshot(self.store)
        payload = json.loads(snapshot)
        self.assertEqual(payload["format"], "physiodesk-pro-snapshot")
        other = Store(":memory:")
        try:
            counts = import_snapshot(other, snapshot)
            self.assertEqual(counts["patients"], 2)
            self.assertEqual(counts["appointments"], 1)
            self.assertEqual(other.counts(), self.store.counts())
        finally:
            other.close()

    def test_snapshot_replaces_existing(self):
        snapshot = export_snapshot(self.store)
        self.svc.add_patient("Extra")
        import_snapshot(self.store, snapshot)
        self.assertEqual(self.store.counts()["patients"], 2)

    def test_snapshot_invalid_rejected_atomically(self):
        before = self.store.counts()
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, "{not json")
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps({"format": "other"}))
        tampered = json.loads(export_snapshot(self.store))
        tampered["tables"]["patients"][0]["birth_year"] = "abc"
        with self.assertRaises(ValidationError):
            import_snapshot(self.store, json.dumps(tampered))
        self.assertEqual(self.store.counts(), before)

    def test_demo_seed_and_refusal(self):
        store = Store(":memory:")
        try:
            counts = PhysioService(store).seed_demo()
            self.assertEqual(counts["patients"], 4)
            self.assertGreater(counts["appointments"], 0)
            with self.assertRaises(ConflictError):
                PhysioService(store).seed_demo()
        finally:
            store.close()


class TestCliWeb(unittest.TestCase):
    def run_cli(self, db_path, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli_main(["--db", db_path, *argv])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_demo_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "demo.db")
            code, out, _ = self.run_cli(db, "demo")
            self.assertEqual(code, 0)
            self.assertIn("patients: 4", out)
            code, out, _ = self.run_cli(db, "report", "revenue")
            self.assertEqual(code, 0)
            self.assertIn("gross_agorot", out)
            code, out, _ = self.run_cli(db, "dashboard")
            self.assertEqual(code, 0)
            self.assertIn("active_patients: 4", out)

    def test_cli_full_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "clinic.db")
            for argv in (
                ("add-therapist", "--name", "T A"),
                ("add-room", "--name", "Room 1"),
                ("add-treatment", "--name", "Session", "--duration-min",
                 "45", "--price-agorot", "25000"),
                ("add-patient", "--name", "P One"),
                ("book", "--patient-id", "1", "--therapist-id", "1",
                 "--treatment-type-id", "1", "--room-id", "1",
                 "--start", f"{MONDAY} 09:00"),
                ("complete", "--appointment-id", "1"),
                ("pay", "--charge-id", "1", "--amount-agorot", "25000"),
            ):
                code, _out, err = self.run_cli(db, *argv)
                self.assertEqual(code, 0, f"{argv}: {err}")
            code, out, _ = self.run_cli(db, "list-charges")
            self.assertIn("status=paid", out)

    def test_cli_error_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "clinic.db")
            code, _out, err = self.run_cli(
                db, "book", "--patient-id", "9", "--therapist-id", "9",
                "--treatment-type-id", "9", "--start", f"{MONDAY} 09:00")
            self.assertEqual(code, 1)
            self.assertIn("Error:", err)

    def test_web_pages_and_auth(self):
        store = Store(":memory:")
        svc = PhysioService(store)
        svc.seed_demo()
        svc.add_patient("<script>alert(1)</script>")
        server = make_server(store, host="127.0.0.1", port=0, token="test-token-123456")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base + "/", timeout=5)
            self.assertEqual(ctx.exception.code, 401)
            for path in ("/", "/patients", "/appointments", "/plans",
                         "/arrears"):
                with urllib.request.urlopen(
                        f"{base}{path}?token=test-token-123456", timeout=5) as resp:
                    body = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200, path)
                self.assertIn("PhysioDesk Pro", body)
            with urllib.request.urlopen(
                    f"{base}/patients?token=test-token-123456", timeout=5) as resp:
                body = resp.read().decode("utf-8")
            self.assertNotIn("<script>alert(1)</script>", body)
            self.assertIn("&lt;script&gt;", body)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"{base}/nope?token=test-token-123456", timeout=5)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            store.close()


if __name__ == "__main__":
    unittest.main()
