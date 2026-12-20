"""Invoices/VAT, payments, refunds, private, workshops, retail,
prop rentals, payroll."""
from datetime import datetime

from helpers import ConflictError, ValidationError, YogaTestCase


class InvoiceTests(YogaTestCase):
    def test_vat_added_on_top_exact(self):
        self.svc.update_settings({"tax_rate_bps": "1700"})
        member = self.member()
        invoice = self.svc.create_invoice(member["id"], 10000)
        self.assertEqual(invoice["tax_cents"], 1700)
        self.assertEqual(invoice["total_cents"], 11700)
        odd = self.svc.create_invoice(member["id"], 9999)
        self.assertEqual(odd["tax_cents"], 1700)
        self.assertEqual(odd["total_cents"], 11699)

    def test_per_invoice_tax_override(self):
        member = self.member()
        invoice = self.svc.create_invoice(member["id"], 10000,
                                          tax_rate_bps=800)
        self.assertEqual(invoice["total_cents"], 10800)
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(member["id"], 100, tax_rate_bps=10001)

    def test_membership_invoice_uses_tax_setting(self):
        self.svc.update_settings({"tax_rate_bps": "1700"})
        _member, membership = self.enrolled()
        invoice = self.svc.get_invoice(membership["invoice_id"])
        self.assertEqual(invoice["subtotal_cents"], 45000)
        self.assertEqual(invoice["tax_cents"], 7650)
        self.assertEqual(invoice["total_cents"], 52650)

    def test_partial_payments_and_status(self):
        member, membership = self.enrolled()
        invoice_id = membership["invoice_id"]
        self.svc.record_payment(invoice_id, 20000, method="card")
        invoice = self.svc.get_invoice(invoice_id)
        self.assertEqual(invoice["status"], "open")
        self.assertEqual(invoice["balance_cents"], 25000)
        self.svc.record_payment(invoice_id, 25000)
        invoice = self.svc.get_invoice(invoice_id)
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["balance_cents"], 0)
        self.assertTrue(member["id"])

    def test_overpayment_rejected(self):
        _member, membership = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.record_payment(membership["invoice_id"], 45001)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(membership["invoice_id"], 0)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(membership["invoice_id"], 100,
                                    method="bitcoin")

    def test_refund_capped_at_cash_paid(self):
        _member, membership = self.enrolled()
        self.svc.record_payment(membership["invoice_id"], 10000)
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(membership["invoice_id"], 10001)
        result = self.svc.refund_payment(membership["invoice_id"], 4000)
        self.assertEqual(result["invoice"]["refundable_cents"], 6000)
        self.assertEqual(result["invoice"]["balance_cents"], 39000)

    def test_void_only_unpaid(self):
        member = self.member()
        invoice = self.svc.create_invoice(member["id"], 5000)
        voided = self.svc.void_invoice(invoice["id"])
        self.assertEqual(voided["status"], "void")
        with self.assertRaises(ConflictError):
            self.svc.record_payment(invoice["id"], 100)
        paid = self.svc.create_invoice(member["id"], 5000)
        self.svc.record_payment(paid["id"], 100)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(paid["id"])

    def test_write_off(self):
        member = self.member()
        invoice = self.svc.create_invoice(member["id"], 5000)
        self.svc.record_payment(invoice["id"], 2000)
        written = self.svc.write_off_invoice(invoice["id"])
        self.assertEqual(written["status"], "written_off")
        self.assertEqual(written["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.write_off_invoice(invoice["id"])

    def test_member_balance(self):
        member, membership = self.enrolled()
        self.svc.record_payment(membership["invoice_id"], 45000)
        self.svc.create_invoice(member["id"], 3000)
        balance = self.svc.member_balance(member["id"])
        self.assertEqual(balance["balance_cents"], 3000)
        self.assertEqual(balance["open_invoice_count"], 1)
        self.assertEqual(balance["total_paid_cents"], 45000)

    def test_due_before_issued_rejected(self):
        member = self.member()
        with self.assertRaises(ValidationError):
            self.svc.create_invoice(member["id"], 100,
                                    issued_on="2026-02-02",
                                    due_on="2026-02-01")


class PrivateWorkshopTests(YogaTestCase):
    def test_private_session_invoice_and_complete(self):
        member, _m = self.enrolled()
        private = self.svc.book_private_session(
            member["id"], self.noa["id"], self.reformer_room["id"],
            "2026-02-04T10:00", focus="pilates_reformer",
            price_cents=25000)
        invoice = self.svc.get_invoice(private["invoice_id"])
        self.assertEqual(invoice["total_cents"], 25000)
        self.assertEqual(invoice["kind"], "private")
        with self.assertRaises(ConflictError):
            self.svc.complete_private_session(
                private["id"], now=datetime(2026, 2, 4, 10, 30))
        done = self.svc.complete_private_session(
            private["id"], now=datetime(2026, 2, 4, 11, 0))
        self.assertEqual(done["status"], "completed")

    def test_private_safety_and_specialty(self):
        member, _m = self.enrolled()
        with self.assertRaises(ConflictError):  # reformer in plain room
            self.svc.book_private_session(
                member["id"], self.noa["id"], self.plain["id"],
                "2026-02-04T10:00", focus="pilates_reformer")
        with self.assertRaises(ConflictError):  # Maya does not teach it
            self.svc.book_private_session(
                member["id"], self.maya["id"], self.reformer_room["id"],
                "2026-02-04T10:00", focus="pilates_reformer")

    def test_private_cancel_free_voids_late_stands(self):
        member, _m = self.enrolled()
        private = self.svc.book_private_session(
            member["id"], self.maya["id"], self.sun["id"],
            "2026-02-04T10:00", price_cents=20000)
        result = self.svc.cancel_private_session(
            private["id"], now=datetime(2026, 2, 2, 9, 0))
        self.assertEqual(result["cancellation_outcome"], "free")
        self.assertEqual(result["invoice"], "voided_unpaid")
        late = self.svc.book_private_session(
            member["id"], self.maya["id"], self.sun["id"],
            "2026-02-04T12:00", price_cents=20000)
        result = self.svc.cancel_private_session(
            late["id"], now=datetime(2026, 2, 4, 10, 0))
        self.assertEqual(result["cancellation_outcome"], "late")
        self.assertEqual(result["invoice"], "late_cancel_invoice_stands")

    def test_workshop_tickets_and_oversell(self):
        workshop = self.svc.add_workshop(
            "Arm Balance Lab", self.adam["id"], self.loft["id"],
            "2026-02-07T10:00", class_type="aerial", capacity=4,
            price_cents=12000)
        member, _m = self.enrolled()
        ticket = self.svc.sell_workshop_tickets(
            workshop["id"], 3, member_id=member["id"])
        self.assertEqual(ticket["total_cents"], 36000)
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(
                workshop["id"], 2, buyer_name="Walk In")
        self.svc.sell_workshop_tickets(workshop["id"], 1,
                                       buyer_name="Walk In")
        self.assertEqual(
            self.svc.get_workshop(workshop["id"])["places_left"], 0)

    def test_workshop_safety(self):
        with self.assertRaises(ConflictError):  # aerial over rig count
            self.svc.add_workshop(
                "Big Aerial", self.adam["id"], self.loft["id"],
                "2026-02-07T10:00", class_type="aerial", capacity=8)

    def test_ticket_cancel_refund_rules(self):
        workshop = self.svc.add_workshop(
            "Yin Evening", self.maya["id"], self.sun["id"],
            "2026-02-07T18:00", class_type="yin", capacity=10,
            price_cents=8000)
        member, _m = self.enrolled()
        ticket = self.svc.sell_workshop_tickets(
            workshop["id"], 1, member_id=member["id"])
        self.svc.record_payment(ticket["invoice_id"], 8000)
        with self.assertRaises(ConflictError):
            self.svc.cancel_workshop_ticket(ticket["id"])
        cancelled = self.svc.cancel_workshop_ticket(ticket["id"],
                                                    refund=True)
        self.assertEqual(cancelled["status"], "refunded")
        self.assertEqual(
            self.svc.get_workshop(workshop["id"])["places_left"], 10)

    def test_workshop_cancel_surfaces_outstanding(self):
        workshop = self.svc.add_workshop(
            "Yin Evening", self.maya["id"], self.sun["id"],
            "2026-02-07T18:00", class_type="yin", capacity=10,
            price_cents=8000)
        member, _m = self.enrolled()
        ticket = self.svc.sell_workshop_tickets(
            workshop["id"], 2, member_id=member["id"])
        self.svc.record_payment(ticket["invoice_id"], 16000)
        result = self.svc.set_workshop_status(workshop["id"],
                                              "cancelled")
        self.assertEqual(len(result["outstanding_tickets"]), 1)
        self.assertEqual(
            result["outstanding_tickets"][0]["refundable_cents"], 16000)
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(workshop["id"], 1,
                                           buyer_name="Late")


class RetailTests(YogaTestCase):
    def _product(self, **kwargs):
        defaults = dict(sku="MAT-1", name="Pro Mat", price_cents=24900,
                        category="mat", stock_qty=5, low_stock_qty=2)
        defaults.update(kwargs)
        return self.svc.add_product(**defaults)

    def test_sale_decrements_stock_and_invoices(self):
        product = self._product()
        member = self.member()
        sale = self.svc.sell_products([(product["id"], 2)],
                                      member_id=member["id"])
        self.assertEqual(sale["total_cents"], 49800)
        self.assertEqual(self.svc.get_product(product["id"])
                         ["stock_qty"], 3)
        invoice = self.svc.get_invoice(sale["invoice_id"])
        self.assertEqual(invoice["kind"], "retail")

    def test_sale_oversell_and_inactive(self):
        product = self._product()
        with self.assertRaises(ConflictError):
            self.svc.sell_products([(product["id"], 6)],
                                   buyer_name="Walk In")
        self.svc.update_product(product["id"], active=False)
        with self.assertRaises(ConflictError):
            self.svc.sell_products([(product["id"], 1)],
                                   buyer_name="Walk In")

    def test_duplicate_sku_and_low_stock(self):
        product = self._product(stock_qty=2)
        self.assertTrue(product["low_stock"])
        with self.assertRaises(ConflictError):
            self._product()
        self.assertEqual(len(self.svc.list_products(
            low_stock_only=True)), 1)

    def test_sale_needs_buyer_and_items(self):
        product = self._product()
        with self.assertRaises(ValidationError):
            self.svc.sell_products([], buyer_name="X")
        with self.assertRaises(ValidationError):
            self.svc.sell_products([(product["id"], 1)])

    def test_sale_merges_duplicate_lines(self):
        product = self._product()
        sale = self.svc.sell_products(
            [(product["id"], 1), {"product_id": product["id"],
                                  "quantity": 2}],
            buyer_name="Walk In")
        self.assertEqual(len(sale["items"]), 1)
        self.assertEqual(sale["items"][0]["quantity"], 3)


class RentalTests(YogaTestCase):
    def test_rent_and_return_clean(self):
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "mat",
                                    rented_on="2026-02-02",
                                    due_on="2026-02-03")
        self.assertEqual(rental["deposit_cents"], 2000)
        invoice = self.svc.get_invoice(rental["rental_invoice_id"])
        self.assertEqual(invoice["total_cents"], 500)
        props = {p["kind"]: p for p in self.svc.list_prop_types()}
        self.assertEqual(props["mat"]["available"], 19)
        returned = self.svc.return_prop(rental["id"],
                                        returned_on="2026-02-03")
        self.assertEqual(returned["status"], "returned")
        self.assertEqual(returned["deposit_refunded_cents"], 2000)
        self.assertEqual(returned["fees_cents"], 0)

    def test_late_and_damage_fees_from_deposit(self):
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "mat",
                                    rented_on="2026-02-02",
                                    due_on="2026-02-03")
        returned = self.svc.return_prop(
            rental["id"], returned_on="2026-02-05",
            damage_fee_cents=1000, damage_notes="Torn corner.")
        # 2 late days * 300 + 1000 damage = 1600, all from deposit.
        self.assertEqual(returned["fees_cents"], 1600)
        self.assertEqual(returned["deposit_applied_cents"], 1600)
        self.assertEqual(returned["deposit_refunded_cents"], 400)
        fee_invoice = self.svc.get_invoice(returned["fee_invoice_id"])
        self.assertEqual(fee_invoice["status"], "paid")
        self.assertEqual(fee_invoice["refundable_cents"], 0)

    def test_fees_beyond_deposit_leave_balance(self):
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "towel",
                                    rented_on="2026-02-02",
                                    due_on="2026-02-03")
        returned = self.svc.return_prop(
            rental["id"], returned_on="2026-02-03",
            damage_fee_cents=5000)
        fee_invoice = self.svc.get_invoice(returned["fee_invoice_id"])
        self.assertEqual(fee_invoice["balance_cents"], 4000)
        self.assertEqual(returned["deposit_refunded_cents"], 0)

    def test_lost_prop(self):
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "bolster",
                                    rented_on="2026-02-02")
        returned = self.svc.return_prop(rental["id"],
                                        returned_on="2026-02-04",
                                        lost=True)
        self.assertEqual(returned["status"], "lost")
        self.assertGreaterEqual(returned["fees_cents"], 3000)

    def test_rental_availability_and_prop_admin(self):
        self.svc.update_prop_type("wheel", total_qty=1)
        member = self.member()
        self.svc.rent_prop(member["id"], "wheel",
                           rented_on="2026-02-02")
        with self.assertRaises(ConflictError):
            self.svc.rent_prop(member["id"], "wheel",
                               rented_on="2026-02-02")
        with self.assertRaises(ConflictError):
            self.svc.update_prop_type("wheel", total_qty=0)
        with self.assertRaises(ValidationError):
            self.svc.rent_prop(member["id"], "reformer",
                               rented_on="2026-02-02")

    def test_return_twice_rejected(self):
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "strap",
                                    rented_on="2026-02-02")
        self.svc.return_prop(rental["id"], returned_on="2026-02-02")
        with self.assertRaises(ConflictError):
            self.svc.return_prop(rental["id"], returned_on="2026-02-02")


