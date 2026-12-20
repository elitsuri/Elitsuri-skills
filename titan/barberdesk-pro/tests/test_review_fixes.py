"""Regression tests for the independent adversarial review
(docs/REVIEW.md): every Critical/Major finding and the feasible
Minor findings, reproduced as the reviewer probed them."""
import copy
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from http.server import ThreadingHTTPServer

from helpers import NOW, BarberTestCase

from barberdesk import io_csv
from barberdesk.cli import main, seed_demo
from barberdesk.domain import percent_of
from barberdesk.errors import BarberError, ConflictError, ValidationError
from barberdesk.web import make_handler


class ReviewCase(BarberTestCase):
    def pack(self, credits=10, price=27000, valid_days=365, **kw):
        return self.svc.add_membership_plan(
            kw.pop("name", "10-Cut Pack"), plan_type="pack",
            price_cents=price, credits=credits, valid_days=valid_days,
            **kw)

    def sell_pack(self, client=None, **kw):
        plan = self.pack(**kw)
        return self.svc.sell_membership((client or self.client)["id"],
                                        plan["id"])

    def credits(self, membership_id):
        return self.svc.get_membership(membership_id)["credits_remaining"]

    def start(self, appt):
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        self.svc.start_service(appt["id"])
        return appt


class TestC1MembershipDoubleSpend(ReviewCase):
    def test_redeem_then_complete_burns_one_credit(self):
        membership = self.sell_pack()
        appt = self.book()
        self.svc.redeem_membership(membership["id"], appt["id"])
        self.assertEqual(self.credits(membership["id"]), 9)
        result = self.complete(appt)
        self.assertEqual(self.credits(membership["id"]), 9)
        self.assertEqual(result["invoice"]["total_cents"], 0)

    def test_redeem_twice_rejected(self):
        membership = self.sell_pack()
        appt = self.book()
        self.svc.redeem_membership(membership["id"], appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])
        self.assertEqual(self.credits(membership["id"]), 9)

    def test_complete_with_membership_burns_one_credit(self):
        membership = self.sell_pack()
        result = self.complete(membership_id=membership["id"])
        self.assertEqual(self.credits(membership["id"]), 9)
        self.assertEqual(result["invoice"]["total_cents"], 0)

    def test_complete_with_different_membership_rejected(self):
        first = self.sell_pack()
        second = self.sell_pack(name="Other Pack")
        appt = self.book()
        self.svc.redeem_membership(first["id"], appt["id"])
        self.start(appt)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt["id"],
                                          membership_id=second["id"])
        self.assertEqual(self.credits(first["id"]), 9)
        self.assertEqual(self.credits(second["id"]), 10)


class TestC2PayrollMembershipAddon(ReviewCase):
    def test_commission_never_exceeds_collected(self):
        # Reviewer probe: fade 3500 covered by membership + beard
        # add-on 1800; collected 1800; commission at 45% on 1800 only.
        membership = self.sell_pack()
        appt = self.book()
        self.svc.add_addon(appt["id"], self.beard["id"])
        result = self.complete(appt, membership_id=membership["id"])
        self.assertEqual(result["invoice"]["total_cents"], 1800)
        payroll = self.svc.payroll(self.marcus["id"], "2026-02-01",
                                   "2026-02-28")
        self.assertEqual(payroll["collected_cents"], 1800)
        self.assertEqual(payroll["commissionable_cents"], 1800)
        self.assertEqual(payroll["commission_cents"], 810)

    def test_membership_only_earns_no_commission(self):
        membership = self.sell_pack()
        self.complete(membership_id=membership["id"])
        payroll = self.svc.payroll(self.marcus["id"], "2026-02-01",
                                   "2026-02-28")
        self.assertEqual(payroll["commissionable_cents"], 0)
        self.assertEqual(payroll["commission_cents"], 0)


class TestM1DepositGate(ReviewCase):
    def test_complete_from_checked_in_rejected(self):
        appt = self.book()
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt["id"])

    def test_unpaid_deposit_cannot_complete(self):
        client = self.make_client(
            "Color Client", consent_signed_on="2026-01-15")
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        appt = self.book(client=client, barber=self.sam,
                         service=self.color)
        self.assertEqual(appt["deposit_required_cents"], 2700)
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_service(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt["id"])


