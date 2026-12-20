"""Regression tests for the independent adversarial review
(docs/REVIEW.md, score 7.5/10): 2 Critical, 13 Major, 12 Minor.
Each test reproduces the reviewer's scenario and asserts the
corrected behavior."""
import copy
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

from helpers import ALL_DAYS, NOW, SpaTestCase
from spadesk import SpaService, io_csv
from spadesk.errors import ConflictError, ValidationError
from spadesk.web import make_handler, render_dashboard

ROOT = os.path.join(os.path.dirname(__file__), "..")
FEB = {"from_dt": "2026-02-01T00:00:00",
       "to_dt": "2026-03-01T00:00:00"}


class CriticalTests(SpaTestCase):
    def test_c1_two_gift_cards_settlement_creates_no_money(self):
        self.svc.set_settings({"late_cancel_fee_cents": 5000})
        service = self.svc.add_service(
            "Review Massage 60", 60, 10000, room_type="massage",
            required_specialty="swedish")
        appt = self.book(service=service,
                         starts_at="2026-02-02T12:00:00")
        self.svc.issue_gift_card(10000, code="A")
        self.svc.issue_gift_card(10000, code="B")
        invoice_id = appt["invoice"]["id"]
        self.svc.pay_invoice(invoice_id, amount_cents=5000,
                             method="gift_card", gift_card_code="A")
        self.svc.pay_invoice(invoice_id, amount_cents=5000,
                             method="gift_card", gift_card_code="B")
        result = self.svc.cancel_appointment(appt["id"])  # late
        self.assertEqual(result["refund_cents"], 5000)
        # Fee retained from A (first card), B refunded in full.
        self.assertEqual(
            self.svc.get_gift_card(code="A")["balance_cents"], 5000)
        self.assertEqual(
            self.svc.get_gift_card(code="B")["balance_cents"], 10000)
        # Refunding the fee invoice restores A to exactly initial.
        self.svc.refund_invoice(result["fee_invoice_id"],
                                method="gift_card",
                                gift_card_code="A")
        self.assertEqual(
            self.svc.get_gift_card(code="A")["balance_cents"], 10000)

    def test_c2_couples_partner_allergen_refused(self):
        partner = self.client(allergies=["lavender"])
        addon = self.svc.add_addon("Lavender Oil", 1000,
                                   allergen_tags=["lavender"])
        with self.assertRaises(ConflictError):
            self.book(service=self.couples, room=self.couples_room,
                      therapist=self.adam,
                      therapist2_id=self.sara["id"],
                      partner_client_id=partner["id"],
                      addon_ids=[addon["id"]])
        self.assertEqual(self.svc.list_appointments(), [])


