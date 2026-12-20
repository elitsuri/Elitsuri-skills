"""Regression tests for the independent review (docs/REVIEW.md).

One test class per finding group: C1-C4, M1-M11 and the minors.
All data is fictional; clock is Monday 2026-02-02 09:00 (helpers).
"""
import copy
import io
import json
import os
import re
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from http.server import ThreadingHTTPServer

from helpers import ConflictError, TattooTestCase, ValidationError
from tattoodesk import TattooService
from tattoodesk.cli import main as cli_main, seed_demo
from tattoodesk.io_csv import backup_data, export_csv, restore_backup
from tattoodesk.web import make_handler


def line(cents=10000, **kw):
    return dict(description="Work", qty=1, unit_price_cents=cents, **kw)


class C1DepositMethodAbuseTests(TattooTestCase):
    def test_pay_invoice_with_deposit_method_rejected(self):
        inv = self.svc.create_invoice(self.client["id"], [line(5000)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 5000, method="deposit")
        after = self.svc.invoice_with_balance(inv["id"])
        self.assertEqual(after["paid_cents"], 0)
        self.assertEqual(after["status"], "issued")

    def test_sell_with_deposit_method_rejected_stock_unchanged(self):
        before = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client["id"], self.balm["id"],
                                  method="deposit")
        self.assertEqual(
            self.svc.store.get("products", self.balm["id"])["stock_qty"],
            before)
        self.assertEqual(self.svc.store.all("invoices"), [])


class C2DepositGiftCardTests(TattooTestCase):
    def test_pay_deposit_by_gift_card_debits_card(self):
        self.svc.create_gift_card("GC1", 10000)
        appt = self.book()
        self.svc.pay_deposit(appt["id"], 3000, method="gift_card",
                             gift_card_code="GC1")
        self.assertEqual(self.svc.gift_card_by_code("GC1")["balance_cents"],
                         7000)

    def test_pay_deposit_gift_card_needs_code(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 3000, method="gift_card")
        self.assertEqual(self.svc.store.get(
            "appointments", appt["id"])["deposit_paid_cents"], 0)

    def test_pay_deposit_with_deposit_method_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 3000, method="deposit")

    def test_pay_deposit_gift_card_insufficient_rolls_back(self):
        self.svc.create_gift_card("GC2", 1000)
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 3000, method="gift_card",
                                 gift_card_code="GC2")
        self.assertEqual(self.svc.gift_card_by_code("GC2")["balance_cents"],
                         1000)
        self.assertEqual(self.svc.store.get(
            "appointments", appt["id"])["deposit_paid_cents"], 0)


class C3DepositDoubleSpendTests(TattooTestCase):
    def test_apply_deposit_before_completion_rejected(self):
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [line()],
                                    appointment_id=appt["id"],
                                    apply_deposit=True)

    def test_cancel_after_legacy_application_refunds_nothing_twice(self):
        # Simulate pre-fix data: deposit applied while still scheduled.
        appt = self.book(starts="2026-02-10 10:00")
        self.svc.pay_deposit(appt["id"], 3000)
        with self.svc.store.transaction():
            self.svc.store.insert("deposit_ledger", dict(
                appointment_id=appt["id"], client_id=self.client["id"],
                amount_cents=-3000, kind="applied", notes="invoice:1",
                created_at="2026-02-02 09:00"))
        result = self.svc.cancel_appointment(appt["id"])  # early cancel
        self.assertEqual(result["refunded_cents"], 0)
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 0)

    def test_late_cancel_forfeits_only_remaining_balance(self):
        appt = self.book(starts="2026-02-03 10:00")  # late window
        self.svc.pay_deposit(appt["id"], 3000)
        with self.svc.store.transaction():
            self.svc.store.insert("deposit_ledger", dict(
                appointment_id=appt["id"], client_id=self.client["id"],
                amount_cents=-2000, kind="applied", notes="invoice:1",
                created_at="2026-02-02 09:00"))
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["forfeited_cents"], 1000)
        self.assertEqual(result["refunded_cents"], 0)
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 0)


