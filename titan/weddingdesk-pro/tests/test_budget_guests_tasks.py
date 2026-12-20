"""Budget, guests/RSVP/seating, tasks/checklist, run sheet."""
from helpers import ConflictError, ValidationError, WeddingTestCase


class TestBudget(WeddingTestCase):
    def test_add_and_list_lines(self):
        self.svc.add_budget_line(self.wedding["id"], "venue",
                                 planned_cents=850000,
                                 actual_cents=850000)
        lines = self.svc.list_budget_lines(self.wedding["id"])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["category"], "venue")

    def test_bad_category(self):
        with self.assertRaises(ValidationError):
            self.svc.add_budget_line(self.wedding["id"], "yacht")

    def test_negative_planned_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_budget_line(self.wedding["id"], "venue",
                                     planned_cents=-5)

    def test_summary_totals_and_contingency(self):
        wid = self.wedding["id"]
        self.svc.add_budget_line(wid, "venue", planned_cents=800000,
                                 actual_cents=850000)
        self.svc.add_budget_line(wid, "catering", planned_cents=1000000,
                                 actual_cents=900000)
        summary = self.svc.budget_summary(wid)
        self.assertEqual(summary["planned_cents"], 1800000)
        self.assertEqual(summary["actual_cents"], 1750000)
        self.assertEqual(summary["remaining_cents"], 50000)
        self.assertEqual(summary["contingency_cents"], 180000)
        self.assertEqual(summary["planned_with_contingency_cents"],
                         1980000)
        self.assertFalse(summary["over_budget"])

    def test_over_budget_category_flagged(self):
        wid = self.wedding["id"]
        self.svc.add_budget_line(wid, "flowers", planned_cents=100000,
                                 actual_cents=150000)
        summary = self.svc.budget_summary(wid)
        self.assertEqual(summary["over_budget_categories"], ["flowers"])
        self.assertTrue(summary["over_budget"])

    def test_per_guest_uses_estimate(self):
        wid = self.wedding["id"]  # estimate 120
        self.svc.add_budget_line(wid, "catering", planned_cents=1200000,
                                 actual_cents=1320000)
        summary = self.svc.budget_summary(wid)
        self.assertEqual(summary["guest_basis"], 120)
        self.assertEqual(summary["per_guest_actual_cents"], 11000)

    def test_per_guest_uses_confirmed_heads(self):
        wid = self.wedding["id"]
        self.svc.add_budget_line(wid, "catering", planned_cents=100000,
                                 actual_cents=100000)
        self.make_guest(rsvp_status="confirmed", plus_one=True)
        summary = self.svc.budget_summary(wid)
        self.assertEqual(summary["guest_basis"], 2)
        self.assertEqual(summary["per_guest_actual_cents"], 50000)

    def test_per_guest_none_without_guests(self):
        wedding = self.make_wedding(guest_estimate=0)
        summary = self.svc.budget_summary(wedding["id"])
        self.assertIsNone(summary["per_guest_actual_cents"])

    def test_vat_in_actual(self):
        wid = self.wedding["id"]
        self.svc.add_budget_line(wid, "venue", planned_cents=120000,
                                 actual_cents=120000, vat_bps=2000)
        summary = self.svc.budget_summary(wid)
        self.assertEqual(summary["vat_in_actual_cents"], 20000)

    def test_budget_line_vendor_booking_link(self):
        booking = self.book()
        line = self.svc.add_budget_line(
            self.wedding["id"], "venue", planned_cents=200000,
            vendor_booking_id=booking["id"])
        self.assertEqual(line["vendor_booking_id"], booking["id"])

    def test_budget_line_wrong_wedding_booking(self):
        booking = self.book()
        other = self.make_wedding(wedding_date="2026-10-03")
        with self.assertRaises(ValidationError):
            self.svc.add_budget_line(other["id"], "venue",
                                     vendor_booking_id=booking["id"])

    def test_update_budget_line(self):
        line = self.svc.add_budget_line(self.wedding["id"], "cake",
                                        planned_cents=50000)
        updated = self.svc.update_budget_line(line["id"],
                                              actual_cents=55000)
        self.assertEqual(updated["actual_cents"], 55000)


