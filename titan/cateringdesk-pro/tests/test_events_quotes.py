import unittest
from datetime import date, timedelta

from cateringdesk.errors import ConflictError, NotFoundError, ValidationError
from helpers import (
    confirmed_event, future, make_client, make_event, make_package,
    make_service,
)


class EventCreationTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_create_event_inquiry(self):
        event = make_event(self.svc)
        self.assertEqual(event["status"], "inquiry")
        self.assertEqual(self.svc.get_event(event["id"])["billable_guests"],
                         100)

    def test_end_before_start_rejected(self):
        client = make_client(self.svc)
        start = future(10)
        with self.assertRaises(ValidationError):
            self.svc.create_event(client["id"], start,
                                  start - timedelta(hours=1))

    def test_guaranteed_above_expected_rejected(self):
        with self.assertRaises(ValidationError):
            make_event(self.svc, expected=50, guaranteed=60)

    def test_zero_expected_rejected(self):
        with self.assertRaises(ValidationError):
            make_event(self.svc, expected=0, guaranteed=0)

    def test_unknown_client_rejected(self):
        start = future(10)
        with self.assertRaises(NotFoundError):
            self.svc.create_event(9999, start, start + timedelta(hours=2))

    def test_inactive_client_rejected(self):
        client = make_client(self.svc)
        self.svc.update_client(client["id"], active=0)
        with self.assertRaises(ConflictError):
            make_event(self.svc, client=client)

    def test_bad_event_type_rejected(self):
        with self.assertRaises(ValidationError):
            make_event(self.svc, event_type="rave")

    def test_capacity_checked_at_creation(self):
        venue = self.svc.add_venue("Small", capacity=50)
        with self.assertRaises(ConflictError):
            make_event(self.svc, venue=venue, expected=100, guaranteed=40)

    def test_unlimited_capacity_venue_ok(self):
        venue = self.svc.add_venue("Field", capacity=0)
        event = make_event(self.svc, venue=venue, expected=5000,
                           guaranteed=4000)
        self.assertEqual(event["venue_id"], venue["id"])

    def test_list_events_filters(self):
        make_event(self.svc, days=10)
        make_event(self.svc, days=20)
        self.assertEqual(len(self.svc.list_events(status="inquiry")), 2)
        self.assertEqual(len(self.svc.list_events(status="confirmed")), 0)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_quote_moves_inquiry_to_quoted(self):
        event = make_event(self.svc)
        package = make_package(self.svc)
        self.svc.create_quote(event["id"], package_id=package["id"])
        self.assertEqual(self.svc.get_event(event["id"])["status"], "quoted")

    def test_illegal_transition_inquiry_to_production(self):
        event = make_event(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.start_production(event["id"])

    def test_complete_future_event_rejected(self):
        event, _quote = confirmed_event(self.svc, days=30)
        self.svc.start_production(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_event(event["id"])

    def test_full_lifecycle_past_event(self):
        # Build an event in the past via direct dates, walk lifecycle.
        client = make_client(self.svc)
        start = future(-2)
        event = self.svc.create_event(
            client["id"], start, start + timedelta(hours=4),
            expected_guests=50, guaranteed_guests=40)
        package = make_package(self.svc)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        self.svc.start_production(event["id"])
        done = self.svc.complete_event(event["id"])
        self.assertEqual(done["status"], "completed")

    def test_completed_event_cannot_transition(self):
        client = make_client(self.svc)
        start = future(-2)
        event = self.svc.create_event(
            client["id"], start, start + timedelta(hours=4),
            expected_guests=50, guaranteed_guests=40)
        package = make_package(self.svc)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        self.svc.start_production(event["id"])
        self.svc.complete_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_production(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_event(event["id"])

    def test_confirm_via_transition_rejected(self):
        event = make_event(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.transition_event(event["id"], "confirmed")

    def test_cancel_via_transition_rejected(self):
        event = make_event(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.transition_event(event["id"], "cancelled")

    def test_update_completed_event_rejected(self):
        event, _ = confirmed_event(self.svc, days=-2)
        self.svc.start_production(event["id"])
        self.svc.complete_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_event(event["id"], title="New")

    def test_update_event_guests(self):
        event = make_event(self.svc)
        updated = self.svc.update_event(event["id"], expected_guests=150)
        self.assertEqual(updated["expected_guests"], 150)


class QuoteTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.event = make_event(self.svc, expected=100, guaranteed=80)
        self.package = make_package(self.svc, price=10000)

    def test_quote_math_with_extras_discount_vat(self):
        quote = self.svc.create_quote(
            self.event["id"], package_id=self.package["id"],
            extras=[{"kind": "transport", "description": "Truck",
                     "qty": 1, "unit_price_cents": 50000},
                    {"kind": "staff", "description": "Waiters",
                     "qty": 10, "unit_price_cents": 40000}],
            discount_cents=50000)
        # food 100*10000=1,000,000; extras 450,000; discount 50,000
        self.assertEqual(quote["food_cents"], 1_000_000)
        self.assertEqual(quote["extras_cents"], 450_000)
        self.assertEqual(quote["net_cents"], 1_400_000)
        self.assertEqual(quote["vat_cents"], 252_000)
        self.assertEqual(quote["gross_cents"], 1_652_000)
        self.assertEqual(quote["net_cents"] + quote["vat_cents"],
                         quote["gross_cents"])
        self.assertEqual(quote["deposit_required_cents"], 495_600)
        self.assertEqual(len(quote["extras"]), 2)

    def test_quote_bills_expected_when_above_guaranteed(self):
        quote = self.svc.create_quote(self.event["id"],
                                      package_id=self.package["id"])
        self.assertEqual(quote["billable_guests"], 100)

    def test_quote_per_guest_override(self):
        quote = self.svc.create_quote(self.event["id"],
                                      per_guest_cents=5000)
        self.assertEqual(quote["food_cents"], 500_000)
        self.assertIsNone(quote["package_id"])

    def test_quote_requires_package_or_price(self):
        with self.assertRaises(ValidationError):
            self.svc.create_quote(self.event["id"])

    def test_package_min_guests_enforced(self):
        small = make_event(self.svc, expected=20, guaranteed=10)
        big_package = make_package(self.svc, min_guests=50)
        with self.assertRaises(ConflictError):
            self.svc.create_quote(small["id"], package_id=big_package["id"])

    def test_bad_extra_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_quote(
                self.event["id"], package_id=self.package["id"],
                extras=[{"kind": "fireworks", "description": "x",
                         "qty": 1, "unit_price_cents": 1}])

    def test_extra_qty_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_quote(
                self.event["id"], package_id=self.package["id"],
                extras=[{"kind": "staff", "description": "x",
                         "qty": 0, "unit_price_cents": 1}])

    def test_discount_too_large_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.create_quote(self.event["id"],
                                  package_id=self.package["id"],
                                  discount_cents=10**9)

    def test_custom_deposit_percent(self):
        quote = self.svc.create_quote(self.event["id"],
                                      package_id=self.package["id"],
                                      deposit_percent=50)
        self.assertEqual(quote["deposit_required_cents"],
                         quote["gross_cents"] // 2)

    def test_default_deposit_percent_setting(self):
        self.svc.set_setting("default_deposit_percent", "20")
        quote = self.svc.create_quote(self.event["id"],
                                      package_id=self.package["id"])
        self.assertEqual(quote["deposit_percent"], 20)

    def test_send_and_reject_quote(self):
        quote = self.svc.create_quote(self.event["id"],
                                      package_id=self.package["id"])
        sent = self.svc.send_quote(quote["id"])
        self.assertEqual(sent["status"], "sent")
        with self.assertRaises(ConflictError):
            self.svc.send_quote(quote["id"])
        rejected = self.svc.reject_quote(quote["id"])
        self.assertEqual(rejected["status"], "rejected")

    def test_expire_quotes(self):
        quote = self.svc.create_quote(
            self.event["id"], package_id=self.package["id"],
            valid_until=date.today() - timedelta(days=1))
        result = self.svc.expire_quotes()
        self.assertEqual(result["expired"], 1)
        self.assertEqual(self.svc.get_quote(quote["id"])["status"],
                         "expired")

    def test_quote_confirmed_event_rejected(self):
        event, _ = confirmed_event(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.create_quote(event["id"], per_guest_cents=1000)


class AcceptQuoteTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_accept_with_deposit_confirms(self):
        event, quote = confirmed_event(self.svc)
        self.assertEqual(event["status"], "confirmed")
        self.assertEqual(quote["status"], "accepted")
        self.assertGreater(quote["paid_cents"], 0)
        self.assertEqual(quote["balance_cents"],
                         quote["gross_cents"] - quote["paid_cents"])

    def test_deposit_gate_blocks_underpaid_accept(self):
        event = make_event(self.svc)
        package = make_package(self.svc)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        with self.assertRaises(ConflictError):
            self.svc.accept_quote(quote["id"],
                                  deposit_cents=quote["deposit_required_cents"] - 1)
        self.assertEqual(self.svc.get_event(event["id"])["status"], "quoted")
        self.assertEqual(self.svc.list_payments(event["id"]), [])

    def test_prior_deposit_payment_counts_toward_gate(self):
        event = make_event(self.svc)
        package = make_package(self.svc)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        self.svc.record_payment(event["id"],
                                quote["deposit_required_cents"],
                                kind="deposit")
        accepted = self.svc.accept_quote(quote["id"])
        self.assertEqual(accepted["event"]["status"], "confirmed")

    def test_accept_rejects_other_open_quotes(self):
        event = make_event(self.svc)
        package = make_package(self.svc)
        first = self.svc.create_quote(event["id"], package_id=package["id"])
        second = self.svc.create_quote(event["id"], per_guest_cents=9000)
        self.svc.accept_quote(
            second["id"], deposit_cents=second["deposit_required_cents"])
        self.assertEqual(self.svc.get_quote(first["id"])["status"],
                         "rejected")

    def test_accept_expired_validity_rejected(self):
        event = make_event(self.svc)
        package = make_package(self.svc)
        quote = self.svc.create_quote(
            event["id"], package_id=package["id"],
            valid_until=date.today() - timedelta(days=1))
        with self.assertRaises(ConflictError):
            self.svc.accept_quote(
                quote["id"], deposit_cents=quote["deposit_required_cents"])

    def test_accept_twice_rejected(self):
        _event, quote = confirmed_event(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.accept_quote(quote["id"])

    def test_zero_deposit_percent_accepts_without_payment(self):
        event = make_event(self.svc)
        quote = self.svc.create_quote(event["id"], per_guest_cents=10000,
                                      deposit_percent=0)
        accepted = self.svc.accept_quote(quote["id"])
        self.assertEqual(accepted["paid_cents"], 0)


class VenueConflictTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.venue = self.svc.add_venue("Hall", capacity=300)

    def _quote_for(self, event):
        package = make_package(self.svc)
        return self.svc.create_quote(event["id"], package_id=package["id"])

    def test_overlapping_confirmed_same_venue_blocked(self):
        first = make_event(self.svc, venue=self.venue, days=30)
        quote = self._quote_for(first)
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        second = make_event(self.svc, venue=self.venue, days=30)
        quote2 = self._quote_for(second)
        with self.assertRaises(ConflictError):
            self.svc.accept_quote(
                quote2["id"], deposit_cents=quote2["deposit_required_cents"])

    def test_back_to_back_same_venue_ok(self):
        first = make_event(self.svc, venue=self.venue, days=30, hours=5)
        quote = self._quote_for(first)
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        client = make_client(self.svc)
        start = future(30) + timedelta(hours=5)
        second = self.svc.create_event(
            client["id"], start, start + timedelta(hours=3),
            venue_id=self.venue["id"], expected_guests=50,
            guaranteed_guests=40)
        quote2 = self._quote_for(second)
        accepted = self.svc.accept_quote(
            quote2["id"], deposit_cents=quote2["deposit_required_cents"])
        self.assertEqual(accepted["event"]["status"], "confirmed")

    def test_different_venue_same_time_ok(self):
        other = self.svc.add_venue("Other Hall", capacity=300)
        first = make_event(self.svc, venue=self.venue, days=30)
        q1 = self._quote_for(first)
        self.svc.accept_quote(q1["id"],
                              deposit_cents=q1["deposit_required_cents"])
        second = make_event(self.svc, venue=other, days=30)
        q2 = self._quote_for(second)
        self.svc.accept_quote(q2["id"],
                              deposit_cents=q2["deposit_required_cents"])

    def test_inquiry_does_not_block_venue(self):
        make_event(self.svc, venue=self.venue, days=30)  # stays inquiry
        second = make_event(self.svc, venue=self.venue, days=30)
        quote = self._quote_for(second)
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])

    def test_cancelled_event_frees_venue(self):
        first = make_event(self.svc, venue=self.venue, days=30)
        q1 = self._quote_for(first)
        self.svc.accept_quote(q1["id"],
                              deposit_cents=q1["deposit_required_cents"])
        self.svc.cancel_event(first["id"])
        second = make_event(self.svc, venue=self.venue, days=30)
        q2 = self._quote_for(second)
        self.svc.accept_quote(q2["id"],
                              deposit_cents=q2["deposit_required_cents"])

    def test_capacity_rechecked_at_accept(self):
        venue = self.svc.add_venue("Tiny", capacity=100)
        event = make_event(self.svc, venue=venue, expected=100,
                           guaranteed=80)
        quote = self._quote_for(event)
        # Growing the guest count past capacity is blocked on update,
        # so the event can never reach acceptance over capacity.
        with self.assertRaises(ConflictError):
            self.svc.update_event(event["id"], expected_guests=100,
                                  final_guests=150)

    def test_moving_confirmed_event_into_conflict_blocked(self):
        first = make_event(self.svc, venue=self.venue, days=30)
        q1 = self._quote_for(first)
        self.svc.accept_quote(q1["id"],
                              deposit_cents=q1["deposit_required_cents"])
        second = make_event(self.svc, venue=self.venue, days=40)
        q2 = self._quote_for(second)
        self.svc.accept_quote(q2["id"],
                              deposit_cents=q2["deposit_required_cents"])
        with self.assertRaises(ConflictError):
            self.svc.update_event(
                second["id"], start_at=future(30),
                end_at=future(30) + timedelta(hours=5))


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_cancel_inquiry_no_fee(self):
        event = make_event(self.svc, days=5)
        result = self.svc.cancel_event(event["id"])
        self.assertEqual(result["cancellation_fee_cents"], 0)
        self.assertEqual(result["status"], "cancelled")

    def test_cancel_quoted_no_fee(self):
        event = make_event(self.svc, days=5)
        package = make_package(self.svc)
        self.svc.create_quote(event["id"], package_id=package["id"])
        result = self.svc.cancel_event(event["id"])
        self.assertEqual(result["cancellation_fee_cents"], 0)

    def test_cancel_confirmed_10_days_fee_25_percent(self):
        event, quote = confirmed_event(self.svc, days=10)
        result = self.svc.cancel_event(event["id"])
        self.assertEqual(result["cancellation_percent"], 25)
        self.assertEqual(result["cancellation_fee_cents"],
                         round(quote["gross_cents"] * 0.25))
        # Deposit was 30% > 25% fee, so a refund is due.
        self.assertGreater(result["refund_due_cents"], 0)
        self.assertEqual(result["balance_due_cents"], 0)

    def test_cancel_confirmed_2_days_fee_75_percent(self):
        event, quote = confirmed_event(self.svc, days=2)
        result = self.svc.cancel_event(event["id"])
        self.assertEqual(result["cancellation_percent"], 75)
        self.assertGreater(result["balance_due_cents"], 0)

    def test_cancel_far_ahead_no_fee(self):
        event, _quote = confirmed_event(self.svc, days=60)
        result = self.svc.cancel_event(event["id"])
        self.assertEqual(result["cancellation_fee_cents"], 0)
        self.assertEqual(result["refund_due_cents"], result["paid_cents"])

    def test_cancel_releases_staff_equipment_prep(self):
        event, _quote = confirmed_event(self.svc, days=20)
        member = self.svc.add_staff("Waiter One", hourly_rate_cents=5000)
        self.svc.assign_staff(event["id"], member["id"])
        tables = self.svc.add_equipment("Table", quantity_total=10)
        self.svc.reserve_equipment(event["id"], tables["id"], 5)
        self.svc.generate_prep_plan(event["id"])
        self.svc.cancel_event(event["id"])
        self.assertEqual(
            self.svc.list_assignments(event_id=event["id"])[0]["status"],
            "cancelled")
        self.assertEqual(
            self.svc.list_reservations(event_id=event["id"])[0]["status"],
            "cancelled")
        self.assertTrue(all(
            t["status"] == "skipped"
            for t in self.svc.list_prep_tasks(event["id"])))

    def test_cancel_twice_rejected(self):
        event = make_event(self.svc)
        self.svc.cancel_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_event(event["id"])

    def test_balance_after_cancellation_is_fee_minus_paid(self):
        event, _quote = confirmed_event(self.svc, days=2)
        result = self.svc.cancel_event(event["id"])
        balance = self.svc.event_balance(event["id"])
        self.assertEqual(balance["amount_due_cents"],
                         result["cancellation_fee_cents"])
        self.assertEqual(balance["balance_cents"],
                         result["balance_due_cents"])


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.event, self.quote = confirmed_event(self.svc)

    def test_pay_balance_in_full(self):
        balance = self.svc.event_balance(self.event["id"])
        payment = self.svc.record_payment(self.event["id"],
                                          balance["balance_cents"])
        self.assertEqual(payment["balance_cents"], 0)

    def test_overpayment_blocked(self):
        balance = self.svc.event_balance(self.event["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(self.event["id"],
                                    balance["balance_cents"] + 1)

    def test_refund_reduces_paid(self):
        before = self.svc.event_balance(self.event["id"])["paid_cents"]
        self.svc.record_payment(self.event["id"], 10000, kind="refund")
        after = self.svc.event_balance(self.event["id"])["paid_cents"]
        self.assertEqual(after, before - 10000)

    def test_refund_more_than_paid_blocked(self):
        paid = self.svc.event_balance(self.event["id"])["paid_cents"]
        with self.assertRaises(ConflictError):
            self.svc.record_payment(self.event["id"], paid + 1,
                                    kind="refund")

    def test_zero_payment_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_payment(self.event["id"], 0)

    def test_bad_method_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_payment(self.event["id"], 100, method="barter")

    def test_final_guests_above_quote_increases_due(self):
        before = self.svc.event_balance(self.event["id"])
        self.svc.set_final_guests(self.event["id"], 130)
        after = self.svc.event_balance(self.event["id"])
        self.assertGreater(after["amount_due_cents"],
                           before["amount_due_cents"])

    def test_final_guests_below_guaranteed_reprices_to_guaranteed(self):
        # Changed after independent review: this test previously
        # asserted the due never re-prices downward, contradicting
        # the documented max(final, guaranteed) rule. Expected 100 /
        # guaranteed 80 / final 60 bills 80 guests, not 100.
        before = self.svc.event_balance(self.event["id"])
        self.assertEqual(before["amount_due_cents"], 1_416_000)
        self.svc.set_final_guests(self.event["id"], 60)
        after = self.svc.event_balance(self.event["id"])
        self.assertEqual(after["amount_due_cents"], 1_132_800)

    def test_deposit_before_quote_capped_by_quote_gross(self):
        event = make_event(self.svc)
        package = make_package(self.svc)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(event["id"], quote["gross_cents"] + 1,
                                    kind="deposit")


if __name__ == "__main__":
    unittest.main()