class C4ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "race.db")
        self.svc = TattooService(self.db, clock=lambda: datetime(2026, 2, 2, 9))
        self.client = self.svc.add_client("Race Client")

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def _race(self, fn, threads=6):
        barrier = threading.Barrier(threads)
        results = []

        def worker():
            svc = TattooService(self.db,
                                clock=lambda: datetime(2026, 2, 2, 9))
            try:
                barrier.wait(timeout=10)
                results.append(("ok", fn(svc)))
            except Exception as exc:  # noqa: BLE001 - collected for assert
                results.append(("err", type(exc).__name__))
            finally:
                svc.close()

        pool = [threading.Thread(target=worker) for _ in range(threads)]
        for t in pool:
            t.start()
        for t in pool:
            t.join(timeout=30)
        return results

    def test_concurrent_gift_card_payments_spend_once(self):
        self.svc.create_gift_card("RACE", 5000)
        inv = self.svc.create_invoice(self.client["id"], [line(5000)])
        results = self._race(lambda svc: svc.record_payment(
            inv["id"], 5000, method="gift_card", gift_card_code="RACE"))
        self.assertEqual([r[0] for r in results].count("ok"), 1)
        after = self.svc.invoice_with_balance(inv["id"])
        self.assertEqual(after["paid_cents"], 5000)
        self.assertEqual(self.svc.gift_card_by_code("RACE")["balance_cents"], 0)

    def test_concurrent_deposit_payments_spend_once(self):
        station = self.svc.add_station("S1", "tattoo")
        self.svc.log_sterilization(station["id"], method="spore_test")
        self.svc.log_sterilization(station["id"], method="autoclave")
        artist = self.svc.add_artist(
            "A", specialties="traditional",
            license_expires_on="2027-01-01",
            bloodborne_expires_on="2027-01-01")
        service = self.svc.add_service("Flash", "tattoo_flat",
                                       price_cents=10000)
        client = self.svc.add_client(
            "Adult", date_of_birth="1990-01-01", id_verified=True,
            consent_signed_on="2026-01-01")
        appt = self.svc.book_appointment(
            client["id"], artist["id"], service["id"], "2026-02-10 10:00",
            station_id=station["id"])
        results = self._race(
            lambda svc: svc.pay_deposit(appt["id"], 3000), threads=4)
        self.assertEqual([r[0] for r in results].count("ok"), 1)
        self.assertEqual(self.svc.store.get(
            "appointments", appt["id"])["deposit_paid_cents"], 3000)
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 3000)


class M1RetailAtomicityTests(TattooTestCase):
    def test_sell_gift_card_without_code_changes_nothing(self):
        before = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client["id"], self.balm["id"], qty=2,
                                  method="gift_card")
        self.assertEqual(
            self.svc.store.get("products", self.balm["id"])["stock_qty"],
            before)
        self.assertEqual(self.svc.store.all("invoices"), [])

    def test_sell_gift_card_with_code_debits_and_pays(self):
        self.svc.create_gift_card("SHOP", 10000)
        inv = self.svc.sell_product(self.client["id"], self.balm["id"], qty=2,
                                    method="gift_card", gift_card_code="SHOP")
        self.assertEqual(inv["status"], "paid")
        self.assertEqual(self.svc.gift_card_by_code("SHOP")["balance_cents"],
                         7000)

    def test_sell_gift_card_insufficient_balance_rolls_back(self):
        self.svc.create_gift_card("SMALL", 100)
        before = self.svc.store.get("products", self.balm["id"])["stock_qty"]
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client["id"], self.balm["id"],
                                  method="gift_card", gift_card_code="SMALL")
        self.assertEqual(
            self.svc.store.get("products", self.balm["id"])["stock_qty"],
            before)
        self.assertEqual(self.svc.store.all("invoices"), [])


