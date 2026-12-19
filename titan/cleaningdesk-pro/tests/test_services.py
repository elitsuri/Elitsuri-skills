"""Tests for cleaningdesk.services (business logic layer)."""

import unittest
from datetime import datetime, timezone

from cleaningdesk import services
from cleaningdesk.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from cleaningdesk.store import Store


class ServicesTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    # -- fixture helpers -------------------------------------------------
    def make_client(self, name="Acme Offices", **kwargs):
        kwargs.setdefault("email", "office@acme.example.com")
        return services.add_client(self.store, name, **kwargs)

    def make_site(self, client_id=None, name="Acme HQ", **kwargs):
        if client_id is None:
            client_id = self.make_client()["id"]
        return services.add_site(self.store, client_id, name, **kwargs)

    def make_cleaner(self, name="Dana Demo", **kwargs):
        kwargs.setdefault("hourly_rate", "45.00")
        return services.add_cleaner(self.store, name, **kwargs)

    def make_job(self, site_id=None, cleaner_id=None,
                 scheduled_date="2026-02-02", start_time="09:00",
                 duration_minutes=60, price="100.00", **kwargs):
        if site_id is None:
            site_id = self.make_site()["id"]
        return services.add_job(
            self.store, site_id, scheduled_date, start_time,
            duration_minutes, price, cleaner_id=cleaner_id, **kwargs,
        )

    def make_completed_job(self, price="100.00", **kwargs):
        job = self.make_job(price=price, **kwargs)
        services.complete_job(self.store, job["id"])
        return services.get_job(self.store, job["id"])


class ClientSiteCleanerTests(ServicesTestCase):
    def test_client_crud_and_search(self):
        client = self.make_client(phone="050-000-0101")
        self.assertEqual(client["active"], 1)
        fetched = services.get_client(self.store, client["id"])
        self.assertEqual(fetched["name"], "Acme Offices")

        updated = services.update_client(
            self.store, client["id"], name="Acme Offices Ltd",
            notes="Key holder at reception.",
        )
        self.assertEqual(updated["name"], "Acme Offices Ltd")
        self.assertEqual(updated["notes"], "Key holder at reception.")

        other = self.make_client("Beta Retail",
                                 email="hi@beta.example.com")
        self.assertEqual(
            [c["id"] for c in services.list_clients(self.store)],
            [client["id"], other["id"]],
        )
        self.assertEqual(
            [c["id"] for c in services.list_clients(
                self.store, search="beta")],
            [other["id"]],
        )
        # LIKE wildcards in the search term stay literal.
        self.assertEqual(
            services.list_clients(self.store, search="%"), []
        )

        services.set_client_active(self.store, other["id"], False)
        self.assertEqual(
            [c["id"] for c in services.list_clients(
                self.store, active_only=True)],
            [client["id"]],
        )
        reactivated = services.set_client_active(
            self.store, other["id"], True
        )
        self.assertEqual(reactivated["active"], 1)

    def test_client_validation_and_not_found(self):
        with self.assertRaises(ValidationError):
            services.add_client(self.store, "   ")
        with self.assertRaises(ValidationError):
            services.add_client(self.store, "X", email="not-an-email")
        with self.assertRaises(NotFoundError):
            services.get_client(self.store, 9999)
        client = self.make_client()
        with self.assertRaises(ValidationError):
            services.update_client(self.store, client["id"],
                                   active=False)
        with self.assertRaises(ValidationError):
            services.update_client(self.store, client["id"],
                                   bogus_field="x")

    def test_site_crud(self):
        client = self.make_client()
        site = services.add_site(
            self.store, client["id"], "HQ", address="1 Example St",
            area_sqm=250, access_notes="Side door.",
        )
        self.assertEqual(site["client_id"], client["id"])
        self.assertEqual(site["area_sqm"], 250)
        updated = services.update_site(self.store, site["id"],
                                       area_sqm=300)
        self.assertEqual(updated["area_sqm"], 300)
        with self.assertRaises(ValidationError):
            services.update_site(self.store, site["id"],
                                 client_id=client["id"])
        with self.assertRaises(NotFoundError):
            services.add_site(self.store, 9999, "Nowhere")
        with self.assertRaises(ValidationError):
            services.add_site(self.store, client["id"], "Bad",
                              area_sqm=-5)

        second = services.add_site(self.store, client["id"], "Annex")
        services.set_site_active(self.store, second["id"], False)
        self.assertEqual(
            [s["id"] for s in services.list_sites(
                self.store, client_id=client["id"], active_only=True)],
            [site["id"]],
        )
        self.assertEqual(
            len(services.list_sites(self.store,
                                    client_id=client["id"])), 2
        )

    def test_cleaner_crud_and_money_parsing(self):
        cleaner = self.make_cleaner(max_daily_minutes=480)
        # "45.00" is parsed to 4500 cents.
        self.assertEqual(cleaner["hourly_rate_cents"], 4500)
        self.assertEqual(cleaner["max_daily_minutes"], 480)

        updated = services.update_cleaner(
            self.store, cleaner["id"], hourly_rate="50.50"
        )
        self.assertEqual(updated["hourly_rate_cents"], 5050)
        with self.assertRaises(ValidationError):
            services.update_cleaner(self.store, cleaner["id"],
                                    hourly_rate_cents=1)
        with self.assertRaises(ValidationError):
            services.add_cleaner(self.store, "Bad", hourly_rate="-1")
        with self.assertRaises(ValidationError):
            services.add_cleaner(self.store, "Bad",
                                 max_daily_minutes=0)

        services.set_cleaner_active(self.store, cleaner["id"], False)
        self.assertEqual(
            services.list_cleaners(self.store, active_only=True), []
        )
        self.assertEqual(len(services.list_cleaners(self.store)), 1)


