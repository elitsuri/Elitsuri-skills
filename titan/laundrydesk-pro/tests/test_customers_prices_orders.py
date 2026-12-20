"""Customers, price list, intake pricing and tagging."""
from helpers import (ConflictError, LaundryTestCase, NotFoundError,
                     ValidationError)


class CustomerTests(LaundryTestCase):
    def test_add_customer_defaults(self):
        c = self.make_customer()
        self.assertEqual(c["starch"], "none")
        self.assertEqual(c["account_balance_cents"], 0)
        self.assertEqual(c["loyalty_points"], 0)
        self.assertTrue(c["active"])

    def test_customer_requires_name(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("  ", phone="555-9999")

    def test_customer_requires_phone_or_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("No Contact")

    def test_customer_email_only_ok(self):
        c = self.svc.add_customer("Email Only", email="e@example.com")
        self.assertEqual(c["phone"], "")

    def test_customer_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Bad", email="not-an-email")

    def test_customer_short_phone_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Bad", phone="12")

    def test_customer_bad_starch_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_customer(starch="extra-crispy")

    def test_customer_bad_fragrance_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_customer(fragrance="pine")

    def test_customer_bad_zone_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_customer(zone="moon")

    def test_customer_negative_credit_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_customer(credit_limit_cents=-1)

    def test_customer_float_credit_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_customer(credit_limit_cents=10.5)

    def test_customer_bool_credit_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_customer(credit_limit_cents=True)

    def test_duplicate_email_rejected_case_insensitive(self):
        with self.assertRaises(ConflictError):
            self.make_customer(email=self.customer["email"].upper())

    def test_duplicate_phone_rejected(self):
        with self.assertRaises(ConflictError):
            self.make_customer(phone=self.customer["phone"])

    def test_update_customer_preferences(self):
        updated = self.svc.update_customer(
            self.customer["id"], starch="heavy",
            fragrance="hypoallergenic", allergy_notes="No scent.")
        self.assertEqual(updated["starch"], "heavy")
        self.assertEqual(updated["allergy_notes"], "No scent.")

    def test_update_customer_unknown_field(self):
        with self.assertRaises(ValidationError):
            self.svc.update_customer(self.customer["id"], nickname="x")

    def test_update_customer_no_changes(self):
        with self.assertRaises(ValidationError):
            self.svc.update_customer(self.customer["id"])

    def test_update_customer_cannot_remove_all_contact(self):
        solo = self.svc.add_customer("Solo", email="solo@example.com")
        with self.assertRaises(ValidationError):
            self.svc.update_customer(solo["id"], email="")

    def test_update_credit_below_balance_rejected(self):
        order = self.make_ready_order()
        self.svc.pickup_order(order["id"], allow_balance=True)
        with self.assertRaises(ConflictError):
            self.svc.update_customer(self.customer["id"],
                                     credit_limit_cents=100)

    def test_get_missing_customer(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_customer(9999)

    def test_list_customers_search(self):
        self.make_customer(name="Zebra Person")
        found = self.svc.list_customers(search="zebra")
        self.assertEqual(len(found), 1)

    def test_deactivate_customer_with_open_order_blocked(self):
        self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.deactivate_customer(self.customer["id"])

    def test_deactivate_customer_ok(self):
        c = self.make_customer()
        updated = self.svc.deactivate_customer(c["id"])
        self.assertFalse(updated["active"])
        self.assertNotIn(c["id"],
                         [x["id"] for x in self.svc.list_customers()])

    def test_order_for_inactive_customer_blocked(self):
        c = self.make_customer()
        self.svc.deactivate_customer(c["id"])
        with self.assertRaises(ConflictError):
            self.make_order(customer=c)

    def test_loyalty_adjust_and_floor(self):
        self.svc.adjust_loyalty(self.customer["id"], 50, "promo")
        with self.assertRaises(ConflictError):
            self.svc.adjust_loyalty(self.customer["id"], -51)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])["loyalty_points"],
            50)

    def test_loyalty_adjust_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.adjust_loyalty(self.customer["id"], 0)


