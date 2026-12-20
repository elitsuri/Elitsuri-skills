import unittest
from datetime import date, datetime, time, timedelta

from helpers import (confirmed_order, future, make_arrangement,
                     make_customer, make_order, make_service, make_slot,
                     make_staff, make_variety, make_zone)
from floristdesk.errors import ConflictError, ValidationError

TODAY = date.today()


class OrderCreationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_pickup_order_totals_and_vat(self):
        order = make_order(self.s, arrangement=make_arrangement(
            self.s, price=11800))
        self.assertEqual(order["status"], "draft")
        self.assertEqual(order["gross_cents"], 11800)
        self.assertEqual(order["net_cents"], 10000)
        self.assertEqual(order["vat_cents"], 1800)
        self.assertEqual(order["delivery_fee_cents"], 0)

    def test_delivery_fee_added(self):
        zone = make_zone(self.s, fee=3500)
        order = make_order(self.s, arrangement=make_arrangement(
            self.s, price=10000), fulfillment="delivery",
            delivery_zone_id=zone["id"], recipient_address="1 Main St")
        self.assertEqual(order["gross_cents"], 13500)

    def test_delivery_requires_zone(self):
        with self.assertRaises(ValidationError):
            make_order(self.s, fulfillment="delivery",
                       recipient_address="1 Main St")

    def test_delivery_requires_address(self):
        zone = make_zone(self.s)
        with self.assertRaises(ValidationError):
            make_order(self.s, fulfillment="delivery",
                       delivery_zone_id=zone["id"])

    def test_zone_minimum_enforced(self):
        zone = make_zone(self.s, fee=1000, minimum=20000)
        with self.assertRaises(ConflictError):
            make_order(self.s, arrangement=make_arrangement(
                self.s, price=10000), fulfillment="delivery",
                delivery_zone_id=zone["id"], recipient_address="1 Main St")

    def test_pickup_rejects_zone(self):
        zone = make_zone(self.s)
        with self.assertRaises(ValidationError):
            make_order(self.s, delivery_zone_id=zone["id"])

    def test_pickup_rejects_driver(self):
        driver = make_staff(self.s, role="driver")
        with self.assertRaises(ValidationError):
            make_order(self.s, driver_id=driver["id"])

    def test_customer_discount_applied(self):
        customer = make_customer(self.s, discount_percent=10)
        order = make_order(self.s, customer=customer,
                           arrangement=make_arrangement(self.s, price=10000))
        self.assertEqual(order["discount_cents"], 1000)
        self.assertEqual(order["gross_cents"], 9000)

    def test_custom_line(self):
        customer = make_customer(self.s)
        order = self.s.create_order(customer["id"], [{
            "description": "Custom wreath", "qty": 2,
            "unit_price_cents": 15000}], scheduled_at=future(3))
        self.assertEqual(order["gross_cents"], 30000)

    def test_empty_lines_rejected(self):
        customer = make_customer(self.s)
        with self.assertRaises(ValidationError):
            self.s.create_order(customer["id"], [], scheduled_at=future(3))

    def test_event_default_deposit(self):
        order = make_order(self.s, kind="wedding",
                           arrangement=make_arrangement(self.s, price=100000))
        self.assertEqual(order["deposit_percent"], 30)
        self.assertEqual(order["deposit_required_cents"], 30000)

    def test_standard_no_deposit(self):
        order = make_order(self.s)
        self.assertEqual(order["deposit_required_cents"], 0)

    def test_card_and_substitution_stored(self):
        order = make_order(self.s, card_message="With love",
                           substitution_note="No lilies")
        self.assertEqual(order["card_message"], "With love")
        updated = self.s.set_substitution_note(order["id"], "Roses only")
        self.assertEqual(updated["substitution_note"], "Roses only")

    def test_slot_date_must_match(self):
        zone = make_zone(self.s)
        slot = make_slot(self.s, days=5)
        with self.assertRaises(ValidationError):
            make_order(self.s, days=10, fulfillment="delivery",
                       delivery_zone_id=zone["id"],
                       delivery_slot_id=slot["id"],
                       recipient_address="1 Main St")


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_full_pickup_lifecycle(self):
        order = make_order(self.s)
        for status in ("confirmed", "in_production", "ready", "picked_up"):
            order = self.s.transition_order(order["id"], status)
        self.assertEqual(order["status"], "picked_up")

    def test_full_delivery_lifecycle(self):
        zone = make_zone(self.s)
        driver = make_staff(self.s, role="driver")
        order = make_order(self.s, fulfillment="delivery",
                           delivery_zone_id=zone["id"],
                           recipient_address="1 Main St",
                           driver_id=driver["id"])
        for status in ("confirmed", "in_production", "ready",
                       "out_for_delivery", "delivered"):
            order = self.s.transition_order(order["id"], status)
        self.assertEqual(order["status"], "delivered")

    def test_illegal_transition(self):
        order = make_order(self.s)
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "ready")

    def test_terminal_state_locked(self):
        order = make_order(self.s)
        for status in ("confirmed", "in_production", "ready", "picked_up"):
            order = self.s.transition_order(order["id"], status)
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "cancelled")

    def test_pickup_cannot_go_out_for_delivery(self):
        order = make_order(self.s)
        for status in ("confirmed", "in_production", "ready"):
            order = self.s.transition_order(order["id"], status)
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "out_for_delivery")

    def test_delivery_cannot_be_picked_up(self):
        zone = make_zone(self.s)
        order = make_order(self.s, fulfillment="delivery",
                           delivery_zone_id=zone["id"],
                           recipient_address="1 Main St")
        for status in ("confirmed", "in_production", "ready"):
            order = self.s.transition_order(order["id"], status)
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "picked_up")

    def test_out_for_delivery_requires_driver(self):
        zone = make_zone(self.s)
        order = make_order(self.s, fulfillment="delivery",
                           delivery_zone_id=zone["id"],
                           recipient_address="1 Main St")
        for status in ("confirmed", "in_production", "ready"):
            order = self.s.transition_order(order["id"], status)
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "out_for_delivery")

    def test_production_consumes_fefo(self):
        arrangement = make_arrangement(self.s, stems=12, stock=100)
        order = make_order(self.s, arrangement=arrangement, qty=2)
        self.s.transition_order(order["id"], "confirmed")
        order = self.s.transition_order(order["id"], "in_production")
        self.assertTrue(order["stock_consumed"])
        self.assertEqual(
            self.s.stock_stems(arrangement["variety_id"]), 100 - 24)

    def test_production_insufficient_stock_atomic(self):
        arrangement = make_arrangement(self.s, stems=60, stock=100)
        order = make_order(self.s, arrangement=arrangement, qty=2)
        self.s.transition_order(order["id"], "confirmed")
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "in_production")
        self.assertEqual(self.s.get_order(order["id"])["status"],
                         "confirmed")
        self.assertEqual(
            self.s.stock_stems(arrangement["variety_id"]), 100)

    def test_production_multi_variety_atomic(self):
        arrangement = make_arrangement(self.s, stems=10, stock=100)
        scarce = make_variety(self.s, stock=5)
        self.s.set_recipe_line(arrangement["id"], scarce["id"], 10)
        order = make_order(self.s, arrangement=arrangement, qty=1)
        self.s.transition_order(order["id"], "confirmed")
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "in_production")
        self.assertEqual(
            self.s.stock_stems(arrangement["variety_id"]), 100)

    def test_stock_check_report(self):
        arrangement = make_arrangement(self.s, stems=12, stock=20)
        order = make_order(self.s, arrangement=arrangement, qty=2)
        check = self.s.order_stock_check(order["id"], on=TODAY)
        self.assertFalse(check["ok"])
        self.assertEqual(check["lines"][0]["shortfall_stems"], 4)


class DepositCancellationTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def wedding(self, days=10, price=100000):
        return make_order(self.s, kind="wedding", days=days,
                          arrangement=make_arrangement(self.s, price=price))

    def test_deposit_gate_blocks_confirm(self):
        order = self.wedding()
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(self.s.get_order(order["id"])["status"], "draft")

    def test_deposit_in_same_step_confirms(self):
        order = self.wedding()
        confirmed = self.s.transition_order(
            order["id"], "confirmed", deposit_cents=30000)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(confirmed["paid_cents"], 30000)

    def test_partial_deposit_still_blocks(self):
        order = self.wedding()
        self.s.record_payment("order", order["id"], 10000, kind="deposit")
        with self.assertRaises(ConflictError):
            self.s.transition_order(order["id"], "confirmed")

    def test_deposit_paid_in_parts(self):
        order = self.wedding()
        self.s.record_payment("order", order["id"], 10000, kind="deposit")
        self.s.record_payment("order", order["id"], 20000, kind="deposit")
        confirmed = self.s.transition_order(order["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_cancel_draft_no_fee(self):
        order = self.wedding(days=1)
        cancelled = self.s.cancel_order(order["id"])
        self.assertEqual(cancelled["cancellation_fee_cents"], 0)

    def test_cancel_early_no_fee(self):
        order = confirmed_order(self.s, days=10)
        cancelled = self.s.cancel_order(order["id"])
        self.assertEqual(cancelled["cancellation_fee_percent"], 0)

    def test_cancel_48_to_72h_quarter(self):
        order = make_order(self.s, days=10,
                           arrangement=make_arrangement(self.s, price=10000))
        self.s.transition_order(order["id"], "confirmed")
        at = future(10) - timedelta(hours=60)
        cancelled = self.s.cancel_order(order["id"], at=at)
        self.assertEqual(cancelled["cancellation_fee_percent"], 25)
        self.assertEqual(cancelled["cancellation_fee_cents"], 2500)

    def test_cancel_24_to_48h_half(self):
        order = make_order(self.s, days=10,
                           arrangement=make_arrangement(self.s, price=10000))
        self.s.transition_order(order["id"], "confirmed")
        at = future(10) - timedelta(hours=30)
        cancelled = self.s.cancel_order(order["id"], at=at)
        self.assertEqual(cancelled["cancellation_fee_cents"], 5000)

    def test_cancel_under_24h_full(self):
        order = make_order(self.s, days=10,
                           arrangement=make_arrangement(self.s, price=10000))
        self.s.transition_order(order["id"], "confirmed")
        at = future(10) - timedelta(hours=2)
        cancelled = self.s.cancel_order(order["id"], at=at)
        self.assertEqual(cancelled["cancellation_fee_cents"], 10000)

    def test_cancel_refund_due(self):
        order = self.wedding(days=10)
        self.s.transition_order(order["id"], "confirmed",
                                deposit_cents=30000)
        cancelled = self.s.cancel_order(order["id"])
        self.assertEqual(cancelled["refund_due_cents"], 30000)
        self.assertEqual(cancelled["balance_cents"], -30000)

    def test_pay_cancellation_fee(self):
        order = make_order(self.s, days=10,
                           arrangement=make_arrangement(self.s, price=10000))
        self.s.transition_order(order["id"], "confirmed")
        at = future(10) - timedelta(hours=30)
        self.s.cancel_order(order["id"], at=at)
        payment = self.s.record_payment("order", order["id"], 5000,
                                        kind="cancellation_fee")
        self.assertEqual(payment["amount_cents"], 5000)
        self.assertEqual(self.s.get_order(order["id"])["balance_cents"], 0)

    def test_overpay_order_rejected(self):
        order = make_order(self.s,
                           arrangement=make_arrangement(self.s, price=10000))
        with self.assertRaises(ConflictError):
            self.s.record_payment("order", order["id"], 10001)

    def test_refund_more_than_paid_rejected(self):
        order = make_order(self.s)
        with self.assertRaises(ConflictError):
            self.s.record_payment("order", order["id"], 100, kind="refund")


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.zone = make_zone(self.s)

    def delivery_order(self, slot=None, days=10, **kwargs):
        return make_order(self.s, days=days, fulfillment="delivery",
                          delivery_zone_id=self.zone["id"],
                          delivery_slot_id=slot["id"] if slot else None,
                          recipient_address="1 Main St", **kwargs)

    def test_slot_capacity_enforced_at_confirm(self):
        slot = make_slot(self.s, days=10, capacity=1)
        first = self.delivery_order(slot)
        second = self.delivery_order(slot)
        self.s.transition_order(first["id"], "confirmed")
        with self.assertRaises(ConflictError):
            self.s.transition_order(second["id"], "confirmed")

    def test_slot_booked_counts(self):
        slot = make_slot(self.s, days=10, capacity=5)
        order = self.delivery_order(slot)
        self.assertEqual(self.s.get_delivery_slot(slot["id"])["booked"], 0)
        self.s.transition_order(order["id"], "confirmed")
        got = self.s.get_delivery_slot(slot["id"])
        self.assertEqual(got["booked"], 1)
        self.assertEqual(got["remaining"], 4)

    def test_cancelled_order_frees_slot(self):
        slot = make_slot(self.s, days=10, capacity=1)
        first = self.delivery_order(slot)
        self.s.transition_order(first["id"], "confirmed")
        self.s.cancel_order(first["id"])
        second = self.delivery_order(slot)
        confirmed = self.s.transition_order(second["id"], "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")

    def test_driver_capacity_per_slot(self):
        slot = make_slot(self.s, days=10, capacity=10)
        driver = make_staff(self.s, role="driver",
                            max_deliveries_per_slot=1)
        first = self.delivery_order(slot, driver_id=driver["id"])
        second = self.delivery_order(slot)
        with self.assertRaises(ConflictError):
            self.s.assign_driver(second["id"], driver["id"])
        self.assertIsNotNone(first)

    def test_driver_wrong_role(self):
        florist = make_staff(self.s, role="florist")
        order = self.delivery_order()
        with self.assertRaises(ValidationError):
            self.s.assign_driver(order["id"], florist["id"])

    def test_florist_capacity_per_day(self):
        florist = make_staff(self.s, role="florist", max_orders_per_day=1)
        make_order(self.s, florist_id=florist["id"])
        second = make_order(self.s)
        with self.assertRaises(ConflictError):
            self.s.assign_florist(second["id"], florist["id"])

    def test_florist_wrong_role(self):
        driver = make_staff(self.s, role="driver")
        order = make_order(self.s)
        with self.assertRaises(ValidationError):
            self.s.assign_florist(order["id"], driver["id"])

    def test_shift_overlap_rejected(self):
        florist = make_staff(self.s, role="florist")
        start = datetime.combine(TODAY + timedelta(days=1), time(8))
        self.s.add_shift(florist["id"], start, start + timedelta(hours=8))
        with self.assertRaises(ConflictError):
            self.s.add_shift(florist["id"], start + timedelta(hours=4),
                             start + timedelta(hours=12))

    def test_shift_back_to_back_ok(self):
        florist = make_staff(self.s, role="florist")
        start = datetime.combine(TODAY + timedelta(days=1), time(8))
        self.s.add_shift(florist["id"], start, start + timedelta(hours=8))
        shift = self.s.add_shift(florist["id"], start + timedelta(hours=8),
                                 start + timedelta(hours=12))
        self.assertEqual(shift["status"], "assigned")

    def test_shift_labor_cost(self):
        florist = make_staff(self.s, role="florist",
                             hourly_rate_cents=5000)
        start = datetime.combine(TODAY + timedelta(days=1), time(8))
        shift = self.s.add_shift(florist["id"], start,
                                 start + timedelta(hours=8))
        self.assertEqual(shift["labor_cost_cents"], 40000)

    def test_cancelled_shift_frees_overlap(self):
        florist = make_staff(self.s, role="florist")
        start = datetime.combine(TODAY + timedelta(days=1), time(8))
        shift = self.s.add_shift(florist["id"], start,
                                 start + timedelta(hours=8))
        self.s.set_shift_status(shift["id"], "cancelled")
        again = self.s.add_shift(florist["id"], start,
                                 start + timedelta(hours=8))
        self.assertEqual(again["status"], "assigned")


if __name__ == "__main__":
    unittest.main()
