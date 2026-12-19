"""Tests for SalonService business operations."""

import os
import sys
import threading
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from salondesk import SalonService, Store  # noqa: E402
from salondesk.errors import ConflictError, NotFoundError, ValidationError  # noqa: E402

DAY = "2026-12-21"


class SalonTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.svc = SalonService(self.store)
        self.client = self.svc.add_client("Demo Client One",
                                          email="one@example.com")
        self.client2 = self.svc.add_client("Demo Client Two")
        self.stylist = self.svc.add_stylist("Demo Stylist Alpha")
        self.stylist2 = self.svc.add_stylist("Demo Stylist Beta",
                                             commission_bp=2500)
        self.service = self.svc.add_service("Haircut", 45, 12000, "hair")
        self.service2 = self.svc.add_service("Beard Trim", 30, 6000, "barber")
        self.station = self.svc.add_station("Station 1")
        self.station2 = self.svc.add_station("Station 2")

    def tearDown(self):
        self.store.close()

    def book(self, start=f"{DAY} 10:00", **overrides):
        args = dict(client_id=self.client, stylist_id=self.stylist,
                    service_id=self.service, station_id=self.station,
                    start=start)
        args.update(overrides)
        return self.svc.book_appointment(**args)


class TestClients(SalonTestCase):
    def test_add_and_get(self):
        row = self.svc.get_client(self.client)
        self.assertEqual(row["name"], "Demo Client One")
        self.assertEqual(row["active"], 1)

    def test_list_clients(self):
        self.assertEqual(len(self.svc.list_clients()), 2)

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("   ")

    def test_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("Demo Three", email="not-an-email")

    def test_bad_birthday_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_client("Demo Three", birthday="31/12/1990")

    def test_birthday_stored(self):
        cid = self.svc.add_client("Demo Three", birthday="1990-12-31")
        self.assertEqual(self.svc.get_client(cid)["birthday"], "1990-12-31")

    def test_get_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_client(9999)

    def test_get_client_bad_id_type(self):
        with self.assertRaises(ValidationError):
            self.svc.get_client("abc")

    def test_deactivate(self):
        self.svc.deactivate_client(self.client)
        self.assertEqual(self.svc.get_client(self.client)["active"], 0)
        self.assertEqual(len(self.svc.list_clients(active_only=True)), 1)
        self.assertEqual(len(self.svc.list_clients()), 2)

    def test_deactivate_unknown(self):
        with self.assertRaises(NotFoundError):
            self.svc.deactivate_client(9999)


class TestCatalog(SalonTestCase):
    def test_stylist_defaults(self):
        row = [s for s in self.svc.list_stylists()
               if s["id"] == self.stylist][0]
        self.assertEqual(row["role"], "stylist")
        self.assertEqual(row["commission_bp"], 3000)

    def test_commission_too_high(self):
        with self.assertRaises(ValidationError):
            self.svc.add_stylist("Demo X", commission_bp=10001)

    def test_commission_negative(self):
        with self.assertRaises(ValidationError):
            self.svc.add_stylist("Demo X", commission_bp=-1)

    def test_service_zero_duration_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Bad", 0, 1000)

    def test_service_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Bad", 30, -1)

    def test_service_free_allowed(self):
        sid = self.svc.add_service("Consultation", 15, 0)
        self.assertTrue(any(s["id"] == sid for s in self.svc.list_services()))

    def test_service_huge_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_service("Bad", 30, 10**12 + 1)

    def test_station_empty_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_station("")

    def test_lists(self):
        self.assertEqual(len(self.svc.list_stylists()), 2)
        self.assertEqual(len(self.svc.list_services()), 2)
        self.assertEqual(len(self.svc.list_stations()), 2)


