import unittest

from helpers import add_booking, add_client, add_package, make_service
from photodesk.errors import ConflictError, ValidationError


class PaymentScheduleTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10001)

    def test_schedule_exact_split_remainder_last(self):
        created = self.svc.payment_schedule(
            self.booking["id"], deposit_percent=30, installments=3,
            replace_unpaid=True)
        amounts = [p["amount_cents"] for p in created]
        self.assertEqual(sum(amounts), 10001)
        self.assertEqual(amounts[0], 3000)
        self.assertEqual(amounts[-1], max(amounts[1:]))

    def test_schedule_refuses_existing_unpaid(self):
        with self.assertRaises(ConflictError):
            self.svc.payment_schedule(self.booking["id"])

    def test_schedule_zero_deposit(self):
        created = self.svc.payment_schedule(
            self.booking["id"], deposit_percent=0, installments=2,
            replace_unpaid=True)
        self.assertEqual([p["kind"] for p in created],
                         ["installment", "final"])
        self.assertEqual(sum(p["amount_cents"] for p in created), 10001)

    def test_schedule_full_deposit(self):
        created = self.svc.payment_schedule(
            self.booking["id"], deposit_percent=100, installments=2,
            replace_unpaid=True)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["amount_cents"], 10001)

    def test_schedule_includes_travel_fee(self):
        booking = add_booking(self.svc, start="13:00",
                              location_type="outdoor", travel_km=10,
                              travel_fee_cents=2000, price_cents=10000)
        created = self.svc.payment_schedule(
            booking["id"], deposit_percent=50, installments=1,
            replace_unpaid=True)
        self.assertEqual(sum(p["amount_cents"] for p in created), 12000)

    def test_schedule_cancelled_rejected(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.payment_schedule(self.booking["id"],
                                      replace_unpaid=True)

    def test_record_payment(self):
        payment = self.svc.list_payments(
            booking_id=self.booking["id"])[0]
        recorded = self.svc.record_payment(payment["id"],
                                           paid_date="2026-12-22")
        self.assertEqual(recorded["status"], "paid")
        self.assertEqual(recorded["paid_date"], "2026-12-22")

    def test_record_twice_rejected(self):
        payment = self.svc.list_payments(
            booking_id=self.booking["id"])[0]
        self.svc.record_payment(payment["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(payment["id"])

    def test_paid_payment_immutable(self):
        payment = self.svc.list_payments(
            booking_id=self.booking["id"])[0]
        self.svc.record_payment(payment["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_payment(payment["id"], amount_cents=1)
        with self.assertRaises(ConflictError):
            self.svc.void_payment(payment["id"])
        with self.assertRaises(ConflictError):
            self.svc.delete_payment(payment["id"])

    def test_void_and_delete_unpaid(self):
        payment = self.svc.list_payments(
            booking_id=self.booking["id"])[0]
        voided = self.svc.void_payment(payment["id"])
        self.assertEqual(voided["status"], "void")
        self.svc.delete_payment(payment["id"])

    def test_add_payment_currency_mismatch(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, booking_id=self.booking["id"],
                                 currency="EUR")

    def test_add_payment_refund_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(1000, booking_id=self.booking["id"],
                                 kind="refund")

    def test_add_payment_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(0, booking_id=self.booking["id"])

    def test_tip(self):
        tip = self.svc.add_tip(self.booking["id"], 2500)
        self.assertEqual(tip["kind"], "tip")
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["paid_cents"], 2500)


class RefundTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)
        for payment in self.svc.list_payments(
                booking_id=self.booking["id"]):
            self.svc.record_payment(payment["id"])

    def test_refund_within_held(self):
        refund = self.svc.add_refund(4000, booking_id=self.booking["id"])
        self.assertEqual(refund["kind"], "refund")
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["net_paid_cents"], 6000)

    def test_refund_over_held_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_refund(10001, booking_id=self.booking["id"])

    def test_refunds_cannot_stack_over_held(self):
        self.svc.add_refund(8000, booking_id=self.booking["id"])
        with self.assertRaises(ValidationError):
            self.svc.add_refund(3000, booking_id=self.booking["id"])

    def test_refund_needs_booking_or_client(self):
        with self.assertRaises(ValidationError):
            self.svc.add_refund(1000)


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)
        self.client_id = self.booking["client_id"]

    def test_order_margin(self):
        order = self.svc.add_order(
            self.client_id, booking_id=self.booking["id"],
            description="Album", quantity=2, unit_price_cents=20000,
            lab_cost_cents=8000)
        self.assertEqual(order["total_cents"], 40000)
        self.assertEqual(order["margin_cents"], 24000)
        self.assertEqual(order["margin_percent"], 60)

    def test_order_client_mismatch(self):
        other = add_client(self.svc, "B", email="b@example.com")
        with self.assertRaises(ValidationError):
            self.svc.add_order(other["id"],
                               booking_id=self.booking["id"])

    def test_order_create_as_delivered_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_order(self.client_id, status="delivered")

    def test_order_pipeline(self):
        order = self.svc.add_order(self.client_id, unit_price_cents=5000)
        for status in ("ordered", "in-production", "shipped",
                       "delivered"):
            order = self.svc.set_order_status(order["id"], status,
                                              tracking="TRK1")
        self.assertEqual(order["status"], "delivered")
        self.assertTrue(order["delivered_date"])
        self.assertEqual(order["tracking"], "TRK1")

    def test_order_cannot_skip_to_delivered(self):
        order = self.svc.add_order(self.client_id, unit_price_cents=5000)
        with self.assertRaises(ConflictError):
            self.svc.set_order_status(order["id"], "delivered")

    def test_order_cancel_voids_due_payments(self):
        order = self.svc.add_order(self.client_id, unit_price_cents=5000)
        self.svc.add_payment(5000, order_id=order["id"], kind="order")
        self.svc.set_order_status(order["id"], "cancelled")
        payments = self.svc.list_payments(client_id=self.client_id)
        order_payments = [p for p in payments
                          if p["order_id"] == order["id"]]
        self.assertEqual(order_payments[0]["status"], "void")

    def test_delivered_order_read_only(self):
        order = self.svc.add_order(self.client_id, unit_price_cents=5000,
                                   status="ordered")
        self.svc.set_order_status(order["id"], "shipped")
        self.svc.set_order_status(order["id"], "delivered")
        with self.assertRaises(ConflictError):
            self.svc.update_order(order["id"], quantity=3)

    def test_delete_order_with_paid_money_rejected(self):
        order = self.svc.add_order(self.client_id, unit_price_cents=5000)
        payment = self.svc.add_payment(5000, order_id=order["id"],
                                       kind="order", status="paid")
        self.assertEqual(payment["status"], "paid")
        with self.assertRaises(ConflictError):
            self.svc.delete_order(order["id"])


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)

    def test_invoice_sequential_numbers(self):
        first = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 35000}])
        second = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Prints", "quantity": 2,
              "unit_cents": 4500}])
        self.assertEqual(first["number"], "INV-0001")
        self.assertEqual(second["number"], "INV-0002")
        self.assertEqual(second["total_cents"], 9000)

    def test_invoice_vat_split(self):
        self.svc.update_settings(vat_bps=2000)
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 12000}])
        self.assertEqual(invoice["subtotal_cents"], 10000)
        self.assertEqual(invoice["vat_cents"], 2000)
        self.assertEqual(invoice["total_cents"], 12000)

    def test_invoice_per_line_vat(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 12000, "vat_bps": 2000},
             {"description": "Gift", "quantity": 1,
              "unit_cents": 5000, "vat_bps": 0}])
        self.assertEqual(invoice["vat_cents"], 2000)
        self.assertEqual(invoice["total_cents"], 17000)

    def test_invoice_zero_total_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "Free", "quantity": 1,
                  "unit_cents": 0}])

    def test_invoice_no_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.client["id"], [])

    def test_invoice_due_before_issued_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.client["id"],
                [{"description": "S", "quantity": 1, "unit_cents": 100}],
                issued_date="2027-01-10", due_date="2027-01-01")

    def test_invoice_paid_records_payment(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 35000}])
        paid = self.svc.set_invoice_status(invoice["id"], "paid")
        self.assertIsNotNone(paid["payment_id"])
        payments = self.svc.list_payments(client_id=self.client["id"])
        self.assertEqual(payments[0]["amount_cents"], 35000)

    def test_paid_invoice_cannot_reopen(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "S", "quantity": 1, "unit_cents": 100}])
        self.svc.set_invoice_status(invoice["id"], "paid")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "open")

    def test_void_paid_invoice_offsets_payment(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "S", "quantity": 1, "unit_cents": 10000}])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.set_invoice_status(invoice["id"], "void")
        value = self.svc.client_lifetime_value(self.client["id"])
        self.assertEqual(value["by_currency"]["USD"]["net_cents"], 0)

    def test_void_invoice_is_final(self):
        invoice = self.svc.create_invoice(
            self.client["id"],
            [{"description": "S", "quantity": 1, "unit_cents": 100}])
        self.svc.set_invoice_status(invoice["id"], "void")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "paid")

    def test_invoice_number_not_reused_after_void(self):
        first = self.svc.create_invoice(
            self.client["id"],
            [{"description": "S", "quantity": 1, "unit_cents": 100}])
        self.svc.set_invoice_status(first["id"], "void")
        second = self.svc.create_invoice(
            self.client["id"],
            [{"description": "S", "quantity": 1, "unit_cents": 100}])
        self.assertEqual(second["number"], "INV-0002")


class GiftCardPackTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.booking = add_booking(self.svc, client=self.client,
                                   price_cents=10000)

    def test_gift_card_issue_records_payment(self):
        card = self.svc.add_gift_card(15000, code="GC-1",
                                      client_id=self.client["id"])
        self.assertEqual(card["balance_cents"], 15000)
        payments = self.svc.list_payments(client_id=self.client["id"])
        self.assertTrue(any(p["kind"] == "gift-card"
                            for p in payments))

    def test_gift_card_redeem_partial(self):
        self.svc.add_gift_card(15000, code="GC-1")
        result = self.svc.redeem_gift_card(
            "GC-1", 6000, booking_id=self.booking["id"])
        self.assertEqual(result["gift_card"]["balance_cents"], 9000)
        balance = self.svc.booking_balance(self.booking["id"])
        self.assertEqual(balance["paid_cents"], 6000)

    def test_gift_card_redeem_full_marks_redeemed(self):
        self.svc.add_gift_card(5000, code="GC-1")
        result = self.svc.redeem_gift_card("GC-1", 5000)
        self.assertEqual(result["gift_card"]["status"], "redeemed")

    def test_gift_card_over_balance_rejected(self):
        self.svc.add_gift_card(5000, code="GC-1")
        with self.assertRaises(ValidationError):
            self.svc.redeem_gift_card("GC-1", 5001)

    def test_gift_card_idempotent_redeem(self):
        self.svc.add_gift_card(5000, code="GC-1")
        first = self.svc.redeem_gift_card(
            "GC-1", 2000, idempotency_key="key-1")
        second = self.svc.redeem_gift_card(
            "GC-1", 2000, idempotency_key="key-1")
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["gift_card"]["balance_cents"], 3000)

    def test_gift_card_expired(self):
        self.svc.add_gift_card(5000, code="GC-1",
                               expires_date="2026-01-01")
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card("GC-1", 1000)

    def test_gift_card_currency_mismatch(self):
        self.svc.add_gift_card(5000, code="GC-1", currency="EUR")
        with self.assertRaises(ValidationError):
            self.svc.redeem_gift_card("GC-1", 1000,
                                      booking_id=self.booking["id"])

    def test_gift_card_void(self):
        card = self.svc.add_gift_card(5000, code="GC-1")
        voided = self.svc.void_gift_card(card["id"])
        self.assertEqual(voided["status"], "void")
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card("GC-1", 1000)

    def test_pack_use_and_exhaust(self):
        pack = self.svc.add_pack(self.client["id"], 2, price_cents=20000)
        self.svc.use_pack_credit(pack["id"],
                                 booking_id=self.booking["id"])
        result = self.svc.use_pack_credit(pack["id"])
        self.assertEqual(result["pack"]["status"], "exhausted")
        with self.assertRaises(ConflictError):
            self.svc.use_pack_credit(pack["id"])

    def test_pack_refund_credit_revives(self):
        pack = self.svc.add_pack(self.client["id"], 1, price_cents=10000)
        self.svc.use_pack_credit(pack["id"])
        result = self.svc.refund_pack_credit(pack["id"])
        self.assertEqual(result["pack"]["status"], "active")
        self.assertEqual(result["pack"]["used_credits"], 0)

    def test_pack_other_client_booking_rejected(self):
        other = add_client(self.svc, "B", email="b@example.com")
        pack = self.svc.add_pack(other["id"], 2)
        with self.assertRaises(ValidationError):
            self.svc.use_pack_credit(pack["id"],
                                     booking_id=self.booking["id"])

    def test_pack_idempotent_use(self):
        pack = self.svc.add_pack(self.client["id"], 3)
        self.svc.use_pack_credit(pack["id"], idempotency_key="k")
        result = self.svc.use_pack_credit(pack["id"],
                                          idempotency_key="k")
        self.assertTrue(result["duplicate"])
        self.assertEqual(result["pack"]["used_credits"], 1)


class WaitlistContractTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)

    def test_waitlist_convert(self):
        package = add_package(self.svc)
        entry = self.svc.add_waitlist(
            self.client["id"], package_id=package["id"],
            preferred_date="2027-01-04", start="10:00")
        from helpers import add_photographer
        person = add_photographer(self.svc)
        booking = self.svc.convert_waitlist(
            entry["id"], photographer_id=person["id"])
        self.assertEqual(booking["status"], "booked")
        converted = self.svc.list_waitlist(status="converted")
        self.assertEqual(converted[0]["booking_id"], booking["id"])

    def test_waitlist_convert_twice_rejected(self):
        entry = self.svc.add_waitlist(self.client["id"],
                                      preferred_date="2027-01-04")
        from helpers import add_photographer
        person = add_photographer(self.svc)
        self.svc.convert_waitlist(entry["id"],
                                  photographer_id=person["id"])
        with self.assertRaises(ConflictError):
            self.svc.convert_waitlist(entry["id"],
                                      photographer_id=person["id"])

    def test_waitlist_update_cannot_convert_directly(self):
        entry = self.svc.add_waitlist(self.client["id"])
        with self.assertRaises(ValidationError):
            self.svc.update_waitlist(entry["id"], status="converted")

    def test_contract_sign_syncs_booking_flag(self):
        booking = add_booking(self.svc, client=self.client)
        contract = self.svc.add_contract(
            self.client["id"], kind="contract",
            booking_id=booking["id"], status="pending")
        self.assertEqual(
            self.svc.get_booking(booking["id"])["contract_signed"], 0)
        self.svc.set_contract_status(contract["id"], "signed")
        self.assertEqual(
            self.svc.get_booking(booking["id"])["contract_signed"], 1)

    def test_model_release_syncs_client(self):
        booking = add_booking(self.svc, client=self.client)
        self.svc.add_contract(self.client["id"], kind="model-release",
                              booking_id=booking["id"], status="signed")
        self.assertEqual(
            self.svc.get_client(self.client["id"])["model_release"],
            "signed")

    def test_delete_signed_contract_clears_flag(self):
        booking = add_booking(self.svc, client=self.client)
        contract = self.svc.add_contract(
            self.client["id"], kind="contract",
            booking_id=booking["id"], status="signed")
        self.svc.delete_contract(contract["id"])
        self.assertEqual(
            self.svc.get_booking(booking["id"])["contract_signed"], 0)


if __name__ == "__main__":
    unittest.main()
