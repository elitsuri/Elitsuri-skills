"""Regression tests for the independent adversarial review.

One or more tests per finding ID in docs/REVIEW.md (C1-C4, M1-M9,
minor 1-11). Each test reproduces the review's scenario and asserts
the fixed behaviour: money, credits and stock are never created by
refunding, voiding, re-invoicing, restoring or queue-jumping.
"""
import copy
import http.client
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer

from helpers import NailTestCase
from naildesk.cli import main as cli_main
from naildesk.errors import ConflictError, ValidationError
from naildesk.io_csv import backup_data, export_csv, restore_backup
from naildesk.web import make_handler, render_compliance, serve


def payments_of(svc, kind):
    return [p for p in svc.store.all("payments") if p["kind"] == kind]


class C1RefundVoidMoneyTests(NailTestCase):
    def buy_pack(self, credits=4, price=16000, **kwargs):
        return self.svc.purchase_membership(
            self.client["id"], "Gel Pack", credits, price, **kwargs)

    def test_c1_deposit_refund_debits_ledger(self):
        appt = self.ready_appointment()
        deposit_payment = payments_of(self.svc, "deposit")[0]
        self.svc.refund_payment(deposit_payment["id"])
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 0)
        # Completion now refuses: the deposit is no longer paid.
        with self.assertRaises(ValidationError):
            self.complete(appt)
        # Repay, complete, and the deposit applies exactly once.
        self.svc.pay_deposit(appt["id"], 900)
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(invoice["deposit_applied_cents"], 900)

    def test_c1_gift_card_sale_refund_cancels_card(self):
        self.svc.create_gift_card("GIFT-C1", 10000)
        sale = payments_of(self.svc, "gift-card-sale")[0]
        self.svc.refund_payment(sale["id"])
        card = self.svc.gift_card_by_code("GIFT-C1")
        self.assertEqual(card["balance_cents"], 0)
        self.assertEqual(card["status"], "cancelled")
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client["id"], self.oil["id"],
                                  method="gift-card",
                                  gift_card_code="GIFT-C1")

    def test_c1_gift_card_sale_partial_or_used_refund_rejected(self):
        self.svc.create_gift_card("GIFT-C1B", 10000)
        sale = payments_of(self.svc, "gift-card-sale")[0]
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(sale["id"], amount_cents=5000)
        self.svc.sell_product(self.client["id"], self.oil["id"],
                              method="gift-card",
                              gift_card_code="GIFT-C1B")
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(sale["id"])
        self.assertEqual(self.svc.gift_card_by_code("GIFT-C1B")
                         ["balance_cents"], 8800)

    def test_c1_membership_purchase_refund_cancels_pack(self):
        pack = self.buy_pack()
        payment = payments_of(self.svc, "membership-purchase")[0]
        self.svc.refund_payment(payment["id"])
        after = self.svc.store.get("memberships", pack["id"])
        self.assertEqual(after["status"], "cancelled")
        self.assertEqual(after["remaining_credits"], 0)
        kinds = [r["kind"] for r in self.svc.membership_ledger(pack["id"])]
        self.assertIn("cancelled", kinds)
        with self.assertRaises(ValidationError):
            self.book(membership_id=pack["id"])

    def test_c1_used_membership_purchase_refund_rejected(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        payment = payments_of(self.svc, "membership-purchase")[0]
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(payment["id"])
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 3)

    def test_c1_void_membership_purchase_invoice_cancels_pack(self):
        pack = self.buy_pack()
        self.svc.void_invoice(pack["invoice_id"], reason="mistake")
        after = self.svc.store.get("memberships", pack["id"])
        self.assertEqual(after["status"], "cancelled")
        self.assertEqual(after["remaining_credits"], 0)

    def test_c1_gift_funded_deposit_refund_no_double_value(self):
        self.svc.create_gift_card("GIFT-C1C", 5000)
        appt = self.book()
        self.svc.pay_deposit(appt["id"], 900, method="gift-card",
                             gift_card_code="GIFT-C1C")
        deposit_payment = payments_of(self.svc, "deposit")[0]
        self.svc.refund_payment(deposit_payment["id"])
        # Card re-credited AND deposit ledger debited: not both alive.
        self.assertEqual(self.svc.gift_card_by_code("GIFT-C1C")
                         ["balance_cents"], 5000)
        self.assertEqual(self.svc._deposit_balance(appt["id"]), 0)