class ConflictRuleTests(ServicesTestCase):
    def test_site_overlap_rejected(self):
        site = self.make_site()
        self.make_job(site_id=site["id"], start_time="09:00",
                      duration_minutes=60)
        with self.assertRaises(ConflictError):
            # 09:30-10:30 overlaps 09:00-10:00 at the same site.
            self.make_job(site_id=site["id"], start_time="09:30",
                          duration_minutes=60)

    def test_cleaner_overlap_rejected_across_sites(self):
        cleaner = self.make_cleaner()
        site_a = self.make_site(name="Site A")
        site_b = self.make_site(name="Site B")
        self.make_job(site_id=site_a["id"], cleaner_id=cleaner["id"],
                      start_time="09:00", duration_minutes=60)
        with self.assertRaises(ConflictError):
            self.make_job(site_id=site_b["id"],
                          cleaner_id=cleaner["id"],
                          start_time="09:45", duration_minutes=30)

    def test_half_open_adjacency_allowed(self):
        # Back-to-back jobs (end == next start) must not conflict,
        # for the site and for the cleaner alike.
        cleaner = self.make_cleaner()
        site = self.make_site()
        self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                      start_time="09:00", duration_minutes=60)
        second = self.make_job(site_id=site["id"],
                               cleaner_id=cleaner["id"],
                               start_time="10:00", duration_minutes=60)
        self.assertEqual(second["start_time"], "10:00")
        # A job ending exactly when the first starts is fine too.
        third = self.make_job(site_id=site["id"],
                              cleaner_id=cleaner["id"],
                              start_time="08:00", duration_minutes=60)
        self.assertEqual(third["start_time"], "08:00")

    def test_cancelled_job_frees_the_slot(self):
        site = self.make_site()
        job = self.make_job(site_id=site["id"], start_time="09:00",
                            duration_minutes=60)
        services.cancel_job(self.store, job["id"])
        replacement = self.make_job(site_id=site["id"],
                                    start_time="09:00",
                                    duration_minutes=60)
        self.assertEqual(replacement["status"], "scheduled")

    def test_daily_minutes_cap(self):
        cleaner = self.make_cleaner(max_daily_minutes=120)
        site = self.make_site()
        self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                      start_time="09:00", duration_minutes=60)
        # Adjacent second hour reaches the cap exactly: allowed.
        self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                      start_time="10:00", duration_minutes=60)
        # One more minute anywhere that day exceeds the cap.
        with self.assertRaises(ConflictError):
            self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                          start_time="11:00", duration_minutes=1)
        # The next day is a fresh budget.
        self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                      scheduled_date="2026-02-03", start_time="09:00",
                      duration_minutes=120)

    def test_daily_cap_ignores_cancelled_and_unassigned(self):
        cleaner = self.make_cleaner(max_daily_minutes=60)
        site = self.make_site()
        job = self.make_job(site_id=site["id"],
                            cleaner_id=cleaner["id"],
                            start_time="09:00", duration_minutes=60)
        services.cancel_job(self.store, job["id"])
        # Cancelled minutes no longer count against the cap.
        self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                      start_time="11:00", duration_minutes=60)

    def test_inactive_entities_cannot_receive_jobs_or_plans(self):
        client = self.make_client()
        site = self.make_site(client_id=client["id"])
        cleaner = self.make_cleaner()

        services.set_cleaner_active(self.store, cleaner["id"], False)
        with self.assertRaises(StateError):
            self.make_job(site_id=site["id"], cleaner_id=cleaner["id"])
        services.set_cleaner_active(self.store, cleaner["id"], True)

        services.set_site_active(self.store, site["id"], False)
        with self.assertRaises(StateError):
            self.make_job(site_id=site["id"])
        with self.assertRaises(StateError):
            services.add_plan(self.store, site["id"], "Weekly", 7,
                              "2026-02-02", "09:00", 60, "100.00")
        services.set_site_active(self.store, site["id"], True)

        services.set_client_active(self.store, client["id"], False)
        with self.assertRaises(StateError):
            self.make_job(site_id=site["id"])
        with self.assertRaises(StateError):
            services.add_plan(self.store, site["id"], "Weekly", 7,
                              "2026-02-02", "09:00", 60, "100.00")

    def test_job_input_validation(self):
        site = self.make_site()
        with self.assertRaises(ValidationError):
            self.make_job(site_id=site["id"], duration_minutes=0)
        with self.assertRaises(ValidationError):
            # 23:30 + 60 minutes runs past midnight.
            self.make_job(site_id=site["id"], start_time="23:30",
                          duration_minutes=60)
        with self.assertRaises(ValidationError):
            self.make_job(site_id=site["id"],
                          scheduled_date="2026-02-30")
        with self.assertRaises(ValidationError):
            self.make_job(site_id=site["id"], checklist=["ok", "  "])
        with self.assertRaises(ValidationError):
            self.make_job(site_id=site["id"],
                          checklist=[f"item {i}" for i in range(51)])