class RestoreValidationTests(SpaTestCase):
    def populated_backup(self):
        # Built on a throwaway service so subTests can each start
        # from the same populated state.
        svc = SpaService(":memory:", clock=lambda: NOW)
        try:
            room = svc.add_room("Lotus Room", "massage")
            therapist = svc.add_therapist(
                "Maya Levi", ["swedish"], availability=ALL_DAYS)
            service = svc.add_service(
                "Swedish Massage 60", 60, 28000, buffer_minutes=15,
                required_specialty="swedish", room_type="massage")
            plan = svc.add_package_plan("5-Pack", 5, 125000,
                                        valid_days=180)
            client = svc.add_client(
                "Client 1", consent_signed_on="2026-01-05",
                consent_expires_on="2028-12-31")
            package = svc.purchase_package(client["id"], plan["id"])
            svc.pay_invoice(package["invoice"]["id"])
            svc.book_appointment(client["id"], service["id"],
                                 room["id"], therapist["id"],
                                 "2026-02-03T10:00:00",
                                 use_credit=True)
            svc.issue_gift_card(10000, code="G1")
            return io_csv.backup_json(svc)
        finally:
            svc.close()

    def assert_tamper_rejected(self, mutate):
        backup = self.populated_backup()
        mutate(backup["tables"])
        fresh = SpaService(":memory:", clock=lambda: NOW)
        try:
            with self.assertRaises(ValidationError):
                io_csv.restore_json(fresh, backup)
            self.assertEqual(fresh.list_clients(), [])
        finally:
            fresh.close()

    def test_m1_tampered_backups_rejected(self):
        cases = {
            "payment over invoice total": lambda t: t["payments"][0]
                .update(amount_cents=999999),
            "credit grant inflated": lambda t: t["credit_ledger"]
                .append({**t["credit_ledger"][0], "id": 9999,
                         "delta": 1000000, "kind": "grant"}),
            "tax setting not a number": lambda t: [
                r.update(value="abc") for r in t["settings"]
                if r["key"] == "tax_rate_bps"],
            "unknown setting": lambda t: t["settings"].append(
                {"key": "evil", "value": "1"}),
            "consent_required out of range": lambda t: [
                r.update(value="999") for r in t["settings"]
                if r["key"] == "consent_required"],
            "bogus invoice status": lambda t: t["invoices"][0]
                .update(status="bogus"),
            "bogus package status": lambda t: t["client_packages"][0]
                .update(status="bogus"),
            "negative service price": lambda t: t["services"][0]
                .update(price_cents=-5000),
            "availability not json": lambda t: t["therapists"][0]
                .update(availability="not json"),
            "bogus health flag": lambda t: t["clients"][0]
                .update(health_flags='["bogus_flag"]'),
            "overlapping duplicate appointment": lambda t: t[
                "appointments"].append(
                    {**t["appointments"][0], "id": 9999,
                     "invoice_id": None}),
            "invoice lines do not sum to net": lambda t: t[
                "invoice_lines"][0].update(
                    qty=2, net_cents=2 * t["invoice_lines"][0]
                    ["unit_net_cents"]),
            "cancelled gift card with balance": lambda t: t[
                "gift_cards"][0].update(status="cancelled"),
            "payments on void invoice": lambda t: [
                i.update(status="void") for i in t["invoices"]
                if i["kind"] == "package"],
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                self.assert_tamper_rejected(mutate)

    def test_m1_non_object_row_is_validation_error(self):
        backup = self.populated_backup()
        backup["tables"]["clients"] = [["not", "an", "object"]]
        with self.assertRaises(ValidationError):
            io_csv.restore_json(self.svc, backup)

    def test_m1_v1_backup_still_restores(self):
        backup = self.populated_backup()
        backup["schema_version"] = 1
        for table, columns in (
                ("therapist_certs", ["cert_type"]),
                ("package_plans", ["intro_only"]),
                ("appointments", ["therapist_fee_cents",
                                  "therapist_share_bps",
                                  "therapist2_fee_cents",
                                  "therapist2_share_bps"]),
                ("waitlist", ["partner_client_id"])):
            for row in backup["tables"][table]:
                for column in columns:
                    row.pop(column, None)
        fresh = SpaService(":memory:", clock=lambda: NOW)
        try:
            result = io_csv.restore_json(fresh, backup)
            self.assertEqual(result["restored"]["clients"], 1)
        finally:
            fresh.close()


class GiftCardTrapTests(SpaTestCase):
    def test_m2_cancelled_gift_card_appointment_cancellable(self):
        appt = self.book(starts_at="2026-02-05T10:00:00")
        self.svc.issue_gift_card(30000, code="G1")
        self.svc.pay_invoice(appt["invoice"]["id"],
                             method="gift_card", gift_card_code="G1")
        self.svc.cancel_gift_card(code="G1")
        result = self.svc.cancel_appointment(appt["id"],
                                             reason="spa")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["refund_cents"], 28000)

    def test_m3_refund_to_expired_card_revives_and_is_visible(self):
        appt = self.book(starts_at="2026-02-05T10:00:00")
        self.svc.issue_gift_card(30000, code="G1",
                                 expires_on="2026-02-05")
        self.svc.pay_invoice(appt["invoice"]["id"],
                             method="gift_card", gift_card_code="G1")
        self.svc.cancel_appointment(
            appt["id"], reason="spa",
            now=datetime(2026, 2, 6, 9, 0))
        card = self.svc.get_gift_card(code="G1")
        self.assertEqual(card["status"], "active")
        self.assertEqual(card["balance_cents"], 30000)
        self.assertGreater(card["expires_on"], "2026-02-06")
        liability = self.reports.gift_card_liability(
            now=datetime(2026, 2, 6, 9, 0))
        self.assertEqual(liability["liability_cents"], 30000)

    def test_m3_legacy_expired_balance_in_liability_and_sweep(self):
        self.svc.issue_gift_card(10000, code="G1",
                                 expires_on="2026-02-05")
        with self.svc.store.transaction() as conn:
            conn.execute("UPDATE gift_cards SET status='expired' "
                         "WHERE code='G1'")
        liability = self.reports.gift_card_liability(
            now=datetime(2026, 2, 6, 9, 0))
        self.assertEqual(liability["liability_cents"], 10000)
        result = self.svc.sweep_expired(
            now=datetime(2026, 2, 6, 9, 0))
        self.assertEqual(result["gift_cents_expired"], 10000)
        self.assertEqual(
            self.svc.get_gift_card(code="G1")["balance_cents"], 0)


