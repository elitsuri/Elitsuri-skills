"""Payments, schedules, invoices, refunds/cancellation, staff, rentals."""
from helpers import ConflictError, ValidationError, WeddingTestCase


class TestPayments(WeddingTestCase):
    def test_add_client_payment(self):
        payment = self.svc.add_payment(self.wedding["id"],
                                       amount_cents=50000,
                                       due_on="2026-03-01")
        self.assertEqual(payment["kind"], "client")
        self.assertEqual(payment["paid_on"], "")

    def test_zero_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"], amount_cents=0)

    def test_vendor_payment_needs_booking(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"], kind="vendor",
                                 amount_cents=1000)

    def test_client_payment_with_booking_rejected(self):
        booking = self.book()
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"], kind="client",
                                 amount_cents=1000,
                                 vendor_booking_id=booking["id"])

    def test_bad_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"], amount_cents=1000,
                                 method="barter")

    def test_record_payment(self):
        payment = self.svc.add_payment(self.wedding["id"],
                                       amount_cents=50000)
        paid = self.svc.record_payment(payment["id"],
                                       paid_on="2026-02-05",
                                       method="card")
        self.assertEqual(paid["paid_on"], "2026-02-05")
        self.assertEqual(paid["method"], "card")

    def test_record_payment_twice_rejected(self):
        payment = self.svc.add_payment(self.wedding["id"],
                                       amount_cents=50000)
        self.svc.record_payment(payment["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(payment["id"])

    def test_overdue_payments(self):
        self.svc.add_payment(self.wedding["id"], amount_cents=1000,
                             due_on="2026-01-15")
        self.svc.add_payment(self.wedding["id"], amount_cents=1000,
                             due_on="2026-03-01")
        paid = self.svc.add_payment(self.wedding["id"], amount_cents=1000,
                                    due_on="2026-01-01")
        self.svc.record_payment(paid["id"])
        overdue = self.svc.overdue_payments()
        self.assertEqual(len(overdue), 1)
        self.assertEqual(overdue[0]["days_overdue"], 18)

    def test_payment_totals(self):
        self.book()  # vendor 200000 scheduled
        client = self.svc.add_payment(self.wedding["id"],
                                      amount_cents=180000)
        self.svc.record_payment(client["id"])
        self.svc.add_payment(self.wedding["id"], amount_cents=420000)
        totals = self.svc.payment_totals(self.wedding["id"])
        self.assertEqual(totals["client"]["paid_cents"], 180000)
        self.assertEqual(totals["client"]["outstanding_cents"], 420000)
        self.assertEqual(totals["vendor"]["scheduled_cents"], 200000)
        self.assertEqual(totals["client_net_cents"], 180000)


class TestClientSchedule(WeddingTestCase):
    def test_schedule_split_exact(self):
        created = self.svc.client_payment_schedule(self.wedding["id"])
        amounts = [(p["label"], p["amount_cents"]) for p in created]
        # 600000 total, 30% deposit, 2 installments + final.
        self.assertEqual(amounts, [("deposit", 180000),
                                   ("installment", 140000),
                                   ("installment", 140000),
                                   ("final", 140000)])
        self.assertEqual(sum(a for _, a in amounts), 600000)

    def test_schedule_remainder_in_final(self):
        wedding = self.make_wedding(package_price_cents=100001,
                                    wedding_date="2026-10-03")
        created = self.svc.client_payment_schedule(
            wedding["id"], deposit_percent=33, installments=2)
        self.assertEqual(sum(p["amount_cents"] for p in created), 100001)
        self.assertEqual(created[0]["amount_cents"], 33000)

    def test_schedule_final_due_before_wedding(self):
        created = self.svc.client_payment_schedule(self.wedding["id"])
        final = [p for p in created if p["label"] == "final"][0]
        self.assertEqual(final["due_on"], "2026-08-29")  # 14d before

    def test_schedule_twice_rejected(self):
        self.svc.client_payment_schedule(self.wedding["id"])
        with self.assertRaises(ConflictError):
            self.svc.client_payment_schedule(self.wedding["id"])

    def test_schedule_needs_price(self):
        wedding = self.make_wedding(package_price_cents=0,
                                    wedding_date="2026-10-03")
        with self.assertRaises(ValidationError):
            self.svc.client_payment_schedule(wedding["id"])

    def test_schedule_no_installments(self):
        created = self.svc.client_payment_schedule(
            self.wedding["id"], installments=0)
        self.assertEqual([p["label"] for p in created],
                         ["deposit", "final"])


class TestInvoices(WeddingTestCase):
    def test_create_invoice_sequential_numbers(self):
        first = self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "Deposit", "quantity": 1,
              "unit_cents": 180000}])
        second = self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "Installment", "quantity": 1,
              "unit_cents": 140000}])
        self.assertEqual(first["number"], "INV-0001")
        self.assertEqual(second["number"], "INV-0002")

    def test_invoice_vat_math(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "Planning", "quantity": 2,
              "unit_cents": 50000, "vat_bps": 2000},
             {"description": "Travel", "quantity": 1,
              "unit_cents": 10000, "vat_bps": 0}])
        self.assertEqual(invoice["subtotal_cents"], 110000)
        self.assertEqual(invoice["vat_cents"], 20000)
        self.assertEqual(invoice["total_cents"], 130000)
        self.assertEqual(len(invoice["lines"]), 2)

    def test_invoice_due_date_default(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "X", "unit_cents": 1000}],
            issued_on="2026-02-02")
        self.assertEqual(invoice["due_on"], "2026-02-16")

    def test_invoice_needs_lines(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(self.wedding["id"], [])

    def test_invoice_bad_quantity(self):
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(
                self.wedding["id"],
                [{"description": "X", "quantity": 0, "unit_cents": 100}])

    def test_invoice_status_flow(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"], [{"description": "X", "unit_cents": 100}])
        paid = self.svc.set_invoice_status(invoice["id"], "paid")
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(len(self.svc.list_invoices(status="paid")), 1)

    def test_void_invoice_cannot_reopen(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"], [{"description": "X", "unit_cents": 100}])
        self.svc.set_invoice_status(invoice["id"], "void")
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "open")


class TestCancellationRefunds(WeddingTestCase):
    def _paid_wedding(self, wedding_date, paid=200000):
        wedding = self.make_wedding(wedding_date=wedding_date)
        payment = self.svc.add_payment(wedding["id"],
                                       amount_cents=paid)
        self.svc.record_payment(payment["id"], paid_on="2026-02-01")
        return wedding

    def test_cancel_far_out_full_refund(self):
        wedding = self._paid_wedding("2026-12-12")  # >180 days
        result = self.svc.cancel_wedding(wedding["id"],
                                         cancelled_on="2026-02-02")
        self.assertEqual(result["refund_percent"], 100)
        self.assertEqual(result["refund"]["amount_cents"], 200000)
        self.assertEqual(result["wedding"]["status"], "cancelled")

    def test_cancel_100_days_75_percent(self):
        wedding = self._paid_wedding("2026-05-13")
        result = self.svc.cancel_wedding(wedding["id"],
                                         cancelled_on="2026-02-02")
        self.assertEqual(result["days_before"], 100)
        self.assertEqual(result["refund"]["amount_cents"], 150000)

    def test_cancel_last_minute_no_refund(self):
        wedding = self._paid_wedding("2026-02-09")
        result = self.svc.cancel_wedding(wedding["id"],
                                         cancelled_on="2026-02-02")
        self.assertEqual(result["refund_percent"], 0)
        self.assertIsNone(result["refund"])

    def test_cancel_completed_rejected(self):
        wedding = self.make_wedding(status="final-week")
        self.svc.set_wedding_status(wedding["id"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.cancel_wedding(wedding["id"])

    def test_manual_refund_capped_at_held(self):
        wedding = self._paid_wedding("2026-09-12", paid=50000)
        refund = self.svc.add_refund(wedding["id"], 20000,
                                     reason="goodwill")
        self.assertEqual(refund["amount_cents"], 20000)
        with self.assertRaises(ValidationError):
            self.svc.add_refund(wedding["id"], 40000)
        totals = self.svc.payment_totals(wedding["id"])
        self.assertEqual(totals["client_net_cents"], 30000)


class TestStaff(WeddingTestCase):
    def test_add_staff(self):
        member = self.svc.add_staff("Tom Becker", role="coordinator",
                                    hourly_rate_cents=3200)
        self.assertEqual(member["role"], "coordinator")

    def test_bad_role_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", role="boss")

    def test_assign_with_commission(self):
        assignment = self.svc.assign_staff(
            self.wedding["id"], self.staff["id"], hours_x100=1000)
        # 5% of 600000 package = 30000 commission.
        self.assertEqual(assignment["commission_cents"], 30000)
        listed = self.svc.list_assignments(self.wedding["id"])[0]
        # 10h * 6000 + 30000 = 90000.
        self.assertEqual(listed["pay_cents"], 90000)
        self.assertEqual(listed["staff_name"], "Ruth Callahan")

    def test_assign_shift_hours_derived(self):
        assignment = self.svc.assign_staff(
            self.wedding["id"], self.staff["id"],
            shift_starts_at="2026-09-12T09:00:00+00:00",
            shift_ends_at="2026-09-12T17:30:00+00:00")
        self.assertEqual(assignment["hours_x100"], 850)

    def test_assign_overlapping_shift_rejected(self):
        self.svc.assign_staff(
            self.wedding["id"], self.staff["id"],
            shift_starts_at="2026-09-12T09:00:00+00:00",
            shift_ends_at="2026-09-12T17:00:00+00:00")
        other = self.make_wedding(wedding_date="2026-09-12")
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(
                other["id"], self.staff["id"],
                shift_starts_at="2026-09-12T12:00:00+00:00",
                shift_ends_at="2026-09-12T20:00:00+00:00")

    def test_assign_same_staff_twice_rejected(self):
        self.svc.assign_staff(self.wedding["id"], self.staff["id"])
        with self.assertRaises(ValidationError):
            self.svc.assign_staff(self.wedding["id"], self.staff["id"])

    def test_payroll_aggregation(self):
        self.svc.assign_staff(self.wedding["id"], self.staff["id"],
                              hours_x100=1000)
        other = self.make_wedding(wedding_date="2026-10-03",
                                  package_price_cents=400000)
        self.svc.assign_staff(other["id"], self.staff["id"],
                              hours_x100=500)
        payroll = self.svc.payroll()
        self.assertEqual(len(payroll), 1)
        self.assertEqual(payroll[0]["assignments"], 2)
        self.assertEqual(payroll[0]["hours_x100"], 1500)
        # pay: (60000+30000) + (30000+20000)
        self.assertEqual(payroll[0]["pay_cents"], 140000)
        self.assertEqual(payroll[0]["commission_cents"], 50000)


class TestInventory(WeddingTestCase):
    def setUp(self):
        super().setUp()
        self.arch = self.svc.add_item("DEC-ARCH", "Ceremony arch",
                                      category="ceremony", quantity=2,
                                      replacement_cents=45000)

    def test_add_item(self):
        self.assertEqual(self.arch["quantity"], 2)

    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_item("DEC-ARCH", "Another arch")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_item("X-1", "Thing", category="vehicles")

    def test_reserve_item(self):
        reservation = self.svc.reserve_item(self.wedding["id"],
                                            self.arch["id"], quantity=1)
        self.assertEqual(reservation["reserved_on"], "2026-09-12")
        self.assertEqual(reservation["status"], "reserved")

    def test_reserve_over_stock_same_date(self):
        self.svc.reserve_item(self.wedding["id"], self.arch["id"],
                              quantity=2)
        other = self.make_wedding()  # same date
        with self.assertRaises(ConflictError):
            self.svc.reserve_item(other["id"], self.arch["id"],
                                  quantity=1)

    def test_reserve_other_date_ok(self):
        self.svc.reserve_item(self.wedding["id"], self.arch["id"],
                              quantity=2)
        other = self.make_wedding(wedding_date="2026-10-03")
        reservation = self.svc.reserve_item(other["id"],
                                            self.arch["id"], quantity=2)
        self.assertEqual(reservation["quantity"], 2)

    def test_return_with_damage_fee(self):
        reservation = self.svc.reserve_item(self.wedding["id"],
                                            self.arch["id"], quantity=2)
        returned = self.svc.return_item(reservation["id"],
                                        damaged_qty=1)
        self.assertEqual(returned["returned_qty"], 1)
        self.assertEqual(returned["damage_fee_cents"], 45000)
        self.assertEqual(returned["status"], "returned")

    def test_return_lost_reduces_stock(self):
        reservation = self.svc.reserve_item(self.wedding["id"],
                                            self.arch["id"], quantity=2)
        self.svc.return_item(reservation["id"], lost_qty=1)
        self.assertEqual(self.svc.get_item(self.arch["id"])["quantity"],
                         1)

    def test_return_more_than_reserved_rejected(self):
        reservation = self.svc.reserve_item(self.wedding["id"],
                                            self.arch["id"], quantity=1)
        with self.assertRaises(ValidationError):
            self.svc.return_item(reservation["id"], returned_qty=1,
                                 damaged_qty=1)

    def test_return_twice_rejected(self):
        reservation = self.svc.reserve_item(self.wedding["id"],
                                            self.arch["id"], quantity=1)
        self.svc.return_item(reservation["id"])
        with self.assertRaises(ConflictError):
            self.svc.return_item(reservation["id"])

    def test_list_reservations(self):
        self.svc.reserve_item(self.wedding["id"], self.arch["id"],
                              quantity=1)
        rows = self.svc.list_reservations(self.wedding["id"])
        self.assertEqual(rows[0]["item_name"], "Ceremony arch")