class TestBooking(SalonTestCase):
    def test_book_snapshots_duration_and_price(self):
        appt = self.svc.get_appointment(self.book())
        self.assertEqual(appt["status"], "scheduled")
        self.assertEqual(appt["duration_min"], 45)
        self.assertEqual(appt["price_cents"], 12000)
        self.assertEqual(appt["start_at"], f"{DAY}T10:00:00")
        self.assertEqual(appt["end_at"], f"{DAY}T10:45:00")

    def test_stylist_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start=f"{DAY} 10:30", station_id=self.station2,
                      client_id=self.client2)

    def test_station_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(start=f"{DAY} 10:15", stylist_id=self.stylist2,
                      client_id=self.client2)

    def test_back_to_back_allowed(self):
        self.book()
        self.book(start=f"{DAY} 10:45", client_id=self.client2)

    def test_different_stylist_and_station_allowed(self):
        self.book()
        self.book(stylist_id=self.stylist2, station_id=self.station2,
                  client_id=self.client2)

    def test_cancelled_slot_frees_up(self):
        appt_id = self.book()
        self.svc.cancel_appointment(appt_id)
        self.book(client_id=self.client2)

    def test_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.book(client_id=9999)

    def test_unknown_stylist(self):
        with self.assertRaises(NotFoundError):
            self.book(stylist_id=9999)

    def test_unknown_service(self):
        with self.assertRaises(NotFoundError):
            self.book(service_id=9999)

    def test_unknown_station(self):
        with self.assertRaises(NotFoundError):
            self.book(station_id=9999)

    def test_inactive_client_cannot_book(self):
        self.svc.deactivate_client(self.client)
        with self.assertRaises(ConflictError):
            self.book()

    def test_inactive_stylist_cannot_book(self):
        self.store.conn.execute(
            "UPDATE stylists SET active = 0 WHERE id = ?", (self.stylist,))
        with self.assertRaises(ConflictError):
            self.book()

    def test_inactive_service_cannot_book(self):
        self.store.conn.execute(
            "UPDATE services SET active = 0 WHERE id = ?", (self.service,))
        with self.assertRaises(ConflictError):
            self.book()

    def test_inactive_station_cannot_book(self):
        self.store.conn.execute(
            "UPDATE stations SET active = 0 WHERE id = ?", (self.station,))
        with self.assertRaises(ConflictError):
            self.book()

    def test_bad_start_rejected(self):
        with self.assertRaises(ValidationError):
            self.book(start="tomorrow morning")

    def test_list_by_date_range(self):
        self.book()
        self.book(start="2026-12-22 10:00", client_id=self.client2)
        rows = self.svc.list_appointments(date_from=DAY, date_to=DAY)
        self.assertEqual(len(rows), 1)

    def test_list_by_status(self):
        appt_id = self.book()
        self.svc.cancel_appointment(appt_id)
        self.assertEqual(
            len(self.svc.list_appointments(status="cancelled")), 1)
        self.assertEqual(
            len(self.svc.list_appointments(status="scheduled")), 0)

    def test_list_bad_status(self):
        with self.assertRaises(ValidationError):
            self.svc.list_appointments(status="pending")

    def test_get_unknown_appointment(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_appointment(9999)


class TestRescheduleCancelNoShow(SalonTestCase):
    def test_reschedule_moves(self):
        appt_id = self.book()
        self.svc.reschedule_appointment(appt_id, f"{DAY} 14:00")
        appt = self.svc.get_appointment(appt_id)
        self.assertEqual(appt["start_at"], f"{DAY}T14:00:00")
        self.assertEqual(appt["end_at"], f"{DAY}T14:45:00")

    def test_reschedule_onto_own_slot_ok(self):
        appt_id = self.book()
        self.svc.reschedule_appointment(appt_id, f"{DAY} 10:15")

    def test_reschedule_conflict(self):
        self.book()
        other = self.book(start=f"{DAY} 12:00", client_id=self.client2)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(other, f"{DAY} 10:30")

    def test_reschedule_cancelled_rejected(self):
        appt_id = self.book()
        self.svc.cancel_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(appt_id, f"{DAY} 14:00")

    def test_cancel_twice_rejected(self):
        appt_id = self.book()
        self.svc.cancel_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.cancel_appointment(appt_id)

    def test_no_show_without_fee(self):
        appt_id = self.book()
        self.assertIsNone(self.svc.mark_no_show(appt_id))
        self.assertEqual(self.svc.get_appointment(appt_id)["status"], "no_show")
        self.assertEqual(self.svc.list_charges(), [])

    def test_no_show_with_fee_creates_charge(self):
        appt_id = self.book()
        charge_id = self.svc.mark_no_show(appt_id, fee_cents=5000)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual(charge["subtotal_cents"], 5000)
        self.assertEqual(charge["total_cents"], 5900)  # +18% VAT
        self.assertEqual(charge["appointment_id"], appt_id)

    def test_no_show_negative_fee_rejected(self):
        appt_id = self.book()
        with self.assertRaises(ValidationError):
            self.svc.mark_no_show(appt_id, fee_cents=-1)

    def test_no_show_after_complete_rejected(self):
        appt_id = self.book()
        self.svc.complete_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(appt_id)


class TestCompleteAndPackages(SalonTestCase):
    def test_complete_creates_charge_with_vat(self):
        appt_id = self.book()
        charge_id = self.svc.complete_appointment(appt_id)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual(charge["subtotal_cents"], 12000)
        self.assertEqual(charge["vat_cents"], 2160)
        self.assertEqual(charge["total_cents"], 14160)
        self.assertEqual(charge["status"], "open")
        self.assertEqual(self.svc.get_appointment(appt_id)["status"],
                         "completed")

    def test_complete_twice_rejected(self):
        appt_id = self.book()
        self.svc.complete_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt_id)
        self.assertEqual(len(self.svc.list_charges()), 1)

    def test_complete_cancelled_rejected(self):
        appt_id = self.book()
        self.svc.cancel_appointment(appt_id)
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt_id)

    def test_buy_package_returns_ids_and_charge(self):
        result = self.svc.buy_package(self.client, "Haircut 5-Pack", 5, 50000)
        self.assertIn("package_id", result)
        self.assertIn("charge_id", result)
        packages = self.svc.list_packages(client_id=self.client)
        self.assertEqual(packages[0]["total_sessions"], 5)
        self.assertEqual(packages[0]["used_sessions"], 0)
        self.assertEqual(
            self.svc.get_charge(result["charge_id"])["total_cents"], 59000)

    def test_buy_package_zero_sessions_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.buy_package(self.client, "Bad", 0, 1000)

    def test_buy_package_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.buy_package(9999, "Pack", 5, 1000)

    def test_complete_with_package_no_charge(self):
        package_id = self.svc.buy_package(
            self.client, "Haircut 5-Pack", 5, 50000)["package_id"]
        charges_before = len(self.svc.list_charges())
        appt_id = self.book()
        self.assertIsNone(
            self.svc.complete_appointment(appt_id, package_id=package_id))
        self.assertEqual(len(self.svc.list_charges()), charges_before)
        package = self.svc.list_packages(client_id=self.client)[0]
        self.assertEqual(package["used_sessions"], 1)
        self.assertEqual(self.svc.get_appointment(appt_id)["package_id"],
                         package_id)

    def test_package_wrong_client_rejected(self):
        package_id = self.svc.buy_package(
            self.client2, "Pack", 5, 50000)["package_id"]
        appt_id = self.book()
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt_id, package_id=package_id)
        self.assertEqual(self.svc.get_appointment(appt_id)["status"],
                         "scheduled")

    def test_package_exhausted_rejected(self):
        package_id = self.svc.buy_package(
            self.client, "Single", 1, 10000)["package_id"]
        self.svc.complete_appointment(self.book(), package_id=package_id)
        second = self.book(start=f"{DAY} 12:00")
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(second, package_id=package_id)

    def test_package_expired_rejected(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        package_id = self.svc.buy_package(
            self.client, "Old Pack", 5, 50000,
            expires_on=yesterday)["package_id"]
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(self.book(), package_id=package_id)

    def test_package_expiring_today_ok(self):
        package_id = self.svc.buy_package(
            self.client, "Pack", 5, 50000,
            expires_on=date.today().isoformat())["package_id"]
        self.assertIsNone(self.svc.complete_appointment(
            self.book(), package_id=package_id))

    def test_complete_unknown_package(self):
        with self.assertRaises(NotFoundError):
            self.svc.complete_appointment(self.book(), package_id=9999)

    def test_list_packages_all(self):
        self.svc.buy_package(self.client, "A", 2, 1000)
        self.svc.buy_package(self.client2, "B", 2, 1000)
        self.assertEqual(len(self.svc.list_packages()), 2)


class TestProducts(SalonTestCase):
    def setUp(self):
        super().setUp()
        self.product = self.svc.add_product(
            "DEMO-SHAMPOO", "Demo Shampoo", stock=10, cost_cents=2500,
            price_cents=5900, reorder_level=4)

    def test_add_and_list(self):
        rows = self.svc.list_products()
        self.assertEqual(rows[0]["stock"], 10)
        self.assertEqual(rows[0]["sku"], "DEMO-SHAMPOO")

    def test_duplicate_sku_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_product("DEMO-SHAMPOO", "Copy")

    def test_negative_stock_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_product("X", "Bad", stock=-1)

    def test_adjust_stock_up_and_down(self):
        self.assertEqual(self.svc.adjust_stock(self.product, 5, "delivery"), 15)
        self.assertEqual(self.svc.adjust_stock(self.product, -3, "damage"), 12)

    def test_adjust_stock_never_negative(self):
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(self.product, -11)
        self.assertEqual(self.svc.list_products()[0]["stock"], 10)

    def test_adjust_unknown_product(self):
        with self.assertRaises(NotFoundError):
            self.svc.adjust_stock(9999, 1)

    def test_sell_product(self):
        charge_id = self.svc.sell_product(self.client, self.product, qty=2)
        self.assertEqual(self.svc.list_products()[0]["stock"], 8)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual(charge["subtotal_cents"], 11800)
        self.assertEqual(charge["total_cents"], 13924)  # +18% VAT
        movements = self.store.conn.execute(
            "SELECT delta, reason FROM stock_movements ORDER BY id").fetchall()
        self.assertEqual([(m[0], m[1]) for m in movements],
                         [(10, "initial stock"), (-2, "sale")])

    def test_sell_more_than_stock_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.sell_product(self.client, self.product, qty=11)
        self.assertEqual(self.svc.list_products()[0]["stock"], 10)
        self.assertEqual(self.svc.list_charges(), [])

    def test_sell_zero_qty_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.sell_product(self.client, self.product, qty=0)

    def test_sell_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.sell_product(9999, self.product)


class TestChargesAndPayments(SalonTestCase):
    def test_charge_math_with_discount(self):
        charge_id = self.svc.create_charge(
            self.client, "Demo charge", 10000, discount_cents=1000)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual(charge["vat_cents"], 1620)  # 18% of 9000
        self.assertEqual(charge["total_cents"], 10620)
        self.assertEqual(charge["status"], "open")

    def test_charge_custom_vat(self):
        charge_id = self.svc.create_charge(
            self.client, "Demo charge", 10000, vat_bp=0)
        self.assertEqual(self.svc.get_charge(charge_id)["total_cents"], 10000)

    def test_discount_over_subtotal_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_charge(self.client, "Bad", 1000,
                                   discount_cents=1001)

    def test_charge_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.create_charge(9999, "Bad", 1000)

    def test_charge_bad_due_date(self):
        with self.assertRaises(ValidationError):
            self.svc.create_charge(self.client, "Bad", 1000, due_on="soon")

    def test_zero_charge_is_paid(self):
        charge_id = self.svc.create_charge(self.client, "Free", 0)
        self.assertEqual(self.svc.get_charge(charge_id)["status"], "paid")

    def test_partial_then_full_payment(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000,
                                           vat_bp=0)
        self.svc.record_payment(charge_id, 4000)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual((charge["paid_cents"], charge["status"]),
                         (4000, "partial"))
        self.svc.record_payment(charge_id, 6000, method="card")
        charge = self.svc.get_charge(charge_id)
        self.assertEqual((charge["paid_cents"], charge["status"]),
                         (10000, "paid"))

    def test_overpay_rejected(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000,
                                           vat_bp=0)
        with self.assertRaises(ConflictError):
            self.svc.record_payment(charge_id, 10001)
        self.assertEqual(self.svc.get_charge(charge_id)["paid_cents"], 0)

    def test_pay_paid_charge_rejected(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000,
                                           vat_bp=0)
        self.svc.record_payment(charge_id, 10000)
        with self.assertRaises(ConflictError):
            self.svc.record_payment(charge_id, 1)

    def test_payment_zero_rejected(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(charge_id, 0)

    def test_payment_bad_method_rejected(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(charge_id, 100, method="barter")

    def test_payment_unknown_charge(self):
        with self.assertRaises(NotFoundError):
            self.svc.record_payment(9999, 100)

    def test_void_unpaid_charge(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000)
        self.svc.void_charge(charge_id)
        self.assertEqual(self.svc.get_charge(charge_id)["status"], "void")
        with self.assertRaises(ConflictError):
            self.svc.record_payment(charge_id, 100)

    def test_void_partially_paid_rejected(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000,
                                           vat_bp=0)
        self.svc.record_payment(charge_id, 100)
        with self.assertRaises(ConflictError):
            self.svc.void_charge(charge_id)

    def test_list_charges_filters(self):
        self.svc.create_charge(self.client, "A", 1000)
        other = self.svc.create_charge(self.client2, "B", 1000)
        self.svc.void_charge(other)
        self.assertEqual(len(self.svc.list_charges(client_id=self.client)), 1)
        self.assertEqual(len(self.svc.list_charges(status="void")), 1)
        with self.assertRaises(ValidationError):
            self.svc.list_charges(status="pending")


class TestWaitlistGiftExpenses(SalonTestCase):
    def test_waitlist_flow(self):
        wid = self.svc.add_waitlist(self.client, self.service, DAY,
                                    notes="Morning")
        rows = self.svc.list_waitlist()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "waiting")
        self.svc.set_waitlist_status(wid, "offered")
        self.assertEqual(self.svc.list_waitlist(), [])
        self.assertEqual(len(self.svc.list_waitlist(status="offered")), 1)

    def test_waitlist_bad_date(self):
        with self.assertRaises(ValidationError):
            self.svc.add_waitlist(self.client, self.service, "next week")

    def test_waitlist_unknown_service(self):
        with self.assertRaises(NotFoundError):
            self.svc.add_waitlist(self.client, 9999, DAY)

    def test_waitlist_bad_status(self):
        wid = self.svc.add_waitlist(self.client, self.service, DAY)
        with self.assertRaises(ValidationError):
            self.svc.set_waitlist_status(wid, "maybe")

    def test_gift_card_issue_and_redeem_partial(self):
        self.svc.issue_gift_card("DEMO-1", 10000, client_id=self.client)
        charge_id = self.svc.create_charge(self.client, "Demo", 20000,
                                           vat_bp=0)
        redeemed = self.svc.redeem_gift_card("DEMO-1", charge_id)
        self.assertEqual(redeemed, 10000)
        charge = self.svc.get_charge(charge_id)
        self.assertEqual((charge["paid_cents"], charge["status"]),
                         (10000, "partial"))
        payment = self.store.conn.execute(
            "SELECT method FROM payments").fetchone()
        self.assertEqual(payment[0], "gift_card")

    def test_gift_card_redeem_capped_at_remaining(self):
        self.svc.issue_gift_card("DEMO-2", 50000)
        charge_id = self.svc.create_charge(self.client, "Demo", 8000,
                                           vat_bp=0)
        self.assertEqual(self.svc.redeem_gift_card("DEMO-2", charge_id), 8000)
        self.assertEqual(self.svc.get_charge(charge_id)["status"], "paid")
        balance = self.store.conn.execute(
            "SELECT balance_cents FROM gift_cards WHERE code = 'DEMO-2'"
        ).fetchone()[0]
        self.assertEqual(balance, 42000)

    def test_gift_card_explicit_amount(self):
        self.svc.issue_gift_card("DEMO-3", 10000)
        charge_id = self.svc.create_charge(self.client, "Demo", 20000,
                                           vat_bp=0)
        self.assertEqual(
            self.svc.redeem_gift_card("DEMO-3", charge_id, 3000), 3000)

    def test_gift_card_amount_over_balance_rejected(self):
        self.svc.issue_gift_card("DEMO-4", 1000)
        charge_id = self.svc.create_charge(self.client, "Demo", 20000,
                                           vat_bp=0)
        with self.assertRaises(ConflictError):
            self.svc.redeem_gift_card("DEMO-4", charge_id, 1001)

    def test_gift_card_duplicate_code_rejected(self):
        self.svc.issue_gift_card("DEMO-5", 1000)
        with self.assertRaises(ConflictError):
            self.svc.issue_gift_card("DEMO-5", 1000)

    def test_gift_card_unknown_code(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 1000)
        with self.assertRaises(NotFoundError):
            self.svc.redeem_gift_card("NOPE", charge_id)

    def test_gift_card_zero_amount_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.issue_gift_card("DEMO-6", 0)

    def test_expenses(self):
        self.svc.add_expense("Demo supplies", 25000, "supplies",
                             spent_on=DAY)
        self.svc.add_expense("Demo laundry", 8000)
        rows = self.svc.list_expenses()
        self.assertEqual(len(rows), 2)
        laundry = [r for r in rows if r["description"] == "Demo laundry"][0]
        self.assertEqual(laundry["spent_on"], date.today().isoformat())

    def test_expense_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("Bad", 0)

    def test_expense_bad_date_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_expense("Bad", 100, spent_on="yesterday-ish")


class TestSeedDemo(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.svc = SalonService(self.store)

    def tearDown(self):
        self.store.close()

    def test_seed_creates_demo_data(self):
        counts = self.svc.seed_demo()
        self.assertEqual(counts["clients"], 4)
        self.assertEqual(counts["stylists"], 3)
        self.assertEqual(counts["services"], 5)
        self.assertEqual(counts["stations"], 3)
        self.assertEqual(counts["appointments"], 3)
        self.assertEqual(counts["products"], 3)
        self.assertGreaterEqual(counts["charges"], 1)

    def test_seed_idempotent(self):
        first = self.svc.seed_demo()
        second = self.svc.seed_demo()
        self.assertEqual(first, second)
        self.assertEqual(len(self.svc.list_clients()), 4)

    def test_seed_skips_when_clients_exist(self):
        self.svc.add_client("Demo Existing")
        counts = self.svc.seed_demo()
        self.assertEqual(counts["clients"], 1)
        self.assertEqual(counts["stylists"], 0)


class TestConcurrency(SalonTestCase):
    def _run_threads(self, fn, count=8):
        results = {"ok": 0, "conflict": 0, "other": []}
        barrier = threading.Barrier(count)

        def worker():
            barrier.wait()
            try:
                fn()
                results["ok"] += 1
            except ConflictError:
                results["conflict"] += 1
            except Exception as exc:  # pragma: no cover - failure detail
                results["other"].append(repr(exc))

        threads = [threading.Thread(target=worker) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(results["other"], [])
        return results

    def test_no_double_booking_under_race(self):
        results = self._run_threads(lambda: self.book())
        self.assertEqual(results["ok"], 1)
        self.assertEqual(len(self.svc.list_appointments()), 1)

    def test_no_double_complete_under_race(self):
        appt_id = self.book()
        results = self._run_threads(
            lambda: self.svc.complete_appointment(appt_id))
        self.assertEqual(results["ok"], 1)
        self.assertEqual(len(self.svc.list_charges()), 1)

    def test_no_overpay_under_race(self):
        charge_id = self.svc.create_charge(self.client, "Demo", 10000,
                                           vat_bp=0)
        results = self._run_threads(
            lambda: self.svc.record_payment(charge_id, 10000))
        self.assertEqual(results["ok"], 1)
        self.assertEqual(self.svc.get_charge(charge_id)["paid_cents"], 10000)

    def test_no_oversell_under_race(self):
        product = self.svc.add_product("DEMO-RACE", "Demo Race Item",
                                       stock=3, price_cents=1000)
        results = self._run_threads(
            lambda: self.svc.sell_product(self.client, product, qty=1),
            count=8)
        self.assertEqual(results["ok"], 3)
        stock = [p for p in self.svc.list_products()
                 if p["id"] == product][0]["stock"]
        self.assertEqual(stock, 0)


if __name__ == "__main__":
    unittest.main()