class PlanGenerationTests(ServicesTestCase):
    def make_plan(self, site_id=None, **overrides):
        if site_id is None:
            site_id = self.make_site()["id"]
        args = dict(
            name="Weekly clean", frequency_days=7,
            start_date="2026-02-02", start_time="09:00",
            duration_minutes=90, price="150.00",
            checklist=["Bins", "Floors", "Glass"],
        )
        args.update(overrides)
        return services.add_plan(self.store, site_id, **args)

    def test_plan_round_trip_checklist_decoded(self):
        plan = self.make_plan()
        self.assertEqual(plan["checklist"], ["Bins", "Floors", "Glass"])
        self.assertEqual(plan["price_cents"], 15000)
        fetched = services.get_plan(self.store, plan["id"])
        self.assertEqual(fetched["checklist"],
                         ["Bins", "Floors", "Glass"])
        listed = services.list_plans(self.store, active_only=True)
        self.assertEqual([p["id"] for p in listed], [plan["id"]])

    def test_generate_creates_occurrences_with_copied_fields(self):
        plan = self.make_plan()
        result = services.generate_jobs(
            self.store, plan["id"], "2026-02-02", "2026-02-23"
        )
        # Feb 2, 9, 16, 23 -> four weekly occurrences.
        self.assertEqual(result["created"], 4)
        self.assertEqual(result["skipped_existing"], 0)
        self.assertEqual(len(result["job_ids"]), 4)
        jobs = services.list_jobs(self.store)
        self.assertEqual(
            [j["scheduled_date"] for j in jobs],
            ["2026-02-02", "2026-02-09", "2026-02-16", "2026-02-23"],
        )
        for job in jobs:
            self.assertEqual(job["plan_id"], plan["id"])
            self.assertEqual(job["price_cents"], 15000)
            self.assertEqual(job["duration_minutes"], 90)
            self.assertEqual(job["start_time"], "09:00")
            full = services.get_job(self.store, job["id"])
            self.assertEqual(
                [item["label"] for item in full["checklist"]],
                ["Bins", "Floors", "Glass"],
            )
            self.assertTrue(
                all(item["done"] == 0 for item in full["checklist"])
            )

    def test_generate_is_idempotent(self):
        plan = self.make_plan()
        first = services.generate_jobs(
            self.store, plan["id"], "2026-02-02", "2026-02-23"
        )
        second = services.generate_jobs(
            self.store, plan["id"], "2026-02-02", "2026-02-23"
        )
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["skipped_existing"], first["created"])
        self.assertEqual(second["job_ids"], [])
        self.assertEqual(len(services.list_jobs(self.store)), 4)
        # Widening the range only adds the new occurrences.
        third = services.generate_jobs(
            self.store, plan["id"], "2026-02-02", "2026-03-09"
        )
        self.assertEqual(third["created"], 2)  # Mar 2 and Mar 9
        self.assertEqual(third["skipped_existing"], 4)

    def test_generate_respects_plan_window_and_phase(self):
        plan = self.make_plan(end_date="2026-02-16")
        result = services.generate_jobs(
            self.store, plan["id"], "2026-01-01", "2026-03-31"
        )
        # Clipped to [start, end]: Feb 2, 9, 16 only.
        self.assertEqual(result["created"], 3)
        # A from_date mid-cycle keeps the plan's phase (Mondays),
        # it does not restart the cycle at from_date.
        other_site = self.make_site(name="Other")
        plan2 = self.make_plan(site_id=other_site["id"],
                               start_time="13:00")
        services.generate_jobs(self.store, plan2["id"],
                               "2026-02-05", "2026-02-28")
        dates = [j["scheduled_date"] for j in services.list_jobs(
            self.store, site_id=other_site["id"])]
        self.assertEqual(dates, ["2026-02-09", "2026-02-16",
                                 "2026-02-23"])

    def test_generate_inactive_plan_and_range_guard(self):
        plan = self.make_plan()
        services.set_plan_active(self.store, plan["id"], False)
        with self.assertRaises(StateError):
            services.generate_jobs(self.store, plan["id"],
                                   "2026-02-02", "2026-02-23")
        services.set_plan_active(self.store, plan["id"], True)
        with self.assertRaises(ValidationError):
            services.generate_jobs(self.store, plan["id"],
                                   "2026-01-01", "2027-01-03")
        with self.assertRaises(ValidationError):
            services.generate_jobs(self.store, plan["id"],
                                   "2026-02-23", "2026-02-02")

    def test_generate_skips_conflicting_occurrence(self):
        site = self.make_site()
        plan = self.make_plan(site_id=site["id"])
        # A manual job blocks the Feb 9 occurrence slot at the site.
        self.make_job(site_id=site["id"], scheduled_date="2026-02-09",
                      start_time="09:30", duration_minutes=30)
        result = services.generate_jobs(
            self.store, plan["id"], "2026-02-02", "2026-02-23"
        )
        self.assertEqual(result["created"], 3)
        self.assertEqual(result["skipped_conflict"], 1)