class SafetyRecheckTests(SpaTestCase):
    def test_m4_check_in_rechecks_health(self):
        client = self.client()
        appt = self.book(client=client, service=self.hammam,
                         room=self.hammam_room, therapist=self.adam,
                         starts_at="2026-02-02T10:00:00")
        self.svc.update_client(client["id"], pregnant=True,
                               health_flags=["hypertension"])
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"],
                              now=datetime(2026, 2, 2, 9, 30))

    def test_m4_check_in_rechecks_consent_and_therapist(self):
        client = self.client()
        appt = self.book(client=client,
                         starts_at="2026-02-02T10:00:00")
        self.svc.update_client(
            client["id"], consent_signed_on="2025-01-01",
            consent_expires_on="2026-02-01")
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"],
                              now=datetime(2026, 2, 2, 9, 30))
        self.svc.update_client(
            client["id"], consent_expires_on="2028-12-31")
        self.svc.update_therapist(self.maya["id"], status="left")
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"],
                              now=datetime(2026, 2, 2, 9, 30))

    def test_m4_complete_before_start_refused(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        self.svc.check_in(appt["id"],
                          now=datetime(2026, 2, 2, 9, 30))
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(
                appt["id"], now=datetime(2026, 2, 2, 9, 45))
        done = self.svc.complete_appointment(
            appt["id"], now=datetime(2026, 2, 2, 11, 0))
        self.assertEqual(done["status"], "completed")


class PackageTrapTests(SpaTestCase):
    def test_m5_cancel_package_blocked_while_credit_reserved(self):
        client = self.client()
        package = self.svc.purchase_package(client["id"],
                                            self.pack5["id"])
        self.book(client=client, use_credit=True)
        with self.assertRaises(ConflictError):
            self.svc.cancel_package(package["id"])

    def test_m5_credit_refund_to_expired_package_reactivates(self):
        client = self.client()
        plan = self.svc.add_package_plan("Week Pack", 3, 10000,
                                         valid_days=7)
        package = self.svc.purchase_package(client["id"], plan["id"])
        appt = self.book(client=client, use_credit=True,
                         starts_at="2026-02-03T10:00:00")
        self.svc.sweep_expired(now=NOW + timedelta(days=30))
        self.assertEqual(self.svc.get_package(package["id"])
                         ["status"], "expired")
        result = self.svc.cancel_appointment(
            appt["id"], reason="spa", now=NOW + timedelta(days=30))
        self.assertEqual(result["credits_refunded"], 1)
        refreshed = self.svc.get_package(package["id"])
        self.assertEqual(refreshed["status"], "active")
        self.assertEqual(refreshed["balance"], 1)
        balance = self.svc.client_credit_balance(
            client["id"], now=NOW + timedelta(days=30))
        self.assertEqual(balance["usable_credits"], 1)
        summary = self.reports.summary(now=NOW + timedelta(days=30))
        liability = self.reports.package_liability(
            now=NOW + timedelta(days=30))
        self.assertEqual(summary["package_credits_outstanding"],
                         liability["credits_outstanding"])

    def test_m6_buying_already_expired_package_refused(self):
        plan = self.svc.add_package_plan("Month Pack", 3, 50000,
                                         valid_days=30)
        before = len(self.svc.list_invoices())
        with self.assertRaises(ConflictError):
            self.svc.purchase_package(self.client()["id"], plan["id"],
                                      starts_on="2025-01-01",
                                      pay_method="cash")
        self.assertEqual(len(self.svc.list_invoices()), before)


class PayrollSnapshotTests(SpaTestCase):
    def test_m7_rate_change_does_not_rewrite_payroll(self):
        appt = self.book(service=self.couples, room=self.couples_room,
                         therapist=self.adam,
                         therapist2_id=self.sara["id"])
        start = datetime.fromisoformat(appt["starts_at"])
        self.svc.check_in(appt["id"],
                          now=start - timedelta(minutes=30))
        self.svc.complete_appointment(
            appt["id"], now=start + timedelta(minutes=70))
        before = self.reports.payroll(**FEB)["total_cents"]
        self.svc.update_therapist(self.adam["id"],
                                  per_treatment_fee_cents=99999,
                                  revenue_share_bps=10000)
        self.svc.update_therapist(self.sara["id"],
                                  per_treatment_fee_cents=99999,
                                  revenue_share_bps=10000)
        self.assertEqual(self.reports.payroll(**FEB)["total_cents"],
                         before)


class WaitlistPromotionTests(SpaTestCase):
    def test_m8_couples_promotion_tries_all_second_therapists(self):
        client = self.client()
        partner = self.client()
        self.svc.add_to_waitlist(
            client["id"], self.couples["id"],
            "2026-02-03T09:00:00", "2026-02-03T12:00:00",
            partner_client_id=partner["id"])
        # Adam is primary; Maya/Noa (tried first) lack the couples
        # specialty, Sara is eligible and must be reached.
        result = self.svc.promote_waitlist(
            "2026-02-03T10:00:00", self.adam["id"],
            self.couples_room["id"])
        self.assertIsNotNone(result)
        appt = self.svc.get_appointment(result["appointment_id"])
        self.assertEqual(appt["therapist2_id"], self.sara["id"])
        self.assertEqual(appt["partner_client_id"], partner["id"])


class CertificationTests(SpaTestCase):
    def test_m9_revoked_or_future_cert_does_not_qualify(self):
        for name, issued in (("NOT prenatal - revoked", "2020-01-01"),
                             ("Prenatal Massage Certification",
                              "2027-01-01")):
            therapist = self.svc.add_therapist(
                f"T {issued}", ["prenatal"], availability=ALL_DAYS)
            self.svc.add_certification(
                therapist["id"], name, issued_on=issued,
                expires_on="2028-01-01")
            with self.assertRaises(ConflictError):
                self.book(client=self.client(pregnant=True),
                          service=self.prenatal, therapist=therapist)

    def test_m9_exact_cert_type_qualifies(self):
        therapist = self.svc.add_therapist(
            "Uma", ["prenatal"], availability=ALL_DAYS)
        self.svc.add_certification(
            therapist["id"], "Advanced Diploma in Wellness",
            cert_type="prenatal", issued_on="2020-01-01",
            expires_on="2028-01-01")
        appt = self.book(client=self.client(pregnant=True),
                         service=self.prenatal, therapist=therapist)
        self.assertEqual(appt["status"], "booked")

    def test_m10_sauna_room_type_implies_heat(self):
        service = self.svc.add_service(
            "Sauna Session", 30, 10000, room_type="sauna",
            is_heat=False)
        self.assertTrue(service["is_heat"])
        with self.assertRaises(ConflictError):
            self.book(client=self.client(pregnant=True),
                      service=service, room=self.sauna_room,
                      therapist=self.adam)


class SettlementTaxTests(SpaTestCase):
    def test_m11_settlement_uses_original_tax_rate(self):
        self.svc.set_settings({"tax_rate_bps": 1700,
                               "late_cancel_fee_cents": 10000})
        service = self.svc.add_service(
            "Taxed Massage", 60, 10000, room_type="massage",
            required_specialty="swedish")
        appt = self.book(service=service,
                         starts_at="2026-02-02T12:00:00")
        self.svc.pay_invoice(appt["invoice"]["id"])  # 11700 gross
        self.svc.set_settings({"tax_rate_bps": 0})
        result = self.svc.cancel_appointment(appt["id"])  # late
        # Fee gross at the original 17%: 11700 retained, 0 refund.
        self.assertEqual(result["refund_cents"], 0)
        fee = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(fee["tax_rate_bps"], 1700)
        self.assertEqual(fee["total_cents"], 11700)
        self.assertEqual(fee["status"], "paid")

    def test_m11_written_off_invoice_not_resurrected(self):
        self.svc.set_settings({"late_cancel_fee_cents": 5000})
        appt = self.book(starts_at="2026-02-02T12:00:00")
        invoice_id = appt["invoice"]["id"]
        self.svc.pay_invoice(invoice_id, amount_cents=4000)
        self.svc.write_off_invoice(invoice_id)
        result = self.svc.cancel_appointment(appt["id"])  # late
        self.assertEqual(self.svc.get_invoice(invoice_id)["status"],
                         "written_off")
        fee = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(fee["paid_cents"], 4000)


class DashboardAndCliTests(SpaTestCase):
    def test_m12_dashboard_shows_future_not_stale_past(self):
        for day in range(3, 29):
            self.book(client=self.client(f"Past{day}"),
                      starts_at=f"2026-02-{day:02d}T10:00:00")
        self.book(client=self.client("FutureZed"),
                  starts_at="2026-06-01T10:00:00")
        page = render_dashboard(self.svc,
                                now=datetime(2026, 3, 1, 9, 0))
        self.assertIn("FutureZed", page)
        self.assertNotIn("Past3", page)

    def run_cli(self, *args, db=":memory:"):
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "launcher.py"),
             "--db", db, *args],
            capture_output=True, text=True, cwd=ROOT, timeout=60)

    def test_m13_cli_bad_now_is_clean_error(self):
        result = self.run_cli("--now", "bogus", "init")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("error", json.loads(result.stderr))

    def test_m13_cli_corrupt_db_is_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "corrupt.db")
            with open(db, "wb") as fh:
                fh.write(b"this is not sqlite at all" * 50)
            result = self.run_cli("init", db=db)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)

    def test_m13_cli_and_api_bad_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "spa.db")
            result = subprocess.run(
                [sys.executable, os.path.join(ROOT, "launcher.py"),
                 "--db", db, "--now", "2026-02-02T09:00:00",
                 "create-invoice", "--lines", "123"],
                capture_output=True, text=True, cwd=ROOT, timeout=60)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)
        for bad in (123, {"description": "x"}, "lines", [123],
                    [("x", 1)]):
            with self.assertRaises(ValidationError):
                self.svc.create_invoice(None, bad)