class M2RestoreValidationTests(TattooTestCase):
    def backup(self):
        return copy.deepcopy(backup_data(self.svc))

    def assert_rejected_and_intact(self, payload):
        clients_before = len(self.svc.list_clients())
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, payload)
        self.assertEqual(len(self.svc.list_clients()), clients_before)
        self.assertEqual(self.svc.setting_int("min_age"), 18)

    def test_empty_tables_rejected(self):
        self.assert_rejected_and_intact(
            {"app": "tattoodesk-pro", "version": 1, "tables": {}})

    def test_missing_one_table_rejected(self):
        data = self.backup()
        del data["tables"]["settings"]
        self.assert_rejected_and_intact(data)

    def test_empty_settings_rejected_min_age_survives(self):
        data = self.backup()
        data["tables"]["settings"] = []
        self.assert_rejected_and_intact(data)

    def test_invalid_setting_value_rejected(self):
        data = self.backup()
        for row in data["tables"]["settings"]:
            if row["key"] == "min_age":
                row["value"] = "0x"
        self.assert_rejected_and_intact(data)

    def test_unknown_setting_rejected(self):
        data = self.backup()
        data["tables"]["settings"].append({"key": "evil", "value": "1"})
        self.assert_rejected_and_intact(data)

    def test_garbage_values_rejected(self):
        for table, column, value in (
                ("products", "stock_qty", -50),
                ("clients", "date_of_birth", "not-a-date"),
                ("clients", "name", ""),
                ("appointments", "status", "whatever")):
            data = self.backup()
            if not data["tables"][table]:
                continue
            data["tables"][table][0][column] = value
            self.assert_rejected_and_intact(data)

    def test_negative_gift_card_balance_rejected(self):
        self.svc.create_gift_card("GCX", 5000)
        data = self.backup()
        data["tables"]["gift_cards"][0]["balance_cents"] = -9999
        self.assert_rejected_and_intact(data)

    def test_partial_row_rejected_as_validation_error(self):
        data = self.backup()
        data["tables"]["clients"].append({"id": 99})
        self.assert_rejected_and_intact(data)

    def test_old_backup_without_new_settings_restores_with_defaults(self):
        data = self.backup()
        data["tables"]["settings"] = [
            r for r in data["tables"]["settings"]
            if r["key"] not in ("guardian_min_age", "demo_seeded")]
        other = TattooService(":memory:")
        try:
            restore_backup(other, data)
            self.assertEqual(other.setting_int("guardian_min_age"), 16)
            self.assertEqual(other.setting_int("min_age"), 18)
        finally:
            other.close()


class M3FutureCompletionTests(TattooTestCase):
    def test_future_appointment_cannot_complete(self):
        appt = self.ready_appointment(starts="2026-03-02 10:00")
        with self.assertRaises(ValidationError):
            self.svc.complete_appointment(appt["id"], needle_lot="L1")
        self.assertEqual(self.svc.store.get(
            "appointments", appt["id"])["status"], "scheduled")
        self.assertEqual(self.svc.store.all("followups"), [])

    def test_completed_slot_cannot_be_rebooked(self):
        appt = self.book(starts="2026-02-02 10:00")
        self.svc.pay_deposit(appt["id"], 3000)
        self.svc.set_design_status(appt["id"], "approved")
        # 09:00 now, 10:00 start: inside the 60-minute grace window.
        self.svc.complete_appointment(appt["id"], needle_lot="L1")
        other = self.make_client()
        with self.assertRaises(ConflictError):
            self.book(client=other, starts="2026-02-02 10:00")


