"""Reports, CSV, backup/restore, CLI end-to-end, web dashboard."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer

from helpers import NOW, SpaTestCase
from spadesk import SpaService, io_csv
from spadesk.errors import ValidationError
from spadesk.web import make_handler, render_dashboard

ROOT = os.path.join(os.path.dirname(__file__), "..")
FEB = {"from_dt": "2026-02-01T00:00:00", "to_dt": "2026-03-01T00:00:00"}


class ReportTests(SpaTestCase):
    def test_summary_counts(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        self.book(client=client, use_credit=True)
        self.svc.issue_gift_card(10000, code="G1")
        summary = self.reports.summary()
        self.assertEqual(summary["clients_active"], 1)
        self.assertEqual(summary["appointments_upcoming"], 1)
        self.assertEqual(summary["package_credits_outstanding"], 4)
        self.assertEqual(summary["gift_card_liability_cents"], 10000)
    def test_revenue_by_kind_excludes_void_and_gift_issue(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.intro["id"],
                                  pay_method="cash")
        appt = self.book(client=client)
        self.svc.issue_gift_card(50000, code="G1")  # not revenue
        revenue = self.reports.revenue(**FEB)
        self.assertEqual(revenue["by_kind"]["package"]["net_cents"],
                         72000)
        self.assertEqual(
            revenue["by_kind"]["appointment"]["net_cents"], 28000)
        self.svc.cancel_appointment(appt["id"], reason="spa")
        revenue = self.reports.revenue(**FEB)
        self.assertNotIn("appointment", revenue["by_kind"])
    def test_revenue_collected_and_refunds(self):
        invoice = self.svc.create_invoice(None, [("X", 1, 10000)])
        self.svc.pay_invoice(invoice["id"])
        self.svc.refund_invoice(invoice["id"], amount_cents=2500)
        revenue = self.reports.revenue(**FEB)
        self.assertEqual(revenue["collected_cents"], 7500)
        self.assertEqual(revenue["refunds_cents"], 2500)
    def test_arrears_buckets(self):
        self.svc.create_invoice(None, [("Old", 1, 1000)],
                                due_on="2025-10-01")
        self.svc.create_invoice(None, [("Recent", 1, 2000)],
                                due_on="2026-01-20")
        self.svc.create_invoice(None, [("Future", 1, 4000)],
                                due_on="2026-03-01")
        arrears = self.reports.arrears()
        self.assertEqual(arrears["buckets"]["over_90"], 1000)
        self.assertEqual(arrears["buckets"]["1_30"], 2000)
        self.assertEqual(arrears["buckets"]["current"], 4000)
        self.assertEqual(arrears["total_cents"], 7000)
    def test_room_utilization(self):
        self.book()
        report = self.reports.room_utilization(**FEB)
        lotus = [r for r in report["rooms"]
                 if r["name"] == "Lotus Room"][0]
        self.assertEqual(lotus["appointments"], 1)
        self.assertEqual(lotus["booked_minutes"], 75)  # incl. buffer
    def test_therapist_utilization_couples_counts_both(self):
        self.book(service=self.couples, room=self.couples_room,
                  therapist=self.adam, therapist2_id=self.sara["id"])
        report = self.reports.therapist_utilization(**FEB)
        by_name = {t["name"]: t for t in report["therapists"]}
        self.assertEqual(by_name["Adam Rosen"]["appointments"], 1)
        self.assertEqual(by_name["Sara Azulay"]["appointments"], 1)
        self.assertEqual(by_name["Maya Levi"]["appointments"], 0)
    def test_outcomes_no_show_rate(self):
        done = self.book(starts_at="2026-02-02T10:00:00")
        self.svc.check_in(done["id"],
                          now=datetime(2026, 2, 2, 9, 30))
        self.svc.complete_appointment(
            done["id"], now=datetime(2026, 2, 2, 11, 0))
        missed = self.book(room=self.massage_room2,
                           therapist=self.noa,
                           starts_at="2026-02-02T10:00:00")
        self.svc.mark_no_show(missed["id"],
                              now=datetime(2026, 2, 2, 10, 30))
        outcomes = self.reports.appointment_outcomes(**FEB)
        self.assertEqual(outcomes["by_status"]["completed"], 1)
        self.assertEqual(outcomes["by_status"]["no_show"], 1)
        self.assertEqual(outcomes["no_show_rate_bps"], 5000)
        self.assertEqual(outcomes["no_show_denominator"], 2)
    def test_package_liability_value(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        self.book(client=client, use_credit=True)
        liability = self.reports.package_liability()
        self.assertEqual(liability["credits_outstanding"], 4)
        self.assertEqual(liability["value_cents"], 100000)
    def test_gift_card_liability(self):
        self.svc.issue_gift_card(10000, code="G1")
        self.svc.issue_gift_card(5000, code="G2")
        self.svc.cancel_gift_card(code="G2")
        liability = self.reports.gift_card_liability()
        self.assertEqual(liability["liability_cents"], 10000)
        self.assertEqual(liability["active_cards"], 1)
    def test_expiring_report(self):
        self.client(consent_signed_on="2025-01-01",
                    consent_expires_on="2026-02-20")
        self.svc.add_client("No Consent Person")
        self.svc.add_certification(self.maya["id"], "First Aid",
                                   expires_on="2026-02-15")
        report = self.reports.expiring(within_days=30)
        self.assertEqual(len(report["consents_expiring"]), 1)
        self.assertEqual(len(report["consents_missing"]), 1)
        self.assertEqual(len(report["certifications_expiring"]), 1)
    def test_retail_report(self):
        oil = self.svc.add_product("OIL", "Oil", 1000, stock=10,
                                   low_stock_threshold=3)
        self.svc.add_product("CANDLE", "Candle", 500, stock=1,
                             low_stock_threshold=5)
        self.svc.sell_retail([(oil["id"], 3)])
        report = self.reports.retail(**FEB)
        self.assertEqual(report["net_cents"], 3000)
        self.assertEqual(report["sold"][0]["qty"], 3)
        self.assertEqual([p["sku"] for p in report["low_stock"]],
                         ["CANDLE"])
    def test_client_statement(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.intro["id"])
        statement = self.reports.client_statement(client["id"])
        self.assertEqual(statement["credit_balance"]
                         ["usable_credits"], 3)
        self.assertEqual(statement["open_balance_cents"], 72000)
    def test_bad_period_rejected(self):
        with self.assertRaises(ValidationError):
            self.reports.revenue(from_dt="2026-03-01T00:00:00",
                                 to_dt="2026-02-01T00:00:00")


class CsvBackupTests(SpaTestCase):
    def populate(self):
        client = self.client("=2+5 Formula Name")
        self.svc.purchase_package(client["id"], self.intro["id"])
        self.book(client=client, use_credit=True)
        self.svc.issue_gift_card(10000, code="G1")
        return client
    def test_csv_round_trip(self):
        self.populate()
        with tempfile.TemporaryDirectory() as tmp:
            exported = io_csv.export_csv(self.svc, tmp)
            self.assertEqual(exported["rows"]["clients"], 1)
            fresh = SpaService(":memory:", clock=lambda: NOW)
            try:
                imported = io_csv.import_csv(fresh, tmp)
                self.assertEqual(imported["rows"]["clients"], 1)
                clients = fresh.list_clients()
                self.assertEqual(clients[0]["name"],
                                 "=2+5 Formula Name")
                self.assertEqual(len(fresh.list_appointments()), 1)
                self.assertTrue(fresh.store.integrity_check()["ok"])
            finally:
                fresh.close()
    def test_csv_formula_neutralized_on_disk(self):
        self.populate()
        with tempfile.TemporaryDirectory() as tmp:
            io_csv.export_csv(self.svc, tmp)
            with open(os.path.join(tmp, "clients.csv"),
                      encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("'=2+5 Formula Name", content)
    def test_csv_import_bad_row_rolls_back(self):
        self.populate()
        with tempfile.TemporaryDirectory() as tmp:
            io_csv.export_csv(self.svc, tmp)
            with open(os.path.join(tmp, "products.csv"), "a",
                      encoding="utf-8") as fh:
                fh.write("999,BAD,Bad,notanint,1,1,1,2026-01-01\n")
            fresh = SpaService(":memory:", clock=lambda: NOW)
            try:
                with self.assertRaises(ValidationError):
                    io_csv.import_csv(fresh, tmp)
                self.assertEqual(fresh.list_clients(), [])
            finally:
                fresh.close()
    def test_csv_import_missing_directory(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "/nonexistent-dir-xyz")
    def test_backup_restore_round_trip(self):
        client = self.populate()
        backup = io_csv.backup_json(self.svc)
        fresh = SpaService(":memory:", clock=lambda: NOW)
        try:
            result = io_csv.restore_json(fresh, backup)
            self.assertEqual(result["restored"]["clients"], 1)
            self.assertEqual(fresh.get_client(client["id"])["name"],
                             "=2+5 Formula Name")
            self.assertEqual(
                fresh.client_credit_balance(client["id"])
                ["usable_credits"], 2)
        finally:
            fresh.close()
    def test_restore_replaces_existing(self):
        self.populate()
        backup = io_csv.backup_json(self.svc)
        self.client("Extra Person")
        io_csv.restore_json(self.svc, backup)
        self.assertEqual(len(self.svc.list_clients()), 1)
    def test_restore_wrong_app(self):
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, {"app": "other",
                                           "schema_version": 1,
                                           "tables": {}})
    def test_restore_wrong_version(self):
        backup = io_csv.backup_json(self.svc)
        backup["schema_version"] = 99
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)
    def test_restore_missing_table(self):
        backup = io_csv.backup_json(self.svc)
        del backup["tables"]["clients"]
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)
    def test_restore_unknown_table(self):
        backup = io_csv.backup_json(self.svc)
        backup["tables"]["secrets"] = []
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)
    def test_restore_fk_violation_rolls_back(self):
        client = self.populate()
        backup = io_csv.backup_json(self.svc)
        backup["tables"]["appointments"][0]["client_id"] = 424242
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)
        # Original data untouched.
        self.assertEqual(self.svc.get_client(client["id"])["id"],
                         client["id"])
    def test_restore_negative_stock_rejected(self):
        self.svc.add_product("OIL", "Oil", 1000, stock=5)
        backup = io_csv.backup_json(self.svc)
        backup["tables"]["products"][0]["stock"] = -3
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)
    def test_restore_gift_ledger_mismatch_rejected(self):
        self.svc.issue_gift_card(10000, code="G1")
        backup = io_csv.backup_json(self.svc)
        backup["tables"]["gift_cards"][0]["balance_cents"] = 9999
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)
    def test_neutralize_helpers(self):
        for raw in ("=x", "+x", "-x", "@x", "\tx"):
            self.assertEqual(io_csv.neutralize_cell(raw), "'" + raw)
            self.assertEqual(
                io_csv.deneutralize_cell(io_csv.neutralize_cell(raw)),
                raw)
        self.assertEqual(io_csv.neutralize_cell("plain"), "plain")


class SeedTests(SpaTestCase):
    def load_demo(self):
        with open(os.path.join(ROOT, "examples", "demo-data.json"),
                  encoding="utf-8") as fh:
            return json.load(fh)
    def test_seed_demo_creates_everything(self):
        fresh = SpaService(":memory:", clock=lambda: NOW)
        try:
            result = fresh.seed_demo(self.load_demo())
            self.assertEqual(result["created"]["rooms"], 6)
            self.assertEqual(result["created"]["appointments"], 4)
            self.assertEqual(result["skipped"], 0)
        finally:
            fresh.close()
    def test_seed_demo_idempotent(self):
        fresh = SpaService(":memory:", clock=lambda: NOW)
        try:
            fresh.seed_demo(self.load_demo())
            again = fresh.seed_demo(self.load_demo())
            self.assertTrue(all(v == 0
                                for v in again["created"].values()))
            self.assertGreater(again["skipped"], 0)
        finally:
            fresh.close()


class CliTests(unittest.TestCase):
    def run_cli(self, db, *args):
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "launcher.py"),
             "--db", db, "--now", "2026-02-02T09:00:00", *args],
            capture_output=True, text=True, cwd=ROOT, timeout=60)
    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "spa.db")
            seeded = self.run_cli(db, "seed-demo")
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            self.assertEqual(json.loads(seeded.stdout)
                             ["created"]["clients"], 4)
            summary = self.run_cli(db, "report", "summary")
            self.assertEqual(json.loads(summary.stdout)
                             ["clients_active"], 4)
            clients = json.loads(self.run_cli(db, "clients").stdout)
            services = json.loads(self.run_cli(db, "services").stdout)
            rooms = json.loads(self.run_cli(db, "rooms").stdout)
            therapists = json.loads(
                self.run_cli(db, "therapists").stdout)
            swedish = [s for s in services
                       if s["name"].startswith("Swedish")][0]
            massage = [r for r in rooms
                       if r["room_type"] == "massage"][0]
            maya = [t for t in therapists
                    if t["name"] == "Maya Levi"][0]
            booked = self.run_cli(
                db, "book", str(clients[0]["id"]), str(swedish["id"]),
                str(massage["id"]), str(maya["id"]),
                "2026-02-10T10:00:00")
            self.assertEqual(booked.returncode, 0, booked.stderr)
            appt = json.loads(booked.stdout)
            self.assertEqual(appt["status"], "booked")
            paid = self.run_cli(db, "pay", str(appt["invoice"]["id"]),
                                "--method", "card")
            self.assertEqual(json.loads(paid.stdout)
                             ["invoice"]["status"], "paid")
    def test_cli_error_is_json_and_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "spa.db")
            result = self.run_cli(db, "client", "9999")
            self.assertEqual(result.returncode, 2)
            self.assertIn("error", json.loads(result.stderr))
    def test_cli_settings_and_backup_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "spa.db")
            backup = os.path.join(tmp, "backup.json")
            self.run_cli(db, "seed-demo")
            set_result = self.run_cli(
                db, "settings", "--set", "tax_rate_bps=800")
            self.assertEqual(json.loads(set_result.stdout)
                             ["tax_rate_bps"], "800")
            made = self.run_cli(db, "backup", backup)
            self.assertEqual(made.returncode, 0, made.stderr)
            db2 = os.path.join(tmp, "spa2.db")
            restored = self.run_cli(db2, "restore", backup)
            self.assertEqual(restored.returncode, 0, restored.stderr)
            summary = self.run_cli(db2, "report", "summary")
            self.assertEqual(json.loads(summary.stdout)
                             ["clients_active"], 4)


class WebTests(SpaTestCase):
    def test_dashboard_escapes_html(self):
        evil = self.client("<script>alert(1)</script>")
        self.book(client=evil)
        page = render_dashboard(self.svc)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)
    def test_dashboard_shows_summary(self):
        self.book()
        page = render_dashboard(self.svc)
        self.assertIn("SpaDesk Pro", page)
        self.assertIn("Upcoming appointments", page)
    def test_http_smoke(self):
        self.book()
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/summary",
                    timeout=10) as response:
                self.assertEqual(response.status, 200)
                payload = json.loads(response.read())
                self.assertEqual(payload["appointments_upcoming"], 1)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(b"SpaDesk", resp.read())
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=10)
            self.assertEqual(ctx.exception.code, 404)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/summary",
                data=b"{}", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(request, timeout=10)
            self.assertEqual(ctx.exception.code, 405)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
