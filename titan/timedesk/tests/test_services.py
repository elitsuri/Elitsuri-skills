import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from timedesk.errors import (
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from timedesk.services import TimeDeskService
from timedesk.store import Store

UTC = timezone.utc
T0 = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)  # Sunday


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.clock = [T0]
        self.service = TimeDeskService(
            self.store, clock=lambda: self.clock[0]
        )
        self.client = self.service.add_client("Northwind Studio (demo)",
                                              "hello@example.com")
        self.project = self.service.add_project(
            self.client["id"], "Brand website", "280", 6
        )

    def tearDown(self):
        self.store.close()


class ClientProjectTests(ServiceTestCase):
    def test_add_and_list_clients(self):
        clients = self.service.list_clients()
        self.assertEqual(len(clients), 1)
        self.assertEqual(clients[0]["email"], "hello@example.com")

    def test_duplicate_client_name_conflicts_case_insensitive(self):
        with self.assertRaises(ConflictError):
            self.service.add_client("northwind studio (demo)")

    def test_add_project_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.service.add_project(999, "X", "100")

    def test_duplicate_project_name_same_client_conflicts(self):
        with self.assertRaises(ConflictError):
            self.service.add_project(self.client["id"], "Brand Website", "100")

    def test_same_project_name_other_client_ok(self):
        other = self.service.add_client("Other Co")
        project = self.service.add_project(other["id"], "Brand website", "100")
        self.assertEqual(project["client_name"], "Other Co")

    def test_project_rate_stored_as_decimal(self):
        self.assertEqual(self.project["hourly_rate"], Decimal("280.00"))

    def test_archived_client_hidden_and_rejects_projects(self):
        self.store.set_client_archived(self.client["id"], True)
        self.assertEqual(self.service.list_clients(), [])
        self.assertEqual(len(self.service.list_clients(True)), 1)
        with self.assertRaises(ValidationError):
            self.service.add_project(self.client["id"], "New", "100")

    def test_set_rate_affects_future_entries_only(self):
        entry1 = self.service.add_entry(
            self.project["id"], date="2026-12-20", duration_minutes=60)
        self.service.update_project_rate(self.project["id"], "300")
        entry2 = self.service.add_entry(
            self.project["id"], date="2026-12-20", start_time="11:00",
            duration_minutes=60)
        self.assertEqual(entry1["amount"], Decimal("280.00"))
        self.assertEqual(entry1["hourly_rate"], Decimal("280.00"))
        self.assertEqual(entry2["amount"], Decimal("300.00"))


class TimerStateMachineTests(ServiceTestCase):
    def test_status_idle(self):
        status = self.service.timer_status()
        self.assertFalse(status["running"])
        self.assertEqual(status["elapsed_seconds"], 0)

    def test_start_then_status_shows_project_and_elapsed(self):
        self.service.start_timer(self.project["id"], "Layout")
        self.clock[0] = T0 + timedelta(minutes=95)
        status = self.service.timer_status()
        self.assertTrue(status["running"])
        self.assertEqual(status["timer"]["project_name"], "Brand website")
        self.assertEqual(status["timer"]["client_name"],
                         "Northwind Studio (demo)")
        self.assertEqual(status["elapsed_seconds"], 95 * 60)
        self.assertEqual(status["elapsed"], "1:35:00")

    def test_start_while_running_rejected(self):
        self.service.start_timer(self.project["id"])
        with self.assertRaises(StateError):
            self.service.start_timer(self.project["id"])

    def test_stop_while_idle_rejected(self):
        with self.assertRaises(StateError):
            self.service.stop_timer()

    def test_discard_while_idle_rejected(self):
        with self.assertRaises(StateError):
            self.service.discard_timer()

    def test_stop_writes_entry_with_rounding(self):
        self.service.start_timer(self.project["id"], "Layout")
        self.clock[0] = T0 + timedelta(minutes=95)
        entry = self.service.stop_timer()
        self.assertEqual(entry["raw_seconds"], 95 * 60)
        self.assertEqual(entry["billable_seconds"], 96 * 60)  # 6-min increment
        self.assertEqual(entry["amount"], Decimal("448.00"))
        self.assertEqual(entry["source"], "timer")
        self.assertFalse(self.service.timer_status()["running"])

    def test_stop_immediately_rejected_timer_kept(self):
        self.service.start_timer(self.project["id"])
        with self.assertRaises(StateError):
            self.service.stop_timer()
        self.assertTrue(self.service.timer_status()["running"])

    def test_stop_after_seven_days_rejected(self):
        self.service.start_timer(self.project["id"])
        self.clock[0] = T0 + timedelta(days=8)
        with self.assertRaises(StateError):
            self.service.stop_timer()

    def test_discard_saves_nothing(self):
        self.service.start_timer(self.project["id"])
        self.clock[0] = T0 + timedelta(hours=2)
        self.service.discard_timer()
        self.assertEqual(self.service.list_entries(), [])
        self.assertFalse(self.service.timer_status()["running"])

    def test_switch_stops_previous_and_starts_new(self):
        other = self.service.add_project(self.client["id"], "Fixes", "250", 15)
        self.service.start_timer(self.project["id"], "First")
        self.clock[0] = T0 + timedelta(minutes=30)
        status = self.service.start_timer(other["id"], "Second", switch=True)
        self.assertEqual(status["timer"]["project_name"], "Fixes")
        stopped = status["stopped_entry"]
        self.assertEqual(stopped["project_name"], "Brand website")
        self.assertEqual(len(self.service.list_entries()), 1)

    def test_start_unknown_project(self):
        with self.assertRaises(NotFoundError):
            self.service.start_timer(999)

    def test_start_archived_project_rejected(self):
        self.store.set_project_archived(self.project["id"], True)
        with self.assertRaises(ValidationError):
            self.service.start_timer(self.project["id"])

    def test_stop_description_override(self):
        self.service.start_timer(self.project["id"], "draft")
        self.clock[0] = T0 + timedelta(minutes=10)
        entry = self.service.stop_timer(description="final text")
        self.assertEqual(entry["description"], "final text")

    def test_timer_persists_across_service_instances(self):
        self.service.start_timer(self.project["id"], "Layout")
        other_service = TimeDeskService(self.store, clock=lambda: T0)
        self.assertTrue(other_service.timer_status()["running"])

    def test_backdated_start_and_stop_with_at(self):
        self.service.start_timer(self.project["id"], at="2026-12-18T09:00+00:00")
        entry = self.service.stop_timer(at="2026-12-18T10:30+00:00")
        self.assertEqual(entry["entry_date"], "2026-12-18")
        self.assertEqual(entry["raw_seconds"], 5400)


