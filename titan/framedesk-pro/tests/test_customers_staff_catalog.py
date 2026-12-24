"""Customers, staff, service catalog, materials inventory, artworks."""
from helpers import FrameTestCase


class CustomerTests(FrameTestCase):
    def test_add_and_get(self):
        customer = self.customer(name="Ada")
        self.assertEqual(
            self.service.get_customer(customer["id"])["name"],
            "Ada")

    def test_phone_or_email_required(self):
        self.assertFails(self.service.add_customer, "No Contact")

    def test_bad_email_rejected(self):
        self.assertFails(self.service.add_customer, "X",
                         email="not-an-email")

    def test_bad_phone_rejected(self):
        self.assertFails(self.service.add_customer, "X",
                         phone="call-me")

    def test_duplicate_phone_rejected(self):
        self.customer(phone="555-0101")
        self.assertFails(self.customer, phone="5550101")

    def test_duplicate_phone_country_prefix(self):
        self.customer(phone="212-555-0101")
        self.assertFails(self.customer, phone="+1 (212) 555-0101")

    def test_duplicate_email_case_insensitive(self):
        self.customer(email="Ada@Example.com")
        self.assertFails(self.customer, email="ada@example.com")

    def test_bad_source_rejected(self):
        self.assertFails(self.customer, source="moon")

    def test_negative_credit_limit_rejected(self):
        self.assertFails(self.customer, credit_limit_cents=-1)

    def test_float_credit_limit_rejected(self):
        self.assertFails(self.customer, credit_limit_cents=10.5)

    def test_bool_credit_limit_rejected(self):
        self.assertFails(self.customer, credit_limit_cents=True)

    def test_update_customer(self):
        customer = self.customer()
        updated = self.service.update_customer(
            customer["id"], name="Renamed")
        self.assertEqual(updated["name"], "Renamed")

    def test_update_unknown_field_rejected(self):
        customer = self.customer()
        self.assertFails(self.service.update_customer,
                         customer["id"], nickname="x")

    def test_update_credit_below_balance_rejected(self):
        customer = self.customer(credit_limit_cents=1000)
        self.service.store.update(
            "customers", customer["id"],
            {"account_balance_cents": 800})
        self.assertFails(self.service.update_customer,
                         customer["id"], credit_limit_cents=500)

    def test_list_search(self):
        self.customer(name="Ada Lovelace")
        self.customer(name="Bob")
        self.assertEqual(
            len(self.service.list_customers(search="ada")), 1)

    def test_deactivate_and_reactivate(self):
        customer = self.customer()
        self.service.deactivate_customer(customer["id"])
        self.assertEqual(self.service.list_customers(), [])
        self.service.reactivate_customer(customer["id"])
        self.assertEqual(len(self.service.list_customers()), 1)

    def test_deactivate_twice_rejected(self):
        customer = self.customer()
        self.service.deactivate_customer(customer["id"])
        self.assertFails(self.service.deactivate_customer,
                         customer["id"])

    def test_get_missing_customer(self):
        self.assertFails(self.service.get_customer, 999)

    def test_statement_empty(self):
        customer = self.customer()
        statement = self.service.customer_statement(customer["id"])
        self.assertEqual(statement["by_currency"], {})

    def test_settle_without_balance_rejected(self):
        customer = self.customer()
        self.assertFails(self.service.settle_account,
                         customer["id"], 100)