class PriceTests(LaundryTestCase):
    def test_add_price_item(self):
        item = self.svc.add_price_item("DC-COAT", "Coat", "dry-clean",
                                       2200, garment_type="coat")
        self.assertEqual(item["unit"], "item")
        self.assertTrue(item["active"])

    def test_duplicate_code_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_price_item("dc-shirt", "Copy", "dry-clean",
                                    100)

    def test_price_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self.svc.add_price_item("FREE", "Free", "wash", 0)

    def test_bad_service_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_price_item("X1", "X", "ironing-magic", 100)

    def test_bad_code_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_price_item("bad code!", "X", "wash", 100)

    def test_min_charge_only_for_kg(self):
        with self.assertRaises(ValidationError):
            self.svc.add_price_item("X2", "X", "wash", 100,
                                    min_charge_cents=500)

    def test_update_price(self):
        item = self.svc.list_price_items("dry-clean")[0]
        updated = self.svc.update_price_item(item["id"],
                                             price_cents=700)
        self.assertEqual(updated["price_cents"], 700)

    def test_deactivated_price_not_used(self):
        dress = [p for p in self.svc.list_price_items("dry-clean")
                 if p["code"] == "DC-DRESS"][0]
        self.svc.update_price_item(dress["id"], active=False)
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "dress", "service_type": "dry-clean"}])

    def test_find_price_exact_beats_generic(self):
        self.svc.add_price_item("DC-ANY", "Any dry clean", "dry-clean",
                                999)
        found = self.svc.find_price("dry-clean", "shirt")
        self.assertEqual(found["code"], "DC-SHIRT")
        found = self.svc.find_price("dry-clean", "coat")
        self.assertEqual(found["code"], "DC-ANY")