class ManualEntryTests(ServiceTestCase):
    def test_add_entry_by_minutes(self):
        entry = self.service.add_entry(
            self.project["id"], date="2026-12-20", duration_minutes=60,
            description="Work")
        self.assertEqual(entry["amount"], Decimal("280.00"))
        self.assertEqual(entry["source"], "manual")

    def test_add_entry_by_start_and_end(self):
        entry = self.service.add_entry(
            self.project["id"], date="2026-12-20", start_time="09:00",
            end_time="10:30")
        self.assertEqual(entry["raw_seconds"], 5400)

    def test_add_entry_end_before_start_crosses_midnight(self):
        entry = self.service.add_entry(
            self.project["id"], date="2026-12-20", start_time="23:00",
            end_time="00:30")
        self.assertEqual(entry["raw_seconds"], 5400)
        self.assertEqual(entry["entry_date"], "2026-12-20")

    def test_add_entry_decimal_minutes(self):
        entry = self.service.add_entry(
            self.project["id"], date="2026-12-20", duration_minutes="7.5")
        self.assertEqual(entry["raw_seconds"], 450)

    def test_add_entry_requires_duration_or_end(self):
        with self.assertRaises(ValidationError):
            self.service.add_entry(self.project["id"], date="2026-12-20")

    def test_add_entry_rejects_over_24h(self):
        with self.assertRaises(ValidationError):
            self.service.add_entry(
                self.project["id"], date="2026-12-20", duration_minutes=2000)

    def test_add_entry_rejects_zero_and_negative(self):
        for bad in (0, -30):
            with self.assertRaises(ValidationError):
                self.service.add_entry(
                    self.project["id"], date="2026-12-20",
                    duration_minutes=bad)

    def test_add_entry_non_billable_amount_zero(self):
        entry = self.service.add_entry(
            self.project["id"], date="2026-12-20", duration_minutes=60,
            billable=False)
        self.assertEqual(entry["amount"], Decimal("0.00"))
        self.assertFalse(entry["billable"])

    def test_add_entry_unknown_project(self):
        with self.assertRaises(NotFoundError):
            self.service.add_entry(999, date="2026-12-20", duration_minutes=60)

    def test_list_entries_filters(self):
        self.service.add_entry(self.project["id"], date="2026-12-20",
                               duration_minutes=60)
        self.service.add_entry(self.project["id"], date="2026-11-15",
                               duration_minutes=60, billed=True)
        self.assertEqual(len(self.service.list_entries(month="2026-12")), 1)
        self.assertEqual(len(self.service.list_entries(billed=False)), 1)
        self.assertEqual(
            len(self.service.list_entries(client_id=self.client["id"])), 2)
        self.assertEqual(
            len(self.service.list_entries(date_from="2026-12-01")), 1)

    def test_delete_entry(self):
        entry = self.service.add_entry(self.project["id"], date="2026-12-20",
                                       duration_minutes=60)
        self.service.delete_entry(entry["id"])
        self.assertEqual(self.service.list_entries(), [])
        with self.assertRaises(NotFoundError):
            self.service.delete_entry(entry["id"])

    def test_mark_billed_scoped_by_month(self):
        self.service.add_entry(self.project["id"], date="2026-12-20",
                               duration_minutes=60)
        self.service.add_entry(self.project["id"], date="2026-11-15",
                               duration_minutes=60)
        self.assertEqual(
            self.service.mark_billed(client_id=self.client["id"],
                                     month="2026-12"), 1)
        self.assertEqual(len(self.service.list_entries(billed=False)), 1)