class TestGuests(WeddingTestCase):
    def test_add_guest_defaults(self):
        guest = self.make_guest()
        self.assertEqual(guest["rsvp_status"], "invited")
        self.assertEqual(guest["plus_one"], 0)

    def test_bad_rsvp_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_guest(rsvp_status="probably")

    def test_bad_meal_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_guest(meal="lobster")

    def test_bad_side_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_guest(side="groom")

    def test_rsvp_summary_counts(self):
        self.make_guest(rsvp_status="confirmed", meal="beef",
                        plus_one=True)
        self.make_guest(rsvp_status="confirmed", meal="vegan",
                        dietary="gluten-free")
        self.make_guest(rsvp_status="declined")
        self.make_guest(rsvp_status="maybe")
        self.make_guest(rsvp_status="invited")
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["invited_parties"], 5)
        self.assertEqual(summary["confirmed_heads"], 3)
        self.assertEqual(summary["meals"], {"beef": 1, "vegan": 1})
        self.assertEqual(summary["dietary_flags"], 1)
        self.assertEqual(summary["response_rate_percent"], 80)

    def test_rsvp_summary_empty(self):
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertIsNone(summary["response_rate_percent"])
        self.assertEqual(summary["confirmed_heads"], 0)

    def test_households_counted(self):
        self.make_guest(household="Smith")
        self.make_guest(household="Smith")
        self.make_guest(household="Jones")
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["households"], 2)

    def test_set_rsvp_with_meal(self):
        guest = self.make_guest()
        updated = self.svc.set_rsvp(guest["id"], "confirmed",
                                    meal="chicken")
        self.assertEqual(updated["meal"], "chicken")

    def test_check_in(self):
        guest = self.make_guest(rsvp_status="confirmed")
        checked = self.svc.check_in_guest(guest["id"])
        self.assertEqual(checked["checked_in"], 1)
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["checked_in"], 1)

    def test_check_in_declined_rejected(self):
        guest = self.make_guest(rsvp_status="declined")
        with self.assertRaises(ConflictError):
            self.svc.check_in_guest(guest["id"])

    def test_list_guests_filter(self):
        self.make_guest(rsvp_status="confirmed")
        self.make_guest(rsvp_status="declined")
        confirmed = self.svc.list_guests(self.wedding["id"], "confirmed")
        self.assertEqual(len(confirmed), 1)


