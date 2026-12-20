import unittest
from datetime import date, timedelta

from helpers import (future_date, make_customer, make_pet, make_product,
                     make_service)
from petdesk.errors import ConflictError, ValidationError


class PosSaleTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_anonymous_sale_paid_in_full(self):
        p = make_product(self.s, stock=10, price=11800)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 2}])
        self.assertEqual(inv["gross_cents"], 23600)
        self.assertEqual(inv["net_cents"], 20000)
        self.assertEqual(inv["vat_cents"], 3600)
        self.assertEqual(inv["status"], "paid")
        self.assertIsNone(inv["customer_id"])

    def test_anonymous_partial_payment_blocked(self):
        p = make_product(self.s, stock=10, price=10000)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            payment_cents=5000)
        self.assertEqual(self.s.get_product(p["id"])["stock_qty"], 10)

    def test_customer_discount_and_credit(self):
        customer = make_customer(self.s, discount_percent=10,
                                 credit_limit_cents=20000,
                                 payment_terms_days=30)
        p = make_product(self.s, stock=10, price=10000)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 2}],
                              customer_id=customer["id"], payment_cents=0)
        self.assertEqual(inv["gross_cents"], 18000)
        self.assertEqual(inv["status"], "open")
        self.assertEqual(self.s.customer_open_balance(customer["id"]), 18000)
        # Next unpaid sale would exceed the 20000 credit limit.
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            customer_id=customer["id"], payment_cents=0)

    def test_zero_credit_limit_means_pay_now(self):
        customer = make_customer(self.s)  # credit limit 0
        p = make_product(self.s, stock=10, price=10000)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            customer_id=customer["id"], payment_cents=9999)

    def test_overpayment_blocked(self):
        p = make_product(self.s, stock=10, price=10000)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            payment_cents=10001)

    def test_duplicate_lines_merged(self):
        p = make_product(self.s, stock=10, price=10000)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 1},
                               {"product_id": p["id"], "qty": 2}])
        self.assertEqual(len(inv["lines"]), 1)
        self.assertEqual(inv["lines"][0]["qty"], 3)

    def test_sale_validation(self):
        with self.assertRaises(ValidationError):
            self.s.pos_sale([])
        p = make_product(self.s, stock=10)
        self.s.update_product(p["id"], active=False)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}])

    def test_explicit_discount_overrides_customer(self):
        customer = make_customer(self.s, discount_percent=50)
        p = make_product(self.s, stock=10, price=10000)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                              customer_id=customer["id"],
                              discount_percent=0)
        self.assertEqual(inv["gross_cents"], 10000)


class PaymentInvoiceTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s, credit_limit_cents=100000,
                                      payment_terms_days=30)
        p = make_product(self.s, stock=10, price=10000)
        self.inv = self.s.pos_sale([{"product_id": p["id"], "qty": 2}],
                                   customer_id=self.customer["id"],
                                   payment_cents=5000)

    def test_partial_then_full_payment(self):
        self.assertEqual(self.inv["balance_cents"], 15000)
        inv = self.s.record_payment(self.inv["id"], 10000, method="bit")
        self.assertEqual(inv["status"], "open")
        inv = self.s.record_payment(self.inv["id"], 5000)
        self.assertEqual(inv["status"], "paid")
        self.assertEqual(inv["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.s.record_payment(self.inv["id"], 1)

    def test_payment_overpay_and_validation(self):
        with self.assertRaises(ConflictError):
            self.s.record_payment(self.inv["id"], 15001)
        with self.assertRaises(ValidationError):
            self.s.record_payment(self.inv["id"], 0)
        with self.assertRaises(ValidationError):
            self.s.record_payment(self.inv["id"], 100, method="barter")

    def test_void_unpaid_restocks_and_restores_loyalty(self):
        self.s.adjust_loyalty(self.customer["id"], 50)
        p = make_product(self.s, stock=10, price=10000)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 3}],
                              customer_id=self.customer["id"],
                              payment_cents=0, loyalty_points_redeem=20)
        self.assertEqual(self.s.get_product(p["id"])["stock_qty"], 7)
        self.assertEqual(
            self.s.get_customer(self.customer["id"])["loyalty_points"], 30)
        voided = self.s.void_invoice(inv["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(self.s.get_product(p["id"])["stock_qty"], 10)
        self.assertEqual(
            self.s.get_customer(self.customer["id"])["loyalty_points"], 50)
        with self.assertRaises(ConflictError):
            self.s.void_invoice(inv["id"])
        with self.assertRaises(ConflictError):
            self.s.record_payment(inv["id"], 100)

    def test_void_paid_invoice_blocked(self):
        with self.assertRaises(ConflictError):
            self.s.void_invoice(self.inv["id"])  # 5000 already paid

    def test_list_invoices_filters(self):
        self.assertEqual(len(self.s.list_invoices(status="open")), 1)
        self.assertEqual(len(self.s.list_invoices(
            customer_id=self.customer["id"], kind="retail")), 1)
        self.assertEqual(len(self.s.list_invoices(kind="grooming")), 0)


class LoyaltyTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = make_customer(self.s, credit_limit_cents=1000000)

    def points(self):
        return self.s.get_customer(self.customer["id"])["loyalty_points"]

    def test_earn_on_paid_invoice(self):
        p = make_product(self.s, stock=10, price=25900)
        self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                        customer_id=self.customer["id"])
        self.assertEqual(self.points(), 25)

    def test_earn_only_when_fully_paid_once(self):
        p = make_product(self.s, stock=10, price=10000)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                              customer_id=self.customer["id"],
                              payment_cents=5000)
        self.assertEqual(self.points(), 0)
        self.s.record_payment(inv["id"], 5000)
        self.assertEqual(self.points(), 10)

    def test_redeem_with_cap(self):
        self.s.adjust_loyalty(self.customer["id"], 100)
        p = make_product(self.s, stock=10, price=10000)
        # Cap is 20% of 10000 = 2000 cents = 20 points.
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            customer_id=self.customer["id"],
                            loyalty_points_redeem=21)
        inv = self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                              customer_id=self.customer["id"],
                              loyalty_points_redeem=20)
        self.assertEqual(inv["loyalty_discount_cents"], 2000)
        self.assertEqual(inv["gross_cents"], 8000)
        self.assertEqual(inv["net_cents"] + inv["vat_cents"], 8000)
        # 100 - 20 redeemed + 8 earned on the 8000 paid.
        self.assertEqual(self.points(), 88)

    def test_redeem_needs_customer_and_balance(self):
        p = make_product(self.s, stock=10, price=10000)
        with self.assertRaises(ValidationError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            loyalty_points_redeem=5)
        with self.assertRaises(ConflictError):
            self.s.pos_sale([{"product_id": p["id"], "qty": 1}],
                            customer_id=self.customer["id"],
                            loyalty_points_redeem=5)

    def test_adjust_loyalty(self):
        self.s.adjust_loyalty(self.customer["id"], 30, reason="promo")
        self.assertEqual(self.points(), 30)
        with self.assertRaises(ConflictError):
            self.s.adjust_loyalty(self.customer["id"], -31)
        ledger = self.s.list_loyalty(self.customer["id"])
        self.assertEqual(ledger[0]["balance_after"], 30)


class BoardingTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.kennel = self.s.add_kennel("Kennel A", size_class="L",
                                        nightly_rate_cents=12000)

    def test_book_and_checkout(self):
        pet = make_pet(self.s, weight_grams=20000)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(0), future_date(3),
                                    feeding_notes="2 cups morning")
        self.assertEqual(stay["nights"], 3)
        self.assertEqual(stay["gross_cents"], 36000)
        self.assertEqual(stay["net_cents"] + stay["vat_cents"], 36000)
        self.s.transition_boarding(stay["id"], "checked_in")
        result = self.s.checkout_boarding(stay["id"],
                                          checkout_on=future_date(3))
        self.assertEqual(result["status"], "checked_out")
        self.assertEqual(result["invoice"]["kind"], "boarding")
        self.assertEqual(result["invoice"]["gross_cents"], 36000)
        self.assertEqual(result["invoice"]["status"], "paid")

    def test_kennel_too_small(self):
        small = self.s.add_kennel("Tiny", size_class="S",
                                  nightly_rate_cents=5000)
        big = make_pet(self.s, weight_grams=30000)
        with self.assertRaises(ConflictError):
            self.s.book_boarding(big["id"], small["id"], future_date(5),
                                 future_date(6))

    def test_kennel_overlap_and_adjacent(self):
        pet1, pet2 = make_pet(self.s), make_pet(self.s)
        self.s.book_boarding(pet1["id"], self.kennel["id"], future_date(5),
                             future_date(8))
        with self.assertRaises(ConflictError):
            self.s.book_boarding(pet2["id"], self.kennel["id"],
                                 future_date(7), future_date(9))
        # Adjacent stay starting on checkout day is fine.
        stay = self.s.book_boarding(pet2["id"], self.kennel["id"],
                                    future_date(8), future_date(10))
        self.assertEqual(stay["nights"], 2)

    def test_pet_double_boarding_blocked(self):
        pet = make_pet(self.s)
        other = self.s.add_kennel("Kennel B", size_class="XL",
                                  nightly_rate_cents=15000)
        self.s.book_boarding(pet["id"], self.kennel["id"], future_date(5),
                             future_date(8))
        with self.assertRaises(ConflictError):
            self.s.book_boarding(pet["id"], other["id"], future_date(6),
                                 future_date(7))

    def test_boarding_validation(self):
        pet = make_pet(self.s)
        with self.assertRaises(ValidationError):
            self.s.book_boarding(pet["id"], self.kennel["id"],
                                 future_date(5), future_date(5))
        with self.assertRaises(ValidationError):
            self.s.book_boarding(pet["id"], self.kennel["id"],
                                 future_date(8), future_date(5))

    def test_boarding_rabies_gate(self):
        pet = make_pet(self.s, vaccinated=False)
        with self.assertRaises(ConflictError):
            self.s.book_boarding(pet["id"], self.kennel["id"],
                                 future_date(5), future_date(6))
        self.s.set_setting("rabies_policy", "warn")
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(5), future_date(6))
        self.assertIn("WARNING", stay["vaccination_warning"])

    def test_boarding_transitions_and_no_show(self):
        customer = make_customer(self.s)
        pet = make_pet(self.s, customer=customer)
        stay = self.s.book_boarding(pet["id"], self.kennel["id"],
                                    future_date(5), future_date(6))
        with self.assertRaises(ValidationError):
            self.s.transition_boarding(stay["id"], "checked_out")
        with self.assertRaises(ConflictError):
            self.s.checkout_boarding(stay["id"])
        self.s.transition_boarding(stay["id"], "no_show")
        self.assertEqual(self.s.get_customer(customer["id"])["no_show_count"],
                         1)

    def test_kennel_occupancy(self):
        pet = make_pet(self.s)
        self.s.book_boarding(pet["id"], self.kennel["id"],
                             date.today(), future_date(2))
        occupancy = self.s.kennel_occupancy()
        self.assertEqual(len(occupancy), 1)
        self.assertTrue(occupancy[0]["occupied"])
        self.assertEqual(occupancy[0]["pet_id"], pet["id"])
        future_occ = self.s.kennel_occupancy(future_date(10))
        self.assertFalse(future_occ[0]["occupied"])

    def test_kennel_crud(self):
        with self.assertRaises(ConflictError):
            self.s.add_kennel("Kennel A")
        updated = self.s.update_kennel(self.kennel["id"],
                                       nightly_rate_cents=13000)
        self.assertEqual(updated["nightly_rate_cents"], 13000)
        self.assertEqual(len(self.s.list_kennels(active_only=True)), 1)


if __name__ == "__main__":
    unittest.main()
