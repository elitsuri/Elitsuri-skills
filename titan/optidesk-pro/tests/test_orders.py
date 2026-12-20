import unittest
from datetime import date, timedelta

from optidesk.errors import ConflictError, NotFoundError, ValidationError
from optidesk.services import OptiService
from optidesk.store import Store


class OrderTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = OptiService(self.store)
        self.customer = self.svc.add_customer("Alice Example")
        self.rx = self.svc.add_prescription(
            self.customer, "-2.50", "-2.75", r_cyl="-0.75", r_axis=180,
            issued_on="2026-01-01")
        self.frame = self.svc.add_frame(
            "Brand", "Model", 54900, cost_agorot=21000, stock_qty=2)
        self.lens = self.svc.add_lens("Single 1.60", 39900)
        self.lab = self.svc.add_supplier("Demo Lab", kind="lab")

    def tearDown(self):
        self.store.close()

    def make_order(self, **kwargs):
        kwargs.setdefault("prescription_id", self.rx)
        kwargs.setdefault("frame_id", self.frame)
        kwargs.setdefault("lens_id", self.lens)
        return self.svc.create_order(self.customer, **kwargs)

    def deliver(self, order_id):
        for status in ("sent_to_lab", "in_production", "ready",
                       "delivered"):
            self.svc.set_order_status(order_id, status)


class OrderCreationTests(OrderTestCase):
    def test_totals_gross_vat_inclusive(self):
        order = self.make_order(
            extras=[{"description": "Case", "qty": 1,
                     "unit_price_agorot": 4900}])
        # 54900 + 2*39900 + 4900 = 139600 gross
        self.assertEqual(order["gross_agorot"], 139600)
        self.assertEqual(order["net_agorot"] + order["vat_agorot"],
                         139600)
        self.assertEqual(order["balance_agorot"], 139600)
        self.assertEqual(order["status"], "draft")

    def test_totals_vat_exclusive(self):
        order = self.svc.create_order(
            self.customer, frame_id=self.frame, lens_id=None, lens_qty=0,
            vat_inclusive=False)
        self.assertEqual(order["net_agorot"], 54900)
        self.assertEqual(order["vat_agorot"], 9882)
        self.assertEqual(order["gross_agorot"], 64782)

    def test_discount_applied(self):
        order = self.make_order(discount_agorot=10000)
        self.assertEqual(order["gross_agorot"],
                         54900 + 2 * 39900 - 10000)

    def test_discount_too_big_rejected_and_stock_kept(self):
        with self.assertRaises(ValidationError):
            self.make_order(discount_agorot=10**9)
        self.assertEqual(self.svc.get_frame(self.frame)["stock_qty"], 2)

    def test_frame_reserved_from_stock(self):
        order = self.make_order()
        self.assertEqual(self.svc.get_frame(self.frame)["stock_qty"], 1)
        movements = self.svc.list_stock_movements(self.frame)
        self.assertEqual(movements[-1]["reason"], "reservation")
        self.assertEqual(movements[-1]["order_id"], order["id"])

    def test_out_of_stock_frame_conflicts(self):
        self.make_order()
        self.make_order()
        with self.assertRaises(ConflictError):
            self.make_order()

    def test_deposit_recorded(self):
        order = self.make_order(deposit_agorot=50000,
                                deposit_method="card")
        self.assertEqual(order["paid_agorot"], 50000)
        payments = self.svc.list_payments(order["id"])
        self.assertEqual(payments[0]["kind"], "deposit")

    def test_deposit_over_total_rejected(self):
        with self.assertRaises(ConflictError):
            self.make_order(deposit_agorot=10**7)

    def test_prescription_of_other_customer_rejected(self):
        other = self.svc.add_customer("Bob Example")
        with self.assertRaises(ConflictError):
            self.svc.create_order(other, prescription_id=self.rx)

    def test_missing_records(self):
        with self.assertRaises(NotFoundError):
            self.svc.create_order(999)
        with self.assertRaises(NotFoundError):
            self.svc.create_order(self.customer, frame_id=999)
        with self.assertRaises(NotFoundError):
            self.svc.create_order(self.customer, lens_id=999)

    def test_lens_qty_rules(self):
        with self.assertRaises(ValidationError):
            self.svc.create_order(self.customer, lens_id=self.lens,
                                  lens_qty=0)
        with self.assertRaises(ValidationError):
            self.svc.create_order(self.customer, lens_qty=1)

    def test_extras_validation(self):
        with self.assertRaises(ValidationError):
            self.make_order(extras=[{"description": "", "qty": 1,
                                     "unit_price_agorot": 100}])
        with self.assertRaises(ValidationError):
            self.make_order(extras=[{"description": "Case", "qty": 0,
                                     "unit_price_agorot": 100}])

    def test_price_snapshot_immune_to_catalog_change(self):
        order = self.make_order()
        self.store.conn.execute(
            "UPDATE frames SET price_agorot = 1 WHERE id = ?",
            (self.frame,))
        self.assertEqual(self.svc.get_order(order["id"])["gross_agorot"],
                         order["gross_agorot"])


