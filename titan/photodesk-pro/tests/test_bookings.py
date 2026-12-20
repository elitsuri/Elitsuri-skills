import unittest

from helpers import (MONDAY, add_booking, add_client, add_package,
                     add_photographer, make_service, shoot_booking)
from photodesk.errors import ConflictError, ValidationError


class BookingCreateTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.person = add_photographer(self.svc)

    def test_booked_creates_deposit_schedule(self):
        booking = add_booking(self.svc, self.client, self.person,
                              price_cents=10000)
        payments = self.svc.list_payments(booking_id=booking["id"])
        kinds = {p["kind"]: p["amount_cents"] for p in payments}
        self.assertEqual(kinds, {"deposit": 3000, "final": 7000})

    def test_inquiry_has_no_schedule(self):
        booking = add_booking(self.svc, self.client, self.person,
                              status="inquiry", price_cents=10000)
        self.assertEqual(
            self.svc.list_payments(booking_id=booking["id"]), [])

    def test_package_supplies_price_and_duration(self):
        package = add_package(self.svc, price_cents=35000,
                              duration_min=90, turnaround_days=10)
        booking = add_booking(self.svc, self.client, self.person,
                              package=package)
        self.assertEqual(booking["price_cents"], 35000)
        self.assertEqual(booking["duration_min"], 90)
        self.assertEqual(booking["deposit_cents"], 10500)
        self.assertEqual(booking["included_digitals"], 15)

    def test_create_as_shot_rejected(self):
        with self.assertRaises(ValidationError):
            add_booking(self.svc, self.client, self.person,
                        status="shot")

    def test_booked_needs_date(self):
        with self.assertRaises(ValidationError):
            self.svc.add_booking(self.client["id"],
                                 photographer_id=self.person["id"],
                                 status="booked", price_cents=1000)

    def test_booked_needs_photographer(self):
        with self.assertRaises(ValidationError):
            self.svc.add_booking(self.client["id"], shoot_date=MONDAY,
                                 status="booked", price_cents=1000)

    def test_deposit_over_price_rejected(self):
        with self.assertRaises(ValidationError):
            add_booking(self.svc, self.client, self.person,
                        price_cents=1000, deposit_cents=2000)

    def test_shoot_ending_after_midnight_rejected(self):
        with self.assertRaises(ValidationError):
            add_booking(self.svc, self.client, self.person,
                        start="23:30", duration_min=60)

    def test_inactive_client_rejected(self):
        self.svc.deactivate_client(self.client["id"])
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person)

    def test_inactive_package_rejected(self):
        package = add_package(self.svc)
        self.svc.deactivate_package(package["id"])
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        package=package)

    def test_weather_hold_studio_rejected(self):
        with self.assertRaises(ValidationError):
            add_booking(self.svc, self.client, self.person,
                        weather_hold=True)

    def test_travel_fee_from_settings(self):
        self.svc.update_settings(travel_fee_per_km_cents=80,
                                 free_travel_km=15)
        booking = add_booking(self.svc, self.client, self.person,
                              location_type="outdoor", location="Park",
                              travel_km=55, price_cents=10000)
        self.assertEqual(booking["travel_fee_cents"], 3200)
        balance = self.svc.booking_balance(booking["id"])
        self.assertEqual(balance["total_cents"], 13200)

    def test_travel_fee_override(self):
        booking = add_booking(self.svc, self.client, self.person,
                              location_type="on-location",
                              travel_km=55, travel_fee_cents=5000,
                              price_cents=10000)
        self.assertEqual(booking["travel_fee_cents"], 5000)

    def test_studio_travel_fee_zero_by_default(self):
        self.svc.update_settings(travel_fee_per_km_cents=80)
        booking = add_booking(self.svc, self.client, self.person,
                              travel_km=55, price_cents=10000)
        self.assertEqual(booking["travel_fee_cents"], 0)


class ConflictTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)
        self.person = add_photographer(self.svc)
        self.other = add_photographer(self.svc, "Jonas Weber")

    def test_photographer_double_booked(self):
        add_booking(self.svc, self.client, self.person)
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        start="10:30")

    def test_buffer_blocks_next_shoot(self):
        add_booking(self.svc, self.client, self.person, start="10:00",
                    duration_min=60, buffer_min=15)
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        start="11:10")

    def test_after_buffer_ok(self):
        add_booking(self.svc, self.client, self.person, start="10:00",
                    duration_min=60, buffer_min=15)
        booking = add_booking(self.svc, self.client, self.person,
                              start="11:15")
        self.assertEqual(booking["start_min"], 675)

    def test_travel_time_blocks(self):
        add_booking(self.svc, self.client, self.person, start="10:00",
                    duration_min=60, buffer_min=0,
                    location_type="outdoor", travel_min=30)
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        start="11:15", buffer_min=0)

    def test_space_double_booked(self):
        space = self.svc.add_space("Studio A")
        add_booking(self.svc, self.client, self.person,
                    space_id=space["id"])
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.other,
                        space_id=space["id"], start="10:30")

    def test_different_photographers_same_time_ok(self):
        add_booking(self.svc, self.client, self.person)
        booking = add_booking(self.svc, self.client, self.other)
        self.assertEqual(booking["photographer_id"], self.other["id"])

    def test_inquiry_does_not_block(self):
        add_booking(self.svc, self.client, self.person,
                    status="inquiry")
        booking = add_booking(self.svc, self.client, self.person)
        self.assertEqual(booking["status"], "booked")

    def test_outside_working_hours(self):
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        start="07:00")

    def test_ending_after_work_end(self):
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person,
                        start="19:30", duration_min=60)

    def test_non_working_weekday(self):
        weekday_only = add_photographer(self.svc, "Weekday Only",
                                        work_days="0,1,2,3,4")
        with self.assertRaises(ConflictError):
            # 2027-01-09 is a Saturday.
            add_booking(self.svc, self.client, weekday_only,
                        shoot_date="2027-01-09")

    def test_time_off_blocks(self):
        self.svc.add_time_off(self.person["id"], MONDAY, MONDAY)
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person)

    def test_inactive_photographer_blocks(self):
        self.svc.deactivate_photographer(self.person["id"])
        with self.assertRaises(ConflictError):
            add_booking(self.svc, self.client, self.person)

    def test_cancelled_booking_frees_slot(self):
        booking = add_booking(self.svc, self.client, self.person)
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        again = add_booking(self.svc, self.client, self.person)
        self.assertEqual(again["status"], "booked")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)

    def test_shot_requires_contract(self):
        with self.assertRaises(ConflictError):
            self.svc.set_booking_status(self.booking["id"], "shot")

    def test_shot_after_signing(self):
        row = shoot_booking(self.svc, self.booking)
        self.assertEqual(row["status"], "shot")
        self.assertEqual(row["shot_date"], MONDAY)
        self.assertTrue(row["stage_due_date"])

    def test_minor_needs_consent(self):
        client = add_client(self.svc, "Kid", email="kid@example.com",
                            is_minor=True, guardian_name="Sam")
        booking = add_booking(self.svc, client=client,
                              start="13:00")
        self.svc.sign_booking_flags(booking["id"], contract=True)
        with self.assertRaises(ConflictError):
            self.svc.set_booking_status(booking["id"], "shot")
        self.svc.sign_booking_flags(booking["id"], minor_consent=True)
        row = self.svc.set_booking_status(booking["id"], "shot")
        self.assertEqual(row["status"], "shot")

    def test_cannot_skip_stages(self):
        shoot_booking(self.svc, self.booking)
        with self.assertRaises(ConflictError):
            self.svc.set_booking_status(self.booking["id"], "proofing")

    def test_full_pipeline_to_archived(self):
        shoot_booking(self.svc, self.booking)
        for status in ("culling", "editing", "proofing", "delivered",
                       "archived"):
            row = self.svc.set_booking_status(self.booking["id"],
                                              status)
        self.assertEqual(row["status"], "archived")
        self.assertTrue(row["delivered_date"])
        self.assertEqual(row["stage_due_date"], "")

    def test_archived_is_final(self):
        shoot_booking(self.svc, self.booking)
        for status in ("culling", "editing", "proofing", "delivered",
                       "archived"):
            self.svc.set_booking_status(self.booking["id"], status)
        with self.assertRaises(ConflictError):
            self.svc.set_booking_status(self.booking["id"], "booked")

    def test_inquiry_to_booked_creates_schedule(self):
        inquiry = add_booking(self.svc, status="inquiry", start="13:00",
                              price_cents=10000)
        self.svc.set_booking_status(inquiry["id"], "booked")
        payments = self.svc.list_payments(booking_id=inquiry["id"])
        self.assertEqual(len(payments), 2)

    def test_proof_selection_extra_images(self):
        package = add_package(self.svc, included_digitals=15)
        booking = add_booking(self.svc, package=package, start="13:00")
        shoot_booking(self.svc, booking)
        result = self.svc.record_proof_selection(booking["id"], 60, 20)
        self.assertEqual(result["extra_images"], 5)
        self.assertEqual(result["extra_images_charge_cents"], 12500)
        balance = self.svc.booking_balance(booking["id"])
        self.assertEqual(balance["total_cents"], 35000 + 12500)

    def test_proof_selected_over_total_rejected(self):
        shoot_booking(self.svc, self.booking)
        with self.assertRaises(ValidationError):
            self.svc.record_proof_selection(self.booking["id"], 10, 11)

    def test_proof_before_shot_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.record_proof_selection(self.booking["id"], 10, 5)

    def test_booking_addons_in_total(self):
        self.svc.add_booking_addon(self.booking["id"], "Album", 20000,
                                   quantity=2)
        self.assertEqual(self.svc.booking_total_cents(
            self.booking["id"]), 10000 + 40000)

    def test_addon_from_package_addon(self):
        package = add_package(self.svc)
        addon = self.svc.add_package_addon(package["id"], "Extra hour",
                                           12000)
        row = self.svc.add_booking_addon(self.booking["id"], "",
                                         addon_id=addon["id"])
        self.assertEqual(row["name"], "Extra hour")
        self.assertEqual(row["price_cents"], 12000)

    def test_addon_on_cancelled_rejected(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        with self.assertRaises(ConflictError):
            self.svc.add_booking_addon(self.booking["id"], "Album",
                                       1000)


class CancelRescheduleTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)
        deposit = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])

    def test_cancel_early_full_refund_due(self):
        result = self.svc.cancel_booking(self.booking["id"],
                                         on_date="2026-12-21")
        self.assertEqual(result["cancellation"]["forfeit_percent"], 0)
        self.assertEqual(result["cancellation"]["refund_due_cents"],
                         3000)

    def test_cancel_late_forfeits_deposit(self):
        result = self.svc.cancel_booking(self.booking["id"],
                                         on_date="2027-01-03")
        self.assertEqual(result["cancellation"]["forfeit_percent"], 100)
        self.assertEqual(result["cancellation"]["refund_due_cents"], 0)

    def test_cancel_mid_tier(self):
        result = self.svc.cancel_booking(self.booking["id"],
                                         on_date="2026-12-28")
        # 7 days notice: 25% of the 3000 deposit forfeited.
        self.assertEqual(result["cancellation"]["forfeited_cents"], 750)
        self.assertEqual(result["cancellation"]["refund_due_cents"],
                         2250)

    def test_cancel_voids_due_payments(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        due = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["status"] == "due"]
        self.assertEqual(due, [])

    def test_cancel_after_shot_rejected(self):
        shoot_booking(self.svc, self.booking)
        with self.assertRaises(ConflictError):
            self.svc.cancel_booking(self.booking["id"])

    def test_cancelled_revives_to_inquiry(self):
        self.svc.cancel_booking(self.booking["id"],
                                on_date="2026-12-21")
        row = self.svc.set_booking_status(self.booking["id"], "inquiry")
        self.assertEqual(row["status"], "inquiry")

    def test_no_show_fee(self):
        result = self.svc.set_booking_status(self.booking["id"],
                                             "no-show")
        self.assertEqual(result["no_show_fee_cents"], 5000)
        fees = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["kind"] == "fee"]
        self.assertEqual(fees[0]["amount_cents"], 5000)

    def test_no_show_can_rebook(self):
        self.svc.set_booking_status(self.booking["id"], "no-show")
        row = self.svc.set_booking_status(self.booking["id"], "booked")
        self.assertEqual(row["status"], "booked")

    def test_reschedule_moves_final_due_date(self):
        row = self.svc.reschedule_booking(self.booking["id"],
                                          "2027-01-11")
        self.assertEqual(row["shoot_date"], "2027-01-11")
        final = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"])
            if p["kind"] == "final" and p["status"] == "due"][0]
        self.assertEqual(final["due_date"], "2027-01-11")

    def test_reschedule_into_conflict_rejected(self):
        person_id = self.booking["photographer_id"]
        client = add_client(self.svc, "B", email="b@example.com")
        self.svc.add_booking(client["id"], photographer_id=person_id,
                             shoot_date="2027-01-11", start="10:00",
                             status="booked", price_cents=1000)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_booking(self.booking["id"],
                                        "2027-01-11")

    def test_reschedule_after_shot_rejected(self):
        shoot_booking(self.svc, self.booking)
        with self.assertRaises(ConflictError):
            self.svc.reschedule_booking(self.booking["id"],
                                        "2027-01-11")

    def test_weather_hold_and_reschedule(self):
        outdoor = add_booking(self.svc, start="13:00",
                              location_type="outdoor", location="Park")
        row = self.svc.set_weather_hold(outdoor["id"], True,
                                        new_date="2027-01-05")
        self.assertEqual(row["shoot_date"], "2027-01-05")
        self.assertEqual(row["weather_hold"], 1)

    def test_weather_hold_studio_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.set_weather_hold(self.booking["id"], True)

    def test_recurring_series(self):
        client = add_client(self.svc, "C", email="c@example.com")
        person = add_photographer(self.svc, "Second")
        package = add_package(self.svc, "Mini")
        created = self.svc.add_recurring_bookings(
            client["id"], person["id"], package["id"], MONDAY,
            occurrences=3, interval_days=7)
        self.assertEqual(len(created), 3)
        self.assertEqual(len({b["series_id"] for b in created}), 1)
        self.assertEqual(created[1]["shoot_date"], "2027-01-11")

    def test_recurring_conflict_rolls_back(self):
        client = add_client(self.svc, "C", email="c@example.com")
        package = add_package(self.svc, "Mini")
        with self.assertRaises(ConflictError):
            # First occurrence clashes with self.booking (10:00 Mon).
            self.svc.add_recurring_bookings(
                client["id"], self.booking["photographer_id"],
                package["id"], MONDAY, occurrences=2)
        rows = self.svc.list_bookings(client_id=client["id"])
        self.assertEqual(rows, [])


class BookingEditTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.booking = add_booking(self.svc, price_cents=10000)

    def test_edit_price_reconciles_schedule(self):
        self.svc.update_booking(self.booking["id"], price_cents=20000)
        due = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["status"] == "due"]
        self.assertEqual(sum(p["amount_cents"] for p in due), 20000)

    def test_edit_price_below_collected_rejected(self):
        deposit = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        with self.assertRaises(ValidationError):
            self.svc.update_booking(self.booking["id"], price_cents=2000)

    def test_edit_time_into_conflict_rejected(self):
        client = add_client(self.svc, "B", email="b@example.com")
        self.svc.add_booking(
            client["id"],
            photographer_id=self.booking["photographer_id"],
            shoot_date=MONDAY, start="13:00", status="booked",
            price_cents=1000)
        with self.assertRaises(ConflictError):
            self.svc.update_booking(self.booking["id"], start="13:00")

    def test_edit_travel_km_recomputes_fee(self):
        self.svc.update_settings(travel_fee_per_km_cents=100,
                                 free_travel_km=10)
        outdoor = add_booking(self.svc, start="13:00",
                              location_type="outdoor", travel_km=20,
                              price_cents=10000)
        self.assertEqual(outdoor["travel_fee_cents"], 1000)
        updated = self.svc.update_booking(outdoor["id"], travel_km=30)
        self.assertEqual(updated["travel_fee_cents"], 2000)

    def test_delete_booking_without_money(self):
        inquiry = add_booking(self.svc, status="inquiry", start="13:00")
        result = self.svc.delete_booking(inquiry["id"])
        self.assertEqual(result["deleted"], inquiry["id"])

    def test_delete_booking_with_money_rejected(self):
        deposit = [p for p in self.svc.list_payments(
            booking_id=self.booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        with self.assertRaises(ConflictError):
            self.svc.delete_booking(self.booking["id"])

    def test_list_bookings_filters(self):
        add_booking(self.svc, status="inquiry", start="13:00")
        self.assertEqual(len(self.svc.list_bookings(status="inquiry")),
                         1)
        self.assertEqual(len(self.svc.list_bookings(
            date_from=MONDAY, date_to=MONDAY)), 2)


if __name__ == "__main__":
    unittest.main()
