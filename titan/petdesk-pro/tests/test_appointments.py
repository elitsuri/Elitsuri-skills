import unittest
from datetime import date, timedelta

from helpers import (completed_appointment, future, future_date,
                     make_appointment, make_customer, make_groom_service,
                     make_groomer, make_pet, make_product, make_service,
                     make_station)
from petdesk.errors import ConflictError, ValidationError


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_service_size_tiers_and_durations(self):
        svc = make_groom_service(self.s, price=10000, minutes=60, extra=20)
        self.assertEqual(svc["prices_by_size"],
                         {"S": 10000, "M": 13000, "L": 16000, "XL": 20000})
        self.assertEqual(svc["durations_by_size"],
                         {"S": 60, "M": 80, "L": 100, "XL": 120})

    def test_service_tier_defaults_flat(self):
        svc = self.s.add_service("Nail trim", price_s_cents=4000)
        self.assertEqual(svc["prices_by_size"]["XL"], 4000)

    def test_service_decreasing_tiers_rejected(self):
        with self.assertRaises(ValidationError):
            self.s.add_service("Bad", price_s_cents=10000,
                               price_m_cents=9000)
        svc = make_groom_service(self.s)
        with self.assertRaises(ValidationError):
            self.s.update_service(svc["id"], price_xl_cents=1)

    def test_service_unique_name_and_skill_validation(self):
        make_groom_service(self.s, name="Bath")
        with self.assertRaises(ConflictError):
            make_groom_service(self.s, name="Bath")
        with self.assertRaises(ValidationError):
            self.s.add_service("X", required_skill="magic")

    def test_quote_by_pet_size(self):
        svc = make_groom_service(self.s, price=10000, minutes=60, extra=20)
        big = make_pet(self.s, weight_grams=45000)
        quote = self.s.quote_service(svc["id"], big["id"])
        self.assertEqual(quote["size_class"], "XL")
        self.assertEqual(quote["price_cents"], 20000)
        self.assertEqual(quote["duration_minutes"], 120)

    def test_staff_skills_roundtrip(self):
        groomer = make_groomer(self.s, skills=["bathing", "cats"])
        self.assertEqual(groomer["skills"], ["bathing", "cats"])
        with self.assertRaises(ValidationError):
            make_groomer(self.s, skills=["flight"])
        updated = self.s.update_staff(groomer["id"], skills="nails,teeth")
        self.assertEqual(updated["skills"], ["nails", "teeth"])

    def test_shift_overlap(self):
        groomer = make_groomer(self.s)
        day = future_date(3).isoformat()
        self.s.add_shift(groomer["id"], day, "09:00", "17:00")
        with self.assertRaises(ConflictError):
            self.s.add_shift(groomer["id"], day, "16:00", "18:00")
        self.s.add_shift(groomer["id"], day, "17:00", "19:00")  # back-to-back
        with self.assertRaises(ValidationError):
            self.s.add_shift(groomer["id"], day, "20:00", "19:00")
        self.assertEqual(len(self.s.list_shifts(staff_id=groomer["id"])), 2)

    def test_cancel_shift(self):
        groomer = make_groomer(self.s)
        shift = self.s.add_shift(groomer["id"], future_date(1).isoformat(),
                                 "09:00", "12:00")
        self.assertEqual(self.s.cancel_shift(shift["id"])["status"],
                         "cancelled")
        with self.assertRaises(ConflictError):
            self.s.cancel_shift(shift["id"])


class BookingTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_book_basic_price_duration_vat(self):
        pet = make_pet(self.s, weight_grams=20000)  # M
        svc = make_groom_service(self.s, price=10000, minutes=60, extra=15)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.assertEqual(appt["status"], "booked")
        self.assertEqual(appt["gross_cents"], 13000)
        self.assertEqual(appt["duration_minutes"], 75)
        self.assertEqual(appt["net_cents"] + appt["vat_cents"], 13000)
        self.assertEqual(appt["size_class"], "M")

    def test_book_with_addon(self):
        pet = make_pet(self.s)
        main = make_groom_service(self.s, price=10000, minutes=60)
        addon = make_groom_service(self.s, price=2000, minutes=10, extra=0,
                                   is_addon=True, category="teeth")
        appt = self.s.book_appointment(pet["id"], [main["id"], addon["id"]],
                                       future(5))
        self.assertEqual(appt["gross_cents"], 12000)
        self.assertEqual(appt["duration_minutes"], 70)
        self.assertEqual(len(appt["lines"]), 2)

    def test_addon_only_rejected(self):
        pet = make_pet(self.s)
        addon = make_groom_service(self.s, is_addon=True)
        with self.assertRaises(ValidationError):
            self.s.book_appointment(pet["id"], [addon["id"]], future(5))

    def test_book_in_past_rejected(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s)
        with self.assertRaises(ValidationError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(-1))

    def test_species_restriction(self):
        cat = make_pet(self.s, species="cat", weight_grams=4000)
        dog_only = make_groom_service(self.s, species="dog")
        with self.assertRaises(ValidationError):
            self.s.book_appointment(cat["id"], [dog_only["id"]], future(5))

    def test_groomer_skill_gate(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s, required_skill="scissoring")
        bather = make_groomer(self.s, skills=["bathing"])
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5),
                                    groomer_id=bather["id"])
        expert = make_groomer(self.s, skills=["scissoring"])
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5),
                                       groomer_id=expert["id"])
        self.assertEqual(appt["groomer_id"], expert["id"])

    def test_groomer_overlap_and_back_to_back(self):
        groomer = make_groomer(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        pet1, pet2 = make_pet(self.s), make_pet(self.s)
        self.s.book_appointment(pet1["id"], [svc["id"]], future(5, 10),
                                groomer_id=groomer["id"])
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet2["id"], [svc["id"]], future(5, 10, 30),
                                    groomer_id=groomer["id"])
        # Back-to-back at 11:00 is fine.
        appt = self.s.book_appointment(pet2["id"], [svc["id"]],
                                       future(5, 11),
                                       groomer_id=groomer["id"])
        self.assertEqual(appt["status"], "booked")

    def test_station_overlap_and_size(self):
        station = make_station(self.s, max_size_class="M")
        svc = make_groom_service(self.s, minutes=60, extra=0)
        big = make_pet(self.s, weight_grams=30000)  # L
        with self.assertRaises(ConflictError):
            self.s.book_appointment(big["id"], [svc["id"]], future(5),
                                    station_id=station["id"])
        small1, small2 = make_pet(self.s), make_pet(self.s)
        self.s.book_appointment(small1["id"], [svc["id"]], future(5, 10),
                                station_id=station["id"])
        with self.assertRaises(ConflictError):
            self.s.book_appointment(small2["id"], [svc["id"]], future(5, 10),
                                    station_id=station["id"])

    def test_pet_double_booking_blocked(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        self.s.book_appointment(pet["id"], [svc["id"]], future(5, 10))
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5, 10, 30))

    def test_cancelled_slot_frees_up(self):
        groomer = make_groomer(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        pet1, pet2 = make_pet(self.s), make_pet(self.s)
        appt = self.s.book_appointment(pet1["id"], [svc["id"]], future(5, 10),
                                       groomer_id=groomer["id"])
        self.s.cancel_appointment(appt["id"])
        appt2 = self.s.book_appointment(pet2["id"], [svc["id"]], future(5, 10),
                                        groomer_id=groomer["id"])
        self.assertEqual(appt2["status"], "booked")

    def test_require_shift_setting(self):
        self.s.set_setting("require_shift", "1")
        groomer = make_groomer(self.s)
        pet = make_pet(self.s)
        svc = make_groom_service(self.s, minutes=60, extra=0)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5, 10),
                                    groomer_id=groomer["id"])
        self.s.add_shift(groomer["id"], future_date(5).isoformat(),
                         "09:00", "17:00")
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5, 10),
                                       groomer_id=groomer["id"])
        self.assertEqual(appt["status"], "booked")

    def test_customer_discount_applies(self):
        customer = make_customer(self.s, discount_percent=10)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.assertEqual(appt["subtotal_cents"], 10000)
        self.assertEqual(appt["discount_cents"], 1000)
        self.assertEqual(appt["gross_cents"], 9000)

    def test_past_midnight_rejected(self):
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, minutes=120, extra=60)
        with self.assertRaises(ValidationError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5, 22))


class VaccinationGateTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_missing_rabies_blocks_by_default(self):
        pet = make_pet(self.s, vaccinated=False)
        svc = make_groom_service(self.s)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5))

    def test_expired_rabies_blocks(self):
        pet = make_pet(self.s, rabies_days=-1)
        svc = make_groom_service(self.s)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(5))

    def test_rabies_expiring_before_appointment_blocks(self):
        pet = make_pet(self.s, rabies_days=3)
        svc = make_groom_service(self.s)
        with self.assertRaises(ConflictError):
            self.s.book_appointment(pet["id"], [svc["id"]], future(10))

    def test_warn_policy_allows_with_warning(self):
        self.s.set_setting("rabies_policy", "warn")
        pet = make_pet(self.s, vaccinated=False)
        svc = make_groom_service(self.s)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.assertIn("WARNING", appt["vaccination_warning"])

    def test_expiring_soon_warns_but_books(self):
        pet = make_pet(self.s, rabies_days=20)
        svc = make_groom_service(self.s)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.assertIn("expires", appt["vaccination_warning"])

    def test_checkin_rechecks_rabies(self):
        self.s.set_setting("rabies_policy", "warn")
        pet = make_pet(self.s, vaccinated=False)
        svc = make_groom_service(self.s)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.s.set_setting("rabies_policy", "block")
        with self.assertRaises(ConflictError):
            self.s.transition_appointment(appt["id"], "checked_in")


class DepositLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_large_booking_requires_deposit(self):
        pet = make_pet(self.s, weight_grams=45000)  # XL price 25000... raise
        svc = make_groom_service(self.s, price=20000)  # XL = 30000
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.assertEqual(appt["gross_cents"], 30000)
        self.assertEqual(appt["status"], "pending_deposit")
        self.assertEqual(appt["deposit_required_cents"], 9000)

    def test_small_booking_no_deposit(self):
        appt = make_appointment(self.s)
        self.assertEqual(appt["status"], "booked")
        self.assertEqual(appt["deposit_required_cents"], 0)

    def test_deposit_payment_activates(self):
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        appt = self.s.pay_deposit(appt["id"], 4000)
        self.assertEqual(appt["status"], "pending_deposit")
        appt = self.s.pay_deposit(appt["id"], 5000)
        self.assertEqual(appt["status"], "booked")
        self.assertEqual(appt["deposit_paid_cents"], 9000)
        self.assertEqual(appt["balance_due_cents"], 21000)

    def test_deposit_overpay_blocked(self):
        appt = make_appointment(self.s)
        with self.assertRaises(ConflictError):
            self.s.pay_deposit(appt["id"], appt["gross_cents"] + 1)

    def test_repeat_no_show_customer_needs_deposit(self):
        customer = make_customer(self.s)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        for day in (5, 6):
            appt = self.s.book_appointment(pet["id"], [svc["id"]],
                                           future(day))
            self.s.mark_no_show(appt["id"])
        self.assertEqual(self.s.get_customer(customer["id"])["no_show_count"],
                         2)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(7))
        self.assertEqual(appt["status"], "pending_deposit")
        self.assertEqual(appt["deposit_required_cents"], 3000)

    def test_lifecycle_transitions(self):
        appt = make_appointment(self.s)
        with self.assertRaises(ConflictError):
            self.s.transition_appointment(appt["id"], "done")
        for status in ("checked_in", "in_progress", "done"):
            appt = self.s.transition_appointment(appt["id"], status)
            self.assertEqual(appt["status"], status)
        with self.assertRaises(ValidationError):
            self.s.transition_appointment(appt["id"], "checked_out")

    def test_checkout_creates_invoice_with_deposit(self):
        customer = make_customer(self.s, credit_limit_cents=100000)
        pet = make_pet(self.s, customer=customer, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(5))
        self.s.pay_deposit(appt["id"], 9000)
        for status in ("checked_in", "in_progress", "done"):
            self.s.transition_appointment(appt["id"], status)
        result = self.s.checkout_appointment(appt["id"], payment_cents=21000)
        self.assertEqual(result["status"], "checked_out")
        invoice = result["invoice"]
        self.assertEqual(invoice["gross_cents"], 30000)
        self.assertEqual(invoice["paid_cents"], 30000)
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["kind"], "grooming")
        # Deposit money recorded once: payments sum to gross.
        self.assertEqual(sum(p["amount_cents"] for p in invoice["payments"]),
                         30000)

    def test_checkout_with_retail_extras(self):
        appt = completed_appointment(self.s)
        product = make_product(self.s, stock=5, price=5000)
        result = self.s.checkout_appointment(
            appt["id"], extra_lines=[{"product_id": product["id"], "qty": 2}])
        self.assertEqual(result["invoice"]["gross_cents"],
                         appt["gross_cents"] + 10000)
        self.assertEqual(self.s.get_product(product["id"])["stock_qty"], 3)

    def test_checkout_requires_done(self):
        appt = make_appointment(self.s)
        with self.assertRaises(ConflictError):
            self.s.checkout_appointment(appt["id"])

    def test_checkout_partial_payment_within_credit(self):
        customer = make_customer(self.s, credit_limit_cents=100000,
                                 payment_terms_days=14)
        appt = completed_appointment(
            self.s, pet=make_pet(self.s, customer=customer))
        result = self.s.checkout_appointment(appt["id"], payment_cents=0)
        self.assertEqual(result["invoice"]["status"], "open")
        self.assertEqual(result["invoice"]["due_on"],
                         (date.today() + timedelta(days=14)).isoformat())


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_early_cancel_free_with_refund_due(self):
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(10))
        self.s.pay_deposit(appt["id"], 9000)
        cancelled = self.s.cancel_appointment(appt["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["cancellation_fee_cents"], 0)
        self.assertEqual(cancelled["refund_due_cents"], 9000)

    def test_late_cancel_fee_invoice(self):
        customer = make_customer(self.s)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(1))
        # Cancel 30h before start -> 25% tier.
        cancelled = self.s.cancel_appointment(
            appt["id"], cancelled_at=future(1) - timedelta(hours=30))
        self.assertEqual(cancelled["cancellation_fee_cents"], 2500)
        self.assertEqual(cancelled["cancellation_fee_percent"], 25)
        invoice = self.s.get_invoice(cancelled["invoice_id"])
        self.assertEqual(invoice["gross_cents"], 2500)
        self.assertEqual(invoice["status"], "open")

    def test_cancel_fee_covered_by_deposit(self):
        pet = make_pet(self.s, weight_grams=45000)
        svc = make_groom_service(self.s, price=20000)  # gross 30000
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(1))
        self.s.pay_deposit(appt["id"], 9000)
        cancelled = self.s.cancel_appointment(
            appt["id"], cancelled_at=future(1) - timedelta(hours=30))
        self.assertEqual(cancelled["cancellation_fee_cents"], 7500)
        self.assertEqual(cancelled["refund_due_cents"], 1500)
        invoice = self.s.get_invoice(cancelled["invoice_id"])
        self.assertEqual(invoice["status"], "paid")

    def test_no_show_full_fee_and_counter(self):
        customer = make_customer(self.s)
        pet = make_pet(self.s, customer=customer)
        svc = make_groom_service(self.s, price=10000)
        appt = self.s.book_appointment(pet["id"], [svc["id"]], future(2))
        result = self.s.mark_no_show(appt["id"])
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(result["cancellation_fee_cents"], 10000)
        self.assertEqual(self.s.get_customer(customer["id"])["no_show_count"],
                         1)

    def test_cancel_done_appointment_blocked(self):
        appt = completed_appointment(self.s)
        with self.assertRaises(ConflictError):
            self.s.cancel_appointment(appt["id"])

    def test_reminders(self):
        pet = make_pet(self.s)
        svc = make_groom_service(self.s)
        self.s.book_appointment(pet["id"], [svc["id"]], future(2))
        self.s.book_appointment(pet["id"], [svc["id"]], future(20))
        reminders = self.s.appointment_reminders(within_days=3)
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["pet_name"], pet["name"])
        self.assertIn("customer_phone", reminders[0])

    def test_list_appointments_filters(self):
        groomer = make_groomer(self.s)
        appt = make_appointment(self.s, groom=groomer, days=4)
        self.assertEqual(len(self.s.list_appointments(
            on_date=future_date(4).isoformat())), 1)
        self.assertEqual(len(self.s.list_appointments(
            groomer_id=groomer["id"])), 1)
        self.assertEqual(len(self.s.list_appointments(status="cancelled")),
                         0)
        self.assertEqual(appt["customer_phone"] != "", True)


if __name__ == "__main__":
    unittest.main()