class DashboardAlertSeedTests(ServiceTestCase):
    def test_dashboard_totals(self):
        # Monday 2026-12-21; its week started Sunday 2026-12-20.
        self.service.add_entry(self.project["id"], date="2026-12-21",
                               duration_minutes=60)
        self.service.add_entry(self.project["id"], date="2026-12-20",
                               duration_minutes=60)  # same week
        self.service.add_entry(self.project["id"], date="2026-12-01",
                               duration_minutes=60, billed=True)
        dash = self.service.dashboard(
            at=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        self.assertEqual(dash["today"]["hours"], Decimal("1.00"))
        self.assertEqual(dash["week"]["entries"], 2)
        self.assertEqual(dash["month_totals"]["entries"], 3)
        self.assertEqual(dash["unbilled"]["amount"], Decimal("560.00"))
        self.assertEqual(dash["unbilled"]["entries"], 2)

    def test_dashboard_includes_timer_and_alerts(self):
        dash = self.service.dashboard(at=datetime(2026, 12, 20, 11, 0,
                                                  tzinfo=UTC))
        self.assertFalse(dash["timer"]["running"])
        self.assertEqual([a.code for a in dash["alerts"]], ["NO_TIMER_TODAY"])

    def test_alert_no_timer_suppressed_after_start_and_stop(self):
        self.service.start_timer(self.project["id"])
        self.clock[0] = T0 + timedelta(minutes=30)
        self.service.stop_timer()
        later = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
        self.assertEqual(self.service.alerts(at=later), [])

    def test_alert_long_timer_via_service(self):
        self.service.start_timer(self.project["id"])
        later = T0 + timedelta(hours=5)
        codes = [a.code for a in self.service.alerts(at=later)]
        self.assertEqual(codes, ["LONG_TIMER"])

    def test_settings_round_trip_and_validation(self):
        self.service.set_setting("long_timer_hours", "2.5")
        self.service.set_setting("workday_alert_time", "08:45")
        self.service.set_setting("workdays", "0,1,2,3,4")
        settings = self.service.get_settings()
        self.assertEqual(settings["long_timer_hours"], Decimal("2.5"))
        self.assertEqual(settings["workday_alert_time"], "08:45")
        self.assertEqual(settings["workdays"], (0, 1, 2, 3, 4))
        for key, value in (("nope", "1"), ("long_timer_hours", "0"),
                           ("long_timer_hours", "25"),
                           ("workday_alert_time", "25:00"),
                           ("workdays", "7"), ("workdays", "mon")):
            with self.assertRaises(ValidationError):
                self.service.set_setting(key, value)

    def test_custom_threshold_changes_alert(self):
        self.service.set_setting("long_timer_hours", "1")
        self.service.start_timer(self.project["id"])
        codes = [a.code for a in
                 self.service.alerts(at=T0 + timedelta(minutes=61))]
        self.assertEqual(codes, ["LONG_TIMER"])

    def test_seed_demo_idempotent_and_fictional(self):
        store = Store(":memory:")
        service = TimeDeskService(store, clock=lambda: T0)
        first = service.seed_demo()
        second = service.seed_demo()
        self.assertTrue(first["seeded"])
        self.assertFalse(second["seeded"])
        self.assertEqual(first["clients"], 3)
        self.assertEqual(first["projects"], 4)
        self.assertEqual(first["entries"], 7)
        names = [c["name"] for c in service.list_clients()]
        self.assertTrue(all("(demo)" in n for n in names))
        dash = service.dashboard()
        self.assertGreater(dash["month_totals"]["entries"], 0)
        self.assertGreater(dash["unbilled"]["amount"], Decimal("0"))
        store.close()


class StoreTests(unittest.TestCase):
    def test_file_store_persists_and_chmods(self):
        import os
        import stat
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "td.db")
            store = Store(path)
            service = TimeDeskService(store, clock=lambda: T0)
            service.add_client("Persist Co")
            store.close()
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)
            store2 = Store(path)
            self.assertEqual(len(store2.list_clients()), 1)
            store2.close()

    def test_store_rejects_empty_path(self):
        with self.assertRaises(ValidationError):
            Store("  ")


if __name__ == "__main__":
    unittest.main()