class C2MembershipApplicationTests(NailTestCase):
    def buy_pack(self, name="Gel Pack", credits=4, price=16000):
        return self.svc.purchase_membership(
            self.client["id"], name, credits, price)

    def test_c2_other_pack_value_cannot_be_applied(self):
        pack_a = self.buy_pack("Pack A", credits=4, price=4000)
        pack_b = self.buy_pack("Pack B", credits=1, price=10000)
        appt = self.ready_appointment(membership_id=pack_a["id"])
        self.complete(appt)  # debits A (value 1000)
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel", "qty": 1,
                  "unit_price_cents": 4500}],
                appointment_id=appt["id"], membership_id=pack_b["id"],
                apply_membership=True)
        self.assertEqual(self.svc.store.get("memberships", pack_b["id"])
                         ["remaining_credits"], 1)

    def test_c2_no_application_before_completion(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel", "qty": 1,
                  "unit_price_cents": 4500}],
                appointment_id=appt["id"], apply_membership=True)
        # Credit was not debited by the rejected invoice.
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 4)

    def test_c2_no_application_for_no_show(self):
        pack = self.buy_pack()
        appt = self.ready_appointment(membership_id=pack["id"])
        self.svc.redeem_membership(pack["id"], appt["id"])
        self._now = datetime(2026, 2, 3, 10, 30)
        self.svc.mark_no_show(appt["id"])
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel", "qty": 1,
                  "unit_price_cents": 4500}],
                appointment_id=appt["id"], apply_membership=True)

    def test_c2_same_pack_applied_at_invoice_debits_once(self):
        pack = self.buy_pack()
        appt = self.ready_appointment()
        self.complete(appt)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel", "qty": 1, "unit_price_cents": 4500}],
            appointment_id=appt["id"], membership_id=pack["id"],
            apply_membership=True)
        self.assertEqual(invoice["membership_applied_cents"], 4000)
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 3)


