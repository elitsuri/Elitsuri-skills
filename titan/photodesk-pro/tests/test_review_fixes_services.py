"""Regression tests for the independent review (services/store side).

Each test reproduces a finding from docs/REVIEW.md: C1-C3, C5-C7,
M1-M10, M13-M15, m7.
"""
import unittest
from datetime import datetime, timezone

from helpers import (MONDAY, add_booking, add_client, add_package,
                     add_photographer, make_service, shoot_booking)
from photodesk.errors import ConflictError, ValidationError
from photodesk.services import PhotoService


def pay_schedule(service, booking_id):
    for payment in service.list_payments(booking_id=booking_id):
        if payment["status"] == "due" and payment["kind"] in (
                "deposit", "final", "installment"):
            service.record_payment(payment["id"])


def due_schedule(service, booking_id):
    return [p for p in service.list_payments(booking_id=booking_id)
            if p["status"] == "due" and p["kind"] in (
                "deposit", "final", "installment")]


class MutableClockService(unittest.TestCase):
    def setUp(self):
        self.now = [datetime(2026, 12, 21, 12, 0,
                             tzinfo=timezone.utc)]
        self.svc = PhotoService(":memory:",
                                clock=lambda: self.now[0])
        self.svc.update_settings(timezone="UTC")

    def advance(self, year, month, day):
        self.now[0] = datetime(year, month, day, 12, 0,
                               tzinfo=timezone.utc)