class TestM2MembershipRestoreAndExpiry(ReviewCase):
    def test_cancel_restores_credit(self):
        membership = self.sell_pack()
        appt = self.book(starts="2026-02-10T10:00:00+00:00")
        self.svc.redeem_membership(membership["id"], appt["id"])
        self.assertEqual(self.credits(membership["id"]), 9)
        self.svc.cancel_appointment(appt["id"])
        self.assertEqual(self.credits(membership["id"]), 10)
        kinds = [r["kind"] for r in self.svc.store.all(
            "membership_ledger", "appointment_id=?", (appt["id"],))]
        self.assertEqual(kinds, ["redeem", "restore"])

    def test_no_show_restores_credit(self):
        membership = self.sell_pack()
        appt = self.book()
        self.svc.redeem_membership(membership["id"], appt["id"])
        self.svc.mark_no_show(appt["id"])
        self.assertEqual(self.credits(membership["id"]), 10)

    def test_monthly_fair_use_restored_on_cancel(self):
        plan = self.svc.add_membership_plan(
            "Monthly", plan_type="monthly", price_cents=5900,
            fair_use_cap=4)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book(starts="2026-02-10T10:00:00+00:00")
        self.svc.redeem_membership(membership["id"], appt["id"])
        self.assertEqual(
            self.svc.get_membership(membership["id"])["used_in_period"], 1)
        self.svc.cancel_appointment(appt["id"])
        self.assertEqual(
            self.svc.get_membership(membership["id"])["used_in_period"], 0)

    def test_redeem_for_date_after_expiry_rejected_up_front(self):
        plan = self.pack(valid_days=5)  # starts Feb 2, expires Feb 7
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book(starts="2026-02-20T10:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])
        self.assertEqual(self.credits(membership["id"]), 10)

    def test_completion_after_expiry_when_credit_already_taken(self):
        plan = self.pack(valid_days=5)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book(starts="2026-02-05T10:00:00+00:00")
        self.svc.redeem_membership(membership["id"], appt["id"])
        self._now = NOW + timedelta(days=7)  # Feb 9, membership expired
        self.svc.log_sanitation(self.chair["id"])
        self.svc.check_in(appt["id"])
        self.svc.start_service(appt["id"])
        result = self.svc.complete_appointment(appt["id"])
        self.assertEqual(result["invoice"]["total_cents"], 0)
        self.assertEqual(self.credits(membership["id"]), 9)


class TestM3VoidUnwinds(ReviewCase):
    def test_void_membership_sale_cancels_membership(self):
        membership = self.sell_pack()
        invoice_id = membership["invoice"]["id"]
        self.svc.void_invoice(invoice_id, refund_payments=True)
        state = self.svc.get_membership(membership["id"])
        self.assertEqual(state["status"], "cancelled")
        self.assertEqual(state["credits_remaining"], 0)
        appt = self.book()
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], appt["id"])

    def test_void_service_invoice_restores_credit(self):
        membership = self.sell_pack()
        appt = self.book()
        self.svc.add_addon(appt["id"], self.beard["id"])
        result = self.complete(appt, membership_id=membership["id"])
        self.assertEqual(self.credits(membership["id"]), 9)
        self.svc.void_invoice(result["invoice"]["id"],
                              refund_payments=True)
        self.assertEqual(self.credits(membership["id"]), 10)