class C3SecondInvoiceTests(NailTestCase):
    def test_c3_zero_applied_first_invoice_blocks_reapply(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        # Deposit (900) covers this whole invoice: membership
        # applied is 0, but the credit is spent.
        first = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel (deposit-covered)", "qty": 1,
              "unit_price_cents": 900}],
            appointment_id=appt["id"], apply_deposit=True,
            apply_membership=True)
        self.assertEqual(first["membership_applied_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel again", "qty": 1,
                  "unit_price_cents": 4500}],
                appointment_id=appt["id"], apply_membership=True)
        # An explicit extras invoice is allowed but cannot apply
        # deposit or membership value.
        extras = self.svc.invoice_for_appointment(
            appt["id"], extras_only=True,
            extra_lines=[{"description": "Art", "qty": 1,
                          "unit_price_cents": 1000}])
        self.assertEqual(extras["membership_applied_cents"], 0)
        self.assertEqual(extras["deposit_applied_cents"], 0)
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Art", "qty": 1,
                  "unit_price_cents": 1000}],
                appointment_id=appt["id"], extras_only=True,
                apply_membership=True)

    def test_c3_duplicate_invoice_cannot_double_commission(self):
        appt = self.ready_appointment()
        self.complete(appt)
        invoice = self.svc.invoice_for_appointment(appt["id"])
        self.svc.record_payment(invoice["id"], 3600, method="card")
        with self.assertRaises(ConflictError):
            self.svc.invoice_for_appointment(appt["id"])
        payroll = self.reports.commission_payroll()
        mia = [r for r in payroll["technicians"]
               if r["technician_id"] == self.mia["id"]][0]
        self.assertEqual(mia["collected_base_cents"], 4500)
        self.assertEqual(mia["commission_cents"], 900)

    def test_c3_extras_invoice_does_not_block_visit_invoice(self):
        appt = self.ready_appointment()
        self.complete(appt)
        extras = self.svc.invoice_for_appointment(
            appt["id"], extras_only=True,
            extra_lines=[{"description": "Art", "qty": 1,
                          "unit_price_cents": 1000}])
        self.assertEqual(extras["extras_only"], 1)
        visit = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(visit["deposit_applied_cents"], 900)
        self.assertEqual(visit["extras_only"], 0)

    def test_c3_void_then_reinvoice_reapplies_same_credit_once(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        first = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(first["membership_applied_cents"], 3600)
        self.svc.void_invoice(first["id"], reason="wrong total")
        second = self.svc.invoice_for_appointment(appt["id"])
        self.assertEqual(second["membership_applied_cents"], 3600)
        self.assertEqual(second["deposit_applied_cents"], 900)
        # Still exactly one debit for the visit.
        self.assertEqual(self.svc.store.get("memberships", pack["id"])
                         ["remaining_credits"], 3)


class C4ProductInvoiceStockTests(NailTestCase):
    def product_invoice(self, qty, product=None):
        product = product or self.oil
        return self.svc.create_invoice(
            self.client["id"],
            [{"description": product["name"], "qty": qty,
              "unit_price_cents": product["price_cents"],
              "product_id": product["id"]}])

    def stock(self, product=None):
        product = product or self.oil
        return self.svc.store.get("products", product["id"])["stock_qty"]

    def test_c4_product_line_decrements_and_void_restocks(self):
        invoice = self.product_invoice(5)
        self.assertEqual(self.stock(), 15)
        self.svc.void_invoice(invoice["id"])
        self.assertEqual(self.stock(), 20)

    def test_c4_oversell_and_inactive_product_rejected(self):
        with self.assertRaises(ConflictError):
            self.product_invoice(9999)
        self.svc.update_product(self.oil["id"], active=False)
        with self.assertRaises(ValidationError):
            self.product_invoice(1)
        self.assertEqual(self.stock(), 20)

    def test_c4_duplicate_lines_aggregate_against_stock(self):
        with self.assertRaises(ConflictError):
            self.svc.create_invoice(self.client["id"], [
                {"description": "Oil", "qty": 15,
                 "unit_price_cents": 1200,
                 "product_id": self.oil["id"]},
                {"description": "Oil", "qty": 15,
                 "unit_price_cents": 1200,
                 "product_id": self.oil["id"]}])
        self.assertEqual(self.stock(), 20)

    def test_c4_legacy_invoice_void_creates_no_stock(self):
        invoice = self.product_invoice(5)
        self.assertEqual(self.stock(), 15)
        # Simulate a pre-fix invoice: its product lines never
        # decremented stock, so no sale movement exists.
        self.svc.adjust_stock(self.oil["id"], 5, reason="legacy-sim")
        self.svc.store.conn.execute(
            "DELETE FROM stock_movements WHERE ref=?",
            (f"invoice:{invoice['id']}",))
        self.svc.void_invoice(invoice["id"])
        self.assertEqual(self.stock(), 20)  # not 25


class M1XssTests(NailTestCase):
    def test_m1_incident_description_escaped_on_compliance(self):
        self.svc.log_incident(
            self.client["id"], "<form><script>alert(1)</script>")
        page = render_compliance(self.svc, csrf_token="tok")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("Resolve</button>", page)  # button still works


class M2M3RestoreTests(NailTestCase):
    def rich_payload(self):
        # Gift-card sale payment, preferred technician, and a
        # redeemed membership: the combination that used to fail.
        self.svc.create_gift_card("GIFT-M2", 10000)
        self.svc.update_client(
            self.client["id"], preferred_technician_id=self.mia["id"])
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)
        appt = self.ready_appointment(membership_id=pack["id"])
        self.complete(appt)
        return backup_data(self.svc)

    def test_m2_restore_common_real_data(self):
        payload = self.rich_payload()
        other = type(self.svc)(":memory:", clock=lambda: self._now)
        try:
            result = restore_backup(other, payload)
            self.assertGreater(result["restored_rows"], 0)
            self.assertEqual(other.gift_card_by_code("GIFT-M2")
                             ["balance_cents"], 10000)
            self.assertEqual(len(other.list_appointments()), 1)
            self.assertEqual(other.list_memberships()[0]
                             ["remaining_credits"], 3)
        finally:
            other.close()

    def test_m2_restore_old_backup_without_frozen_since(self):
        payload = self.rich_payload()
        for row in payload["tables"]["memberships"]:
            row.pop("frozen_since", None)
        other = type(self.svc)(":memory:", clock=lambda: self._now)
        try:
            restore_backup(other, payload)
            self.assertEqual(other.list_memberships()[0]
                             ["frozen_since"], "")
        finally:
            other.close()

    def test_m3_corrupt_values_rejected_atomically(self):
        base = self.rich_payload()
        corruptions = [
            ("products", "stock_qty", -50),
            ("services", "price_cents", -1000),
            ("technicians", "commission_bps", 999999),
            ("clients", "medical_clearance", "false"),
            ("clients", "consent_signed_on", "not-a-date"),
            ("gift_cards", "balance_cents", -1),
            ("gift_cards", "balance_cents", 999999),
            ("memberships", "remaining_credits", 99),
            ("memberships", "credit_value_cents", 1),
            ("invoices", "total_cents", 1),
            ("payments", "method", "bitcoin"),
            ("payments", "amount_cents", 0),
            ("incidents", "severity", "catastrophic"),
            ("services", "chemicals", ""),
            ("appointments", "membership_redeemed", "yes"),
        ]
        # An incident row is needed for the severity corruption.
        self.svc.log_incident(self.client["id"], "Nick")
        base = backup_data(self.svc)
        before = len(self.svc.list_clients())
        for table, column, value in corruptions:
            with self.subTest(table=table, column=column, value=value):
                payload = copy.deepcopy(base)
                rows = [r for r in payload["tables"][table]
                        if column in r]
                if table == "services":
                    rows = [r for r in rows if r["kind"] == "gel-polish"]
                self.assertTrue(rows)
                rows[0][column] = value
                with self.assertRaises(ValidationError):
                    restore_backup(self.svc, payload)
                self.assertEqual(len(self.svc.list_clients()), before)

    def test_m3_string_false_clearance_never_reaches_booking(self):
        diabetic = self.make_client(medical_flags="diabetes",
                                    medical_clearance=False)
        payload = backup_data(self.svc)
        for row in payload["tables"]["clients"]:
            if row["id"] == diabetic["id"]:
                row["medical_clearance"] = "false"
        with self.assertRaises(ValidationError):
            restore_backup(self.svc, payload)
        with self.assertRaises(ValidationError):
            self.book(client=diabetic, service=self.pedicure)