class JobLifecycleTests(ServicesTestCase):
    def test_assign_and_unassign(self):
        cleaner = self.make_cleaner()
        job = self.make_job()
        assigned = services.assign_cleaner(
            self.store, job["id"], cleaner["id"]
        )
        self.assertEqual(assigned["cleaner_id"], cleaner["id"])
        unassigned = services.assign_cleaner(self.store, job["id"], None)
        self.assertIsNone(unassigned["cleaner_id"])

    def test_assign_checks_overlap_and_cap(self):
        cleaner = self.make_cleaner(max_daily_minutes=90)
        site_a = self.make_site(name="A")
        site_b = self.make_site(name="B")
        self.make_job(site_id=site_a["id"], cleaner_id=cleaner["id"],
                      start_time="09:00", duration_minutes=60)
        overlapping = self.make_job(site_id=site_b["id"],
                                    start_time="09:30",
                                    duration_minutes=30)
        with self.assertRaises(ConflictError):
            services.assign_cleaner(self.store, overlapping["id"],
                                    cleaner["id"])
        # Non-overlapping but 60 + 60 > 90 minute cap.
        later = self.make_job(site_id=site_b["id"], start_time="11:00",
                              duration_minutes=60)
        with self.assertRaises(ConflictError):
            services.assign_cleaner(self.store, later["id"],
                                    cleaner["id"])

    def test_assign_rejected_for_terminal_job(self):
        cleaner = self.make_cleaner()
        job = self.make_completed_job()
        with self.assertRaises(StateError):
            services.assign_cleaner(self.store, job["id"],
                                    cleaner["id"])

    def test_reschedule(self):
        cleaner = self.make_cleaner()
        site = self.make_site()
        job = self.make_job(site_id=site["id"],
                            cleaner_id=cleaner["id"],
                            start_time="09:00", duration_minutes=60)
        self.make_job(site_id=site["id"], start_time="11:00",
                      duration_minutes=60)
        moved = services.reschedule_job(
            self.store, job["id"], "2026-02-02", "10:00"
        )
        self.assertEqual(moved["start_time"], "10:00")
        self.assertEqual(moved["duration_minutes"], 60)
        with self.assertRaises(ConflictError):
            services.reschedule_job(self.store, job["id"],
                                    "2026-02-02", "11:30")
        # Failed reschedule left the job untouched.
        self.assertEqual(
            services.get_job(self.store, job["id"])["start_time"],
            "10:00",
        )
        services.start_job(self.store, job["id"])
        with self.assertRaises(StateError):
            services.reschedule_job(self.store, job["id"],
                                    "2026-02-03", "09:00")

    def test_start_complete_happy_path(self):
        job = self.make_job(checklist=["Bins", "Floors"])
        started = services.start_job(self.store, job["id"])
        self.assertEqual(started["status"], "in_progress")
        with self.assertRaises(StateError):
            services.start_job(self.store, job["id"])
        for item in started["checklist"]:
            done = services.set_checklist_item(
                self.store, item["id"], True
            )
            self.assertEqual(done["done"], 1)
            self.assertIsNotNone(done["done_at"])
        completed = services.complete_job(self.store, job["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertIsNotNone(completed["completed_at"])

    def test_complete_with_undone_checklist_needs_force(self):
        job = self.make_job(checklist=["Bins", "Floors"])
        services.set_checklist_item(
            self.store, job["checklist"][0]["id"], True
        )
        with self.assertRaises(StateError):
            services.complete_job(self.store, job["id"])
        self.assertEqual(
            services.get_job(self.store, job["id"])["status"],
            "scheduled",
        )
        forced = services.complete_job(self.store, job["id"], force=True)
        self.assertEqual(forced["status"], "completed")
        # The undone item stays undone as an honest record.
        states = {i["label"]: i["done"] for i in forced["checklist"]}
        self.assertEqual(states, {"Bins": 1, "Floors": 0})

    def test_terminal_states_cannot_transition(self):
        completed = self.make_completed_job()
        cancelled = self.make_job(scheduled_date="2026-02-03")
        services.cancel_job(self.store, cancelled["id"])
        no_access = self.make_job(scheduled_date="2026-02-04")
        services.mark_no_access(self.store, no_access["id"])
        for job in (completed, cancelled, no_access):
            for action in (services.start_job, services.complete_job,
                           services.cancel_job,
                           services.mark_no_access):
                with self.assertRaises(StateError):
                    action(self.store, job["id"])

    def test_checklist_locked_after_completion(self):
        job = self.make_job(checklist=["Bins"])
        services.complete_job(self.store, job["id"], force=True)
        with self.assertRaises(StateError):
            services.set_checklist_item(
                self.store, job["checklist"][0]["id"], True
            )
        with self.assertRaises(NotFoundError):
            services.set_checklist_item(self.store, 9999, True)

    def test_list_jobs_filters(self):
        cleaner = self.make_cleaner()
        site = self.make_site()
        self.make_job(site_id=site["id"], cleaner_id=cleaner["id"],
                      scheduled_date="2026-02-02")
        self.make_job(site_id=site["id"], scheduled_date="2026-02-05",
                      start_time="13:00")
        done = self.make_job(site_id=site["id"],
                             scheduled_date="2026-02-06",
                             start_time="13:00")
        services.complete_job(self.store, done["id"])
        self.assertEqual(
            len(services.list_jobs(self.store,
                                   date_from="2026-02-03")), 2)
        self.assertEqual(
            len(services.list_jobs(self.store,
                                   date_from="2026-02-01",
                                   date_to="2026-02-05")), 2)
        self.assertEqual(
            len(services.list_jobs(self.store,
                                   cleaner_id=cleaner["id"])), 1)
        self.assertEqual(
            len(services.list_jobs(self.store, status="completed")), 1)
        with self.assertRaises(ValidationError):
            services.list_jobs(self.store, status="bogus")


class SupplyTests(ServicesTestCase):
    def test_supply_crud_and_low_stock(self):
        gloves = services.add_supply(
            self.store, "Gloves (box)", stock_qty=3, reorder_level=5,
            unit_cost="24.00",
        )
        self.assertEqual(gloves["unit_cost_cents"], 2400)
        services.add_supply(self.store, "Detergent", stock_qty=10,
                            reorder_level=2, unit_cost="41.00")
        self.assertEqual(
            [s["name"] for s in services.low_stock(self.store)],
            ["Gloves (box)"],
        )
        updated = services.update_supply(
            self.store, gloves["id"], reorder_level=2,
            unit_cost="25.00",
        )
        self.assertEqual(updated["unit_cost_cents"], 2500)
        self.assertEqual(services.low_stock(self.store), [])
        with self.assertRaises(ValidationError):
            services.update_supply(self.store, gloves["id"],
                                   stock_qty=99)
        with self.assertRaises(ConflictError):
            services.add_supply(self.store, "Gloves (box)")

    def test_adjust_stock_and_movements(self):
        supply = services.add_supply(self.store, "Cloths", stock_qty=5,
                                     reorder_level=1)
        after = services.adjust_stock(self.store, supply["id"], 10,
                                      "Restock delivery")
        self.assertEqual(after["stock_qty"], 15)
        after = services.adjust_stock(self.store, supply["id"], -4,
                                      "Sent to a site")
        self.assertEqual(after["stock_qty"], 11)
        movements = self.store.all(
            "SELECT * FROM supply_movements ORDER BY id"
        )
        self.assertEqual([m["delta"] for m in movements], [10, -4])
        self.assertEqual(movements[0]["reason"], "Restock delivery")
        with self.assertRaises(ValidationError):
            services.adjust_stock(self.store, supply["id"], 0, "No-op")

    def test_stock_never_goes_negative(self):
        supply = services.add_supply(self.store, "Cloths", stock_qty=2)
        with self.assertRaises(ConflictError):
            services.adjust_stock(self.store, supply["id"], -3,
                                  "Too much")
        # Stock and movement log are untouched after the failure.
        self.assertEqual(
            services.get_supply(self.store, supply["id"])["stock_qty"],
            2,
        )
        self.assertEqual(
            self.store.all("SELECT * FROM supply_movements"), []
        )
        # Draining to exactly zero is allowed.
        drained = services.adjust_stock(self.store, supply["id"], -2,
                                        "Used up")
        self.assertEqual(drained["stock_qty"], 0)

    def test_consume_supply(self):
        job = self.make_job()
        supply = services.add_supply(self.store, "Detergent",
                                     stock_qty=4)
        after = services.consume_supply(
            self.store, job["id"], supply["id"], 3
        )
        self.assertEqual(after["stock_qty"], 1)
        movement = self.store.one(
            "SELECT * FROM supply_movements ORDER BY id DESC"
        )
        self.assertEqual(movement["job_id"], job["id"])
        self.assertEqual(movement["delta"], -3)
        with self.assertRaises(ConflictError):
            services.consume_supply(self.store, job["id"],
                                    supply["id"], 2)
        with self.assertRaises(ValidationError):
            services.consume_supply(self.store, job["id"],
                                    supply["id"], 0)
        cancelled = self.make_job(scheduled_date="2026-02-03")
        services.cancel_job(self.store, cancelled["id"])
        with self.assertRaises(StateError):
            services.consume_supply(self.store, cancelled["id"],
                                    supply["id"], 1)


class InspectionIssueTests(ServicesTestCase):
    def test_inspection_requires_completed_job(self):
        job = self.make_job()
        with self.assertRaises(StateError):
            services.add_inspection(self.store, job["id"],
                                    "Quality Lead", 90)
        services.complete_job(self.store, job["id"])
        inspection = services.add_inspection(
            self.store, job["id"], "Quality Lead", 92, notes="Great."
        )
        self.assertEqual(inspection["score"], 92)
        self.assertEqual(
            len(services.list_inspections(self.store,
                                          job_id=job["id"])), 1)
        with self.assertRaises(ValidationError):
            services.add_inspection(self.store, job["id"], "Q", 101)
        with self.assertRaises(ValidationError):
            services.add_inspection(self.store, job["id"], "Q", -1)

    def test_issue_lifecycle(self):
        site = self.make_site()
        job = self.make_job(site_id=site["id"])
        issue = services.add_issue(
            self.store, site["id"], "Tap drips", severity="high",
            job_id=job["id"],
        )
        self.assertEqual(issue["status"], "open")
        self.assertEqual(
            len(services.list_issues(self.store, status="open")), 1)
        resolved = services.resolve_issue(self.store, issue["id"])
        self.assertEqual(resolved["status"], "resolved")
        self.assertIsNotNone(resolved["resolved_at"])
        with self.assertRaises(StateError):
            services.resolve_issue(self.store, issue["id"])
        with self.assertRaises(ValidationError):
            services.add_issue(self.store, site["id"], "X",
                               severity="critical")
        # A job from another site cannot be attached to the issue.
        other_site = self.make_site(name="Other")
        with self.assertRaises(ValidationError):
            services.add_issue(self.store, other_site["id"], "X",
                               job_id=job["id"])


class BillingTests(ServicesTestCase):
    def test_charge_vat_and_discount_math(self):
        client = self.make_client()
        # Hand-checked: net 100.00, discount 10.00 -> taxable 90.00,
        # VAT 18% of 9000 = 1620, total 10620 cents.
        charge = services.create_charge(
            self.store, client["id"], "Monthly cleaning", "100.00",
            discount="10.00", issued_date="2026-02-01",
        )
        self.assertEqual(charge["net_cents"], 10000)
        self.assertEqual(charge["discount_cents"], 1000)
        self.assertEqual(charge["tax_rate_bp"], 1800)
        self.assertEqual(charge["total_cents"], 10620)
        self.assertEqual(charge["status"], "open")
        self.assertEqual(charge["paid_cents"], 0)
        self.assertEqual(charge["outstanding_cents"], 10620)
        # Default due date: issued + 30 payment-term days.
        self.assertEqual(charge["due_date"], "2026-03-03")

    def test_vat_rounding_half_up(self):
        client = self.make_client()
        # 3 cents taxable at 18% = 0.54 cents VAT -> rounds up to 1.
        charge = services.create_charge(
            self.store, client["id"], "Tiny", "0.03",
            issued_date="2026-02-01",
        )
        self.assertEqual(charge["total_cents"], 4)
        # 1 cent taxable at 18% = 0.18 cents VAT -> rounds down to 0.
        charge = services.create_charge(
            self.store, client["id"], "Tinier", "0.01",
            issued_date="2026-02-01",
        )
        self.assertEqual(charge["total_cents"], 1)

    def test_tax_rate_setting_and_override(self):
        client = self.make_client()
        self.store.set_setting("tax_rate_bp", "1000")  # 10%
        charge = services.create_charge(
            self.store, client["id"], "Work", "200.00",
            issued_date="2026-02-01",
        )
        self.assertEqual(charge["tax_rate_bp"], 1000)
        self.assertEqual(charge["total_cents"], 22000)
        # An explicit rate beats the setting; 0% is allowed.
        charge = services.create_charge(
            self.store, client["id"], "Exempt", "200.00",
            tax_rate_bp=0, issued_date="2026-02-01",
        )
        self.assertEqual(charge["total_cents"], 20000)

    def test_charge_validation(self):
        client = self.make_client()
        with self.assertRaises(ValidationError):
            services.create_charge(self.store, client["id"], "X",
                                   "50.00", discount="50.01")
        with self.assertRaises(ValidationError):
            services.create_charge(self.store, client["id"], "X",
                                   "50.00", issued_date="2026-02-10",
                                   due_date="2026-02-01")
        # Full discount -> zero total, nothing left to collect.
        charge = services.create_charge(
            self.store, client["id"], "Freebie", "50.00",
            discount="50.00", issued_date="2026-02-01",
        )
        self.assertEqual(charge["total_cents"], 0)
        self.assertEqual(charge["status"], "paid")
        self.assertEqual(charge["outstanding_cents"], 0)

    def test_bill_job(self):
        job = self.make_completed_job(price="150.00")
        charge = services.bill_job(self.store, job["id"],
                                   issued_date="2026-02-03")
        site = services.get_site(self.store, job["site_id"])
        self.assertEqual(charge["client_id"], site["client_id"])
        self.assertEqual(charge["job_id"], job["id"])
        self.assertEqual(charge["net_cents"], 15000)
        # 15000 + 18% VAT (2700) = 17700.
        self.assertEqual(charge["total_cents"], 17700)
        # Billing the same job twice conflicts.
        with self.assertRaises(ConflictError):
            services.bill_job(self.store, job["id"])

    def test_charge_for_job_rules(self):
        site = self.make_site()
        client_id = site["client_id"]
        job = self.make_job(site_id=site["id"])
        # Not completed yet.
        with self.assertRaises(StateError):
            services.create_charge(self.store, client_id, "Early",
                                   "100.00", job_id=job["id"])
        services.complete_job(self.store, job["id"])
        other_client = self.make_client("Other Co",
                                        email="o@other.example.com")
        with self.assertRaises(ValidationError):
            services.create_charge(self.store, other_client["id"],
                                   "Wrong client", "100.00",
                                   job_id=job["id"])

    def test_payments_partial_then_paid_and_overpayment(self):
        client = self.make_client()
        charge = services.create_charge(
            self.store, client["id"], "Work", "100.00",
            tax_rate_bp=0, issued_date="2026-02-01",
        )
        with self.assertRaises(ConflictError):
            services.record_payment(self.store, charge["id"], "100.01")
        with self.assertRaises(ValidationError):
            services.record_payment(self.store, charge["id"], "0")
        with self.assertRaises(ValidationError):
            services.record_payment(self.store, charge["id"], "10.00",
                                    method="bitcoin")
        # Failed attempts recorded nothing.
        fresh = services.get_charge(self.store, charge["id"])
        self.assertEqual(fresh["paid_cents"], 0)
        self.assertEqual(fresh["payments"], [])

        partial = services.record_payment(
            self.store, charge["id"], "40.00", method="cash",
            paid_date="2026-02-05", reference="RCPT-1",
        )
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["paid_cents"], 4000)
        self.assertEqual(partial["outstanding_cents"], 6000)
        with self.assertRaises(ConflictError):
            services.record_payment(self.store, charge["id"], "60.01")

        paid = services.record_payment(self.store, charge["id"],
                                       "60.00")
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["outstanding_cents"], 0)
        self.assertEqual(len(paid["payments"]), 2)
        # A paid charge has no outstanding balance left to take.
        with self.assertRaises(ConflictError):
            services.record_payment(self.store, charge["id"], "0.01")

    def test_void_rules(self):
        job = self.make_completed_job(price="80.00")
        charge = services.bill_job(self.store, job["id"])
        voided = services.void_charge(self.store, charge["id"])
        self.assertEqual(voided["status"], "void")
        self.assertEqual(voided["outstanding_cents"], 0)
        with self.assertRaises(StateError):
            services.void_charge(self.store, charge["id"])
        with self.assertRaises(StateError):
            services.record_payment(self.store, charge["id"], "1.00")
        # After voiding, the job can be billed again.
        rebilled = services.bill_job(self.store, job["id"])
        self.assertEqual(rebilled["status"], "open")
        # A charge with payments cannot be voided.
        services.record_payment(self.store, rebilled["id"], "10.00")
        with self.assertRaises(StateError):
            services.void_charge(self.store, rebilled["id"])

    def test_list_charges_filters_and_balances(self):
        client = self.make_client()
        other = self.make_client("Other", email="o@other.example.com")
        first = services.create_charge(self.store, client["id"], "A",
                                       "10.00", tax_rate_bp=0)
        services.create_charge(self.store, other["id"], "B", "20.00",
                               tax_rate_bp=0)
        services.record_payment(self.store, first["id"], "4.00")
        mine = services.list_charges(self.store,
                                     client_id=client["id"])
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["paid_cents"], 400)
        self.assertEqual(mine[0]["outstanding_cents"], 600)
        partials = services.list_charges(self.store, status="partial")
        self.assertEqual([c["id"] for c in partials], [first["id"]])
        with self.assertRaises(ValidationError):
            services.list_charges(self.store, status="bogus")


