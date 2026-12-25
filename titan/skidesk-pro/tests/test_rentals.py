import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet)
from skidesk import ConflictError, ValidationError


class RentalCreationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)

    def test_day_rental_pricing(self):
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"], hours=24)
        self.assertEqual(r["contract_number"], "RNT-000001")
        self.assertEqual(r["subtotal_cents"], 4000)
        self.assertEqual(r["total_cents"], 4000)
        self.assertEqual(r["deposit_required_cents"], 20000)
        self.assertEqual(r["status"], "reserved")

    def test_rate_plans(self):
        cases = [("half_day", 12, 2500), ("half_day", 13, 5000),
                 ("day", 49, 12000), ("weekend", 48, 7000),
                 ("weekend", 96, 14000), ("week", 168, 18000),
                 ("week", 200, 36000)]
        for idx, (plan, hours, expected) in enumerate(cases):
            equip = seed_equipment(self.s, f"SKI-1{idx:02d}")
            start = self.s.now() + timedelta(days=30 * idx)
            r = make_rental(self.s, self.customer["id"], equip["id"],
                            hours=hours, plan=plan, start=start)
            self.assertEqual(r["subtotal_cents"], expected,
                             (plan, hours))

    def test_multi_item_rental(self):
        start = self.s.now()
        r = self.s.create_rental(
            self.customer["id"],
            [{"equipment_id": self.fleet["skis"]["id"]},
             {"equipment_id": self.fleet["boots"]["id"]},
             {"equipment_id": self.fleet["helmet"]["id"]}],
            start, start + timedelta(hours=24))
        self.assertEqual(r["subtotal_cents"], 4000 + 1500 + 1000)
        self.assertEqual(r["deposit_required_cents"],
                         20000 + 8000 + 5000)
        self.assertEqual(len(r["items"]), 3)

    def test_tax_applied(self):
        self.s.set_setting("tax_bps", 1000)  # 10%
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])
        self.assertEqual(r["tax_cents"], 400)
        self.assertEqual(r["total_cents"], 4400)

    def test_discount_percent_and_fixed(self):
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"], discount_bps=1000,
                        discount_reason="local")
        self.assertEqual(r["discount_cents"], 400)
        self.assertEqual(r["total_cents"], 3600)
        r2 = make_rental(self.s, self.customer["id"],
                         self.fleet["board"]["id"], discount_cents=500,
                         discount_reason="promo")
        self.assertEqual(r2["total_cents"], 4000)

    def test_discount_rules(self):
        eid = self.fleet["skis"]["id"]
        cid = self.customer["id"]
        with self.assertRaises(ValidationError):  # no reason
            make_rental(self.s, cid, eid, discount_cents=100)
        with self.assertRaises(ValidationError):  # both kinds
            make_rental(self.s, cid, eid, discount_cents=100,
                        discount_bps=100, discount_reason="x")
        with self.assertRaises(ValidationError):  # over 50% cap
            make_rental(self.s, cid, eid, discount_bps=6000,
                        discount_reason="x")

    def test_creation_validation(self):
        cid, eid = self.customer["id"], self.fleet["skis"]["id"]
        now = self.s.now()
        bad = [
            lambda: self.s.create_rental(cid, [], now,
                                         now + timedelta(days=1)),
            lambda: self.s.create_rental(
                cid, [{"equipment_id": eid}], now, now),
            lambda: self.s.create_rental(
                cid, [{"equipment_id": eid},
                      {"equipment_id": eid}], now,
                now + timedelta(days=1)),
            lambda: self.s.create_rental(
                cid, [{"equipment_id": eid, "rate_plan": "month"}],
                now, now + timedelta(days=1)),
            lambda: self.s.create_rental(
                cid, [{"equipment_id": 9999}], now,
                now + timedelta(days=1)),
        ]
        for fn in bad:
            with self.assertRaises(Exception):
                fn()

    def test_unrentable_statuses(self):
        for status in ("maintenance", "retired", "lost"):
            equip = seed_equipment(self.s, f"SKI-{status[:3].upper()}",
                                   status=status)
            with self.assertRaises(ConflictError):
                make_rental(self.s, self.customer["id"], equip["id"])

    def test_inactive_customer(self):
        self.s.update_customer(self.customer["id"], active=False)
        with self.assertRaises(ConflictError):
            make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])


class OverlapTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.skis = seed_equipment(self.s)

    def test_overlapping_reservation_rejected(self):
        make_rental(self.s, self.customer["id"], self.skis["id"],
                    hours=24)
        with self.assertRaises(ConflictError):
            make_rental(self.s, self.customer["id"], self.skis["id"],
                        hours=24,
                        start=self.s.now() + timedelta(hours=12))

    def test_back_to_back_allowed(self):
        make_rental(self.s, self.customer["id"], self.skis["id"],
                    hours=24)
        r = make_rental(self.s, self.customer["id"], self.skis["id"],
                        hours=24,
                        start=self.s.now() + timedelta(hours=24))
        self.assertEqual(r["status"], "reserved")

    def test_cancelled_frees_asset(self):
        r = make_rental(self.s, self.customer["id"], self.skis["id"])
        self.s.cancel_rental(r["id"])
        r2 = make_rental(self.s, self.customer["id"], self.skis["id"])
        self.assertEqual(r2["status"], "reserved")

    def test_availability_search(self):
        seed_equipment(self.s, "BOT-001", "boots", size_label="27.5")
        make_rental(self.s, self.customer["id"], self.skis["id"])
        start, end = self.s.now(), self.s.now() + timedelta(hours=24)
        free = self.s.search_availability(start, end,
                                          equip_type="skis")
        self.assertEqual(free, [])
        free_boots = self.s.search_availability(start, end,
                                                equip_type="boots")
        self.assertEqual(len(free_boots), 1)
        check = self.s.check_availability(self.skis["id"], start, end)
        self.assertFalse(check["available"])
        self.assertEqual(len(check["blockers"]), 1)
        later = self.s.check_availability(
            self.skis["id"], end, end + timedelta(hours=24))
        self.assertTrue(later["available"])

    def test_availability_length_filter(self):
        seed_equipment(self.s, "SKI-SHORT", length_cm=140,
                       size_label="140")
        start, end = self.s.now(), self.s.now() + timedelta(hours=24)
        long_only = self.s.search_availability(
            start, end, equip_type="skis", min_length_cm=160)
        self.assertEqual([e["asset_code"] for e in long_only],
                         ["SKI-001"])


class CheckoutReturnTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(self.s)
        self.fleet = seed_fleet(self.s)

    def test_checkout_requires_waiver(self):
        no_waiver = seed_customer(self.s, "No Waiver", waiver=False)
        r = make_rental(self.s, no_waiver["id"],
                        self.fleet["skis"]["id"])
        self.s.record_payment("rental", r["id"], 20000,
                              kind="deposit")
        with self.assertRaises(ConflictError):
            self.s.checkout_rental(r["id"])
        self.s.sign_waiver(no_waiver["id"])
        self.assertEqual(self.s.checkout_rental(r["id"])["status"],
                         "checked_out")

    def test_checkout_requires_deposit(self):
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])
        with self.assertRaises(ConflictError):
            self.s.checkout_rental(r["id"])
        self.s.record_payment("rental", r["id"], 10000,
                              kind="deposit")
        with self.assertRaises(ConflictError):
            self.s.checkout_rental(r["id"])
        self.s.record_payment("rental", r["id"], 10000,
                              kind="deposit")
        self.assertEqual(self.s.checkout_rental(r["id"])["status"],
                         "checked_out")

    def test_deposit_not_required_setting(self):
        self.s.set_setting("deposit_required", 0)
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])
        self.assertEqual(self.s.checkout_rental(r["id"])["status"],
                         "checked_out")

    def test_checkout_marks_equipment_rented_and_counts(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        equip = self.s.get_equipment(self.fleet["skis"]["id"])
        self.assertEqual(equip["status"], "rented")
        self.assertEqual(equip["rental_count"], 1)
        self.assertEqual(equip["rentals_since_service"], 1)
        self.assertEqual(r["unreturned_items"], 1)

    def test_double_checkout_fails(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        with self.assertRaises(ConflictError):
            self.s.checkout_rental(r["id"])

    def test_second_rental_same_asset_blocked_while_out(self):
        checked_out_rental(self.s, self.customer["id"],
                           self.fleet["skis"]["id"], hours=24)
        with self.assertRaises(ConflictError):
            make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"], hours=24,
                        start=self.s.now() + timedelta(hours=2))

    def test_return_on_time_no_late_fee(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"], hours=24)
        self.s.clock.advance(hours=20)
        returned = self.s.return_rental(r["id"])
        self.assertEqual(returned["status"], "returned")
        self.assertEqual(returned["late_fee_cents"], 0)
        self.assertEqual(
            self.s.get_equipment(self.fleet["skis"]["id"])["status"],
            "available")

    def test_late_fee_and_cap(self):
        self.s.set_setting("late_fee_per_hour_cents", 500)
        self.s.set_setting("late_fee_cap_cents", 2000)
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"], hours=24)
        self.s.clock.advance(hours=24 + 10)
        self.assertEqual(self.s.get_rental(r["id"])["display_status"],
                         "overdue")
        returned = self.s.return_rental(r["id"])
        self.assertEqual(returned["late_fee_cents"], 2000)  # capped
        self.assertEqual(returned["total_cents"], 4000 + 2000)

    def test_damage_charge(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        with self.assertRaises(ValidationError):
            self.s.return_rental(r["id"], damage_cents=3000)
        returned = self.s.return_rental(
            r["id"], condition="damaged", damage_cents=3000,
            damage_notes="core shot")
        self.assertEqual(returned["damage_cents"], 3000)
        self.assertEqual(returned["total_cents"], 7000)
        self.assertEqual(
            self.s.get_equipment(self.fleet["skis"]["id"])["status"],
            "maintenance")

    def test_partial_return(self):
        start = self.s.now()
        r = self.s.create_rental(
            self.customer["id"],
            [{"equipment_id": self.fleet["skis"]["id"]},
             {"equipment_id": self.fleet["boots"]["id"]}],
            start, start + timedelta(hours=24))
        self.s.record_payment("rental", r["id"],
                              r["deposit_required_cents"],
                              kind="deposit")
        self.s.checkout_rental(r["id"])
        partial = self.s.return_items(
            r["id"], [{"equipment_id": self.fleet["boots"]["id"]}])
        self.assertEqual(partial["status"], "checked_out")
        self.assertEqual(partial["unreturned_items"], 1)
        with self.assertRaises(ConflictError):
            self.s.return_items(
                r["id"], [{"equipment_id": self.fleet["boots"]["id"]}])
        done = self.s.return_items(
            r["id"], [{"equipment_id": self.fleet["skis"]["id"]}])
        self.assertEqual(done["status"], "returned")

    def test_return_wrong_item(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        with self.assertRaises(ValidationError):
            self.s.return_items(
                r["id"], [{"equipment_id": self.fleet["boots"]["id"]}])

    def test_return_reserved_fails(self):
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])
        with self.assertRaises(ConflictError):
            self.s.return_rental(r["id"])

    def test_lost_equipment(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        result = self.s.mark_equipment_lost(
            r["id"], self.fleet["skis"]["id"])
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["damage_cents"], 45000)
        self.assertEqual(
            self.s.get_equipment(self.fleet["skis"]["id"])["status"],
            "lost")

    def test_extend_rental(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"], hours=24)
        extended = self.s.extend_rental(
            r["id"], self.s.now() + timedelta(hours=72))
        self.assertEqual(extended["subtotal_cents"], 12000)
        with self.assertRaises(ValidationError):
            self.s.extend_rental(r["id"],
                                 self.s.now() + timedelta(hours=48))

    def test_extend_into_booking_conflicts(self):
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"], hours=24)
        make_rental(self.s, self.customer["id"],
                    self.fleet["skis"]["id"], hours=24,
                    start=self.s.now() + timedelta(hours=24))
        with self.assertRaises(ConflictError):
            self.s.extend_rental(r["id"],
                                 self.s.now() + timedelta(hours=72))

    def test_cancel_rules(self):
        r = make_rental(self.s, self.customer["id"],
                        self.fleet["skis"]["id"])
        self.s.record_payment("rental", r["id"], 20000,
                              kind="deposit")
        with self.assertRaises(ConflictError):
            self.s.cancel_rental(r["id"])
        self.s.refund_payment("rental", r["id"], 20000, kind="deposit")
        self.assertEqual(self.s.cancel_rental(r["id"])["status"],
                         "cancelled")
        with self.assertRaises(ConflictError):
            self.s.cancel_rental(r["id"])

    def test_release_deposit_applies_to_balance(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        self.s.return_rental(r["id"])
        released = self.s.release_deposit(r["id"])
        self.assertEqual(released["deposit_applied_cents"], 4000)
        self.assertEqual(released["deposit_released_cents"], 16000)
        self.assertEqual(released["balance_cents"], 0)
        self.assertEqual(released["deposit_collected_cents"], 0)
        with self.assertRaises(ConflictError):
            self.s.release_deposit(r["id"])

    def test_release_deposit_before_return_fails(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"])
        with self.assertRaises(ConflictError):
            self.s.release_deposit(r["id"])

    def test_overdue_listing(self):
        r = checked_out_rental(self.s, self.customer["id"],
                               self.fleet["skis"]["id"], hours=24)
        self.s.clock.advance(hours=30)
        overdue = self.s.list_rentals(overdue_only=True)
        self.assertEqual([x["id"] for x in overdue], [r["id"]])
        self.assertEqual(len(self.s.list_rentals(status="overdue")),
                         1)


if __name__ == "__main__":
    unittest.main()