class TestM4TipFunding(ReviewCase):
    def test_gift_card_tip_debited_from_card(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        result = self.complete(pay=False)
        self.svc.record_payment(result["invoice"]["id"], 3500,
                                method="gift_card", gift_card_code="GIFT-1",
                                tip_cents=1000)
        self.assertEqual(
            self.svc.gift_card_by_code("GIFT-1")["balance_cents"], 500)
        payroll = self.svc.payroll(self.marcus["id"], "2026-02-01",
                                   "2026-02-28")
        self.assertEqual(payroll["tips_cents"], 1000)

    def test_gift_card_tip_beyond_balance_rejected(self):
        self.svc.create_gift_card("GIFT-1", 3500)
        result = self.complete(pay=False)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(
                result["invoice"]["id"], 3500, method="gift_card",
                gift_card_code="GIFT-1", tip_cents=1000)

    def test_client_credit_tip_debited_from_credit(self):
        self.svc.add_client_credit(self.client["id"], 4500)
        result = self.complete(pay=False)
        self.svc.record_payment(result["invoice"]["id"], 3500,
                                method="client_credit", tip_cents=1000)
        self.assertEqual(self.svc.client_balance_cents(self.client["id"]),
                         0)


class TestM5RefundRestoration(ReviewCase):
    def test_deposit_refund_goes_to_client_credit(self):
        client = self.make_client("Color Client")
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        appt = self.book(client=client, barber=self.sam,
                         service=self.color)
        self.svc.pay_deposit(appt["id"], 2700)
        result = self.complete(appt, pay=False)
        invoice = result["invoice"]
        deposit_payment = [p for p in invoice["payments"]
                           if p["method"] == "deposit"][0]
        self.svc.refund_payment(deposit_payment["id"], 2700)
        self.assertEqual(self.svc.client_balance_cents(client["id"]),
                         2700)
        self.assertEqual(self.svc.deposit_balance_cents(appt["id"]), 0)
        # The credit is spendable on the reopened balance.
        balance = self.svc.invoice_with_balance(invoice["id"])
        self.svc.record_payment(invoice["id"], 2700,
                                method="client_credit")
        self.assertEqual(self.svc.client_balance_cents(client["id"]), 0)
        self.assertEqual(balance["balance_cents"], 9000)

    def test_expired_gift_card_refund_goes_to_client_credit(self):
        self.svc.create_gift_card("GIFT-1", 5000,
                                  expires_on="2026-02-10")
        result = self.complete(pay=False)
        payment = self.svc.record_payment(
            result["invoice"]["id"], 3500, method="gift_card",
            gift_card_code="GIFT-1")
        self._now = NOW + timedelta(days=30)
        self.svc.refund_payment(payment["id"], 3500)
        self.assertEqual(self.svc.client_balance_cents(self.client["id"]),
                         3500)


class TestM6CheckInRevalidation(ReviewCase):
    def test_late_check_in_with_stale_sanitation_blocked(self):
        appt = self.book()  # Feb 3 10:00, sanitation logged Feb 2 09:00
        self._now = NOW + timedelta(days=3)  # Feb 5
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"])

    def test_early_check_in_with_fresh_sanitation_allowed(self):
        appt = self.book(starts="2026-02-04T10:00:00+00:00")
        # Sanitation is fresh now (Feb 2) though it would be >24h old
        # by the appointment time; check-in judges freshness now.
        self.assertEqual(self.svc.check_in(appt["id"])["status"],
                         "checked_in")

    def test_barber_deactivated_after_booking_blocks_check_in(self):
        appt = self.book()
        self.svc.update_barber(self.marcus["id"], active=False)
        self.advance_to(appt)
        with self.assertRaises(ValidationError):
            self.svc.check_in(appt["id"])

    def test_license_lapsed_after_booking_blocks_check_in(self):
        appt = self.book()
        self.svc.update_barber(self.marcus["id"],
                               license_expires_on="2026-02-02")
        self.advance_to(appt)
        with self.assertRaises(ValidationError):
            self.svc.check_in(appt["id"])

    def test_client_deactivated_after_booking_blocks_check_in(self):
        appt = self.book()
        self.svc.update_client(self.client["id"], active=False)
        self.advance_to(appt)
        with self.assertRaises(ValidationError):
            self.svc.check_in(appt["id"])

    def test_service_made_chemical_after_booking_blocks_check_in(self):
        appt = self.book(service=self.cut)
        self.svc.update_service(self.cut["id"], chemical=True,
                                chemical_type="ppd-dye")
        self.advance_to(appt)
        with self.assertRaises(ValidationError):
            self.svc.check_in(appt["id"])


class TestM7ChemicalGates(ReviewCase):
    def _color_client(self, **kw):
        client = self.make_client("Color Client", **kw)
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        return client

    def test_minor_without_dob_blocked_from_chemical(self):
        client = self._color_client(
            date_of_birth="", is_minor=True, guardian_name="Pat",
            guardian_phone="555-0105")
        with self.assertRaises(ValidationError):
            self.book(client=client, barber=self.sam, service=self.color)

    def test_future_consent_rejected_on_add(self):
        with self.assertRaises(ValidationError):
            self.make_client("Future", consent_signed_on="2027-01-01")

    def test_consent_valid_requires_signed_not_in_future(self):
        client = self.make_client("Tampered")
        self.svc.store.update("clients", client["id"], {
            "consent_signed_on": "2027-01-01",
            "consent_expires_on": "2028-01-01"})
        row = self.svc.store.get("clients", client["id"])
        self.assertFalse(self.svc.consent_valid(row))

    def test_allergy_token_blocks(self):
        client = self._color_client(allergies="PPD allergy")
        with self.assertRaises(ValidationError):
            self.book(client=client, barber=self.sam, service=self.color)

    def test_update_category_to_color_forces_chemical(self):
        updated = self.svc.update_service(self.cut["id"], category="color")
        self.assertEqual(updated["chemical"], 1)

    def test_update_chemical_off_on_color_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_service(self.color["id"], chemical=False)


class TestM8AddonGates(ReviewCase):
    def test_addon_raises_flagged_prepay_deposit(self):
        client = self.make_client("Flagged")
        self.svc.store.update("clients", client["id"],
                              {"no_show_count": 3})
        appt = self.book(client=client)
        self.assertEqual(appt["deposit_required_cents"], 3500)
        self.svc.pay_deposit(appt["id"], 3500)
        self.svc.add_addon(appt["id"], self.beard["id"])
        appt = self.svc.store.get("appointments", appt["id"])
        self.assertEqual(appt["deposit_required_cents"], 5300)
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_service(appt["id"])

    def test_addon_with_inactive_barber_rejected(self):
        appt = self.book()
        self.svc.update_barber(self.marcus["id"], active=False)
        with self.assertRaises(ValidationError):
            self.svc.add_addon(appt["id"], self.beard["id"])

    def test_addon_with_stale_sanitation_rejected(self):
        appt = self.book(starts="2026-02-10T10:00:00+00:00")
        self._now = NOW + timedelta(days=2)
        with self.assertRaises(ConflictError):
            self.svc.add_addon(appt["id"], self.beard["id"])


class TestM9PriceSnapshot(ReviewCase):
    def test_catalog_price_change_does_not_reprice_booking(self):
        appt = self.book()
        self.svc.update_service(self.fade["id"], price_cents=9900)
        self.assertEqual(self.svc.appointment_total_cents(appt["id"]),
                         3500)
        result = self.complete(appt)
        self.assertEqual(result["invoice"]["total_cents"], 3500)

    def test_late_cancel_fee_uses_snapshot(self):
        appt = self.book()
        self.svc.update_service(self.fade["id"], price_cents=9900)
        self._now = NOW + timedelta(hours=2)  # inside 24h window
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["fee_cents"], 1750)