class M4ServiceGateTests(NailTestCase):
    def test_m4_kind_change_recomputes_gates(self):
        updated = self.svc.update_service(self.manicure["id"],
                                          kind="acrylic-full-set")
        self.assertIn("acrylate", updated["chemicals"])
        self.assertEqual(updated["required_skill"], "acrylic")
        self.assertEqual(updated["station_type"], "manicure-table")
        allergic = self.make_client(allergies="acrylate,hema")
        with self.assertRaises(ValidationError):
            self.book(client=allergic, service=updated)
        # Lena has no acrylic skill.
        with self.assertRaises(ValidationError):
            self.book(technician=self.lena, service=updated)

    def test_m4_blank_or_weakened_overrides_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Sneaky Gel", "gel-polish",
                                 chemicals="")
        with self.assertRaises(ValidationError):
            self.svc.add_service("Sneaky Gel 2", "gel-polish",
                                 chemicals="fragrance")
        with self.assertRaises(ValidationError):
            self.svc.add_service("Sneaky Acrylic", "acrylic-full-set",
                                 required_skill="")
        with self.assertRaises(ValidationError):
            self.svc.add_service("Sneaky Acrylic 2", "acrylic-full-set",
                                 station_type="")
        with self.assertRaises(ValidationError):
            self.svc.update_service(self.gel["id"], chemicals="")
        with self.assertRaises(ValidationError):
            self.svc.update_service(self.gel["id"], required_skill="")