class CancellationSnapshotTests(MutableClockService):
    """C1: forfeiture fixed at cancellation time, both directions."""

    def test_late_cancel_cap_holds_after_shoot_date(self):
        booking = add_booking(self.svc, shoot_date="2026-12-22",
                              price_cents=35000)
        pay_schedule(self.svc, booking["id"])
        result = self.svc.cancel_booking(booking["id"],
                                         on_date="2026-12-21")
        self.assertEqual(result["cancellation"]["forfeit_percent"], 100)
        self.assertEqual(result["cancellation"]["refund_due_cents"],
                         24500)
        self.assertEqual(result["cancelled_on"], "2026-12-21")
        self.assertEqual(result["cancel_forfeited_cents"], 10500)
        self.advance(2026, 12, 23)
        with self.assertRaises(ValidationError):
            self.svc.add_refund(35000, booking_id=booking["id"])
        self.svc.add_refund(24500, booking_id=booking["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_refund(1, booking_id=booking["id"])
        # Override still bypasses the policy cap.
        self.svc.add_refund(10500, booking_id=booking["id"],
                            override=True)

    def test_early_cancel_allowance_survives_later_clock(self):
        booking = add_booking(self.svc, shoot_date="2027-01-10",
                              price_cents=35000)
        pay_schedule(self.svc, booking["id"])
        result = self.svc.cancel_booking(booking["id"],
                                         on_date="2026-12-21")
        self.assertEqual(result["cancellation"]["forfeit_percent"], 0)
        self.advance(2027, 1, 9)
        refund = self.svc.add_refund(35000, booking_id=booking["id"])
        self.assertEqual(refund["amount_cents"], 35000)

    def test_legacy_cancelled_without_snapshot_still_capped(self):
        booking = add_booking(self.svc, shoot_date="2026-12-22",
                              price_cents=35000)
        pay_schedule(self.svc, booking["id"])
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        # Simulate a row cancelled before snapshots existed.
        with self.svc.store.transaction():
            self.svc.store.update("bookings", booking["id"], {
                "cancelled_on": "", "cancel_forfeit_percent": -1,
                "cancel_forfeited_cents": -1,
                "cancel_refund_due_cents": -1})
        self.advance(2026, 12, 23)
        with self.assertRaises(ValidationError):
            self.svc.add_refund(35000, booking_id=booking["id"])
        self.svc.add_refund(24500, booking_id=booking["id"])

    def test_revive_clears_snapshot(self):
        booking = add_booking(self.svc, price_cents=35000)
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        row = self.svc.set_booking_status(booking["id"], "inquiry")
        self.assertEqual(row["cancelled_on"], "")
        self.assertEqual(row["cancel_refund_due_cents"], -1)


class InvoiceCounterTests(unittest.TestCase):
    """C2 (service side): persistent counter, never reused."""

    def test_counter_survives_invoice_deletion(self):
        svc = make_service()
        client = add_client(svc)
        first = svc.create_invoice(
            client["id"],
            [{"description": "S", "quantity": 1, "unit_cents": 10000}])
        self.assertEqual(first["number"], "INV-0001")
        with svc.store.transaction():
            for line in svc.store.all("invoice_lines",
                                      "invoice_id = ?", (first["id"],)):
                svc.store.delete("invoice_lines", line["id"])
            svc.store.delete("invoices", first["id"])
        second = svc.create_invoice(
            client["id"],
            [{"description": "Other", "quantity": 1,
              "unit_cents": 20000}])
        self.assertEqual(second["number"], "INV-0002")
        self.assertEqual(svc.settings()["invoice_counter"], "2")


class DoubleCountServiceTests(unittest.TestCase):
    """C3/M6 service side: lifetime value and payroll count once."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.person = add_photographer(self.svc, commission_bps=1000)
        self.booking = add_booking(self.svc, self.client, self.person,
                                   price_cents=35000)

    def test_gift_sale_and_redemption_counted_once_in_lifetime(self):
        self.svc.add_gift_card(10000, code="GC-1",
                               client_id=self.client["id"])
        self.svc.redeem_gift_card("GC-1", 10000,
                                  booking_id=self.booking["id"])
        value = self.svc.client_lifetime_value(self.client["id"])
        self.assertEqual(
            value["by_currency"]["USD"]["net_cents"], 10000)
        # But the redemption still settles the booking balance.
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["paid_cents"], 10000)

    def test_payroll_commission_excludes_redemption(self):
        self.svc.add_gift_card(10000, code="GC-1",
                               client_id=self.client["id"])
        self.svc.redeem_gift_card("GC-1", 10000,
                                  booking_id=self.booking["id"])
        deposit = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"])
            if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        entry = self.svc.payroll()[0]
        self.assertEqual(entry["collected_cents"], 10500)
        self.assertEqual(entry["commission_cents"], 1050)

    def test_invoice_payment_counts_once_in_lifetime_when_linked(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 35000}],
            booking_id=self.booking["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        value = self.svc.client_lifetime_value(self.client["id"])
        collected = value["by_currency"].get(
            "USD", {"collected_cents": 0})["collected_cents"]
        # The invoice payment is the collected money (schedule rows
        # were offset, not also paid), so it counts exactly once.
        self.assertEqual(collected, 35000)
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["balance_cents"], 0)
        due = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["status"] == "due"]
        self.assertEqual(due, [])


class StaffConflictTests(unittest.TestCase):
    """C5: second shooters cannot be double-booked three ways."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.lead = add_photographer(self.svc, "Lead")
        self.second = add_photographer(self.svc, "Second")

    def test_lead_candidate_who_is_second_shooter_elsewhere(self):
        booking = add_booking(self.svc, self.client, self.lead,
                              start="10:00", duration_min=60)
        self.svc.assign_staff(booking["id"], self.second["id"])
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.second,
                        start="10:30", duration_min=60)

    def test_inquiry_to_booked_rechecks_staff(self):
        inquiry = add_booking(self.svc, self.client, self.lead,
                              start="12:00", duration_min=60,
                              status="inquiry")
        self.svc.assign_staff(inquiry["id"], self.second["id"])
        add_booking(self.svc, self.client, self.second, start="12:30",
                    duration_min=60)
        with self.assertRaises(ConflictError):
            self.svc.set_booking_status(inquiry["id"], "booked")

    def test_edit_lead_to_own_second_shooter_rejected(self):
        booking = add_booking(self.svc, self.client, self.lead,
                              start="10:00", duration_min=60)
        self.svc.assign_staff(booking["id"], self.second["id"])
        with self.assertRaises((ConflictError, ValidationError)):
            self.svc.update_booking(
                booking["id"], photographer_id=self.second["id"])


class CrossMidnightConflictTests(unittest.TestCase):
    """C6: buffer/travel windows spilling into the adjacent day."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.person = add_photographer(self.svc, "Night Owl",
                                       work_start="00:00",
                                       work_end=1440)
        self.other = add_photographer(self.svc, "Other",
                                      work_start="00:00",
                                      work_end=1440)

    def test_buffer_crossing_midnight_blocks_lead(self):
        add_booking(self.svc, self.client, self.person, start="22:00",
                    duration_min=60, buffer_min=480)
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        shoot_date="2027-01-05", start="01:00",
                        duration_min=60)

    def test_travel_crossing_midnight_blocks_lead(self):
        add_booking(self.svc, self.client, self.person, start="22:00",
                    duration_min=60, buffer_min=0)
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        shoot_date="2027-01-05", start="00:30",
                        duration_min=60, buffer_min=0,
                        location_type="outdoor", travel_min=120)

    def test_buffer_crossing_midnight_blocks_space(self):
        space = self.svc.add_space("Studio A")
        add_booking(self.svc, self.client, self.person, start="22:00",
                    duration_min=60, buffer_min=480,
                    space_id=space["id"])
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.other,
                        shoot_date="2027-01-05", start="01:00",
                        duration_min=60, space_id=space["id"])

    def test_buffer_crossing_midnight_blocks_gear(self):
        gear = self.svc.add_gear("Camera")
        first = add_booking(self.svc, self.client, self.person,
                            start="22:00", duration_min=60,
                            buffer_min=480)
        self.svc.reserve_gear(first["id"], gear["id"])
        second = add_booking(self.svc, self.client, self.other,
                             shoot_date="2027-01-05", start="01:00",
                             duration_min=60)
        with self.assertRaises(ConflictError):
            self.svc.reserve_gear(second["id"], gear["id"])

    def test_buffer_crossing_midnight_blocks_staff(self):
        add_booking(self.svc, self.client, self.person, start="22:00",
                    duration_min=60, buffer_min=480)
        second = add_booking(self.svc, self.client, self.other,
                             shoot_date="2027-01-05", start="01:00",
                             duration_min=60)
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(second["id"], self.person["id"])


class IdempotencyScopeTests(unittest.TestCase):
    """C7: a reused key for a different operation is an error."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)

    def test_gift_key_reused_on_other_card(self):
        self.svc.add_gift_card(10000, code="GC-A")
        self.svc.add_gift_card(10000, code="GC-B")
        self.svc.redeem_gift_card("GC-A", 1000, idempotency_key="K1")
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card("GC-B", 9000,
                                      idempotency_key="K1")
        self.assertEqual(
            self.svc.get_gift_card(code="GC-B")["balance_cents"],
            10000)

    def test_gift_issue_key_cannot_redeem(self):
        card = self.svc.add_gift_card(10000, code="GC-A")
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card(
                "GC-A", 1000,
                idempotency_key=f"issue:{card['id']}")

    def test_gift_exact_retry_is_duplicate(self):
        self.svc.add_gift_card(10000, code="GC-A")
        self.svc.redeem_gift_card("GC-A", 1000, idempotency_key="K1")
        result = self.svc.redeem_gift_card("GC-A", 1000,
                                           idempotency_key="K1")
        self.assertTrue(result["duplicate"])

    def test_pack_key_reused_on_other_pack(self):
        pack1 = self.svc.add_pack(self.client["id"], 5)
        pack2 = self.svc.add_pack(self.client["id"], 5)
        self.svc.use_pack_credit(pack1["id"], idempotency_key="K")
        with self.assertRaises(ConflictError):
            self.svc.use_pack_credit(pack2["id"], credits=5,
                                     idempotency_key="K")
        self.assertEqual(self.svc.get_pack(pack2["id"])["used_credits"],
                         0)

    def test_pack_use_key_cannot_refund(self):
        pack = self.svc.add_pack(self.client["id"], 5)
        self.svc.use_pack_credit(pack["id"], idempotency_key="K")
        with self.assertRaises(ConflictError):
            self.svc.refund_pack_credit(pack["id"],
                                        idempotency_key="K")


class ReviveScheduleTests(unittest.TestCase):
    """M1: revived/rebooked bookings get their schedule back."""

    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=35000)
        deposit = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"])
            if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])

    def test_cancel_revive_rebook_restores_final(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        self.svc.set_booking_status(self.booking["id"], "inquiry")
        self.svc.set_booking_status(self.booking["id"], "booked")
        due = due_schedule(self.svc, self.booking["id"])
        self.assertEqual(sum(p["amount_cents"] for p in due), 24500)

    def test_no_show_rebook_restores_final(self):
        self.svc.set_booking_status(self.booking["id"], "no-show")
        self.svc.set_booking_status(self.booking["id"], "booked")
        due = due_schedule(self.svc, self.booking["id"])
        self.assertEqual(sum(p["amount_cents"] for p in due), 24500)


class PaymentScheduleTotalTests(unittest.TestCase):
    """M2: schedule reconciles to total; deposit as-is; tips out."""

    def setUp(self):
        self.svc = make_service()

    def test_deposit_not_inflated_by_travel(self):
        booking = add_booking(self.svc, price_cents=35000,
                              location_type="outdoor", travel_km=10,
                              travel_fee_cents=5000)
        self.assertEqual(booking["deposit_cents"], 10500)
        created = self.svc.payment_schedule(booking["id"],
                                            replace_unpaid=True)
        amounts = {p["kind"]: p["amount_cents"] for p in created}
        self.assertEqual(amounts, {"deposit": 10500, "final": 29500})

    def test_schedule_includes_addons(self):
        booking = add_booking(self.svc, price_cents=35000,
                              location_type="outdoor", travel_km=10,
                              travel_fee_cents=5000)
        self.svc.add_booking_addon(booking["id"], "Album", 10000)
        created = self.svc.payment_schedule(booking["id"],
                                            replace_unpaid=True)
        self.assertEqual(sum(p["amount_cents"] for p in created),
                         50000)

    def test_tip_does_not_shrink_schedule(self):
        booking = add_booking(self.svc, price_cents=35000)
        self.svc.add_tip(booking["id"], 5000)
        created = self.svc.payment_schedule(booking["id"],
                                            replace_unpaid=True)
        self.assertEqual(sum(p["amount_cents"] for p in created),
                         35000)


class ProofEditTests(unittest.TestCase):
    """M3: extra images follow selection; selected <= total always."""

    def setUp(self):
        self.svc = make_service()
        package = add_package(self.svc, included_digitals=15)
        self.booking = add_booking(self.svc, package=package)
        shoot_booking(self.svc, self.booking)
        self.svc.record_proof_selection(self.booking["id"], 100, 20)

    def test_edit_selection_recomputes_extra(self):
        self.assertEqual(
            self.svc.booking_balance(self.booking["id"])
            ["total_cents"], 47500)
        updated = self.svc.update_booking(self.booking["id"],
                                          proof_selected=15)
        self.assertEqual(updated["extra_images"], 0)
        self.assertEqual(
            self.svc.booking_balance(self.booking["id"])
            ["total_cents"], 35000)

    def test_zero_total_rejects_selection_on_edit(self):
        with self.assertRaises(ValidationError):
            self.svc.update_booking(self.booking["id"], proof_total=0,
                                    proof_selected=50)

    def test_zero_total_rejects_selection_on_record(self):
        with self.assertRaises(ValidationError):
            self.svc.record_proof_selection(self.booking["id"], 0, 1)


class BookingEditGuardTests(unittest.TestCase):
    """M4: terminal bookings read-only; inactive edit targets."""

    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=35000)

    def test_cancelled_booking_read_only(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.update_booking(self.booking["id"],
                                    price_cents=99900,
                                    shoot_date="2027-02-01")

    def test_no_show_booking_read_only(self):
        self.svc.set_booking_status(self.booking["id"], "no-show")
        with self.assertRaises(ConflictError):
            self.svc.update_booking(self.booking["id"],
                                    price_cents=99900)

    def test_edit_onto_inactive_space_rejected(self):
        space = self.svc.add_space("Studio B")
        self.svc.deactivate_space(space["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_booking(self.booking["id"],
                                    space_id=space["id"])

    def test_edit_onto_inactive_package_rejected(self):
        package = add_package(self.svc, "Old Package")
        self.svc.deactivate_package(package["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_booking(self.booking["id"],
                                    package_id=package["id"])


class TimeOffClashTests(unittest.TestCase):
    """M5: time off cannot cover staff work or shot bookings."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.lead = add_photographer(self.svc, "Lead")
        self.second = add_photographer(self.svc, "Second")

    def test_time_off_over_staff_assignment_rejected(self):
        booking = add_booking(self.svc, self.client, self.lead)
        self.svc.assign_staff(booking["id"], self.second["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_time_off(self.second["id"], MONDAY, MONDAY)

    def test_time_off_over_shot_booking_rejected(self):
        booking = add_booking(self.svc, self.client, self.lead)
        shoot_booking(self.svc, booking)
        with self.assertRaises(ConflictError):
            self.svc.add_time_off(self.lead["id"], MONDAY, MONDAY)


class InvoiceGuardTests(unittest.TestCase):
    """M6: invoice linkage, single counting, held-only void offset."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.other = add_client(self.svc, "Other",
                                email="other@example.com")
        self.booking = add_booking(self.svc, client=self.client,
                                   price_cents=35000)

    def _invoice(self, amount=35000, **kwargs):
        return self.svc.create_invoice(
            kwargs.pop("client_id", self.client["id"]),
            [{"description": "Session", "quantity": 1,
              "unit_cents": amount}], **kwargs)

    def test_invoice_wrong_client_for_booking_rejected(self):
        with self.assertRaises(ValidationError):
            self._invoice(client_id=self.other["id"],
                          booking_id=self.booking["id"])

    def test_invoice_wrong_currency_for_booking_rejected(self):
        with self.assertRaises(ValidationError):
            self._invoice(booking_id=self.booking["id"],
                          currency="EUR")

    def test_paying_invoice_on_fully_paid_booking_rejected(self):
        pay_schedule(self.svc, self.booking["id"])
        invoice = self._invoice(booking_id=self.booking["id"])
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "paid")
        # Document-only marking is still allowed.
        paid = self.svc.set_invoice_status(invoice["id"], "paid",
                                           record_payment=False)
        self.assertEqual(paid["status"], "paid")
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["balance_cents"], 0)

    def test_invoice_payment_offsets_schedule(self):
        invoice = self._invoice(amount=20000,
                                booking_id=self.booking["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["balance_cents"], 15000)
        due = due_schedule(self.svc, self.booking["id"])
        self.assertEqual(sum(p["amount_cents"] for p in due), 15000)

    def test_void_after_manual_refund_does_not_refund_twice(self):
        invoice = self._invoice(amount=10000)
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.add_refund(10000, client_id=self.client["id"])
        self.svc.set_invoice_status(invoice["id"], "void")
        refunds = [p for p in self.svc.list_payments(
            client_id=self.client["id"]) if p["kind"] == "refund"]
        self.assertEqual(sum(p["amount_cents"] for p in refunds),
                         10000)


class RefundScopeTests(unittest.TestCase):
    """M7: refund client/currency scoping."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.other = add_client(self.svc, "Other",
                                email="other@example.com")
        self.booking = add_booking(self.svc, client=self.client,
                                   price_cents=10000)
        pay_schedule(self.svc, self.booking["id"])

    def test_refund_wrong_client_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_refund(1000, booking_id=self.booking["id"],
                                client_id=self.other["id"])

    def test_client_refund_infers_single_currency(self):
        client = add_client(self.svc, "Euro",
                            email="euro@example.com")
        self.svc.add_payment(10000, client_id=client["id"],
                             kind="other", currency="EUR",
                             status="paid")
        refund = self.svc.add_refund(10000, client_id=client["id"])
        self.assertEqual(refund["currency"], "EUR")

    def test_client_refund_multiple_currencies_needs_currency(self):
        client = add_client(self.svc, "Multi",
                            email="multi@example.com")
        self.svc.add_payment(10000, client_id=client["id"],
                             kind="other", currency="EUR",
                             status="paid")
        self.svc.add_payment(10000, client_id=client["id"],
                             kind="other", currency="USD",
                             status="paid")
        with self.assertRaises(ValidationError):
            self.svc.add_refund(1000, client_id=client["id"])
        refund = self.svc.add_refund(1000, client_id=client["id"],
                                     currency="EUR")
        self.assertEqual(refund["currency"], "EUR")
        with self.assertRaises(ValidationError):
            self.svc.add_refund(20000, client_id=client["id"],
                                currency="EUR")


class LinkageValidationTests(unittest.TestCase):
    """M8: order/payment/expense linkage and kind guards."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.other = add_client(self.svc, "Other",
                                email="other@example.com")
        self.booking = add_booking(self.svc, client=self.client,
                                   price_cents=35000)

    def test_order_currency_must_match_booking(self):
        with self.assertRaises(ValidationError):
            self.svc.add_order(self.client["id"],
                               booking_id=self.booking["id"],
                               currency="EUR", unit_price_cents=10000)

    def test_payment_for_order_wrong_client_and_currency(self):
        order = self.svc.add_order(self.client["id"],
                                   booking_id=self.booking["id"],
                                   unit_price_cents=10000)
        with self.assertRaises(ValidationError):
            self.svc.add_payment(10000, order_id=order["id"],
                                 client_id=self.other["id"],
                                 kind="order", status="paid")
        with self.assertRaises(ValidationError):
            self.svc.add_payment(10000, order_id=order["id"],
                                 kind="order", currency="GBP",
                                 status="paid")

    def test_expense_currency_must_match_booking(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("lab", 1000,
                                 booking_id=self.booking["id"],
                                 currency="EUR")

    def test_manual_gift_card_and_pack_kinds_rejected(self):
        for kind in ("gift-card", "pack"):
            with self.assertRaises(ValidationError):
                self.svc.add_payment(1000,
                                     booking_id=self.booking["id"],
                                     kind=kind, status="paid")

    def test_paid_payment_on_cancelled_booking_rejected(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.add_payment(1000, booking_id=self.booking["id"],
                                 kind="final", status="paid")

    def test_gift_redemption_cannot_exceed_balance_due(self):
        self.svc.add_gift_card(99900, code="GC-BIG")
        with self.assertRaises(ValidationError):
            self.svc.redeem_gift_card("GC-BIG", 99900,
                                      booking_id=self.booking["id"])

    def test_delete_paid_addon_rejected(self):
        addon = self.svc.add_booking_addon(self.booking["id"],
                                           "Album", 10000)
        pay_schedule(self.svc, self.booking["id"])
        with self.assertRaises(ConflictError):
            self.svc.delete_booking_addon(addon["id"])


class LifecycleTerminalTests(unittest.TestCase):
    """M9: waitlist/assignment lifecycles cannot be rewound."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.lead = add_photographer(self.svc, "Lead")
        self.second = add_photographer(self.svc, "Second")

    def test_converted_waitlist_cannot_rewind_or_reconvert(self):
        entry = self.svc.add_waitlist(self.client["id"],
                                      preferred_date=MONDAY)
        self.svc.convert_waitlist(entry["id"],
                                  photographer_id=self.lead["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_waitlist(entry["id"], status="waiting")
        with self.assertRaises(ConflictError):
            self.svc.convert_waitlist(
                entry["id"], shoot_date="2027-01-05",
                photographer_id=self.lead["id"])

    def test_cancelled_assignment_cannot_be_paid(self):
        booking = add_booking(self.svc, self.client, self.lead)
        row = self.svc.assign_staff(booking["id"], self.second["id"],
                                    flat_fee_cents=10000)
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.update_assignment(row["id"], status="paid")
        payroll = self.svc.staff_payroll()
        self.assertEqual(
            sum(p["paid_cents"] for p in payroll), 0)

    def test_completed_assignment_cancelled_with_booking(self):
        booking = add_booking(self.svc, self.client, self.lead)
        row = self.svc.assign_staff(booking["id"], self.second["id"],
                                    flat_fee_cents=10000)
        self.svc.update_assignment(row["id"], status="completed")
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        rows = self.svc.list_assignments(booking_id=booking["id"])
        self.assertEqual(rows[0]["status"], "cancelled")
        payroll = self.svc.staff_payroll()
        self.assertEqual(sum(p["owed_cents"] for p in payroll), 0)


class ContractGuardTests(unittest.TestCase):
    """M10: contract client match; consent revocation re-arms gate."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.other = add_client(self.svc, "Other",
                                email="other@example.com")
        self.booking = add_booking(self.svc, client=self.client)

    def test_contract_wrong_client_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_contract(self.other["id"], kind="contract",
                                  booking_id=self.booking["id"],
                                  status="signed")
        self.assertEqual(
            self.svc.get_booking(self.booking["id"])
            ["contract_signed"], 0)

    def test_unsigning_minor_consent_rearms_gate(self):
        minor = add_client(self.svc, "Kid", email="kid@example.com",
                           is_minor=True, guardian_name="Sam")
        booking = add_booking(self.svc, client=minor, start="13:00")
        self.svc.sign_booking_flags(booking["id"], contract=True,
                                    minor_consent=True)
        self.assertEqual(
            self.svc.get_client(minor["id"])["guardian_consent"], 1)
        self.svc.sign_booking_flags(booking["id"], minor_consent=False)
        self.assertEqual(
            self.svc.get_client(minor["id"])["guardian_consent"], 0)
        with self.assertRaises(ConflictError):
            self.svc.set_booking_status(booking["id"], "shot")

    def test_delete_minor_consent_clears_guardian(self):
        minor = add_client(self.svc, "Kid", email="kid@example.com",
                           is_minor=True, guardian_name="Sam")
        booking = add_booking(self.svc, client=minor, start="13:00")
        contract = self.svc.add_contract(
            minor["id"], kind="minor-consent",
            booking_id=booking["id"], status="signed")
        self.assertEqual(
            self.svc.get_client(minor["id"])["guardian_consent"], 1)
        self.svc.delete_contract(contract["id"])
        self.assertEqual(
            self.svc.get_client(minor["id"])["guardian_consent"], 0)
        self.assertEqual(
            self.svc.get_booking(booking["id"])
            ["minor_consent_signed"], 0)


class GearLifecycleTests(unittest.TestCase):
    """M13: gear state gates; fees inside the booking balance."""

    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=35000)
        self.gear = self.svc.add_gear("Camera",
                                      replacement_cents=50000)

    def test_checkout_damaged_gear_rejected(self):
        link = self.svc.reserve_gear(self.booking["id"],
                                     self.gear["id"])
        self.svc.update_gear(self.gear["id"], status="damaged")
        with self.assertRaises(ConflictError):
            self.svc.checkout_gear(link["id"])

    def test_return_without_checkout_rejected(self):
        link = self.svc.reserve_gear(self.booking["id"],
                                     self.gear["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_gear(link["id"], condition="damaged")

    def test_damage_fee_in_booking_balance(self):
        link = self.svc.reserve_gear(self.booking["id"],
                                     self.gear["id"])
        self.svc.checkout_gear(link["id"])
        self.svc.return_gear(link["id"], condition="damaged",
                             damage_fee_cents=50000)
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["total_cents"], 85000)
        self.assertEqual(balance["balance_cents"], 85000)

    def test_no_show_fee_in_booking_balance(self):
        pay_schedule(self.svc, self.booking["id"])
        self.svc.set_booking_status(self.booking["id"], "no-show")
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["total_cents"], 35000 + 17500)
        self.assertEqual(balance["balance_cents"], 17500)


class TravelAndLeadEditTests(unittest.TestCase):
    """M14: location-type edits recompute travel; lead pipeline."""

    def setUp(self):
        self.svc = make_service()
        self.svc.update_settings(travel_fee_per_km_cents=100,
                                 free_travel_km=10, travel_min=30)

    def test_studio_to_outdoor_recomputes_fee_and_minutes(self):
        booking = add_booking(self.svc, price_cents=35000,
                              travel_km=50)
        self.assertEqual(booking["travel_fee_cents"], 0)
        self.assertEqual(booking["travel_min"], 0)
        updated = self.svc.update_booking(booking["id"],
                                          location_type="outdoor")
        self.assertEqual(updated["travel_fee_cents"], 4000)
        self.assertEqual(updated["travel_min"], 30)
        self.assertEqual(
            self.svc.booking_balance(booking["id"])["total_cents"],
            39000)

    def test_outdoor_to_studio_zeroes_travel(self):
        booking = add_booking(self.svc, price_cents=35000,
                              location_type="outdoor", travel_km=50)
        self.assertEqual(booking["travel_fee_cents"], 4000)
        updated = self.svc.update_booking(booking["id"],
                                          location_type="studio")
        self.assertEqual(updated["travel_fee_cents"], 0)
        self.assertEqual(updated["travel_min"], 0)

    def test_lead_status_not_editable_via_update_client(self):
        client = add_client(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.update_client(client["id"], lead_status="client")
        same = self.svc.update_client(client["id"],
                                      lead_status="lead")
        self.assertEqual(same["lead_status"], "lead")


class GiftPackTerminalTests(unittest.TestCase):
    """M15: gift void settles; pack terminal-state guards."""

    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.booking = add_booking(self.svc, client=self.client,
                                   price_cents=35000)

    def test_void_gift_card_settles_balance(self):
        card = self.svc.add_gift_card(10000, code="GC-1",
                                      client_id=self.client["id"])
        self.svc.redeem_gift_card("GC-1", 4000,
                                  booking_id=self.booking["id"])
        voided = self.svc.void_gift_card(card["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["balance_cents"], 0)
        ledger = self.svc.gift_card_ledger(card["id"])
        self.assertEqual(sum(e["delta_cents"] for e in ledger), 0)
        self.assertTrue(any(e["reason"] == "void" for e in ledger))
        value = self.svc.client_lifetime_value(self.client["id"])
        # Sale 10000 counted once, 6000 returned on void.
        self.assertEqual(
            value["by_currency"]["USD"]["net_cents"], 4000)

    def test_pack_use_on_archived_booking_rejected(self):
        shoot_booking(self.svc, self.booking)
        for status in ("culling", "editing", "proofing", "delivered",
                       "archived"):
            self.svc.set_booking_status(self.booking["id"], status)
        pack = self.svc.add_pack(self.client["id"], 2)
        with self.assertRaises(ConflictError):
            self.svc.use_pack_credit(pack["id"],
                                     booking_id=self.booking["id"])

    def test_pack_refund_on_void_pack_rejected(self):
        pack = self.svc.add_pack(self.client["id"], 2)
        self.svc.use_pack_credit(pack["id"])
        self.svc.void_pack(pack["id"])
        with self.assertRaises(ConflictError):
            self.svc.refund_pack_credit(pack["id"])
        self.assertEqual(self.svc.get_pack(pack["id"])["used_credits"],
                         1)

    def test_pack_refund_reactivates_exhausted(self):
        pack = self.svc.add_pack(self.client["id"], 1)
        self.svc.use_pack_credit(pack["id"])
        result = self.svc.refund_pack_credit(pack["id"])
        self.assertEqual(result["pack"]["status"], "active")


class OrderRefundDueTests(unittest.TestCase):
    """m7: cancelled order surfaces refund-due until settled."""

    def test_cancelled_paid_order_refund_due(self):
        svc = make_service()
        client = add_client(svc)
        order = svc.add_order(client["id"], unit_price_cents=10000)
        svc.add_payment(10000, order_id=order["id"], kind="order",
                        status="paid")
        cancelled = svc.set_order_status(order["id"], "cancelled")
        self.assertEqual(cancelled["refund_due_cents"], 10000)
        self.assertEqual(svc.get_order(order["id"])
                         ["refund_due_cents"], 10000)
        self.assertEqual(svc.list_orders()[0]["refund_due_cents"],
                         10000)
        svc.add_refund(10000, order_id=order["id"])
        self.assertEqual(svc.get_order(order["id"])
                         ["refund_due_cents"], 0)


if __name__ == "__main__":
    unittest.main()