class MinorTests(SpaTestCase):
    def test_exact_midnight_end_allowed(self):
        therapist = self.svc.add_therapist(
            "Night Owl", ["swedish"],
            availability={"monday": [["08:00", "24:00"]]})
        service = self.svc.add_service(
            "Late Massage", 60, 10000, room_type="massage",
            required_specialty="swedish")
        appt = self.book(service=service, therapist=therapist,
                         starts_at="2026-02-02T23:00:00",
                         now=datetime(2026, 2, 2, 9, 0))
        self.assertEqual(appt["ends_at"], "2026-02-03T00:00:00")

    def test_refund_method_must_match_payment_method(self):
        invoice = self.svc.create_invoice(None, [("X", 1, 10000)])
        self.svc.pay_invoice(invoice["id"], method="card")
        with self.assertRaises(ConflictError):
            self.svc.refund_invoice(invoice["id"], method="cash")
        refund = self.svc.refund_invoice(invoice["id"],
                                         method="card")
        self.assertEqual(refund["amount_cents"], 10000)

    def test_revenue_excludes_written_off_and_shows_refunds(self):
        invoice = self.svc.create_invoice(None, [("X", 1, 10000)])
        self.svc.pay_invoice(invoice["id"])
        self.svc.refund_invoice(invoice["id"])
        other = self.svc.create_invoice(None, [("Y", 1, 7000)])
        self.svc.write_off_invoice(other["id"])
        revenue = self.reports.revenue(**FEB)
        self.assertEqual(revenue["net_cents"], 10000)
        self.assertEqual(revenue["net_after_refunds_cents"], 0)
        self.assertEqual(revenue["gross_after_refunds_cents"], 0)
        self.assertEqual(revenue["written_off_gross_cents"], 7000)

    def test_couples_payroll_odd_cent_to_therapist1(self):
        service = self.svc.add_service(
            "Odd Couples", 60, 10001, room_type="couples",
            required_specialty="couples", is_couples=True)
        for therapist in (self.adam, self.sara):
            self.svc.update_therapist(
                therapist["id"], per_treatment_fee_cents=0,
                revenue_share_bps=10000)
        appt = self.book(service=service, room=self.couples_room,
                         therapist=self.adam,
                         therapist2_id=self.sara["id"])
        start = datetime.fromisoformat(appt["starts_at"])
        self.svc.check_in(appt["id"],
                          now=start - timedelta(minutes=30))
        self.svc.complete_appointment(
            appt["id"], now=start + timedelta(minutes=70))
        payroll = self.reports.payroll(**FEB)
        by_name = {e["name"]: e for e in payroll["therapists"]}
        self.assertEqual(by_name["Adam Rosen"]["share_cents"], 5001)
        self.assertEqual(by_name["Sara Azulay"]["share_cents"], 5000)
        self.assertEqual(payroll["total_cents"], 10001)

    def test_csv_quote_prefixed_name_round_trips(self):
        self.client("'=2+2")
        with tempfile.TemporaryDirectory() as tmp:
            io_csv.export_csv(self.svc, tmp)
            fresh = SpaService(":memory:", clock=lambda: NOW)
            try:
                io_csv.import_csv(fresh, tmp)
                self.assertEqual(fresh.list_clients()[0]["name"],
                                 "'=2+2")
            finally:
                fresh.close()
        for raw in ("'=2+2", "  =2+2", "=2+2"):
            self.assertEqual(
                io_csv.deneutralize_cell(io_csv.neutralize_cell(raw)),
                raw)

    def test_seed_demo_idempotent_next_day(self):
        with open(os.path.join(ROOT, "examples", "demo-data.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh)
        fresh = SpaService(":memory:", clock=lambda: NOW)
        try:
            fresh.seed_demo(copy.deepcopy(data), now=NOW)
            again = fresh.seed_demo(copy.deepcopy(data),
                                    now=NOW + timedelta(days=1))
            self.assertTrue(all(v == 0
                                for v in again["created"].values()))
            self.assertEqual(len(fresh.list_appointments()), 4)
        finally:
            fresh.close()

    def test_intro_pack_one_per_client(self):
        plan = self.svc.add_package_plan(
            "Intro Only", 3, 10000, intro_only=True)
        client = self.client()
        self.svc.purchase_package(client["id"], plan["id"])
        with self.assertRaises(ConflictError):
            self.svc.purchase_package(client["id"], plan["id"])

    def test_waitlist_hopeless_entries_refused(self):
        for kwargs in ({"status": "left"}, {"status": "paused"},
                       {"consent_signed_on": "2025-01-01",
                        "consent_expires_on": "2026-01-01"}):
            client = self.client(**kwargs)
            with self.assertRaises(ConflictError):
                self.svc.add_to_waitlist(
                    client["id"], self.swedish["id"],
                    "2026-02-03T09:00:00", "2026-02-03T12:00:00")

    def test_check_in_during_cleanup_buffer_refused(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"],
                              now=datetime(2026, 2, 2, 11, 5))

    def test_freeze_counts_elapsed_days_not_calendar_dates(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.pack5["id"])
        self.svc.freeze_package(
            package["id"], now=datetime(2026, 2, 2, 23, 0))
        unfrozen = self.svc.unfreeze_package(
            package["id"], now=datetime(2026, 2, 3, 1, 0))
        self.assertEqual(unfrozen["frozen_days_used"], 0)
        self.assertEqual(unfrozen["expires_on"],
                         package["expires_on"])

    def test_web_head_options_and_notes_hidden(self):
        self.book(notes="private health note")
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            for method in ("HEAD", "OPTIONS"):
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/", method=method)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(request, timeout=10)
                self.assertEqual(ctx.exception.code, 405)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/appointments",
                    timeout=10) as response:
                body = response.read().decode("utf-8")
            self.assertNotIn("private health note", body)
            self.assertNotIn('"notes"', body)
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_parity_commands_exist(self):
        from spadesk.cli import build_parser
        parser = build_parser()
        for argv in (["update-product", "1", "--price-cents", "5"],
                     ["addon-active", "1", "false"],
                     ["package-plan-active", "1", "false"],
                     ["update-client", "1", "--name", "X",
                      "--notes", "n"],
                     ["waitlist-add", "1", "1",
                      "2026-02-03T09:00:00", "2026-02-03T12:00:00",
                      "--partner-client-id", "2"]):
            args = parser.parse_args(argv)
            self.assertEqual(args.command, argv[0])

    def test_build_exe_bundles_demo_data(self):
        with open(os.path.join(ROOT, "build-exe.bat"),
                  encoding="utf-8") as fh:
            self.assertIn("--add-data", fh.read())
        from spadesk import cli
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "examples"))
            demo = os.path.join(tmp, "examples", "demo-data.json")
            with open(demo, "w", encoding="utf-8") as fh:
                fh.write("{}")
            old = getattr(sys, "_MEIPASS", None)
            sys._MEIPASS = tmp
            try:
                self.assertEqual(cli._demo_path(None), demo)
            finally:
                if old is None:
                    del sys._MEIPASS
                else:
                    sys._MEIPASS = old


if __name__ == "__main__":
    unittest.main()