class M5FreezeTests(NailTestCase):
    def test_m5_same_day_freeze_unfreeze_loop_extends_nothing(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Gel Pack", 4, 16000)
        original = pack["expires_on"]
        for _ in range(3):
            self.svc.freeze_membership(pack["id"], "2026-03-04")
            unfrozen = self.svc.unfreeze_membership(pack["id"])
            self.assertEqual(unfrozen["expires_on"], original)


class M6WaitlistTests(NailTestCase):
    def test_m6_queue_jump_rejected_override_works(self):
        first = self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                      "2026-02-05")
        other = self.make_client()
        second = self.svc.add_waitlist(other["id"], self.gel["id"],
                                       "2026-02-05")
        with self.assertRaises(ConflictError):
            self.svc.book_from_waitlist(second["id"], self.mia["id"],
                                        "2026-02-05 10:00",
                                        station_id=self.table["id"])
        appt = self.svc.book_from_waitlist(
            second["id"], self.mia["id"], "2026-02-05 10:00",
            station_id=self.table["id"], override=True)
        self.assertEqual(appt["status"], "scheduled")
        self.assertEqual(self.svc.store.get("waitlist", first["id"])
                         ["status"], "waiting")

    def test_m6_date_window_and_technician_preference_enforced(self):
        entry = self.svc.add_waitlist(
            self.client["id"], self.gel["id"], "2026-02-05",
            technician_id=self.mia["id"], window_start="10:00",
            window_end="14:00")
        with self.assertRaises(ValidationError):  # wrong date
            self.svc.book_from_waitlist(entry["id"], self.mia["id"],
                                        "2026-02-06 10:00",
                                        station_id=self.table["id"])
        with self.assertRaises(ValidationError):  # outside window
            self.svc.book_from_waitlist(entry["id"], self.mia["id"],
                                        "2026-02-05 15:00",
                                        station_id=self.table["id"])
        with self.assertRaises(ValidationError):  # wrong technician
            self.svc.book_from_waitlist(entry["id"], self.lena["id"],
                                        "2026-02-05 10:00",
                                        station_id=self.table["id"])
        appt = self.svc.book_from_waitlist(entry["id"], self.mia["id"],
                                           "2026-02-05 10:00",
                                           station_id=self.table["id"])
        self.assertEqual(appt["status"], "scheduled")


class M7MembershipCommitmentTests(NailTestCase):
    def test_m7_one_credit_cannot_book_recurring_series(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "One Visit", 1, 4000)
        with self.assertRaises(ValidationError):
            self.svc.book_recurring(
                self.client["id"], self.mia["id"], self.fill["id"],
                "2026-02-03 10:00", station_id=self.table["id"],
                occurrences=4, membership_id=pack["id"])
        # Atomic: nothing was booked.
        self.assertEqual(self.svc.list_appointments(), [])

    def test_m7_reserved_credit_blocks_second_booking(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "One Visit", 1, 4000)
        self.book(membership_id=pack["id"], starts="2026-02-03 10:00")
        with self.assertRaises(ValidationError):
            self.book(membership_id=pack["id"],
                      starts="2026-02-04 10:00",
                      station=self.table2)

    def test_m7_reschedule_rechecks_expiry_and_freeze(self):
        pack = self.svc.create_membership(
            self.client["id"], "Short Pack", 4, price_cents=16000,
            starts_on="2026-02-01", expires_on="2026-02-20")
        appt = self.book(membership_id=pack["id"],
                         starts="2026-02-10 10:00")
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"],
                                            "2026-03-01 10:00")
        self.svc.freeze_membership(pack["id"], "2026-02-15")
        with self.assertRaises(ValidationError):
            self.svc.reschedule_appointment(appt["id"],
                                            "2026-02-12 10:00")