class TestM10BackupValidation(ReviewCase):
    def setUp(self):
        super().setUp()
        self.complete()
        self.svc.create_gift_card("GIFT-1", 5000)
        spouse = self.make_client("Partner")
        plan = self.svc.add_membership_plan(
            "Family Pack", plan_type="family", price_cents=32000,
            credits=12)
        self.svc.sell_membership(self.client["id"], plan["id"],
                                 family_client_ids=[spouse["id"]])
        self.backup = io_csv.backup_data(self.svc)

    def assert_rejected(self, mutate):
        payload = copy.deepcopy(self.backup)
        mutate(payload["tables"])
        before = len(self.svc.list_clients())
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, payload)
        self.assertEqual(len(self.svc.list_clients()), before)

    def test_restore_with_preferred_barber(self):
        # clients.preferred_barber_id references barbers while
        # appointments reference clients: restore must not fail on
        # delete/insert ordering for its own backup.
        self.svc.update_client(
            self.client["id"], preferred_barber_id=self.marcus["id"])
        payload = io_csv.backup_data(self.svc)
        result = io_csv.restore_backup(self.svc, payload)
        self.assertGreater(result["restored_rows"], 0)
        row = self.svc.store.get("clients", self.client["id"])
        self.assertEqual(row["preferred_barber_id"], self.marcus["id"])

    def test_valid_backup_restores(self):
        result = io_csv.restore_backup(self.svc,
                                       copy.deepcopy(self.backup))
        self.assertGreater(result["restored_rows"], 0)

    def test_corrupt_values_rejected(self):
        cases = {
            "gift balance negative":
                lambda t: t["gift_cards"][0].update(balance_cents=-9999),
            "gift balance above initial":
                lambda t: t["gift_cards"][0].update(balance_cents=99999),
            "stock negative":
                lambda t: t["products"][0].update(stock_qty=-50),
            "negative price":
                lambda t: t["services"][0].update(price_cents=-1),
            "appointment starts_at garbage":
                lambda t: t["appointments"][0].update(
                    starts_at="not-a-date"),
            "working_hours broken":
                lambda t: t["barbers"][0].update(working_hours="{broken"),
            "commission_bps huge":
                lambda t: t["barbers"][0].update(commission_bps=999999),
            "license garbage":
                lambda t: t["barbers"][0].update(
                    license_expires_on="garbage"),
            "category bogus":
                lambda t: t["services"][0].update(category="bogus"),
            "duration negative":
                lambda t: t["services"][0].update(duration_minutes=-30),
            "chemical 999":
                lambda t: t["services"][0].update(chemical=999),
            "family ids garbage":
                lambda t: t["memberships"][0].update(
                    family_client_ids="abc,def"),
            "family ids duplicate":
                lambda t: t["memberships"][0].update(
                    family_client_ids="2,2"),
            "refunded exceeds amount":
                lambda t: t["payments"][0].update(
                    refunded_cents=t["payments"][0]["amount_cents"] + 1),
            "invoice total mismatch":
                lambda t: t["invoices"][0].update(total_cents=1),
            "duplicate gift code":
                lambda t: t["gift_cards"].append(
                    dict(t["gift_cards"][0], id=99)),
            "payment method bogus":
                lambda t: t["payments"][0].update(method="bogus"),
            "color not chemical":
                lambda t: [r.update(chemical=0) for r in t["services"]
                           if r["category"] == "color"],
            "credits ledger mismatch":
                lambda t: t["memberships"][0].update(
                    credits_remaining=999),
            "null in required int":
                lambda t: t["products"][0].update(stock_qty=None),
            "minor without guardian":
                lambda t: t["clients"][0].update(is_minor=1),
            "specialty bogus":
                lambda t: t["barbers"][0].update(specialties="bogus"),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                self.assert_rejected(mutate)


class TestM11WebHardening(ReviewCase):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.svc))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read().decode("utf-8", "replace")
        conn.close()
        return response.status, dict(response.getheaders()), data

    def test_evil_host_rejected(self):
        status, _h, _b = self.request(
            "GET", "/clients", headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)

    def test_localhost_host_ok_and_security_headers(self):
        status, headers, _b = self.request(
            "GET", "/clients", headers={"Host": f"localhost:{self.port}"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertIn("Content-Security-Policy", headers)

    def test_evil_origin_post_rejected(self):
        status, _h, _b = self.request(
            "POST", "/clients", body="name=X",
            headers={"Host": "127.0.0.1",
                     "Origin": "http://evil.example.com",
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 403)
        self.assertEqual(len(self.svc.list_clients()), 1)

    def test_malformed_content_length_is_400(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=5)
        conn.putrequest("POST", "/clients", skip_host=True)
        conn.putheader("Host", "127.0.0.1")
        conn.putheader("Content-Length", "abc")
        conn.endheaders()
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 400)

    def test_invalid_utf8_body_is_400(self):
        status, _h, _b = self.request(
            "POST", "/clients", body=b"\xff\xfe",
            headers={"Host": "127.0.0.1",
                     "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 400)


class TestM12WalkinLifecycle(ReviewCase):
    def test_finish_walkin_completes_appointment_and_frees_chair(self):
        walkin = self.svc.add_walkin(self.fade["id"],
                                     client_name="Walk-in Walt",
                                     barber_id=self.marcus["id"])
        seated = self.svc.seat_walkin(walkin["id"], self.marcus["id"],
                                      chair_id=self.chair["id"])
        appt_id = seated["appointment"]["id"]
        finished = self.svc.finish_walkin(walkin["id"])
        self.assertEqual(finished["status"], "done")
        self.assertEqual(finished["appointment"]["status"], "completed")
        self.assertEqual(finished["invoice"]["total_cents"], 3500)
        # Barber and chair are free at that time again.
        rebooked = self.book(starts="2026-02-02T09:00:00+00:00")
        self.assertNotEqual(rebooked["id"], appt_id)

    def test_completing_appointment_closes_walkin(self):
        walkin = self.svc.add_walkin(self.fade["id"],
                                     client_name="Walk-in Walt",
                                     barber_id=self.marcus["id"])
        seated = self.svc.seat_walkin(walkin["id"], self.marcus["id"],
                                      chair_id=self.chair["id"])
        appt_id = seated["appointment"]["id"]
        self.svc.start_service(appt_id)
        self.svc.complete_appointment(appt_id)
        row = self.svc.store.get("walkins", walkin["id"])
        self.assertEqual(row["status"], "done")


class TestM13PayrollRefundPeriod(ReviewCase):
    def test_refund_claws_back_in_refund_period(self):
        result = self.complete(tip_cents=500)
        payment = result["invoice"]["payments"][0]
        feb = self.svc.payroll(self.marcus["id"], "2026-02-01",
                               "2026-02-28")
        self.assertEqual(feb["commission_cents"], 1575)
        self.assertEqual(feb["tips_cents"], 500)
        self._now = NOW + timedelta(days=31)  # Mar 5
        self.svc.refund_payment(payment["id"], 3500, tip_cents=500)
        feb_after = self.svc.payroll(self.marcus["id"], "2026-02-01",
                                     "2026-02-28")
        self.assertEqual(feb_after["commission_cents"], 1575)
        self.assertEqual(feb_after["tips_cents"], 500)
        march = self.svc.payroll(self.marcus["id"], "2026-03-01",
                                 "2026-03-31")
        self.assertEqual(march["commission_cents"], -1575)
        self.assertEqual(march["tips_cents"], -500)
        self.assertEqual(march["refunded_cents"], 3500)

    def test_revenue_report_refund_in_refund_period(self):
        result = self.complete()
        payment = result["invoice"]["payments"][0]
        self._now = NOW + timedelta(days=31)
        self.svc.refund_payment(payment["id"], 3500)
        feb = self.reports.revenue_summary("2026-02-01", "2026-02-28")
        march = self.reports.revenue_summary("2026-03-01", "2026-03-31")
        self.assertEqual(feb["collected_cents"], 3500)
        self.assertEqual(march["collected_cents"], -3500)


class TestM14CsvRoundTrip(ReviewCase):
    def test_appointments_export_reimports_as_noop(self):
        self.book()
        text = io_csv.export_csv(self.svc, "appointments")
        result = io_csv.import_csv(self.svc, "appointments", text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(self.svc.list_appointments()), 1)

    def test_clients_reimport_does_not_duplicate_or_drop_fields(self):
        self.svc.store.update("clients", self.client["id"],
                              {"no_show_count": 2})
        text = io_csv.export_csv(self.svc, "clients")
        result = io_csv.import_csv(self.svc, "clients", text)
        self.assertEqual(result["errors"], [])
        clients = self.svc.list_clients()
        self.assertEqual(len(clients), 1)
        self.assertEqual(clients[0]["no_show_count"], 2)
        self.assertEqual(clients[0]["consent_expires_on"], "2027-01-15")
        self.assertEqual(clients[0]["active"], 1)

    def test_bom_header_accepted(self):
        text = "\ufeffname,email\nBom Client,bom@example.com\n"
        result = io_csv.import_csv(self.svc, "clients", text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["imported"], 1)

    def test_services_and_inventory_reimport_noop(self):
        for table in ("services", "inventory", "barbers"):
            text = io_csv.export_csv(self.svc, table)
            result = io_csv.import_csv(self.svc, table, text)
            self.assertEqual(result["errors"], [], table)
        self.assertEqual(len(self.svc.list_services()), 6)
        pomade = [p for p in self.svc.list_products()
                  if p["sku"] == "POM-MATTE"][0]
        self.assertEqual(pomade["stock_qty"], 10)


class TestM15FlagAfterBooking(ReviewCase):
    def test_flag_acquired_after_booking_blocks_start_until_prepaid(self):
        appt = self.book()
        self.assertEqual(appt["deposit_required_cents"], 0)
        self.svc.store.update("clients", self.client["id"],
                              {"no_show_count": 3})
        self.advance_to(appt)
        checked = self.svc.check_in(appt["id"])
        self.assertEqual(checked["deposit_required_cents"], 3500)
        with self.assertRaises(ConflictError):
            self.svc.start_service(appt["id"])
        self.svc.pay_deposit(appt["id"], 3500)
        self.assertEqual(self.svc.start_service(appt["id"])["status"],
                         "in_service")


class TestMinors(ReviewCase):
    def test_public_membership_credit_line_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [
                {"kind": "service", "description": "Cut", "qty": 1,
                 "unit_cents": 10000},
                {"kind": "membership_credit", "description": "x",
                 "qty": 1, "unit_cents": -9000}])

    def test_future_start_membership_not_redeemable_before_start(self):
        plan = self.pack()
        membership = self.svc.sell_membership(
            self.client["id"], plan["id"], starts_on="2026-03-01")
        early = self.book()
        with self.assertRaises(ConflictError):
            self.svc.redeem_membership(membership["id"], early["id"])
        later = self.book(starts="2026-03-05T10:00:00+00:00")
        self.svc.redeem_membership(membership["id"], later["id"])
        self.assertEqual(self.credits(membership["id"]), 9)

    def test_sell_to_inactive_client_rejected(self):
        self.svc.update_client(self.client["id"], active=False)
        plan = self.pack()
        with self.assertRaises(ValidationError):
            self.svc.sell_membership(self.client["id"], plan["id"])

    def test_top_up_cancelled_membership_rejected(self):
        membership = self.sell_pack()
        self.svc.cancel_membership(membership["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_membership_credits(membership["id"], 5)

    def test_family_ids_deduplicated(self):
        spouse = self.make_client("Partner")
        plan = self.svc.add_membership_plan(
            "Family Pack", plan_type="family", price_cents=32000,
            credits=12)
        membership = self.svc.sell_membership(
            self.client["id"], plan["id"],
            family_client_ids=[spouse["id"], spouse["id"]])
        self.assertEqual(membership["family_client_ids"],
                         str(spouse["id"]))

    def test_freeze_pauses_fair_use_period(self):
        plan = self.svc.add_membership_plan(
            "Monthly", plan_type="monthly", price_cents=5900,
            fair_use_cap=4)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"])
        appt = self.book()
        self.svc.redeem_membership(membership["id"], appt["id"])
        self.svc.freeze_membership(membership["id"])
        self._now = NOW + timedelta(days=46)
        unfrozen = self.svc.unfreeze_membership(membership["id"])
        self.assertEqual(unfrozen["used_in_period"], 1)
        self.assertEqual(unfrozen["period_starts_on"], "2026-03-20")

    def test_valid_days_inclusive_expiry(self):
        plan = self.pack(valid_days=10)
        membership = self.svc.sell_membership(self.client["id"],
                                              plan["id"],
                                              starts_on="2026-02-02")
        self.assertEqual(membership["expires_on"], "2026-02-12")

    def test_cancel_exactly_at_window_boundary_no_fee(self):
        appt = self.book()  # Feb 3 10:00; now Feb 2 09:00 is 25h ahead
        self._now = NOW + timedelta(hours=1)  # exactly 24h ahead
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["fee_cents"], 0)
        self.assertFalse(result["late"])

    def test_fee_invoice_adds_vat_documented(self):
        # Fees are quoted ex-VAT; VAT is added on the fee invoice and
        # deposit forfeiture settles against the invoice total.
        self.svc.set_setting("vat_bps", 2000)
        client = self.make_client("Color Client")
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        appt = self.book(client=client, barber=self.sam,
                         service=self.color)
        self.svc.pay_deposit(appt["id"], 2700)
        self._now = NOW + timedelta(hours=2)
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["fee_cents"], 4500)
        self.assertEqual(result["fee_invoice"]["total_cents"], 5400)
        self.assertEqual(result["forfeited_cents"], 2700)

    def test_no_show_after_check_in_rejected(self):
        appt = self.book()
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(appt["id"])

    def test_walkin_wait_counts_called_and_booked(self):
        first = self.svc.add_walkin(self.fade["id"], client_name="A",
                                    barber_id=self.marcus["id"])
        second = self.svc.add_walkin(self.fade["id"], client_name="B",
                                     barber_id=self.marcus["id"])
        self.assertEqual(
            self.svc.walkin_wait_minutes(second["id"]), 45)
        self.svc.call_walkin(first["id"])
        self.assertEqual(
            self.svc.walkin_wait_minutes(second["id"]), 45)

    def test_add_walkin_inactive_rejected(self):
        self.svc.update_service(self.cut["id"], active=False)
        with self.assertRaises(ValidationError):
            self.svc.add_walkin(self.cut["id"], client_name="X")
        self.svc.update_barber(self.diego["id"], active=False)
        with self.assertRaises(ValidationError):
            self.svc.add_walkin(self.fade["id"], client_name="X",
                                barber_id=self.diego["id"])

    def test_standard_service_without_chair_allowed(self):
        appt = self.svc.book_appointment(
            self.client["id"], self.marcus["id"], self.cut["id"],
            "2026-02-03T12:00:00+00:00", chair_id=None)
        self.assertIsNone(appt["chair_id"])

    def test_percent_of_negative_rounds_away_from_zero(self):
        self.assertEqual(percent_of(-1050, 5), -53)
        self.assertEqual(percent_of(1050, 5), 53)

    def test_csv_formula_guard_leading_space(self):
        self.svc.store.update("clients", self.client["id"],
                              {"name": " =2+5+cmd"})
        text = io_csv.export_csv(self.svc, "clients")
        self.assertIn("' =2+5+cmd", text)

    def test_unique_error_is_friendly(self):
        self.svc.create_gift_card("DUP", 1000)
        with self.assertRaises(ValidationError) as ctx:
            self.svc.create_gift_card("DUP", 1000)
        self.assertNotIn("UNIQUE constraint", str(ctx.exception))

    def test_time_off_crossing_midnight_blocked(self):
        barber = self.svc.add_barber(
            "Night Owl", specialties="fades",
            license_expires_on="2027-06-01")
        long_service = self.svc.add_service(
            "Long Cut", "cut", duration_minutes=120, price_cents=6000)
        self.svc.add_time_off(barber["id"], "2026-02-04", "2026-02-04")
        with self.assertRaises(ConflictError):
            self.svc.book_appointment(
                self.client["id"], barber["id"], long_service["id"],
                "2026-02-03T23:00:00+00:00", chair_id=self.chair["id"])

    def test_cleanup_buffer_may_pass_closing_time(self):
        # Ends 21:00 (closing), buffer to 21:05: allowed by design.
        appt = self.book(starts="2026-02-03T20:20:00+00:00")
        self.assertEqual(appt["buffer_ends_at"],
                         "2026-02-03T21:05:00+00:00")

    def test_gift_card_issuance_is_not_revenue_until_spent(self):
        self.svc.create_gift_card("GIFT-1", 5000)
        self.svc.add_client_credit(self.client["id"], 2000)
        summary = self.reports.revenue_summary("2026-02-01",
                                               "2026-02-28")
        self.assertEqual(summary["collected_cents"], 0)
        self.assertEqual(summary["open_balance_scope"],
                         "all_time_current")

    def test_payroll_collected_scoped_to_barber(self):
        self.complete()  # Marcus
        other = self.book(barber=self.diego,
                          starts="2026-02-03T12:00:00+00:00")
        self.complete(other)
        payroll = self.svc.payroll(self.marcus["id"], "2026-02-01",
                                   "2026-02-28")
        self.assertEqual(payroll["collected_cents"], 3500)


class TestCliMinors(ReviewCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_db_directory_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, err = self.run_cli("--db", tmp, "client", "list")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)

    def test_serve_bad_port_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, err = self.run_cli(
                "--db", os.path.join(tmp, "shop.db"), "serve",
                "--port", "99999")
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)

    def test_payroll_hours_without_barber_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, err = self.run_cli(
                "--db", os.path.join(tmp, "shop.db"), "payroll",
                "2026-02-01", "2026-02-28", "--hours", "10")
        self.assertEqual(code, 1)
        self.assertIn("--hours requires --barber", err)

    def test_update_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.db")
            self.run_cli("--db", db, "seed-demo")
            code, out, _err = self.run_cli(
                "--db", db, "service", "update", "1",
                "--price-cents", "3900")
            self.assertEqual(code, 0)
            self.assertIn("price_cents=USD 39.00", out)
            code, out, _err = self.run_cli(
                "--db", db, "client", "update", "1", "--deactivate")
            self.assertEqual(code, 0)
            self.assertIn("active=0", out)

    def test_seed_demo_atomic_on_failure(self):
        data = {
            "barbers": [{"name": "Demo Barber",
                         "license_expires_in_days": 100}],
            "services": [{"name": "Bad", "category": "bogus"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            with self.assertRaises(BarberError):
                seed_demo(self.svc, path)
        self.assertEqual(
            [b for b in self.svc.list_barbers()
             if b["name"] == "Demo Barber"], [])


if __name__ == "__main__":
    unittest.main()
