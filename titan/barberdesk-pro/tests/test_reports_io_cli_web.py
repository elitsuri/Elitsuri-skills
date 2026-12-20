"""Reports, CSV import/export, backup/restore, CLI and web smoke."""
import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout

from helpers import BarberTestCase, ValidationError
from barberdesk import io_csv
from barberdesk.cli import main, seed_demo
from barberdesk.web import (render_appointments, render_chairs,
                            render_clients, render_dashboard, serve)


class TestReports(BarberTestCase):
    def test_daily_revenue(self):
        self.complete(tip_cents=500)
        report = self.reports.daily_revenue("2026-02-03")
        self.assertEqual(report["collected_cents"], 3500)
        self.assertEqual(report["tips_cents"], 500)
        self.assertEqual(report["completed_appointments"], 1)

    def test_daily_revenue_empty_day(self):
        report = self.reports.daily_revenue("2026-02-02")
        self.assertEqual(report["collected_cents"], 0)

    def test_revenue_summary(self):
        self.complete()
        self.svc.sell_product(self.pomade["id"], qty=1)
        summary = self.reports.revenue_summary("2026-02-02", "2026-02-08")
        self.assertEqual(summary["collected_cents"], 5100)
        self.assertEqual(summary["invoice_count"], 2)

    def test_revenue_by_barber(self):
        self.complete()
        rows = self.reports.revenue_by_barber("2026-02-02", "2026-02-08")
        self.assertEqual(rows[0]["barber_name"], "Marcus Reed")
        self.assertEqual(rows[0]["collected_cents"], 3500)

    def test_revenue_by_service(self):
        self.complete()
        rows = self.reports.revenue_by_service("2026-02-02", "2026-02-08")
        self.assertEqual(rows[0]["service"], "Skin Fade")

    def test_revenue_by_category(self):
        self.complete()
        self.svc.sell_product(self.pomade["id"], qty=1)
        rows = {r["category"]: r for r in
                self.reports.revenue_by_category("2026-02-02",
                                                 "2026-02-08")}
        self.assertEqual(rows["cut"]["collected_cents"], 3500)
        self.assertEqual(rows["retail:pomade"]["collected_cents"], 1600)

    def test_chair_utilization(self):
        self.complete()
        rows = {r["chair_name"]: r for r in
                self.reports.chair_utilization("2026-02-03", "2026-02-03",
                                               open_minutes_per_day=600)}
        self.assertEqual(rows["Chair 1"]["booked_minutes"], 45)
        self.assertEqual(rows["Chair 1"]["utilization"], 0.075)
        self.assertEqual(rows["Chair 2"]["utilization"], 0.0)

    def test_no_show_rate_denominator(self):
        self.complete()
        appt = self.book(client=self.make_client(),
                         starts="2026-02-03T12:00:00+00:00")
        self.svc.mark_no_show(appt["id"])
        report = self.reports.no_show_rate("2026-02-02", "2026-02-08")
        self.assertEqual(report["denominator"], 2)
        self.assertEqual(report["rate"], 0.5)

    def test_no_show_rate_no_denominator(self):
        report = self.reports.no_show_rate("2026-02-02", "2026-02-08")
        self.assertIsNone(report["rate"])
        self.assertEqual(report["denominator"], 0)

    def test_retention_rebooked(self):
        self.complete()
        self.book(starts="2026-02-10T10:00:00+00:00")
        report = self.reports.retention("2026-02-02", "2026-02-08")
        self.assertEqual(report["clients"], 1)
        self.assertEqual(report["rate"], 1.0)

    def test_retention_not_rebooked(self):
        self.complete()
        report = self.reports.retention("2026-02-02", "2026-02-08")
        self.assertEqual(report["rate"], 0.0)

    def test_top_clients(self):
        self.complete()
        rows = self.reports.top_clients("2026-02-02", "2026-02-08")
        self.assertEqual(rows[0]["client_name"], "Jordan Ellis")
        self.assertEqual(rows[0]["collected_cents"], 3500)

    def test_expiring_licenses_and_consents(self):
        self.svc.update_barber(self.marcus["id"],
                               license_expires_on="2026-02-20")
        report = self.reports.expiring(30)
        names = [row["barber_name"] for row in report["licenses"]]
        self.assertIn("Marcus Reed", names)

    def test_expiring_membership(self):
        plan = self.svc.add_membership_plan("Pack", plan_type="pack",
                                            credits=5, valid_days=10)
        self.svc.sell_membership(self.client["id"], plan["id"])
        report = self.reports.expiring(30)
        self.assertEqual(len(report["memberships"]), 1)

    def test_walkin_stats(self):
        walkin = self.svc.add_walkin(self.fade["id"], client_name="Walt")
        self.svc.seat_walkin(walkin["id"], self.marcus["id"],
                             chair_id=self.chair["id"])
        other = self.svc.add_walkin(self.cut["id"], client_name="Lefty")
        self.svc.leave_walkin(other["id"])
        stats = self.reports.walkin_stats("2026-02-02", "2026-02-02")
        self.assertEqual(stats["walkins"], 2)
        self.assertEqual(stats["seated"], 1)
        self.assertEqual(stats["average_wait_minutes"], 0.0)
        self.assertEqual(stats["left_rate"], 0.5)

    def test_tips_by_barber(self):
        self.complete(tip_cents=700)
        rows = self.reports.tips_by_barber("2026-02-02", "2026-02-08")
        self.assertEqual(rows[0]["tips_cents"], 700)

    def test_summary_shape(self):
        summary = self.reports.summary()
        self.assertEqual(summary["barbers"], 3)
        self.assertEqual(summary["sanitation_overdue_chairs"], [])