class M4RescheduleGateTests(TattooTestCase):
    def test_reschedule_past_consent_and_license_expiry_rejected(self):
        appt = self.book(starts="2026-02-03 10:00")
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"], "2028-06-01 08:00",
                                            duration_minutes=720)
        after = self.svc.store.get("appointments", appt["id"])
        self.assertEqual(after["starts_at"], "2026-02-03 10:00")

    def test_reschedule_recomputes_deposit(self):
        appt = self.book(service=self.hourly, starts="2026-02-03 10:00")
        self.assertEqual(appt["deposit_required_cents"], 7200)
        moved = self.svc.reschedule_appointment(
            appt["id"], "2026-02-04 10:00", duration_minutes=240)
        self.assertEqual(moved["deposit_required_cents"], 14400)


class M5BackdatingTests(TattooTestCase):
    def test_backdated_cancel_rejected(self):
        appt = self.book(starts="2026-02-03 10:00")  # 25h away: late
        self.svc.pay_deposit(appt["id"], 3000)
        with self.assertRaises(ValidationError):
            self.svc.cancel_appointment(
                appt["id"], cancelled_at="2026-01-20 10:00")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertTrue(result["late_cancellation"])
        self.assertEqual(result["refunded_cents"], 0)

    def test_future_cancel_rejected(self):
        appt = self.book()
        with self.assertRaises(ValidationError):
            self.svc.cancel_appointment(
                appt["id"], cancelled_at="2026-02-02 10:00")

    def test_backdated_payment_cannot_revive_expired_gift_card(self):
        self.svc.create_gift_card("EXP", 5000, expires_on="2026-02-10")
        inv = self.svc.create_invoice(self.client["id"], [line(8000)])
        self._now = datetime(2026, 2, 11, 9, 0)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1000, method="gift_card",
                                    gift_card_code="EXP",
                                    paid_on="2026-02-09")

    def test_future_paid_on_rejected(self):
        inv = self.svc.create_invoice(self.client["id"], [line(8000)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1000, paid_on="2026-03-01")

    def test_paid_on_before_issue_rejected(self):
        inv = self.svc.create_invoice(self.client["id"], [line(8000)])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(inv["id"], 1000, paid_on="2026-01-01")


class M6GuardianFloorTests(TattooTestCase):
    def test_five_year_old_blocked_even_with_guardian(self):
        self.svc.set_setting("allow_minor_with_guardian", "1")
        child = self.make_client(date_of_birth="2021-01-01",
                                 guardian_name="Pat Parent",
                                 guardian_consent=True)
        with self.assertRaises(ValidationError):
            self.book(client=child)

    def test_guardian_min_age_setting_enforced(self):
        self.svc.set_setting("allow_minor_with_guardian", "1")
        self.svc.set_setting("guardian_min_age", "17")
        teen = self.make_client(date_of_birth="2009-06-01",  # 16
                                guardian_name="Pat Parent",
                                guardian_consent=True)
        with self.assertRaises(ValidationError):
            self.book(client=teen)


class M7UpdatePathTests(TattooTestCase):
    def test_update_artist_renews_certification(self):
        expired = self.svc.add_artist(
            "Old Cert", specialties="traditional",
            license_expires_on="2025-01-01",
            bloodborne_expires_on="2025-01-01", availability={
                d: [["08:00", "21:00"]] for d in (
                    "monday", "tuesday", "wednesday", "thursday",
                    "friday", "saturday", "sunday")})
        with self.assertRaises(ValidationError):
            self.book(artist=expired)
        updated = self.svc.update_artist(
            expired["id"], license_expires_on="2028-01-01",
            bloodborne_expires_on="2028-01-01")
        self.assertEqual(updated["license_expires_on"], "2028-01-01")
        self.assertEqual(self.book(artist=updated)["status"], "scheduled")

    def test_update_artist_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.update_artist(self.maya["id"], commission_bps=10001)
        with self.assertRaises(ValidationError):
            self.svc.update_artist(self.maya["id"], bogus_field=1)

    def test_update_service_price_and_deposit(self):
        updated = self.svc.update_service(self.flash["id"], price_cents=20000)
        self.assertEqual(updated["price_cents"], 20000)
        self.assertEqual(self.book()["deposit_required_cents"], 6000)

    def test_update_product_price_and_sterilized(self):
        updated = self.svc.update_product(self.balm["id"], price_cents=2500,
                                          active=False)
        self.assertEqual(updated["price_cents"], 2500)
        self.assertEqual(updated["active"], 0)
        with self.assertRaises(ValidationError):
            self.svc.update_product(self.balm["id"], stock_qty=99)

    def test_update_station_type_and_name_conflict(self):
        updated = self.svc.update_station(self.station["id"],
                                          autoclave_id="AUTO-9")
        self.assertEqual(updated["autoclave_id"], "AUTO-9")
        with self.assertRaises(ConflictError):
            self.svc.update_station(self.station["id"], name="Station 2")

    def test_update_client_date_of_birth(self):
        updated = self.svc.update_client(self.client["id"],
                                         date_of_birth="1990-03-03")
        self.assertEqual(updated["date_of_birth"], "1990-03-03")
        with self.assertRaises(ValidationError):
            self.svc.update_client(self.client["id"],
                                   date_of_birth="2999-01-01")


class M8ReportingTests(TattooTestCase):
    def test_payroll_by_payment_date_not_issue_date(self):
        inv = self.svc.create_invoice(
            self.client["id"],
            [line(10000, artist_id=self.maya["id"])],
            issued_on="2026-01-15")
        self.svc.record_payment(inv["id"], 10000, paid_on="2026-02-02")
        january = self.reports.commission_payroll("2026-01-01", "2026-01-31")
        february = self.reports.commission_payroll("2026-02-01", "2026-02-28")
        maya_jan = [r for r in january["artists"]
                    if r["name"] == "Maya Ink"][0]
        maya_feb = [r for r in february["artists"]
                    if r["name"] == "Maya Ink"][0]
        self.assertEqual(maya_jan["commission_cents"], 0)
        self.assertEqual(maya_feb["commission_cents"], 5000)

    def test_forfeited_deposit_counts_as_collected(self):
        appt = self.ready_appointment()
        self.svc.cancel_appointment(appt["id"])  # late: forfeits 3000
        self.assertEqual(self.reports.summary()["collected_cents"], 3000)
        revenue = self.reports.revenue()
        self.assertEqual(revenue["collected_cents"], 3000)
        self.assertEqual(revenue["forfeited_deposits_cents"], 3000)
        self.assertEqual(
            revenue["collected_by_method"]["deposit_forfeiture"], 3000)


class M9WebSecurityTests(TattooTestCase):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                          make_handler(self.svc))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def _get(self, path):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            return resp.status, resp.read().decode()

    def _post(self, path, form, headers=None):
        data = urllib.parse.urlencode(form).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            headers=headers or {})
        opener = urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(request, timeout=5) as resp:
                return resp.status, resp.headers.get("Location")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Location")

    def _token(self):
        _, body = self._get("/clients")
        return re.search(r"name='csrf_token' value='([^']+)'", body).group(1)

    def test_post_without_token_rejected(self):
        status, _ = self._post("/clients", {"name": "Csrf Victim"})
        self.assertEqual(status, 403)
        self.assertNotIn("Csrf Victim",
                         [c["name"] for c in self.svc.list_clients()])

    def test_cross_origin_post_rejected_even_with_token(self):
        status, _ = self._post(
            "/clients", {"name": "Evil", "csrf_token": self._token()},
            headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)

    def test_post_with_token_redirects_and_creates_once(self):
        status, location = self._post(
            "/clients", {"name": "Web Client", "csrf_token": self._token()})
        self.assertEqual(status, 303)
        self.assertEqual(location, "/clients")
        self.assertIn("Web Client",
                      [c["name"] for c in self.svc.list_clients()])

    def test_malformed_content_length_is_400_and_server_survives(self):
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(b"POST /clients HTTP/1.1\r\nHost: x\r\n"
                         b"Content-Length: abc\r\n\r\n")
            response = sock.recv(4096).decode(errors="replace")
        self.assertIn("400", response.splitlines()[0])
        status, _ = self._get("/")
        self.assertEqual(status, 200)

    def test_negative_content_length_is_400(self):
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(b"POST /clients HTTP/1.1\r\nHost: x\r\n"
                         b"Content-Length: -5\r\n\r\n")
            response = sock.recv(4096).decode(errors="replace")
        self.assertIn("400", response.splitlines()[0])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class M10CsvInjectionTests(TattooTestCase):
    def test_formula_cells_are_neutralized(self):
        self.svc.add_client("=2+5+cmd|' /C calc'!A0")
        self.svc.add_client("@SUM(1+1)")
        self.svc.add_client("+cmd")
        text = export_csv(self.svc, "clients")
        self.assertIn("'=2+5", text)
        self.assertIn("'@SUM", text)
        self.assertIn("'+cmd", text)
        for row in text.splitlines()[1:]:
            self.assertFalse(row.split(",")[1].startswith(("=", "@", "+")))


