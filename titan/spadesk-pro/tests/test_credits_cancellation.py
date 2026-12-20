"""Packages, credit ledger, freeze, cancellation, no-show, waitlist."""
import unittest
from datetime import datetime, timedelta

from helpers import NOW, SpaTestCase
from spadesk.errors import ConflictError, ValidationError


class PackageTests(SpaTestCase):
    def test_purchase_grants_credits_and_invoice(self):
        client = self.client()
        package = self.svc.purchase_package(client["id"],
                                            self.pack5["id"])
        self.assertEqual(package["balance"], 5)
        self.assertEqual(package["status"], "active")
        self.assertEqual(package["invoice"]["kind"], "package")
        self.assertEqual(package["invoice"]["net_cents"], 125000)
        self.assertEqual(package["expires_on"], "2026-07-31")
    def test_purchase_inactive_plan(self):
        self.svc.set_package_plan_active(self.pack5["id"], False)
        with self.assertRaises(ConflictError):
            self.svc.purchase_package(self.client()["id"],
                                      self.pack5["id"])
    def test_purchase_left_client(self):
        with self.assertRaises(ConflictError):
            self.svc.purchase_package(
                self.client(status="left")["id"], self.pack5["id"])
    def test_purchase_pay_immediately(self):
        package = self.svc.purchase_package(
            self.client()["id"], self.intro["id"], pay_method="card")
        self.assertEqual(package["invoice"]["status"], "paid")
    def test_credit_balance_report(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        balance = self.svc.client_credit_balance(client["id"])
        self.assertEqual(balance["usable_credits"], 5)
    def test_book_with_credit_invoices_addons_only(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        addon = self.svc.add_addon("Tea", 1000)
        appt = self.book(client=client, use_credit=True,
                         addon_ids=[addon["id"]])
        self.assertEqual(appt["credits_used"], 1)
        self.assertEqual(appt["invoice"]["net_cents"], 1000)
        self.assertEqual(
            self.svc.client_credit_balance(client["id"])
            ["usable_credits"], 4)
    def test_book_with_credit_insufficient(self):
        client = self.client()
        with self.assertRaises(ConflictError):
            self.book(client=client, use_credit=True)
        self.assertEqual(self.svc.list_appointments(), [])
    def test_credit_cost_two(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.intro["id"])
        self.book(client=client, service=self.hammam,
                  room=self.hammam_room, therapist=self.adam,
                  use_credit=True)
        self.assertEqual(
            self.svc.client_credit_balance(client["id"])
            ["usable_credits"], 1)
    def test_earliest_expiring_first(self):
        client = self.client()
        later = self.svc.purchase_package(client["id"],
                                          self.pack10["id"])
        sooner = self.svc.purchase_package(client["id"],
                                           self.intro["id"])
        appt = self.book(client=client, use_credit=True)
        self.assertEqual(appt["credit_allocations"],
                         [{"package_id": sooner["id"], "credits": 1}])
        self.assertEqual(self.svc.get_package(later["id"])["balance"],
                         10)
    def test_consume_across_packages(self):
        client = self.client()
        first = self.svc.purchase_package(client["id"],
                                          self.intro["id"])
        self.svc.adjust_credits(first["id"], -2)
        second = self.svc.purchase_package(client["id"],
                                           self.pack5["id"])
        appt = self.book(client=client, service=self.hammam,
                         room=self.hammam_room, therapist=self.adam,
                         use_credit=True)
        self.assertEqual(sum(a["credits"] for a in
                             appt["credit_allocations"]), 2)
        self.assertEqual(self.svc.get_package(first["id"])["balance"],
                         0)
        self.assertEqual(self.svc.get_package(second["id"])["balance"],
                         4)
    def test_exhausted_status(self):
        client = self.client()
        package = self.svc.purchase_package(client["id"],
                                            self.intro["id"])
        self.svc.adjust_credits(package["id"], -3)
        self.assertEqual(self.svc.get_package(package["id"])["status"],
                         "exhausted")
    def test_adjust_cannot_go_negative(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.intro["id"])
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(package["id"], -4)
    def test_adjust_positive(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.intro["id"])
        updated = self.svc.adjust_credits(package["id"], 2,
                                          note="goodwill")
        self.assertEqual(updated["balance"], 5)
    def test_adjust_zero_rejected(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.intro["id"])
        with self.assertRaises(ValidationError):
            self.svc.adjust_credits(package["id"], 0)
    def test_package_not_yet_started(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"],
                                  starts_on="2026-03-01")
        with self.assertRaises(ConflictError):
            self.book(client=client, use_credit=True)
    def test_package_expired_before_appointment(self):
        client = self.client()
        short = self.svc.add_package_plan("Week Pack", 3, 10000,
                                          valid_days=7)
        self.svc.purchase_package(client["id"], short["id"])
        with self.assertRaises(ConflictError):
            self.book(client=client, use_credit=True,
                      starts_at="2026-02-20T10:00:00")
    def test_cancel_package_forfeits(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.pack5["id"])
        cancelled = self.svc.cancel_package(package["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["balance"], 0)
        kinds = [e["kind"] for e in
                 self.svc.get_package(package["id"])["ledger"]]
        self.assertIn("forfeit", kinds)
    def test_cancel_cancelled_package(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.pack5["id"])
        self.svc.cancel_package(package["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_package(package["id"])


class FreezeTests(SpaTestCase):
    def test_freeze_blocks_credit_use(self):
        client = self.client()
        package = self.svc.purchase_package(client["id"],
                                            self.pack5["id"])
        self.svc.freeze_package(package["id"])
        with self.assertRaises(ConflictError):
            self.book(client=client, use_credit=True)
    def test_freeze_cash_booking_still_ok(self):
        client = self.client()
        package = self.svc.purchase_package(client["id"],
                                            self.pack5["id"])
        self.svc.freeze_package(package["id"])
        self.assertEqual(self.book(client=client)["status"], "booked")
    def test_unfreeze_extends_expiry(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.pack5["id"])
        self.svc.freeze_package(package["id"], now=NOW)
        unfrozen = self.svc.unfreeze_package(
            package["id"], now=NOW + timedelta(days=10))
        self.assertEqual(unfrozen["status"], "active")
        self.assertEqual(unfrozen["frozen_days_used"], 10)
        self.assertEqual(unfrozen["expires_on"], "2026-08-10")
    def test_unfreeze_extension_capped_at_allowance(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.intro["id"])  # 14 days
        self.svc.freeze_package(package["id"], now=NOW)
        unfrozen = self.svc.unfreeze_package(
            package["id"], now=NOW + timedelta(days=40))
        self.assertEqual(unfrozen["frozen_days_used"], 14)
    def test_freeze_without_allowance(self):
        plan = self.svc.add_package_plan("No Freeze", 3, 10000,
                                         valid_days=90,
                                         freeze_allowance_days=0)
        package = self.svc.purchase_package(self.client()["id"],
                                            plan["id"])
        with self.assertRaises(ConflictError):
            self.svc.freeze_package(package["id"])
    def test_double_freeze_rejected(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.pack5["id"])
        self.svc.freeze_package(package["id"])
        with self.assertRaises(ConflictError):
            self.svc.freeze_package(package["id"])
    def test_unfreeze_not_frozen(self):
        package = self.svc.purchase_package(self.client()["id"],
                                            self.pack5["id"])
        with self.assertRaises(ConflictError):
            self.svc.unfreeze_package(package["id"])
    def test_frozen_package_not_swept(self):
        plan = self.svc.add_package_plan("Short", 3, 10000,
                                         valid_days=7,
                                         freeze_allowance_days=30)
        package = self.svc.purchase_package(self.client()["id"],
                                            plan["id"])
        self.svc.freeze_package(package["id"])
        result = self.svc.sweep_expired(now=NOW + timedelta(days=30))
        self.assertEqual(result["packages_expired"], 0)
        self.assertEqual(self.svc.get_package(package["id"])["status"],
                         "frozen")


class SweepTests(SpaTestCase):
    def test_sweep_expires_package_credits(self):
        plan = self.svc.add_package_plan("Short", 3, 10000,
                                         valid_days=7)
        package = self.svc.purchase_package(self.client()["id"],
                                            plan["id"])
        result = self.svc.sweep_expired(now=NOW + timedelta(days=30))
        self.assertEqual(result["packages_expired"], 1)
        self.assertEqual(result["credits_expired"], 3)
        got = self.svc.get_package(package["id"])
        self.assertEqual(got["status"], "expired")
        self.assertEqual(got["balance"], 0)
    def test_sweep_idempotent(self):
        plan = self.svc.add_package_plan("Short", 3, 10000,
                                         valid_days=7)
        self.svc.purchase_package(self.client()["id"], plan["id"])
        self.svc.sweep_expired(now=NOW + timedelta(days=30))
        again = self.svc.sweep_expired(now=NOW + timedelta(days=31))
        self.assertEqual(again["packages_expired"], 0)
        self.assertEqual(again["credits_expired"], 0)
    def test_sweep_expires_gift_card(self):
        self.svc.issue_gift_card(5000, code="G1",
                                 expires_on="2026-02-10")
        result = self.svc.sweep_expired(now=NOW + timedelta(days=30))
        self.assertEqual(result["gift_cards_expired"], 1)
        self.assertEqual(result["gift_cents_expired"], 5000)
        card = self.svc.get_gift_card(code="G1")
        self.assertEqual(card["status"], "expired")
        self.assertEqual(card["balance_cents"], 0)
    def test_sweep_expires_waitlist(self):
        client = self.client()
        self.svc.add_to_waitlist(client["id"], self.swedish["id"],
                                 "2026-02-03T10:00:00",
                                 "2026-02-03T12:00:00")
        result = self.svc.sweep_expired(now=NOW + timedelta(days=7))
        self.assertEqual(result["waitlist_expired"], 1)


class CancellationTests(SpaTestCase):
    def setUp(self):
        super().setUp()
        self.svc.set_settings({"late_cancel_fee_cents": 5000,
                               "no_show_fee_cents": 7500})
    def test_free_cancel_refunds_credit_and_voids_invoice(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        appt = self.book(client=client, use_credit=True,
                         starts_at="2026-02-05T10:00:00")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["outcome"], "free")
        self.assertEqual(result["credits_refunded"], 1)
        self.assertEqual(
            self.svc.client_credit_balance(client["id"])
            ["usable_credits"], 5)
        invoice = self.svc.get_invoice(appt["invoice"]["id"])
        self.assertEqual(invoice["status"], "void")
    def test_free_cancel_refunds_cash_paid(self):
        appt = self.book(starts_at="2026-02-05T10:00:00")
        self.svc.pay_invoice(appt["invoice"]["id"], method="card")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["refund_cents"], 28000)
    def test_late_cancel_forfeits_credit_and_charges_fee(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        appt = self.book(client=client, use_credit=True,
                         starts_at="2026-02-02T18:00:00")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["outcome"], "late")
        self.assertEqual(result["credits_refunded"], 0)
        self.assertEqual(
            self.svc.client_credit_balance(client["id"])
            ["usable_credits"], 4)
        fee = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(fee["kind"], "fee")
        self.assertEqual(fee["net_cents"], 5000)
        self.assertEqual(fee["status"], "open")
    def test_late_cancel_paid_refund_minus_fee(self):
        appt = self.book(starts_at="2026-02-02T18:00:00")
        self.svc.pay_invoice(appt["invoice"]["id"], method="cash")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["refund_cents"], 28000 - 5000)
        fee = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(fee["status"], "paid")
    def test_spa_cancel_late_still_full_refund(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        appt = self.book(client=client, use_credit=True,
                         starts_at="2026-02-02T18:00:00")
        result = self.svc.cancel_appointment(appt["id"], reason="spa")
        self.assertEqual(result["outcome"], "spa")
        self.assertEqual(result["credits_refunded"], 1)
        self.assertIsNone(result["fee_invoice_id"])
    def test_excused_cancel_full_refund(self):
        appt = self.book(starts_at="2026-02-02T18:00:00")
        self.svc.pay_invoice(appt["invoice"]["id"], method="cash")
        result = self.svc.cancel_appointment(appt["id"],
                                             reason="excused")
        self.assertEqual(result["refund_cents"], 28000)
    def test_cancel_with_gift_card_restores_card(self):
        self.svc.issue_gift_card(30000, code="GIFT1")
        appt = self.book(starts_at="2026-02-05T10:00:00")
        self.svc.pay_invoice(appt["invoice"]["id"], method="gift_card",
                             gift_card_code="GIFT1")
        self.assertEqual(
            self.svc.get_gift_card(code="GIFT1")["balance_cents"],
            2000)
        self.svc.cancel_appointment(appt["id"])
        self.assertEqual(
            self.svc.get_gift_card(code="GIFT1")["balance_cents"],
            30000)
    def test_cancel_twice_rejected(self):
        appt = self.book(starts_at="2026-02-05T10:00:00")
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_appointment(appt["id"])
    def test_cancel_completed_rejected(self):
        appt = self.book(starts_at="2026-02-02T10:00:00")
        self.svc.check_in(appt["id"], now=datetime(2026, 2, 2, 9, 30))
        self.svc.complete_appointment(
            appt["id"], now=datetime(2026, 2, 2, 11, 0))
        with self.assertRaises(ConflictError):
            self.svc.cancel_appointment(
                appt["id"], now=datetime(2026, 2, 2, 12, 0))
    def test_no_show_fee_and_forfeit(self):
        client = self.client()
        self.svc.purchase_package(client["id"], self.pack5["id"])
        appt = self.book(client=client, use_credit=True,
                         starts_at="2026-02-02T10:00:00")
        result = self.svc.mark_no_show(
            appt["id"], now=datetime(2026, 2, 2, 10, 30))
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(
            self.svc.client_credit_balance(client["id"])
            ["usable_credits"], 4)
        fee = self.svc.get_invoice(result["fee_invoice_id"])
        self.assertEqual(fee["net_cents"], 7500)
    def test_no_show_before_start_rejected(self):
        appt = self.book(starts_at="2026-02-03T10:00:00")
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(appt["id"])
    def test_refund_reactivates_exhausted_package(self):
        client = self.client()
        plan = self.svc.add_package_plan("Single", 1, 25000,
                                         valid_days=90)
        package = self.svc.purchase_package(client["id"], plan["id"])
        appt = self.book(client=client, use_credit=True,
                         starts_at="2026-02-05T10:00:00")
        self.assertEqual(self.svc.get_package(package["id"])["status"],
                         "exhausted")
        self.svc.cancel_appointment(appt["id"])
        got = self.svc.get_package(package["id"])
        self.assertEqual(got["status"], "active")
        self.assertEqual(got["balance"], 1)


class WaitlistTests(SpaTestCase):
    def wait(self, client, **kwargs):
        kwargs.setdefault("earliest_at", "2026-02-03T09:00:00")
        kwargs.setdefault("latest_at", "2026-02-03T12:00:00")
        return self.svc.add_to_waitlist(client["id"],
                                        self.swedish["id"], **kwargs)
    def test_add_and_list(self):
        entry = self.wait(self.client())
        self.assertEqual(entry["status"], "waiting")
        self.assertEqual(len(self.svc.list_waitlist()), 1)
    def test_window_validation(self):
        with self.assertRaises(ValidationError):
            self.wait(self.client(),
                      earliest_at="2026-02-03T12:00:00",
                      latest_at="2026-02-03T09:00:00")
    def test_contraindicated_cannot_join(self):
        client = self.client(health_flags=["hypertension"])
        with self.assertRaises(ConflictError):
            self.svc.add_to_waitlist(
                client["id"], self.hammam["id"],
                "2026-02-03T09:00:00", "2026-02-03T12:00:00")
    def test_cancel_entry(self):
        entry = self.wait(self.client())
        cancelled = self.svc.cancel_waitlist_entry(entry["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.cancel_waitlist_entry(entry["id"])
    def test_promotion_on_cancel(self):
        booked = self.book()
        waiter = self.client()
        self.wait(waiter)
        result = self.svc.cancel_appointment(booked["id"])
        self.assertIsNotNone(result["promoted"])
        self.assertEqual(result["promoted"]["client_id"],
                         waiter["id"])
        promoted = self.svc.get_appointment(
            result["promoted"]["appointment_id"])
        self.assertEqual(promoted["client_id"], waiter["id"])
        self.assertEqual(self.svc.list_waitlist(), [])
    def test_promotion_skips_ineligible(self):
        booked = self.book()
        broke = self.client()      # wants credit, has none
        self.wait(broke, use_credit=True)
        ready = self.client()
        self.wait(ready)
        result = self.svc.cancel_appointment(booked["id"])
        self.assertEqual(result["promoted"]["client_id"], ready["id"])
        still = self.svc.list_waitlist()
        self.assertEqual(len(still), 1)
        self.assertEqual(still[0]["client_id"], broke["id"])
    def test_promotion_respects_window(self):
        booked = self.book()  # 10:00
        self.wait(self.client(), earliest_at="2026-02-03T14:00:00",
                  latest_at="2026-02-03T16:00:00")
        result = self.svc.cancel_appointment(booked["id"])
        self.assertIsNone(result["promoted"])
    def test_promotion_order_first_come(self):
        booked = self.book()
        first = self.client()
        second = self.client()
        self.wait(first)
        self.wait(second)
        result = self.svc.cancel_appointment(booked["id"])
        self.assertEqual(result["promoted"]["client_id"], first["id"])
    def test_manual_promote(self):
        waiter = self.client()
        self.wait(waiter)
        result = self.svc.promote_waitlist(
            "2026-02-03T10:00:00", self.maya["id"],
            self.massage_room["id"])
        self.assertEqual(result["client_id"], waiter["id"])
    def test_manual_promote_no_waiters(self):
        result = self.svc.promote_waitlist(
            "2026-02-03T10:00:00", self.maya["id"],
            self.massage_room["id"])
        self.assertIsNone(result)
    def test_no_promotion_when_disabled(self):
        booked = self.book()
        self.wait(self.client())
        result = self.svc.cancel_appointment(booked["id"],
                                             promote_waitlist=False)
        self.assertIsNone(result["promoted"])
        self.assertEqual(len(self.svc.list_waitlist()), 1)


if __name__ == "__main__":
    unittest.main()