class SeedDemoTests(ServicesTestCase):
    def test_seed_demo_contents(self):
        counts = services.seed_demo(self.store)
        self.assertEqual(counts["clients"], 3)
        self.assertEqual(counts["sites"], 4)
        self.assertEqual(counts["cleaners"], 3)
        self.assertEqual(counts["plans"], 3)
        self.assertGreater(counts["jobs"], 0)
        self.assertGreater(counts["charges"], 0)
        self.assertGreaterEqual(counts["payments"], 1)
        self.assertGreaterEqual(counts["supplies"], 1)
        self.assertEqual(counts["inspections"], 1)
        self.assertEqual(counts["issues"], 1)

        today = datetime.now(timezone.utc).date().isoformat()
        jobs = services.list_jobs(self.store)
        self.assertTrue(any(j["scheduled_date"] < today for j in jobs))
        self.assertTrue(any(j["scheduled_date"] > today for j in jobs))
        self.assertTrue(
            any(j["status"] == "completed" for j in jobs))
        charges = services.list_charges(self.store)
        self.assertTrue(any(c["status"] == "paid" for c in charges))
        open_issues = services.list_issues(self.store, status="open")
        self.assertEqual(len(open_issues), 1)
        self.assertTrue(services.low_stock(self.store))

    def test_seed_demo_refuses_second_run(self):
        services.seed_demo(self.store)
        with self.assertRaises(StateError) as ctx:
            services.seed_demo(self.store)
        self.assertEqual(str(ctx.exception),
                         "demo data already present")
        # Nothing was duplicated by the refused run.
        self.assertEqual(len(services.list_clients(self.store)), 3)

    def test_seed_demo_refuses_nonempty_database(self):
        self.make_client()
        with self.assertRaises(StateError):
            services.seed_demo(self.store)


if __name__ == "__main__":
    unittest.main()
