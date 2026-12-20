import unittest
from datetime import timedelta

from cateringdesk.errors import ConflictError, ValidationError
from helpers import (
    confirmed_event, future, make_event, make_package, make_service,
    unique_phone,
)


class StaffTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.event, _ = confirmed_event(self.svc, days=30)
        self.member = self.svc.add_staff(
            "Waiter One", role="waiter", phone=unique_phone(),
            hourly_rate_cents=6000)

    def test_add_staff_duplicate_phone_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_staff("Other", phone=self.member["phone"])

    def test_bad_role_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", role="dj")

    def test_assign_defaults_to_event_window_and_cost(self):
        assignment = self.svc.assign_staff(self.event["id"],
                                           self.member["id"])
        self.assertEqual(assignment["start_at"], self.event["start_at"])
        # 5 hours at 6000 cents/hour.
        self.assertEqual(assignment["cost_cents"], 30000)

    def test_assign_custom_window_and_rate(self):
        start = future(30, hour=16)
        assignment = self.svc.assign_staff(
            self.event["id"], self.member["id"], start_at=start,
            end_at=start + timedelta(hours=2), hourly_rate_cents=10000)
        self.assertEqual(assignment["cost_cents"], 20000)

    def test_overlapping_assignment_blocked_across_events(self):
        self.svc.assign_staff(self.event["id"], self.member["id"])
        other, _ = confirmed_event(self.svc, days=30)
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(other["id"], self.member["id"])

    def test_back_to_back_shifts_ok(self):
        self.svc.assign_staff(self.event["id"], self.member["id"])
        other = make_event(self.svc, days=31)
        start = future(30) + timedelta(hours=5)
        assignment = self.svc.assign_staff(
            other["id"], self.member["id"], start_at=start,
            end_at=start + timedelta(hours=3))
        self.assertEqual(assignment["status"], "assigned")

    def test_cancelled_assignment_frees_staff(self):
        assignment = self.svc.assign_staff(self.event["id"],
                                           self.member["id"])
        self.svc.update_assignment_status(assignment["id"], "cancelled")
        other, _ = confirmed_event(self.svc, days=30)
        self.svc.assign_staff(other["id"], self.member["id"])

    def test_assign_to_cancelled_event_rejected(self):
        event = make_event(self.svc)
        self.svc.cancel_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.assign_staff(event["id"], self.member["id"])

    def test_shift_end_before_start_rejected(self):
        start = future(30)
        with self.assertRaises(ValidationError):
            self.svc.assign_staff(self.event["id"], self.member["id"],
                                  start_at=start,
                                  end_at=start - timedelta(hours=1))

    def test_assignment_status_flow(self):
        assignment = self.svc.assign_staff(self.event["id"],
                                           self.member["id"])
        confirmed = self.svc.update_assignment_status(assignment["id"],
                                                      "confirmed")
        self.assertEqual(confirmed["status"], "confirmed")
        completed = self.svc.update_assignment_status(assignment["id"],
                                                      "completed")
        self.assertEqual(completed["status"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.update_assignment_status(assignment["id"], "assigned")

    def test_cancelled_assignment_cannot_reactivate(self):
        assignment = self.svc.assign_staff(self.event["id"],
                                           self.member["id"])
        self.svc.update_assignment_status(assignment["id"], "cancelled")
        with self.assertRaises(ConflictError):
            self.svc.update_assignment_status(assignment["id"], "confirmed")


class EquipmentTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.event, _ = confirmed_event(self.svc, days=30)
        self.tables = self.svc.add_equipment(
            "Round table", category="furniture", quantity_total=20,
            rental_price_cents=3500, replacement_cost_cents=45000)

    def test_reserve_within_quantity(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 15)
        self.assertEqual(reservation["status"], "reserved")

    def test_over_reserve_single_event_blocked(self):
        with self.assertRaises(ConflictError):
            self.svc.reserve_equipment(self.event["id"],
                                       self.tables["id"], 21)

    def test_over_reserve_across_overlapping_events_blocked(self):
        self.svc.reserve_equipment(self.event["id"], self.tables["id"], 15)
        other, _ = confirmed_event(self.svc, days=30)
        with self.assertRaises(ConflictError):
            self.svc.reserve_equipment(other["id"], self.tables["id"], 6)
        # Exactly the remaining 5 is fine.
        self.svc.reserve_equipment(other["id"], self.tables["id"], 5)

    def test_non_overlapping_events_share_equipment(self):
        self.svc.reserve_equipment(self.event["id"], self.tables["id"], 20)
        other, _ = confirmed_event(self.svc, days=40)
        self.svc.reserve_equipment(other["id"], self.tables["id"], 20)

    def test_availability_report(self):
        self.svc.reserve_equipment(self.event["id"], self.tables["id"], 15)
        availability = self.svc.equipment_availability(
            self.tables["id"], self.event["start_at"], self.event["end_at"])
        self.assertEqual(availability["available"], 5)
        self.assertEqual(availability["reserved_in_window"], 15)

    def test_returned_units_free_again(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 20)
        self.svc.update_reservation(reservation["id"], "checked_out")
        self.svc.update_reservation(reservation["id"], "returned")
        other, _ = confirmed_event(self.svc, days=30)
        self.svc.reserve_equipment(other["id"], self.tables["id"], 20)

    def test_damage_charge_defaults_to_replacement_cost(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 2)
        damaged = self.svc.update_reservation(reservation["id"], "damaged")
        self.assertEqual(damaged["damage_charge_cents"], 90000)
        balance = self.svc.event_balance(self.event["id"])
        self.assertEqual(balance["damage_charges_cents"], 90000)

    def test_damage_charge_explicit_amount(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 2)
        damaged = self.svc.update_reservation(
            reservation["id"], "damaged", damage_charge_cents=5000)
        self.assertEqual(damaged["damage_charge_cents"], 5000)

    def test_lost_units_reduce_future_availability(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 3)
        self.svc.update_reservation(reservation["id"], "lost")
        later, _ = confirmed_event(self.svc, days=60)
        availability = self.svc.equipment_availability(
            self.tables["id"], later["start_at"], later["end_at"])
        self.assertEqual(availability["lost"], 3)
        self.assertEqual(availability["available"], 17)
        with self.assertRaises(ConflictError):
            self.svc.reserve_equipment(later["id"], self.tables["id"], 18)

    def test_illegal_reservation_transition(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 1)
        self.svc.update_reservation(reservation["id"], "returned")
        with self.assertRaises(ConflictError):
            self.svc.update_reservation(reservation["id"], "checked_out")

    def test_reserve_zero_qty_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.reserve_equipment(self.event["id"],
                                       self.tables["id"], 0)

    def test_reserve_for_cancelled_event_rejected(self):
        event = make_event(self.svc)
        self.svc.cancel_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.reserve_equipment(event["id"], self.tables["id"], 1)


class PrepPlanTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.event, _ = confirmed_event(self.svc, days=30)

    def test_generate_plan_timeline(self):
        tasks = self.svc.generate_prep_plan(self.event["id"])
        self.assertEqual(len(tasks), 9)
        dues = [t["due_at"] for t in tasks]
        self.assertEqual(dues, sorted(dues))
        self.assertEqual(tasks[-1]["due_at"], self.event["start_at"])
        self.assertTrue(all(t["status"] == "pending" for t in tasks))

    def test_generate_plan_idempotent(self):
        first = self.svc.generate_prep_plan(self.event["id"])
        second = self.svc.generate_prep_plan(self.event["id"])
        self.assertEqual(len(first), len(second))

    def test_offsets_relative_to_start(self):
        tasks = self.svc.generate_prep_plan(self.event["id"])
        confirm = [t for t in tasks if "guest count" in t["title"]][0]
        self.assertEqual(confirm["offset_minutes"], -7 * 24 * 60)

    def test_complete_task(self):
        tasks = self.svc.generate_prep_plan(self.event["id"])
        done = self.svc.complete_prep_task(tasks[0]["id"])
        self.assertEqual(done["status"], "done")
        self.assertIsNotNone(done["completed_at"])
        with self.assertRaises(ConflictError):
            self.svc.complete_prep_task(tasks[0]["id"], status="pending")

    def test_skip_task(self):
        tasks = self.svc.generate_prep_plan(self.event["id"])
        skipped = self.svc.complete_prep_task(tasks[0]["id"],
                                              status="skipped")
        self.assertEqual(skipped["status"], "skipped")

    def test_add_custom_task_by_offset(self):
        task = self.svc.add_prep_task(self.event["id"], "Taste menu",
                                      offset_minutes=-2 * 24 * 60)
        self.assertEqual(task["offset_minutes"], -2880)

    def test_add_custom_task_by_due_date(self):
        due = future(28, hour=10)
        task = self.svc.add_prep_task(self.event["id"], "Taste menu",
                                      due_at=due)
        self.assertEqual(task["due_at"], "T".join(
            [due.date().isoformat(), "10:00:00"]))

    def test_add_task_without_time_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_prep_task(self.event["id"], "Floating task")

    def test_plan_for_cancelled_event_rejected(self):
        event = make_event(self.svc)
        self.svc.cancel_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.generate_prep_plan(event["id"])


class ShoppingListTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def _confirmed_with_recipe(self, days, expected, guaranteed,
                               final=None):
        event = make_event(self.svc, days=days, expected=expected,
                           guaranteed=guaranteed)
        package = make_package(self.svc, with_recipe=True)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        if final is not None:
            self.svc.set_final_guests(event["id"], final)
        return event, package

    def test_scales_by_guests(self):
        self._confirmed_with_recipe(days=10, expected=100, guaranteed=80)
        result = self.svc.shopping_list(
            future(0).date(), future(30).date())
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertTrue(item["name"].startswith("Chicken"))
        self.assertEqual(item["qty"], "25")  # 0.25 kg x 100 guests
        self.assertEqual(item["supplier"], "Supplier A")
        self.assertEqual(item["estimated_cost_cents"], 25 * 4000)

    def test_final_count_below_guaranteed_uses_guaranteed(self):
        self._confirmed_with_recipe(days=10, expected=100, guaranteed=80,
                                    final=50)
        result = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(result["items"][0]["qty"], "20")  # 0.25 x 80

    def test_final_count_above_expected_scales_up(self):
        self._confirmed_with_recipe(days=10, expected=100, guaranteed=80,
                                    final=120)
        result = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(result["items"][0]["qty"], "30")

    def test_aggregates_across_events(self):
        self._confirmed_with_recipe(days=10, expected=100, guaranteed=80)
        self._confirmed_with_recipe(days=12, expected=40, guaranteed=40)
        result = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(len(result["events_included"]), 2)
        # Different ingredient rows (one per package) stay separate ids
        # but the total quantity across lines is 25 + 10 = 35 kg.
        total_milli = sum(i["qty_milli"] for i in result["items"])
        self.assertEqual(total_milli, 35000)

    def test_same_ingredient_aggregates_to_one_line(self):
        # Two events sharing one package/ingredient.
        package = make_package(self.svc, with_recipe=True)
        for days, guests in ((10, 100), (12, 40)):
            event = make_event(self.svc, days=days, expected=guests,
                               guaranteed=guests)
            quote = self.svc.create_quote(event["id"],
                                          package_id=package["id"])
            self.svc.accept_quote(
                quote["id"], deposit_cents=quote["deposit_required_cents"])
        result = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["qty"], "35")

    def test_date_range_excludes_outside_events(self):
        self._confirmed_with_recipe(days=60, expected=100, guaranteed=80)
        result = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(result["items"], [])
        self.assertEqual(result["events_included"], [])

    def test_quoted_events_excluded_by_default(self):
        event = make_event(self.svc, days=10)
        package = make_package(self.svc, with_recipe=True)
        self.svc.create_quote(event["id"], package_id=package["id"])
        default = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(default["items"], [])
        included = self.svc.shopping_list(future(0).date(), future(30).date(),
                                          include_quoted=True)
        self.assertEqual(len(included["items"]), 1)

    def test_portions_per_guest_scale(self):
        item = self.svc.add_menu_item("Bites", price_per_guest_cents=1000)
        ingredient = self.svc.add_ingredient("Cheese", unit="kg",
                                             supplier="Dairy",
                                             unit_cost_cents=6000)
        self.svc.add_recipe_line(item["id"], ingredient["id"], 0.1)
        package = self.svc.add_menu_package("Pkg", min_guests=1, price_per_guest_cents=1000)
        self.svc.add_package_item(package["id"], item["id"],
                                  qty_per_guest=2)
        event = make_event(self.svc, days=10, expected=50, guaranteed=50)
        quote = self.svc.create_quote(event["id"], package_id=package["id"])
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        result = self.svc.shopping_list(future(0).date(), future(30).date())
        self.assertEqual(result["items"][0]["qty"], "10")  # 0.1 x 2 x 50

    def test_bad_range_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.shopping_list(future(30).date(), future(0).date())


if __name__ == "__main__":
    unittest.main()