class M11RefundVoidTests(TattooTestCase):
    def test_refund_payment_partial_and_full(self):
        inv = self.svc.create_invoice(self.client["id"], [line(10000)])
        paid = self.svc.record_payment(inv["id"], 10000)
        result = self.svc.refund_payment(paid["payment_id"],
                                         amount_cents=4000, reason="oops")
        self.assertEqual(result["status"], "issued")
        self.assertEqual(result["balance_cents"], 4000)
        result = self.svc.refund_payment(paid["payment_id"])
        self.assertEqual(result["balance_cents"], 10000)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(paid["payment_id"])

    def test_refund_restores_gift_card(self):
        self.svc.create_gift_card("BACK", 5000)
        inv = self.svc.create_invoice(self.client["id"], [line(5000)])
        paid = self.svc.record_payment(inv["id"], 5000, method="gift_card",
                                       gift_card_code="BACK")
        self.assertEqual(self.svc.gift_card_by_code("BACK")["status"],
                         "redeemed")
        self.svc.refund_payment(paid["payment_id"])
        card = self.svc.gift_card_by_code("BACK")
        self.assertEqual(card["balance_cents"], 5000)
        self.assertEqual(card["status"], "active")

    def test_void_with_refund_reverses_deposit_and_restocks(self):
        appt = self.ready_appointment()
        self.complete(appt)
        inv = self.svc.create_invoice(
            self.client["id"],
            [dict(description="Balm", qty=2, unit_price_cents=5000,
                  product_id=self.balm["id"])],
            appointment_id=appt["id"], apply_deposit=True)
        self.svc.record_payment(inv["id"], 7000)
        stock_before = self.svc.store.get(
            "products", self.balm["id"])["stock_qty"]
        with self.assertRaises(ValidationError):
            self.svc.void_invoice(inv["id"])  # default still refuses
        result = self.svc.void_invoice(inv["id"], refund_payments=True,
                                       reason="issued in error")
        self.assertEqual(result["status"], "void")
        self.assertEqual(result["refunded_cents"], 10000)
        self.assertEqual(result["paid_cents"], 0)
        # Deposit balance restored, stock restored.
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 3000)
        self.assertEqual(self.svc.store.get(
            "products", self.balm["id"])["stock_qty"], stock_before + 2)
        # Collected revenue nets to zero after the reversal.
        self.assertEqual(self.reports.summary()["collected_cents"], 0)