class TestCsvIo(BarberTestCase):
    def test_export_clients(self):
        text = io_csv.export_csv(self.svc, "clients")
        self.assertIn("Jordan Ellis", text)
        self.assertTrue(text.startswith("id,name,email"))

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.svc, "secrets")

    def test_export_formula_injection_escaped(self):
        self.make_client("=SUM(A1:A9)")
        text = io_csv.export_csv(self.svc, "clients")
        self.assertIn("'=SUM", text)

    def test_import_clients_round_trip(self):
        text = ("name,email,phone,date_of_birth\n"
                "New Person,new@example.com,555-9,1990-01-01\n")
        result = io_csv.import_csv(self.svc, "clients", text)
        self.assertEqual(result, {"imported": 1, "errors": []})

    def test_import_clients_bad_rows_reported(self):
        text = ("name,email,date_of_birth\n"
                "Good,good@example.com,1990-01-01\n"
                ",bad@example.com,1990-01-01\n"
                "Kid,kid@example.com,2018-01-01\n")
        result = io_csv.import_csv(self.svc, "clients", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4])

    def test_import_missing_header(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "clients", "email\na@b.com\n")

    def test_import_barbers(self):
        text = ("name,specialties,license_expires_on,commission_bps\n"
                'New Barber,"fades,beard",2027-01-01,4500\n')
        result = io_csv.import_csv(self.svc, "barbers", text)
        self.assertEqual(result["imported"], 1)

    def test_import_barbers_bad_int(self):
        text = "name,commission_bps\nNew Barber,lots\n"
        result = io_csv.import_csv(self.svc, "barbers", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_import_services(self):
        text = ("name,category,duration_minutes,price_cents\n"
                "Buzz Cut,cut,20,2000\n")
        result = io_csv.import_csv(self.svc, "services", text)
        self.assertEqual(result["imported"], 1)

    def test_import_inventory(self):
        text = ("sku,name,category,price_cents,stock_qty\n"
                "NEW-9,New Pomade,pomade,1500,7\n")
        result = io_csv.import_csv(self.svc, "inventory", text)
        self.assertEqual(result["imported"], 1)

    def test_import_appointments(self):
        text = ("client_email,barber_name,service_name,starts_at,"
                "chair_name\n"
                f"{self.client['email']},Marcus Reed,Skin Fade,"
                "2026-02-03T10:00:00+00:00,Chair 1\n")
        result = io_csv.import_csv(self.svc, "appointments", text)
        self.assertEqual(result["imported"], 1)

    def test_import_appointments_unknown_barber_row_error(self):
        text = ("client_email,barber_name,service_name,starts_at\n"
                f"{self.client['email']},Nobody,Skin Fade,"
                "2026-02-03T10:00:00+00:00\n")
        result = io_csv.import_csv(self.svc, "appointments", text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("not found", result["errors"][0]["error"])

    def test_import_empty_csv_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.svc, "clients", "")


class TestBackupRestore(BarberTestCase):
    def test_backup_restore_round_trip(self):
        self.complete()
        payload = io_csv.backup_data(self.svc)
        from barberdesk import BarberService
        other = BarberService(":memory:", clock=lambda: self._now)
        try:
            result = io_csv.restore_backup(other, payload)
            self.assertGreater(result["restored_rows"], 0)
            self.assertEqual(len(other.list_clients()),
                             len(self.svc.list_clients()))
            self.assertEqual(len(other.list_appointments()), 1)
        finally:
            other.close()

    def test_restore_wrong_app_rejected(self):
        payload = io_csv.backup_data(self.svc)
        payload["app"] = "something-else"
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)

    def test_restore_wrong_schema_rejected(self):
        payload = io_csv.backup_data(self.svc)
        payload["schema_version"] = 99
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)

    def test_restore_missing_table_rejected(self):
        payload = io_csv.backup_data(self.svc)
        del payload["tables"]["clients"]
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)

    def test_restore_bad_type_rejected(self):
        payload = io_csv.backup_data(self.svc)
        payload["tables"]["clients"][0]["no_show_count"] = "three"
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)

    def test_restore_bad_fk_rejected(self):
        payload = io_csv.backup_data(self.svc)
        payload["tables"]["appointments"].append({
            **{c: 0 for c in self.svc.store.columns("appointments")},
            "id": 999, "client_id": 4242, "barber_id": self.marcus["id"],
            "service_id": self.fade["id"], "chair_id": None,
            "recurring_id": None, "membership_id": None,
            "starts_at": "2026-02-03T10:00:00+00:00",
            "ends_at": "2026-02-03T10:40:00+00:00",
            "buffer_ends_at": "2026-02-03T10:45:00+00:00",
            "status": "booked", "checked_in_at": "", "started_at": "",
            "completed_at": "", "cancelled_at": "", "notes": "",
            "created_at": ""})
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)

    def test_restore_bad_setting_rejected(self):
        payload = io_csv.backup_data(self.svc)
        for row in payload["tables"]["settings"]:
            if row["key"] == "vat_bps":
                row["value"] = "999999"
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)

    def test_failed_restore_leaves_data_intact(self):
        payload = io_csv.backup_data(self.svc)
        payload["tables"]["clients"][0]["id"] = "x"
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)
        self.assertEqual(len(self.svc.list_clients()), 1)

    def test_write_and_read_backup_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "backup.json")
            result = io_csv.write_backup(self.svc, path)
            self.assertGreater(result["rows"], 0)
            payload = io_csv.read_backup_file(path)
            self.assertEqual(payload["app"], "barberdesk-pro")

    def test_read_corrupt_backup_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "bad.json")
            with open(path, "w") as handle:
                handle.write("{not json")
            with self.assertRaises(ValidationError):
                io_csv.read_backup_file(path)