class TestSeating(WeddingTestCase):
    def test_add_table_and_seat(self):
        table = self.make_table(capacity=2)
        guest = self.make_guest(rsvp_status="confirmed")
        seated = self.svc.seat_guest(guest["id"], table["id"])
        self.assertEqual(seated["table_id"], table["id"])
        listed = self.svc.list_tables(self.wedding["id"])[0]
        self.assertEqual(listed["seated"], 1)
        self.assertEqual(listed["seats_left"], 1)

    def test_table_capacity_enforced(self):
        table = self.make_table(capacity=2)
        for _ in range(2):
            guest = self.make_guest(rsvp_status="confirmed")
            self.svc.seat_guest(guest["id"], table["id"])
        third = self.make_guest(rsvp_status="confirmed")
        with self.assertRaises(ConflictError):
            self.svc.seat_guest(third["id"], table["id"])

    def test_plus_one_counts_two_seats(self):
        table = self.make_table(capacity=2)
        guest = self.make_guest(rsvp_status="confirmed", plus_one=True)
        self.svc.seat_guest(guest["id"], table["id"])
        other = self.make_guest(rsvp_status="confirmed")
        with self.assertRaises(ConflictError):
            self.svc.seat_guest(other["id"], table["id"])

    def test_declined_guest_cannot_be_seated(self):
        table = self.make_table()
        guest = self.make_guest(rsvp_status="declined")
        with self.assertRaises(ConflictError):
            self.svc.seat_guest(guest["id"], table["id"])

    def test_declining_frees_seat(self):
        table = self.make_table(capacity=1)
        guest = self.make_guest(rsvp_status="confirmed")
        self.svc.seat_guest(guest["id"], table["id"])
        updated = self.svc.set_rsvp(guest["id"], "declined")
        self.assertIsNone(updated["table_id"])
        other = self.make_guest(rsvp_status="confirmed")
        self.svc.seat_guest(other["id"], table["id"])  # fits now

    def test_adding_plus_one_to_full_table_rejected(self):
        table = self.make_table(capacity=1)
        guest = self.make_guest(rsvp_status="confirmed")
        self.svc.seat_guest(guest["id"], table["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_guest(guest["id"], plus_one=True)
        # Rollback: guest unchanged.
        self.assertEqual(self.svc.get_guest(guest["id"])["plus_one"], 0)

    def test_seat_at_other_wedding_table_rejected(self):
        other = self.make_wedding(wedding_date="2026-10-03")
        table = self.make_table(wedding=other)
        guest = self.make_guest(rsvp_status="confirmed")
        with self.assertRaises(ValidationError):
            self.svc.seat_guest(guest["id"], table["id"])

    def test_unseat(self):
        table = self.make_table()
        guest = self.make_guest(rsvp_status="confirmed")
        self.svc.seat_guest(guest["id"], table["id"])
        unseated = self.svc.seat_guest(guest["id"], None)
        self.assertIsNone(unseated["table_id"])

    def test_duplicate_table_name_rejected(self):
        self.make_table(name="Head Table")
        with self.assertRaises(ValidationError):
            self.make_table(name="Head Table")

    def test_seating_chart(self):
        table = self.make_table(name="Table 1", capacity=10)
        guest = self.make_guest(rsvp_status="confirmed", meal="beef",
                                allergies="nuts")
        self.svc.seat_guest(guest["id"], table["id"])
        chart = self.svc.seating_chart(self.wedding["id"])
        self.assertEqual(len(chart), 1)
        self.assertEqual(chart[0]["guests"][0]["allergies"], "nuts")

    def test_unseated_confirmed_counted(self):
        self.make_guest(rsvp_status="confirmed")
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["unseated_confirmed"], 1)


class TestTasks(WeddingTestCase):
    def test_add_task(self):
        task = self.svc.add_task(self.wedding["id"], "Book cake",
                                 owner="planner", due_on="2026-03-01")
        self.assertEqual(task["status"], "open")

    def test_bad_task_status(self):
        with self.assertRaises(ValidationError):
            self.svc.add_task(self.wedding["id"], "X", status="doing")

    def test_checklist_applied(self):
        created = self.svc.apply_checklist(self.wedding["id"])
        self.assertEqual(len(created), 23)
        titles = [t["title"] for t in created]
        self.assertIn("Book venue and set date", titles)
        venue_task = [t for t in created
                      if t["title"] == "Book venue and set date"][0]
        self.assertEqual(venue_task["due_on"], "2025-09-12")

    def test_checklist_idempotent(self):
        self.svc.apply_checklist(self.wedding["id"])
        again = self.svc.apply_checklist(self.wedding["id"])
        self.assertEqual(again, [])
        self.assertEqual(len(self.svc.list_tasks(self.wedding["id"])), 23)

    def test_checklist_needs_date(self):
        wedding = self.make_wedding(status="lead", wedding_date="")
        with self.assertRaises(ValidationError):
            self.svc.apply_checklist(wedding["id"])

    def test_overdue_tasks(self):
        self.svc.add_task(self.wedding["id"], "Late thing",
                          due_on="2026-01-20")
        self.svc.add_task(self.wedding["id"], "Future thing",
                          due_on="2026-03-01")
        done = self.svc.add_task(self.wedding["id"], "Done late",
                                 due_on="2026-01-01")
        self.svc.update_task(done["id"], status="done")
        overdue = self.svc.overdue_tasks()
        self.assertEqual(len(overdue), 1)
        self.assertEqual(overdue[0]["days_overdue"], 13)

    def test_overdue_skips_cancelled_wedding(self):
        wedding = self.make_wedding(wedding_date="2026-10-03",
                                    status="lead")
        self.svc.add_task(wedding["id"], "Late", due_on="2026-01-01")
        self.svc.set_wedding_status(wedding["id"], "cancelled")
        self.assertEqual(
            [t for t in self.svc.overdue_tasks()
             if t["wedding_id"] == wedding["id"]], [])

    def test_update_task(self):
        task = self.svc.add_task(self.wedding["id"], "X")
        updated = self.svc.update_task(task["id"], status="in-progress",
                                       owner="Ruth")
        self.assertEqual(updated["owner"], "Ruth")


class TestTimeline(WeddingTestCase):
    def _event(self, title, start, end="", **kwargs):
        return self.svc.add_timeline_event(
            self.wedding["id"], title, start, ends_at=end, **kwargs)

    def test_add_event(self):
        event = self._event("Ceremony", "2026-09-12T16:00:00+00:00",
                            "2026-09-12T16:30:00+00:00", kind="ceremony")
        self.assertEqual(event["kind"], "ceremony")

    def test_event_end_before_start_rejected(self):
        with self.assertRaises(ValidationError):
            self._event("Bad", "2026-09-12T16:00:00+00:00",
                        "2026-09-12T15:00:00+00:00")

    def test_bad_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self._event("Bad", "2026-09-12T16:00:00+00:00",
                        kind="fireworks")

    def test_run_sheet_order_and_duration(self):
        self._event("Dinner", "2026-09-12T18:00:00+00:00",
                    "2026-09-12T19:30:00+00:00", kind="meal")
        self._event("Ceremony", "2026-09-12T16:00:00+00:00",
                    "2026-09-12T16:30:00+00:00", kind="ceremony")
        sheet = self.svc.run_sheet(self.wedding["id"])
        self.assertEqual([e["title"] for e in sheet["events"]],
                         ["Ceremony", "Dinner"])
        self.assertEqual(sheet["events"][1]["duration_minutes"], 90)
        self.assertEqual(sheet["warnings"], [])

    def test_run_sheet_overlap_warning(self):
        self._event("Photos", "2026-09-12T16:30:00+00:00",
                    "2026-09-12T17:30:00+00:00", kind="photos")
        self._event("Cocktails", "2026-09-12T17:00:00+00:00",
                    "2026-09-12T18:00:00+00:00", kind="reception")
        sheet = self.svc.run_sheet(self.wedding["id"])
        self.assertEqual(len(sheet["warnings"]), 1)
        self.assertIn("overlaps", sheet["warnings"][0])

    def test_run_sheet_vendor_name(self):
        booking = self.book()
        self._event("Venue setup", "2026-09-12T09:00:00+00:00",
                    "2026-09-12T11:00:00+00:00", kind="setup",
                    vendor_booking_id=booking["id"])
        sheet = self.svc.run_sheet(self.wedding["id"])
        self.assertEqual(sheet["events"][0]["vendor_name"],
                         "Rosewood Manor")

    def test_event_wrong_wedding_booking(self):
        booking = self.book()
        other = self.make_wedding(wedding_date="2026-10-03")
        with self.assertRaises(ValidationError):
            self.svc.add_timeline_event(
                other["id"], "X", "2026-10-03T10:00:00+00:00",
                vendor_booking_id=booking["id"])