class M8GiftDepositRefundTests(NailTestCase):
    def test_m8_early_cancel_recredits_gift_card_not_cash(self):
        self.svc.create_gift_card("GIFT-M8", 5000)
        appt = self.book(starts="2026-02-10 10:00")
        self.svc.pay_deposit(appt["id"], 900, method="gift-card",
                             gift_card_code="GIFT-M8")
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["refunded_cents"], 900)
        self.assertEqual(self.svc.gift_card_by_code("GIFT-M8")
                         ["balance_cents"], 5000)
        # Collected cash is just the gift-card sale: no cash left.
        self.assertEqual(self.reports.summary()["collected_cents"],
                         5000)

    def test_m8_no_show_remainder_recredits_gift_card(self):
        self.svc.set_setting("no_show_forfeit_percent", "50")
        self.svc.create_gift_card("GIFT-M8B", 5000)
        appt = self.book()
        self.svc.pay_deposit(appt["id"], 900, method="gift-card",
                             gift_card_code="GIFT-M8B")
        self._now = datetime(2026, 2, 3, 10, 30)
        self.svc.mark_no_show(appt["id"])
        self.assertEqual(self.svc.gift_card_by_code("GIFT-M8B")
                         ["balance_cents"], 4550)


class WebHardeningTests(NailTestCase):
    def _serve(self):
        handler = make_handler(self.svc)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, handler.csrf_token

    def test_m9_nonlocal_host_rejected(self):
        server, _ = self._serve()
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/clients", headers={"Host": "evil.example"})
        self.assertEqual(conn.getresponse().status, 403)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/clients",
                     headers={"Host": f"127.0.0.1:{port}"})
        self.assertEqual(conn.getresponse().status, 200)

    def test_m9_remote_bind_needs_acknowledgement(self):
        with self.assertRaises(ValidationError):
            serve(self.svc, host="0.0.0.0", port=8767)
        with self.assertRaises(ValidationError):  # minor 1: bad port
            serve(self.svc, host="127.0.0.1", port=99999)

    def test_minor2_malformed_content_length(self):
        server, _ = self._serve()
        port = server.server_address[1]
        for bad in ("abc", "-5"):
            with socket.create_connection(("127.0.0.1", port),
                                          timeout=5) as sock:
                sock.sendall(
                    f"POST /clients HTTP/1.1\r\nHost: 127.0.0.1:{port}"
                    f"\r\nContent-Length: {bad}\r\n\r\n".encode())
                response = sock.recv(4096).decode("utf-8", "replace")
            self.assertIn("400", response.splitlines()[0])

    def test_minor3_origin_suffix_trick_rejected(self):
        server, token = self._serve()
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        body = f"name=Evil&csrf_token={token}"
        conn.request("POST", "/clients", body=body, headers={
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://evil.example//127.0.0.1:{port}",
            "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(conn.getresponse().status, 403)
        names = [c["name"] for c in self.svc.list_clients()]
        self.assertNotIn("Evil", names)


class MinorFixTests(NailTestCase):
    def test_minor1_huge_id_clean_error(self):
        with self.assertRaises(ValidationError):
            self.svc.sign_consent(99999999999999999999999)
        with tempfile.TemporaryDirectory() as tmp:
            code = cli_main(["--db", os.path.join(tmp, "t.db"),
                             "client", "consent",
                             "99999999999999999999999"])
        self.assertEqual(code, 1)

    def test_minor4_csv_bom_formula_neutralized(self):
        self.svc.add_client("\ufeff=2+5", email="bom@example.com")
        text = export_csv(self.svc, "clients")
        self.assertIn("'\ufeff=2+5", text)

    def test_minor5_final_credit_carries_remainder(self):
        pack = self.svc.purchase_membership(
            self.client["id"], "Three Pack", 3, 10000)
        self.assertEqual(pack["credit_value_cents"], 3333)
        self.assertEqual(self.reports.membership_liability()
                         ["liability_cents"], 10000)
        applied = []
        for day in ("2026-02-03", "2026-02-04", "2026-02-05"):
            appt = self.ready_appointment(
                membership_id=pack["id"], starts=f"{day} 10:00")
            self.complete(appt)
            invoice = self.svc.invoice_for_appointment(appt["id"])
            applied.append(invoice["membership_applied_cents"])
            # Top up the deposit-covered remainder so the next visit
            # starts clean (invoice balance is not auto-collected).
            if invoice["balance_cents"] > 0:
                self.svc.record_payment(invoice["id"],
                                        invoice["balance_cents"])
        self.assertEqual(applied, [3333, 3333, 3334])
        self.assertEqual(sum(applied), 10000)

    def test_minor5_pack_price_is_pre_vat_documented(self):
        self.svc.set_setting("vat_bps", "1800")
        pack = self.svc.purchase_membership(
            self.client["id"], "VAT Pack", 4, 10000)
        invoice = self.svc.invoice_with_balance(pack["invoice_id"])
        self.assertEqual(invoice["total_cents"], 11800)
        # Credit value derives from the pre-VAT pack price.
        self.assertEqual(pack["credit_value_cents"], 2500)

    def test_minor6_lamp_hours_accumulate_on_completion(self):
        self.svc.update_station(self.table["id"], lamp_bulb_hours=999,
                                lamp_bulb_max_hours=1000)
        appt = self.ready_appointment()
        self.complete(appt)
        station = self.svc.store.get("stations", self.table["id"])
        self.assertEqual(station["lamp_bulb_hours"], 1000)
        with self.assertRaises(ValidationError):
            self.book(starts="2026-02-04 10:00")

    def test_minor7_empty_availability_is_unrestricted(self):
        # Documented behaviour: no availability windows = bookable
        # at any hour (README, technician CLI help).
        night_owl = self.svc.add_technician(
            "Night Owl", skills="manicure",
            license_expires_on="2027-06-01",
            hygiene_cert_expires_on="2027-06-01")
        appt = self.svc.book_appointment(
            self.client["id"], night_owl["id"], self.manicure["id"],
            "2026-02-03 03:00", station_id=self.table["id"])
        self.assertEqual(appt["status"], "scheduled")

    def test_minor8_backdated_cancel_still_late(self):
        appt = self.ready_appointment(starts="2026-02-03 10:00")
        self._now = datetime(2026, 2, 2, 12, 0)  # inside 24h window
        result = self.svc.cancel_appointment(
            appt["id"], cancelled_at="2026-01-01 09:00")
        self.assertTrue(result["late_cancel"])
        self.assertEqual(result["forfeited_cents"], 900)
        self.assertEqual(result["refunded_cents"], 0)

    def test_minor9_completion_cert_checked_today(self):
        expiring = self.svc.add_technician(
            "Expiring Tech", skills="gel",
            license_expires_on="2026-02-04",
            hygiene_cert_expires_on="2027-06-01",
            availability={day: [["08:00", "21:00"]] for day in (
                "monday", "tuesday", "wednesday", "thursday",
                "friday", "saturday", "sunday")})
        appt = self.ready_appointment(technician=expiring)
        # Complete a week late: license expired after the visit date.
        self._now = datetime(2026, 2, 10, 10, 0)
        self.svc.log_sterilization(self.table["id"],
                                   performed_on="2026-02-10")
        with self.assertRaises(ValidationError):
            self.svc.complete_appointment(appt["id"],
                                          single_use_confirmed=True)

    def test_minor10_invoice_and_payment_dates_bounded(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel", "qty": 1,
                  "unit_price_cents": 4500}], issued_on="2030-01-01")
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Gel", "qty": 1,
                  "unit_price_cents": 4500}], issued_on="2020-01-01")
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Gel", "qty": 1, "unit_price_cents": 4500}])
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    paid_on="2030-01-01")
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    paid_on="2020-01-01")

    def test_minor11_waitlist_past_and_report_range_caps(self):
        with self.assertRaises(ValidationError):
            self.svc.add_waitlist(self.client["id"], self.gel["id"],
                                  "2026-01-01")
        with self.assertRaises(ValidationError):
            self.reports.technician_utilization("2026-01-01",
                                                "9999-01-01")
        with self.assertRaises(ValidationError):
            self.reports.compliance(within_days=999999)


if __name__ == "__main__":
    unittest.main()