class TestCliWeb(BarberTestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_seed_demo_and_report(self):
        with tempfile.TemporaryDirectory() as directory:
            db = os.path.join(directory, "shop.db")
            code, out, _err = self.run_cli("--db", db, "seed-demo")
            self.assertEqual(code, 0)
            self.assertIn("seeded=True", out)
            code, out, _err = self.run_cli("--db", db, "--json",
                                           "report", "summary")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["barbers"], 3)

    def test_seed_demo_idempotent(self):
        from barberdesk import BarberService
        fresh = BarberService(":memory:", clock=lambda: self._now)
        try:
            first = seed_demo(fresh)
            second = seed_demo(fresh)
        finally:
            fresh.close()
        self.assertTrue(first["seeded"])
        self.assertFalse(second["seeded"])

    def test_cli_client_add_and_list(self):
        with tempfile.TemporaryDirectory() as directory:
            db = os.path.join(directory, "shop.db")
            code, out, _ = self.run_cli("--db", db, "client", "add",
                                        "Cli Client", "--email",
                                        "cli@example.com")
            self.assertEqual(code, 0)
            code, out, _ = self.run_cli("--db", db, "client", "list")
            self.assertIn("Cli Client", out)

    def test_cli_error_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            db = os.path.join(directory, "shop.db")
            code, _out, err = self.run_cli("--db", db, "client",
                                           "balance", "999")
            self.assertEqual(code, 1)
            self.assertIn("Error", err)

    def test_cli_booking_flow(self):
        with tempfile.TemporaryDirectory() as directory:
            db = os.path.join(directory, "shop.db")
            self.run_cli("--db", db, "seed-demo")
            code, out, _ = self.run_cli("--db", db, "appointment", "list")
            self.assertEqual(code, 0)
            self.assertIn("status=booked", out)

    def test_web_dashboard_renders(self):
        page = render_dashboard(self.svc)
        self.assertIn("BarberDesk Pro", page)
        self.assertIn("csrf", page)

    def test_web_escapes_client_names(self):
        self.make_client("<script>alert(1)</script>")
        page = render_clients(self.svc)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_web_chairs_and_appointments_render(self):
        self.book()
        self.assertIn("Chair 1", render_chairs(self.svc))
        self.assertIn("Jordan Ellis", render_appointments(self.svc))

    def test_web_refuses_non_loopback(self):
        with self.assertRaises(Exception):
            serve(self.svc, host="0.0.0.0", port=0)


class TestWebHttp(BarberTestCase):
    def _server(self):
        import threading
        from http.server import ThreadingHTTPServer
        from barberdesk.web import make_handler
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        return server

    def test_http_get_dashboard(self):
        import urllib.request
        server = self._server()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as response:
                body = response.read().decode()
            self.assertIn("BarberDesk Pro", body)
        finally:
            server.shutdown()

    def test_http_post_without_csrf_forbidden(self):
        import urllib.error
        import urllib.parse
        import urllib.request
        server = self._server()
        try:
            port = server.server_address[1]
            data = urllib.parse.urlencode({"name": "Sneaky"}).encode()
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/clients", data=data)
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 403)
        finally:
            server.shutdown()

    def test_http_unknown_path_404(self):
        import urllib.error
        import urllib.request
        server = self._server()
        try:
            port = server.server_address[1]
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/nope", timeout=5)
            self.assertEqual(caught.exception.code, 404)
        finally:
            server.shutdown()