class StaffTests(FrameTestCase):
    def test_add_staff(self):
        member = self.staff()
        self.assertEqual(member["role"], "framer")

    def test_bad_role_rejected(self):
        self.assertFails(self.staff, role="wizard")

    def test_piece_rate_bounds(self):
        self.assertFails(self.staff, piece_rate_bps=10001)

    def test_commission_bounds(self):
        self.assertFails(self.staff, commission_bps=-1)

    def test_update_staff_rates(self):
        member = self.staff()
        updated = self.service.update_staff(
            member["id"], hourly_rate_cents=4000)
        self.assertEqual(updated["hourly_rate_cents"], 4000)

    def test_deactivate_staff(self):
        member = self.staff()
        self.service.deactivate_staff(member["id"])
        self.assertEqual(self.service.list_staff(), [])

    def test_expiry_warnings(self):
        self.staff(certification_expires_on="2026-01-20")
        warnings = self.service.staff_expiry_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertFalse(warnings[0]["expired"])

    def test_expired_warning(self):
        self.staff(insurance_expires_on="2025-12-01")
        warnings = self.service.staff_expiry_warnings()
        self.assertTrue(warnings[0]["expired"])

    def test_no_warning_far_future(self):
        self.staff(certification_expires_on="2028-01-01")
        self.assertEqual(self.service.staff_expiry_warnings(), [])


class CatalogTests(FrameTestCase):
    def test_add_and_lookup_by_code(self):
        self.catalog()
        self.assertEqual(
            self.service.get_service_by_code("FRAME")["price_cents"],
            12000)

    def test_duplicate_code_rejected(self):
        self.catalog()
        self.assertFails(self.service.add_service, "FRAME", "Again")

    def test_bad_code_rejected(self):
        self.assertFails(self.service.add_service, "bad code!", "X")

    def test_bad_category_rejected(self):
        self.assertFails(self.service.add_service, "X1", "X",
                         category="magic")

    def test_update_price(self):
        self.catalog()
        service = self.service.get_service_by_code("FRAME")
        updated = self.service.update_service(
            service["id"], price_cents=13000)
        self.assertEqual(updated["price_cents"], 13000)

    def test_deactivate_service(self):
        self.catalog()
        service = self.service.get_service_by_code("FRAME")
        self.service.deactivate_service(service["id"])
        self.assertEqual(len(self.service.list_services()), 2)


class InventoryTests(FrameTestCase):
    def test_moulding_stocked_in_mm(self):
        items = self.materials()
        self.assertEqual(items["moulding"]["quantity"], 60000)

    def test_opening_stock_move_logged(self):
        items = self.materials()
        moves = self.service.list_stock_moves(
            item_id=items["moulding"]["id"])
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["balance_after"], 60000)

    def test_moulding_wrong_unit_rejected(self):
        self.assertFails(
            self.service.add_inventory_item, "M1", "Moulding",
            "moulding", "piece", "per_meter", profile_width_mm=30)

    def test_moulding_wrong_basis_rejected(self):
        self.assertFails(
            self.service.add_inventory_item, "M1", "Moulding",
            "moulding", "mm", "per_piece", profile_width_mm=30)

    def test_moulding_needs_profile_width(self):
        self.assertFails(
            self.service.add_inventory_item, "M1", "Moulding",
            "moulding", "mm", "per_meter")

    def test_sheet_stock_needs_dimensions(self):
        self.assertFails(
            self.service.add_inventory_item, "G1", "Glass",
            "glass", "sheet", "per_sqm")

    def test_duplicate_sku_rejected(self):
        self.materials()
        self.assertFails(
            self.service.add_inventory_item, "MOULD-OAK-30",
            "Again", "moulding", "mm", "per_meter",
            profile_width_mm=30)

    def test_receive_stock(self):
        items = self.materials()
        self.service.receive_stock(items["mat"]["id"], 5)
        self.assertEqual(
            self.service.get_inventory_item(
                items["mat"]["id"])["quantity"], 25)

    def test_receive_idempotent(self):
        items = self.materials()
        self.service.receive_stock(items["mat"]["id"], 5,
                                   idempotency_key="recv-1")
        self.service.receive_stock(items["mat"]["id"], 5,
                                   idempotency_key="recv-1")
        self.assertEqual(
            self.service.get_inventory_item(
                items["mat"]["id"])["quantity"], 25)

    def test_idempotency_key_reuse_conflict(self):
        items = self.materials()
        self.service.receive_stock(items["mat"]["id"], 5,
                                   idempotency_key="recv-1")
        self.assertFails(self.service.receive_stock,
                         items["mat"]["id"], 6,
                         idempotency_key="recv-1")

    def test_adjust_below_zero_rejected(self):
        items = self.materials()
        self.assertFails(self.service.adjust_stock,
                         items["mat"]["id"], -100)

    def test_adjust_zero_rejected(self):
        items = self.materials()
        self.assertFails(self.service.adjust_stock,
                         items["mat"]["id"], 0)

    def test_low_stock(self):
        items = self.materials()
        self.service.adjust_stock(items["mat"]["id"], -18)
        low = self.service.low_stock()
        self.assertIn("MAT-WHITE", [i["sku"] for i in low])

    def test_stock_count(self):
        items = self.materials()
        result = self.service.stock_count(items["mat"]["id"], 17)
        self.assertEqual(result["delta"], -3)
        self.assertEqual(result["item"]["quantity"], 17)

    def test_stock_count_no_change(self):
        items = self.materials()
        result = self.service.stock_count(items["mat"]["id"], 20)
        self.assertEqual(result["delta"], 0)
        self.assertIsNone(result["move"])

    def test_list_by_category(self):
        self.materials()
        self.assertEqual(
            len(self.service.list_inventory(category="glass")), 1)

    def test_update_retail_price(self):
        items = self.materials()
        updated = self.service.update_inventory_item(
            items["moulding"]["id"], retail_price_cents=2000)
        self.assertEqual(updated["retail_price_cents"], 2000)

    def test_deactivate_item(self):
        items = self.materials()
        self.service.deactivate_inventory_item(
            items["hardware"]["id"])
        self.assertFails(self.service.receive_stock,
                         items["hardware"]["id"], 1)