class OrderIntakeTests(LaundryTestCase):
    def test_default_order_total_and_ticket(self):
        order = self.make_order()
        self.assertEqual(order["total_cents"], 1300)
        self.assertEqual(order["ticket_number"], "T-000001")
        self.assertEqual(order["status"], "intake")
        self.assertEqual(len(order["garments"]), 1)
        self.assertEqual(order["garments"][0]["quantity"], 2)

    def test_tags_auto_generated_unique(self):
        first = self.make_order()
        second = self.make_order()
        self.assertNotEqual(first["garments"][0]["tag_code"],
                            second["garments"][0]["tag_code"])
        self.assertTrue(
            first["garments"][0]["tag_code"].startswith("LD-"))

    def test_custom_tag_and_lookup(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "tag_code": "VIP-42"}])
        found = self.svc.find_by_tag("vip-42")
        self.assertEqual(found["order"]["id"], order["id"])

    def test_duplicate_tag_rejected(self):
        self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "tag_code": "TAG-1"}])
        with self.assertRaises(ConflictError):
            self.make_order(garments=[{
                "garment_type": "shirt", "service_type": "dry-clean",
                "tag_code": "tag-1"}])

    def test_duplicate_tag_within_order_rejected(self):
        with self.assertRaises(ConflictError):
            self.make_order(garments=[
                {"garment_type": "shirt", "service_type": "dry-clean",
                 "tag_code": "TAG-9"},
                {"garment_type": "shirt", "service_type": "dry-clean",
                 "tag_code": "TAG-9"}])

    def test_bad_tag_format_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "shirt", "service_type": "dry-clean",
                "tag_code": "bad tag!"}])

    def test_wash_fold_by_weight(self):
        order = self.make_order(garments=[{
            "garment_type": "other", "service_type": "wash-fold",
            "weight_grams": 6500, "color_group": "mixed",
            "fabric": "mixed"}])
        # 6.5 kg * 350 = 2275
        self.assertEqual(order["total_cents"], 2275)

    def test_wash_fold_minimum_charge(self):
        order = self.make_order(garments=[{
            "garment_type": "other", "service_type": "wash-fold",
            "weight_grams": 1000, "color_group": "mixed",
            "fabric": "mixed"}])
        self.assertEqual(order["total_cents"], 1200)

    def test_wash_fold_weight_rounds_up_to_cent(self):
        order = self.make_order(garments=[{
            "garment_type": "other", "service_type": "wash-fold",
            "weight_grams": 4001, "color_group": "mixed",
            "fabric": "mixed"}])
        # 4.001 kg * 350 = 1400.35 -> 1401
        self.assertEqual(order["total_cents"], 1401)

    def test_wash_fold_needs_weight(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "other", "service_type": "wash-fold"}])

    def test_express_surcharge_50_percent(self):
        order = self.make_order(rush="express")
        self.assertEqual(order["surcharge_cents"], 650)
        self.assertEqual(order["total_cents"], 1950)

    def test_same_day_surcharge_100_percent(self):
        order = self.make_order(rush="same-day")
        self.assertEqual(order["total_cents"], 2600)

    def test_discount_bps(self):
        order = self.make_order(discount_bps=1000)
        self.assertEqual(order["discount_cents"], 130)
        self.assertEqual(order["total_cents"], 1170)

    def test_discount_cents(self):
        order = self.make_order(discount_cents=300)
        self.assertEqual(order["total_cents"], 1000)

    def test_discount_over_total_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(discount_cents=1301)

    def test_delivery_fee_below_threshold(self):
        order = self.make_order(delivery_requested=True)
        self.assertEqual(order["delivery_fee_cents"], 700)
        self.assertEqual(order["total_cents"], 2000)

    def test_delivery_free_above_threshold(self):
        order = self.make_order(
            garments=[{"garment_type": "shirt",
                       "service_type": "dry-clean", "quantity": 10}],
            delivery_requested=True)
        self.assertEqual(order["delivery_fee_cents"], 0)

    def test_delivery_needs_address(self):
        c = self.svc.add_customer("No Address", phone="555-7777")
        with self.assertRaises(ValidationError):
            self.make_order(customer=c, delivery_requested=True)

    def test_delicate_needs_acknowledgment(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "dress", "service_type": "dry-clean",
                "fabric": "silk"}])

    def test_delicate_with_acknowledgment_ok(self):
        order = self.make_order(garments=[{
            "garment_type": "dress", "service_type": "dry-clean",
            "fabric": "silk", "delicate_ack": True,
            "damage_notes": "Loose bead at neckline."}])
        self.assertTrue(order["garments"][0]["delicate"])

    def test_leather_is_delicate_by_default(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "leather-jacket",
                "service_type": "leather-special", "fabric": "leather"}])

    def test_empty_garments_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[])

    def test_unknown_garment_field_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "shirt", "service_type": "dry-clean",
                "sparkles": True}])

    def test_bad_quantity_rejected(self):
        for quantity in (0, -1, 1.5, True):
            with self.assertRaises(ValidationError):
                self.make_order(garments=[{
                    "garment_type": "shirt",
                    "service_type": "dry-clean",
                    "quantity": quantity}])

    def test_explicit_unit_price(self):
        order = self.make_order(garments=[{
            "garment_type": "coat", "service_type": "dry-clean",
            "unit_price_cents": 2500}])
        self.assertEqual(order["total_cents"], 2500)

    def test_no_price_available_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "coat", "service_type": "dry-clean"}])

    def test_price_item_service_mismatch_rejected(self):
        wash = [p for p in self.svc.list_price_items("wash")][0]
        with self.assertRaises(ValidationError):
            self.make_order(garments=[{
                "garment_type": "shirt", "service_type": "dry-clean",
                "price_item_id": wash["id"]}])

    def test_promised_before_intake_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(promised_at="2026-02-01T09:00:00+00:00")

    def test_promised_default_standard_48h(self):
        order = self.make_order()
        self.assertTrue(order["promised_at"].startswith("2026-02-04"))

    def test_promised_uses_longest_turnaround(self):
        order = self.make_order(garments=[{
            "garment_type": "dress", "service_type": "dry-clean",
            "fabric": "cotton"}])
        self.assertTrue(order["promised_at"].startswith("2026-02-05"))

    def test_express_promised_24h(self):
        order = self.make_order(rush="express")
        self.assertTrue(order["promised_at"].startswith("2026-02-03"))

    def test_bad_rush_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_order(rush="whenever")

    def test_order_balance_starts_at_total(self):
        order = self.make_order()
        self.assertEqual(order["balance_due_cents"], 1300)
        self.assertEqual(order["paid_cents"], 0)