class OrderLifecycleTests(OrderTestCase):
    def test_happy_path_and_warranty_created(self):
        order = self.make_order()
        self.deliver(order["id"])
        row = self.svc.get_order(order["id"])
        self.assertEqual(row["status"], "delivered")
        self.assertEqual(row["delivered_on"], date.today().isoformat())
        warranty = self.svc.get_warranty(order["id"])
        self.assertEqual(warranty["frame_months"], 12)
        self.assertEqual(warranty["lens_months"], 24)

    def test_illegal_transitions_rejected(self):
        order = self.make_order()
        for target in ("in_production", "ready", "delivered", "draft"):
            with self.assertRaises(ConflictError):
                self.svc.set_order_status(order["id"], target)
        self.svc.set_order_status(order["id"], "sent_to_lab")
        with self.assertRaises(ConflictError):
            self.svc.set_order_status(order["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.set_order_status(order["id"], "draft")

    def test_ready_cannot_cancel_or_go_back(self):
        order = self.make_order()
        for status in ("sent_to_lab", "in_production", "ready"):
            self.svc.set_order_status(order["id"], status)
        with self.assertRaises(ConflictError):
            self.svc.set_order_status(order["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.set_order_status(order["id"], "in_production")

    def test_delivered_is_terminal(self):
        order = self.make_order()
        self.deliver(order["id"])
        for target in ("cancelled", "ready", "sent_to_lab"):
            with self.assertRaises(ConflictError):
                self.svc.set_order_status(order["id"], target)

    def test_cancel_releases_frame(self):
        order = self.make_order()
        self.assertEqual(self.svc.get_frame(self.frame)["stock_qty"], 1)
        self.svc.set_order_status(order["id"], "cancelled")
        self.assertEqual(self.svc.get_frame(self.frame)["stock_qty"], 2)
        movements = self.svc.list_stock_movements(self.frame)
        self.assertEqual(movements[-1]["reason"], "release")

    def test_cancel_with_deposit_refused_until_refunded(self):
        order = self.make_order(deposit_agorot=10000)
        with self.assertRaises(ConflictError):
            self.svc.set_order_status(order["id"], "cancelled")
        self.svc.record_refund(order["id"], 10000)
        self.svc.set_order_status(order["id"], "cancelled")
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "cancelled")

    def test_unknown_status_rejected(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            self.svc.set_order_status(order["id"], "shipped")


class PaymentTests(OrderTestCase):
    def test_partial_then_full_payment(self):
        order = self.make_order()
        self.svc.record_payment(order["id"], 10000, method="card")
        row = self.svc.get_order(order["id"])
        self.assertEqual(row["balance_agorot"],
                         order["gross_agorot"] - 10000)
        self.svc.record_payment(order["id"], row["balance_agorot"])
        self.assertEqual(self.svc.get_order(order["id"])["balance_agorot"],
                         0)

    def test_overpay_rejected(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.record_payment(order["id"],
                                    order["gross_agorot"] + 1)

    def test_refund_capped_at_paid(self):
        order = self.make_order(deposit_agorot=10000)
        with self.assertRaises(ConflictError):
            self.svc.record_refund(order["id"], 10001)
        self.svc.record_refund(order["id"], 4000)
        payments = self.svc.list_payments(order["id"])
        self.assertEqual(payments[-1]["amount_agorot"], -4000)
        self.assertEqual(self.svc.get_order(order["id"])["paid_agorot"],
                         6000)

    def test_payment_on_cancelled_order_rejected(self):
        order = self.make_order()
        self.svc.set_order_status(order["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.record_payment(order["id"], 100)

    def test_bad_method_and_amount(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            self.svc.record_payment(order["id"], 100, method="barter")
        with self.assertRaises(ValidationError):
            self.svc.record_payment(order["id"], 0)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(order["id"], -100)


class LabOrderTests(OrderTestCase):
    def test_lab_lifecycle(self):
        order = self.make_order()
        lab_id = self.svc.create_lab_order(
            order["id"], self.lab, reference="LAB-1",
            expected_on="2027-01-10", cost_agorot=12000)
        row = self.svc.set_lab_order_status(lab_id, "sent",
                                            on_date="2027-01-04")
        self.assertEqual(row["sent_on"], "2027-01-04")
        self.svc.set_lab_order_status(lab_id, "in_production")
        row = self.svc.set_lab_order_status(lab_id, "received",
                                            on_date="2027-01-09")
        self.assertEqual(row["received_on"], "2027-01-09")

    def test_lab_illegal_transition(self):
        order = self.make_order()
        lab_id = self.svc.create_lab_order(order["id"], self.lab)
        with self.assertRaises(ConflictError):
            self.svc.set_lab_order_status(lab_id, "received")
        with self.assertRaises(ConflictError):
            self.svc.set_lab_order_status(lab_id, "in_production")

    def test_lab_order_on_delivered_order_rejected(self):
        order = self.make_order()
        self.deliver(order["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_lab_order(order["id"], self.lab)

    def test_lab_missing_supplier(self):
        order = self.make_order()
        with self.assertRaises(NotFoundError):
            self.svc.create_lab_order(order["id"], 999)


class WarrantyClaimTests(OrderTestCase):
    def test_claim_within_warranty(self):
        order = self.make_order()
        self.deliver(order["id"])
        claim = self.svc.open_warranty_claim(
            order["id"], "frame", "Hinge broke")
        self.svc.set_claim_status(claim, "approved")
        row = self.svc.set_claim_status(claim, "resolved")
        self.assertEqual(row["status"], "resolved")
        self.assertIsNotNone(row["resolved_on"])

    def test_claim_before_delivery_rejected(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.open_warranty_claim(order["id"], "frame", "Broke")

    def test_claim_after_frame_warranty_expired(self):
        order = self.make_order()
        self.deliver(order["id"])
        too_late = (date.today() + timedelta(days=400)).isoformat()
        with self.assertRaises(ConflictError):
            self.svc.open_warranty_claim(
                order["id"], "frame", "Hinge broke", opened_on=too_late)
        # Lens warranty (24 months) is still in force then.
        claim = self.svc.open_warranty_claim(
            order["id"], "lens", "Coating peeling", opened_on=too_late)
        self.assertGreater(claim, 0)

    def test_claim_illegal_transitions(self):
        order = self.make_order()
        self.deliver(order["id"])
        claim = self.svc.open_warranty_claim(
            order["id"], "lens", "Scratch")
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim, "resolved")
        self.svc.set_claim_status(claim, "rejected")
        with self.assertRaises(ConflictError):
            self.svc.set_claim_status(claim, "approved")

    def test_custom_warranty_months(self):
        order = self.make_order()
        for status in ("sent_to_lab", "in_production", "ready"):
            self.svc.set_order_status(order["id"], status)
        self.svc.set_order_status(
            order["id"], "delivered", frame_warranty_months=6,
            lens_warranty_months=36, delivered_on="2026-01-15")
        warranty = self.svc.get_warranty(order["id"])
        self.assertEqual(warranty["frame_expires_on"], "2026-07-15")
        self.assertEqual(warranty["lens_expires_on"], "2029-01-15")


class AppointmentTests(OrderTestCase):
    MONDAY = "2027-01-04"  # a Monday

    def setUp(self):
        super().setUp()
        self.optometrist = self.svc.add_optometrist("Dr Example")
        self.other_optometrist = self.svc.add_optometrist("Dr Second")
        self.room = self.svc.add_room("Exam Room 1")
        self.room2 = self.svc.add_room("Exam Room 2")
        self.exam = self.svc.add_exam_type("Full eye exam", 30, 15000)
        self.other_customer = self.svc.add_customer("Bob Example")

    def book(self, start="2027-01-04 10:00", **overrides):
        args = dict(customer_id=self.customer,
                    optometrist_id=self.optometrist,
                    exam_type_id=self.exam, room_id=self.room)
        args.update(overrides)
        return self.svc.book_appointment(start_at=start, **args)

    def test_book_and_list(self):
        appt = self.book()
        row = self.svc.get_appointment(appt)
        self.assertEqual(row["end_at"], "2027-01-04T10:30:00")
        self.assertEqual(len(self.svc.list_appointments()), 1)

    def test_optometrist_double_booking_rejected(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start="2027-01-04 10:15",
                      customer_id=self.other_customer, room_id=self.room2)

    def test_room_double_booking_rejected(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start="2027-01-04 10:15",
                      customer_id=self.other_customer,
                      optometrist_id=self.other_optometrist)

    def test_customer_double_booking_rejected(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start="2027-01-04 10:15",
                      optometrist_id=self.other_optometrist,
                      room_id=self.room2)

    def test_back_to_back_is_fine(self):
        self.book()
        self.book(start="2027-01-04 10:30",
                  customer_id=self.other_customer)

    def test_outside_working_hours_rejected(self):
        with self.assertRaises(ConflictError):
            self.book(start="2027-01-04 18:45")
        with self.assertRaises(ConflictError):
            self.book(start="2027-01-09 10:00")  # Saturday
        appt = self.book(start="2027-01-09 10:00",
                         enforce_working_hours=False)
        self.assertGreater(appt, 0)

    def test_room_required_for_exam(self):
        with self.assertRaises(ValidationError):
            self.svc.book_appointment(
                self.customer, self.optometrist, self.exam,
                "2027-01-04 12:00")

    def test_cancel_frees_slot(self):
        appt = self.book()
        self.svc.cancel_appointment(appt)
        self.book(customer_id=self.other_customer)

    def test_complete_future_rejected(self):
        appt = self.book(start="2999-01-04 10:00",
                         enforce_working_hours=False)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt)

    def test_complete_past_appointment(self):
        appt = self.book(start="2026-12-14 10:00")
        row = self.svc.complete_appointment(appt)
        self.assertEqual(row["status"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt)

    def test_no_show(self):
        appt = self.book(start="2026-12-14 10:00")
        self.assertEqual(self.svc.mark_no_show(appt)["status"], "no_show")

    def test_reschedule_with_conflict_check(self):
        self.book()
        second = self.book(start="2027-01-04 11:00",
                           customer_id=self.other_customer)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(second, "2027-01-04 10:15")
        row = self.svc.reschedule_appointment(second, "2027-01-04 12:00")
        self.assertEqual(row["start_at"], "2027-01-04T12:00:00")

    def test_waitlist_offer_and_promote(self):
        appt = self.book()
        waiting = self.svc.add_waitlist(
            self.other_customer, self.exam, self.MONDAY,
            optometrist_id=self.optometrist)
        self.svc.cancel_appointment(appt)
        offered = self.svc.list_waitlist(status="offered")
        self.assertEqual([r["id"] for r in offered], [waiting])
        new_appt = self.svc.promote_waitlist(
            waiting, "2027-01-04 10:00", self.optometrist,
            room_id=self.room)
        self.assertGreater(new_appt, 0)
        self.assertEqual(self.svc.list_waitlist(status="booked")[0]["id"],
                         waiting)


if __name__ == "__main__":
    unittest.main()
