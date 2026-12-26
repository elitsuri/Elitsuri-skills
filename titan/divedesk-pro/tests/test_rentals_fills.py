"""Rentals (cert/depth/tank/service gates) and tank fills."""
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_staff)
from divedesk.errors import ConflictError, ValidationError


class RentalPricingTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)

    def test_day_rental_price_and_deposit(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.assertEqual(rental["total_cents"], 2500)
        self.assertEqual(rental["deposit_required_cents"], 20000)
        self.assertEqual(rental["contract_number"], "RNT-000001")
        self.assertEqual(rental["status"], "reserved")

    def test_multi_item_rental(self):
        now = self.svc.now()
        rental = self.svc.create_rental(
            self.customer["id"],
            [{"asset_code": "BCD-001"}, {"asset_code": "REG-001"},
             {"asset_code": "TNK-001"}],
            now, now + timedelta(days=1), planned_max_depth_m=18)
        self.assertEqual(rental["subtotal_cents"], 2500 + 3000 + 1200)
        self.assertEqual(rental["deposit_required_cents"],
                         20000 + 25000 + 10000)

    def test_half_day_units(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"], hours=13,
                             plan="half_day")
        self.assertEqual(rental["items"][0]["units"], 2)
        self.assertEqual(rental["total_cents"], 3000)

    def test_week_plan(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"], hours=24 * 8,
                             plan="week")
        self.assertEqual(rental["items"][0]["units"], 2)
        self.assertEqual(rental["total_cents"], 24000)

    def test_tax_snapshot(self):
        self.svc.set_setting("tax_bps", 1000)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.assertEqual(rental["tax_cents"], 250)
        self.assertEqual(rental["total_cents"], 2750)
        self.svc.set_setting("tax_bps", 0)
        self.assertEqual(
            self.svc.get_rental(rental["id"])["tax_cents"], 250)

    def test_discount_with_reason(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"],
                             discount_cents=500,
                             discount_reason="club member")
        self.assertEqual(rental["total_cents"], 2000)

    def test_discount_needs_reason(self):
        with self.assertRaises(ValidationError):
            make_rental(self.svc, self.customer["id"],
                        self.fleet["bcd"]["id"], discount_cents=500)

    def test_discount_cap(self):
        with self.assertRaises(ValidationError):
            make_rental(self.svc, self.customer["id"],
                        self.fleet["bcd"]["id"], discount_cents=2000,
                        discount_reason="too much")

    def test_discount_bps(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"],
                             discount_bps=1000,
                             discount_reason="club")
        self.assertEqual(rental["discount_cents"], 250)

    def test_empty_items_rejected(self):
        now = self.svc.now()
        with self.assertRaises(ValidationError):
            self.svc.create_rental(self.customer["id"], [], now,
                                   now + timedelta(days=1))

    def test_duplicate_item_rejected(self):
        now = self.svc.now()
        with self.assertRaises(ValidationError):
            self.svc.create_rental(
                self.customer["id"],
                [{"asset_code": "BCD-001"},
                 {"asset_code": "BCD-001"}],
                now, now + timedelta(days=1))

    def test_end_before_start_rejected(self):
        now = self.svc.now()
        with self.assertRaises(ValidationError):
            self.svc.create_rental(
                self.customer["id"], [{"asset_code": "BCD-001"}],
                now, now)

    def test_inactive_customer_rejected(self):
        self.svc.update_customer(self.customer["id"], active=False)
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"],
                        self.fleet["bcd"]["id"])

    def test_maintenance_equipment_rejected(self):
        self.svc.set_equipment_status(self.fleet["bcd"]["id"],
                                      "maintenance")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"],
                        self.fleet["bcd"]["id"])


class RentalSafetyGateTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.fleet = seed_fleet(self.svc)

    def _customer(self, cert, **kwargs):
        kwargs.setdefault("email", f"{cert}@example.com")
        return seed_customer(self.svc, name=cert, cert_level=cert,
                             **kwargs)

    def test_uncertified_cannot_rent_life_support(self):
        customer = self._customer("none")
        for key in ("bcd", "regulator", "tank", "computer"):
            with self.assertRaises(ConflictError, msg=key):
                make_rental(self.svc, customer["id"],
                            self.fleet[key]["id"],
                            planned_max_depth_m=0)

    def test_discover_cannot_rent_life_support(self):
        customer = self._customer("discover")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"],
                        self.fleet["bcd"]["id"],
                        planned_max_depth_m=12)

    def test_uncertified_can_rent_soft_gear(self):
        customer = self._customer("none")
        rental = make_rental(self.svc, customer["id"],
                             self.fleet["wetsuit"]["id"],
                             planned_max_depth_m=0)
        self.assertEqual(rental["status"], "reserved")

    def test_open_water_depth_gate(self):
        customer = self._customer("open_water")
        make_rental(self.svc, customer["id"],
                    self.fleet["bcd"]["id"], planned_max_depth_m=18)
        other = seed_equipment(self.svc, "BCD-002", "bcd")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], other["id"],
                        planned_max_depth_m=19)

    def test_advanced_depth_gate(self):
        customer = self._customer("advanced_open_water")
        make_rental(self.svc, customer["id"],
                    self.fleet["bcd"]["id"], planned_max_depth_m=30)
        other = seed_equipment(self.svc, "BCD-002", "bcd")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], other["id"],
                        planned_max_depth_m=31)

    def test_rescue_depth_gate(self):
        customer = self._customer("rescue")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"],
                        self.fleet["bcd"]["id"],
                        planned_max_depth_m=41)

    def test_expired_vip_blocks_rental(self):
        tank = seed_equipment(self.svc, "TNK-OLD", "tank",
                              vip_expires_on="2026-01-01")
        customer = self._customer("open_water")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], tank["id"])

    def test_expired_hydro_blocks_rental(self):
        tank = seed_equipment(self.svc, "TNK-OLD", "tank",
                              hydro_expires_on="2026-01-01")
        customer = self._customer("open_water")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], tank["id"])

    def test_unrecorded_vip_blocks_rental(self):
        tank = seed_equipment(self.svc, "TNK-OLD", "tank",
                              vip_expires_on=None)
        customer = self._customer("open_water")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], tank["id"])

    def test_vip_expiring_today_is_still_valid(self):
        tank = seed_equipment(self.svc, "TNK-EDGE", "tank",
                              vip_expires_on="2026-12-20")
        customer = self._customer("open_water")
        # Expiry day itself is valid for a rental that ends that
        # day (coverage must span the whole rental period).
        rental = make_rental(self.svc, customer["id"], tank["id"],
                             hours=12, plan="half_day")
        self.assertEqual(rental["status"], "reserved")

    def test_overdue_service_blocks_rental(self):
        reg = seed_equipment(self.svc, "REG-OLD", "regulator",
                             service_due_on="2026-01-01")
        customer = self._customer("open_water")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], reg["id"])

    def test_no_service_record_blocks_rental(self):
        reg = seed_equipment(self.svc, "REG-NEW", "regulator",
                             last_service_on=None,
                             service_due_on=None)
        customer = self._customer("open_water")
        with self.assertRaises(ConflictError):
            make_rental(self.svc, customer["id"], reg["id"])

    def test_wetsuit_has_no_service_gate(self):
        suit = seed_equipment(self.svc, "WS-OLD", "wetsuit",
                              service_due_on="2020-01-01")
        customer = self._customer("open_water")
        rental = make_rental(self.svc, customer["id"], suit["id"])
        self.assertEqual(rental["status"], "reserved")


class RentalLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)

    def test_checkout_requires_waiver(self):
        customer = seed_customer(self.svc, name="No Waiver",
                                 email="nw@example.com", waiver=False)
        rental = make_rental(self.svc, customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])
        self.svc.sign_waiver(customer["id"])
        self.assertEqual(
            self.svc.checkout_rental(rental["id"])["status"],
            "checked_out")

    def test_checkout_requires_deposit(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])

    def test_checkout_deposit_policy_off(self):
        self.svc.set_setting("deposit_required", 0)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.assertEqual(
            self.svc.checkout_rental(rental["id"])["status"],
            "checked_out")

    def test_checkout_marks_equipment_rented_and_counts(self):
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["bcd"]["id"])
        equip = self.svc.get_equipment(self.fleet["bcd"]["id"])
        self.assertEqual(equip["status"], "rented")
        self.assertEqual(equip["rental_count"], 1)
        self.assertEqual(equip["rentals_since_service"], 1)

    def test_checkout_rechecks_tank_vip(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["tank"]["id"])
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        self.svc.update_equipment(self.fleet["tank"]["id"],
                                  vip_expires_on="2026-12-01")
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])

    def test_checkout_rechecks_service_due(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["regulator"]["id"])
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        self.svc.update_equipment(self.fleet["regulator"]["id"],
                                  service_due_on="2026-12-01")
        with self.assertRaises(ConflictError):
            self.svc.checkout_rental(rental["id"])

    def test_double_booking_rejected(self):
        make_rental(self.svc, self.customer["id"],
                    self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            make_rental(self.svc, self.customer["id"],
                        self.fleet["bcd"]["id"])

    def test_back_to_back_booking_ok(self):
        now = self.svc.now()
        make_rental(self.svc, self.customer["id"],
                    self.fleet["bcd"]["id"], start=now)
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"],
                             start=now + timedelta(hours=24))
        self.assertEqual(rental["status"], "reserved")

    def test_availability_search(self):
        now = self.svc.now()
        make_rental(self.svc, self.customer["id"],
                    self.fleet["bcd"]["id"])
        available = self.svc.search_availability(
            now, now + timedelta(days=1), equip_type="bcd")
        self.assertEqual(available, [])
        check = self.svc.check_availability(
            self.fleet["bcd"]["id"], now, now + timedelta(days=1))
        self.assertFalse(check["available"])
        self.assertEqual(len(check["blockers"]), 1)

    def test_cancel_frees_equipment(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        self.svc.cancel_rental(rental["id"])
        again = make_rental(self.svc, self.customer["id"],
                            self.fleet["bcd"]["id"])
        self.assertEqual(again["status"], "reserved")

    def test_cancel_checked_out_rejected(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_rental(rental["id"])

    def test_return_on_time_no_late_fee(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.clock.advance(hours=20)
        returned = self.svc.return_rental(rental["id"])
        self.assertEqual(returned["status"], "returned")
        self.assertEqual(returned["late_fee_cents"], 0)
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["bcd"]["id"])["status"], "available")

    def test_late_fee_per_hour(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.clock.advance(hours=27)
        returned = self.svc.return_rental(rental["id"])
        self.assertEqual(returned["late_fee_cents"], 1500)

    def test_late_fee_capped(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.svc.clock.advance(days=30)
        returned = self.svc.return_rental(rental["id"])
        self.assertEqual(returned["late_fee_cents"], 20000)

    def test_overdue_flag(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        self.assertFalse(self.svc.get_rental(rental["id"])["overdue"])
        self.svc.clock.advance(hours=25)
        self.assertTrue(self.svc.get_rental(rental["id"])["overdue"])
        self.assertEqual(
            len(self.svc.list_rentals(status="overdue")), 1)

    def test_partial_return(self):
        now = self.svc.now()
        rental = self.svc.create_rental(
            self.customer["id"],
            [{"asset_code": "BCD-001"}, {"asset_code": "FIN-001"}],
            now, now + timedelta(days=1), planned_max_depth_m=18)
        self.svc.record_payment(
            "rental", rental["id"],
            rental["deposit_required_cents"], kind="deposit",
            method="card")
        self.svc.checkout_rental(rental["id"])
        partial = self.svc.return_items(
            rental["id"],
            [{"equipment_id": self.fleet["fins"]["id"]}])
        self.assertEqual(partial["status"], "checked_out")
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["fins"]["id"])["status"], "available")
        done = self.svc.return_rental(rental["id"])
        self.assertEqual(done["status"], "returned")

    def test_damage_charge_and_maintenance(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        returned = self.svc.return_items(rental["id"], [{
            "equipment_id": self.fleet["bcd"]["id"],
            "condition": "damaged", "damage_cents": 5000,
            "damage_notes": "torn bladder"}])
        self.assertEqual(returned["damage_cents"], 5000)
        self.assertEqual(returned["total_cents"], 2500 + 5000)
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["bcd"]["id"])["status"], "maintenance")

    def test_damage_needs_notes(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.return_items(rental["id"], [{
                "equipment_id": self.fleet["bcd"]["id"],
                "damage_cents": 100}])

    def test_damage_capped_at_replacement(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.return_items(rental["id"], [{
                "equipment_id": self.fleet["bcd"]["id"],
                "damage_cents": 999999,
                "damage_notes": "destroyed"}])

    def test_mark_lost_default_charge(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["fins"]["id"])
        # fins purchase cost defaults to 42000 in the fixture
        result = self.svc.mark_equipment_lost(
            rental["id"], self.fleet["fins"]["id"])
        self.assertEqual(result["damage_cents"], 42000)
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["fins"]["id"])["status"], "lost")
        self.assertEqual(result["status"], "returned")

    def test_mark_lost_charge_cap(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["fins"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.mark_equipment_lost(
                rental["id"], self.fleet["fins"]["id"],
                charge_cents=999999)

    def test_extend_rental_reprices(self):
        rental = checked_out_rental(self.svc, self.customer["id"],
                                    self.fleet["bcd"]["id"])
        extended = self.svc.extend_rental(
            rental["id"], self.svc.now() + timedelta(days=3))
        self.assertEqual(extended["items"][0]["units"], 3)
        self.assertEqual(extended["total_cents"], 7500)

    def test_extend_into_booking_rejected(self):
        now = self.svc.now()
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"], start=now)
        make_rental(self.svc, self.customer["id"],
                    self.fleet["bcd"]["id"],
                    start=now + timedelta(hours=24))
        with self.assertRaises(ConflictError):
            self.svc.extend_rental(rental["id"],
                                   now + timedelta(days=2))

    def test_extend_backwards_rejected(self):
        rental = make_rental(self.svc, self.customer["id"],
                             self.fleet["bcd"]["id"])
        with self.assertRaises(ValidationError):
            self.svc.extend_rental(rental["id"], self.svc.now())


class FillTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        _inst, _guide, self.tech = seed_staff(self.svc)

    def test_air_fill_default_price(self):
        fill = self.svc.create_fill(self.fleet["tank"]["id"],
                                    end_pressure_bar=200)
        self.assertEqual(fill["gas_type"], "air")
        self.assertEqual(fill["o2_percent_x10"], 209)
        self.assertEqual(fill["price_cents"], 800)
        self.assertEqual(fill["total_cents"], 800)
        self.assertEqual(fill["status"], "completed")

    def test_nitrox_fill_records_analysis_and_mod(self):
        fill = self.svc.create_fill(
            self.fleet["tank"]["id"], gas_type="nitrox",
            o2_percent_x10=320, measured_o2_x10=318,
            customer_id=self.customer["id"],
            filled_by_id=self.tech["id"], end_pressure_bar=210)
        self.assertEqual(fill["mod_m"], 33)
        self.assertEqual(fill["measured_o2_x10"], 318)
        self.assertEqual(fill["price_cents"], 1400)

    def test_trimix_fill(self):
        fill = self.svc.create_fill(
            self.fleet["tank"]["id"], gas_type="trimix",
            o2_percent_x10=180, helium_percent_x10=450,
            measured_o2_x10=181, customer_id=self.customer["id"],
            filled_by_id=self.tech["id"])
        self.assertEqual(fill["price_cents"], 4500)
        self.assertEqual(fill["helium_percent_x10"], 450)

    def test_fill_non_tank_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_fill(self.fleet["bcd"]["id"])

    def test_fill_expired_vip_blocked(self):
        tank = seed_equipment(self.svc, "TNK-OLD", "tank",
                              vip_expires_on="2026-01-01")
        with self.assertRaises(ConflictError):
            self.svc.create_fill(tank["id"])

    def test_fill_expired_hydro_blocked(self):
        tank = seed_equipment(self.svc, "TNK-OLD", "tank",
                              hydro_expires_on="2026-01-01")
        with self.assertRaises(ConflictError):
            self.svc.create_fill(tank["id"])

    def test_fill_unrecorded_hydro_blocked(self):
        tank = seed_equipment(self.svc, "TNK-OLD", "tank",
                              hydro_expires_on=None)
        with self.assertRaises(ConflictError):
            self.svc.create_fill(tank["id"])

    def test_fill_rented_tank_blocked(self):
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["tank"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_fill(self.fleet["tank"]["id"])

    def test_fill_maintenance_tank_blocked(self):
        self.svc.set_equipment_status(self.fleet["tank"]["id"],
                                      "maintenance")
        with self.assertRaises(ConflictError):
            self.svc.create_fill(self.fleet["tank"]["id"])

    def test_nitrox_needs_certified_customer(self):
        customer = seed_customer(
            self.svc, name="Bob", email="bob@example.com",
            cert_level="open_water", nitrox_certified=False)
        with self.assertRaises(ConflictError):
            self.svc.create_fill(
                self.fleet["tank"]["id"], gas_type="nitrox",
                o2_percent_x10=320, measured_o2_x10=320,
                customer_id=customer["id"],
                filled_by_id=self.tech["id"])

    def test_trimix_needs_advanced(self):
        customer = seed_customer(
            self.svc, name="Bob", email="bob@example.com",
            cert_level="open_water", nitrox_certified=True)
        with self.assertRaises(ConflictError):
            self.svc.create_fill(
                self.fleet["tank"]["id"], gas_type="trimix",
                o2_percent_x10=180, helium_percent_x10=450,
                measured_o2_x10=180, customer_id=customer["id"],
                filled_by_id=self.tech["id"])

    def test_fill_without_customer_air_ok(self):
        fill = self.svc.create_fill(self.fleet["tank"]["id"])
        self.assertIsNone(fill["customer_id"])

    def test_fill_pressure_sanity(self):
        with self.assertRaises(ValidationError):
            self.svc.create_fill(self.fleet["tank"]["id"],
                                 start_pressure_bar=200,
                                 end_pressure_bar=100)
        with self.assertRaises(ValidationError):
            self.svc.create_fill(self.fleet["tank"]["id"],
                                 end_pressure_bar=500)

    def test_fill_custom_price_and_tax(self):
        self.svc.set_setting("tax_bps", 1000)
        fill = self.svc.create_fill(self.fleet["tank"]["id"],
                                    price_cents=1000)
        self.assertEqual(fill["tax_cents"], 100)
        self.assertEqual(fill["total_cents"], 1100)

    def test_fill_operator_role_gate(self):
        sales = self.svc.add_staff("Sue", role="sales")
        with self.assertRaises(ValidationError):
            self.svc.create_fill(self.fleet["tank"]["id"],
                                 filled_by_id=sales["id"])

    def test_list_fills_filter(self):
        self.svc.create_fill(self.fleet["tank"]["id"])
        self.svc.create_fill(
            self.fleet["tank"]["id"], gas_type="nitrox",
            o2_percent_x10=320, measured_o2_x10=320,
            customer_id=self.customer["id"],
            filled_by_id=self.tech["id"])
        self.assertEqual(len(self.svc.list_fills()), 2)
        self.assertEqual(
            len(self.svc.list_fills(gas_type="nitrox")), 1)

    def test_cancel_fill(self):
        fill = self.svc.create_fill(self.fleet["tank"]["id"])
        cancelled = self.svc.cancel_fill(fill["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.cancel_fill(fill["id"])

    def test_pay_for_fill(self):
        fill = self.svc.create_fill(self.fleet["tank"]["id"])
        self.svc.record_payment("fill", fill["id"], 800,
                                method="cash")
        self.assertEqual(
            self.svc.get_fill(fill["id"])["balance_cents"], 0)
        with self.assertRaises(ConflictError):
            self.svc.record_payment("fill", fill["id"], 1)


if __name__ == "__main__":
    unittest.main()