class MinorFixTests(TattooTestCase):
    def test_coverup_priced_hourly(self):
        price = self.svc.service_price_cents(self.coverup, self.maya, 180)
        self.assertEqual(price, 42000)  # 14000/h x 3h, not the minimum
        appt = self.book(service=self.coverup, starts="2026-02-03 10:00")
        self.assertEqual(appt["deposit_required_cents"], 12600)

    def test_series_session_number_reused_after_cancel(self):
        series = self.svc.create_series(
            self.client["id"], self.maya["id"], "Sleeve", 3,
            service_id=self.hourly["id"])
        a1 = self.book(service=self.hourly, series_id=series["id"],
                       starts="2026-02-03 10:00")
        self.book(service=self.hourly, series_id=series["id"],
                  starts="2026-02-10 10:00")
        self.svc.cancel_appointment(a1["id"])
        a3 = self.book(service=self.hourly, series_id=series["id"],
                       starts="2026-02-17 10:00")
        self.assertEqual(a3["session_number"], 1)

    def test_series_service_mismatch_rejected(self):
        series = self.svc.create_series(
            self.client["id"], self.maya["id"], "Flash series", 3,
            service_id=self.flash["id"])
        with self.assertRaises(ValidationError):
            self.book(service=self.piercing, artist=self.nora,
                      series_id=series["id"])

    def test_positive_patch_test_blocks_completion(self):
        self.svc.add_patch_test(self.client["id"], "red ink",
                                result="positive")
        appt = self.ready_appointment()
        with self.assertRaises(ValidationError):
            self.complete(appt, substances="red ink")
        # A different substance is fine.
        self.assertEqual(
            self.complete(appt, substances="black ink")["status"],
            "completed")

    def test_chemical_sterilization_warns(self):
        result = self.svc.log_sterilization(self.station["id"],
                                            method="chemical")
        self.assertIn("does not satisfy", result["warning"])

    def test_inactive_product_not_sellable(self):
        self.svc.update_product(self.balm["id"], active=False)
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client["id"], self.balm["id"])
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [dict(
                description="Balm", qty=1, unit_price_cents=1500,
                product_id=self.balm["id"])])

    def test_zero_total_invoice_is_paid(self):
        inv = self.svc.create_invoice(self.client["id"], [line(0)])
        self.assertEqual(inv["status"], "paid")
        self.assertEqual(inv["balance_cents"], 0)
        self.assertEqual(self.reports.client_balances()["clients"], [])

    def test_seed_demo_with_existing_client(self):
        svc = TattooService(":memory:")
        try:
            svc.add_client("Real Client")
            result = seed_demo(svc)
            self.assertFalse(result["already_seeded"])
            self.assertEqual(len(svc.list_clients()), 4)
            self.assertEqual(seed_demo(svc), {"already_seeded": True})
            self.assertEqual(len(svc.list_clients()), 4)
        finally:
            svc.close()

    def test_cli_corrupt_db_is_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "bad.db")
            with open(db, "w") as fh:
                fh.write("this is not a database")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main(["--db", db, "init"])
            self.assertEqual(code, 1)
            self.assertIn("error:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_cli_update_and_refund_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")

            def run(*args):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli_main(["--db", db, *args])
                return code, out.getvalue(), err.getvalue()

            code, out, _ = run("add-artist", "Cli Artist",
                               "--license-expires-on", "2025-01-01")
            self.assertEqual(code, 0)
            artist_id = json.loads(out)["id"]
            code, out, _ = run("update-artist", str(artist_id),
                               "--license-expires-on", "2028-01-01",
                               "--commission-bps", "5000")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["license_expires_on"],
                             "2028-01-01")
            code, out, _ = run("add-client", "Cli Client")
            client_id = json.loads(out)["id"]
            code, out, _ = run("update-client", str(client_id),
                               "--date-of-birth", "1991-02-02")
            self.assertEqual(json.loads(out)["date_of_birth"], "1991-02-02")
            code, out, _ = run("invoice", str(client_id),
                               "--line", "Work|1|5000")
            invoice_id = json.loads(out)["id"]
            code, out, _ = run("pay", str(invoice_id), "5000")
            payment_id = json.loads(out)["payment_id"]
            code, out, _ = run("refund-payment", str(payment_id),
                               "--amount-cents", "2000")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["balance_cents"], 2000)
            code, out, _ = run("void-invoice", str(invoice_id), "--refund")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["status"], "void")


if __name__ == "__main__":
    unittest.main()