class PayrollTests(YogaTestCase):
    def _completed_class(self, bookings=2):
        session = self.session()
        for _ in range(bookings):
            member, _m = self.enrolled()
            booking = self.svc.book(session["id"], member["id"])
            self.svc.mark_attendance(
                booking["id"], "present",
                now=datetime(2026, 2, 3, 18, 5))
        self.svc.complete_session(session["id"],
                                  now=datetime(2026, 2, 3, 19, 0))
        return session

    def test_payroll_per_class_plus_percent(self):
        self._completed_class(bookings=2)
        payroll = self.reports.instructor_payroll()
        self.assertEqual(len(payroll["lines"]), 1)
        line = payroll["lines"][0]
        # Revenue: 2 credits * 4500 = 9000; Maya: 15000 + 10% = 15900.
        self.assertEqual(line["revenue_cents"], 9000)
        self.assertEqual(line["per_class_cents"], 15000)
        self.assertEqual(line["revenue_share_cents"], 900)
        self.assertEqual(line["pay_cents"], 15900)
        self.assertEqual(payroll["total_pay_cents"], 15900)

    def test_payroll_only_completed(self):
        self.session()  # scheduled, not taught
        self.assertEqual(self.reports.instructor_payroll()["lines"], [])

    def test_payroll_private_and_workshop(self):
        member, _m = self.enrolled()
        private = self.svc.book_private_session(
            member["id"], self.adam["id"], self.plain["id"],
            "2026-02-04T10:00", focus="hatha", price_cents=20000)
        self.svc.complete_private_session(
            private["id"], now=datetime(2026, 2, 4, 11, 0))
        workshop = self.svc.add_workshop(
            "Aerial Intro", self.adam["id"], self.loft["id"],
            "2026-02-07T10:00", class_type="aerial", capacity=4,
            price_cents=10000)
        self.svc.sell_workshop_tickets(workshop["id"], 2,
                                       buyer_name="Walk In")
        self.svc.set_workshop_status(
            workshop["id"], "completed",
            now=datetime(2026, 2, 7, 12, 0))
        payroll = self.reports.instructor_payroll()
        kinds = {line["kind"]: line for line in payroll["lines"]}
        # Adam: 14000 + 20% of 20000 = 18000; workshop same math.
        self.assertEqual(kinds["private"]["pay_cents"], 18000)
        self.assertEqual(kinds["workshop"]["pay_cents"], 18000)

    def test_payroll_date_range(self):
        self._completed_class()
        payroll = self.reports.instructor_payroll(
            date_from="2026-03-01", date_to="2026-03-31")
        self.assertEqual(payroll["lines"], [])