class ArtworkTests(FrameTestCase):
    def test_tag_sequential(self):
        customer = self.customer()
        first = self.artwork(customer["id"])
        second = self.artwork(customer["id"])
        self.assertEqual(first["tag_code"], "ART-000001")
        self.assertEqual(second["tag_code"], "ART-000002")

    def test_lookup_by_tag(self):
        art = self.artwork()
        self.assertEqual(
            self.service.get_artwork_by_tag(
                art["tag_code"])["id"], art["id"])

    def test_dimensions_required(self):
        self.assertFails(self.artwork, width_mm=0)

    def test_bad_medium_rejected(self):
        self.assertFails(self.artwork, medium="hologram")

    def test_bad_condition_rejected(self):
        self.assertFails(self.artwork, condition_grade="minty")

    def test_photo_path_rejected(self):
        self.assertFails(self.artwork,
                         photo_refs="/etc/passwd.jpg")

    def test_photo_url_rejected(self):
        self.assertFails(
            self.artwork,
            photo_refs="https://example.com/x.jpg")

    def test_photo_refs_accepted(self):
        art = self.artwork(photo_refs="front.jpg,back.png")
        self.assertEqual(art["photo_refs"], "front.jpg,back.png")

    def test_for_sale_with_customer_rejected(self):
        customer = self.customer()
        self.assertFails(self.artwork, customer["id"],
                         status="for_sale")

    def test_update_declared_value(self):
        art = self.artwork()
        updated = self.service.update_artwork(
            art["id"], declared_value_cents=90000)
        self.assertEqual(updated["declared_value_cents"], 90000)

    def test_history(self):
        self.catalog()
        customer = self.customer()
        art = self.artwork(customer["id"])
        self.job(customer, art)
        history = self.service.artwork_history(art["id"])
        self.assertEqual(len(history["jobs"]), 1)

    def test_insurance_warning(self):
        self.artwork(insurance_expires_on="2026-01-25")
        warnings = self.service.artwork_insurance_warnings()
        self.assertEqual(len(warnings), 1)

    def test_list_by_medium(self):
        self.artwork(medium="oil")
        self.artwork(medium="print")
        self.assertEqual(
            len(self.service.list_artworks(medium="oil")), 1)

    def test_dimensions_frozen_during_job(self):
        self.catalog()
        customer = self.customer()
        art = self.artwork(customer["id"])
        self.job(customer, art)
        self.assertFails(self.service.update_artwork, art["id"],
                         width_mm=500)
