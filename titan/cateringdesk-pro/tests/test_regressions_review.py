"""Regression tests for the independent-review findings.

Each Major finding from the review has at least one test here named
after the behavior that was broken; minors that are cheap to pin
down are covered too. Fictional data only.
"""

import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta

from cateringdesk import reports
from cateringdesk.cli import main as cli_main
from cateringdesk.errors import ConflictError, ValidationError
from cateringdesk.io_csv import (
    export_csv, export_snapshot, import_csv, import_snapshot,
)
from cateringdesk.services import CateringService
from cateringdesk.store import Store
from helpers import (
    confirmed_event, future, make_client, make_event, make_package,
    make_service, unique_phone,
)

PRODUCT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FinalGuestRepricingTests(unittest.TestCase):
    """Major 1: final-guest billing re-prices down to the guarantee."""

    def setUp(self):
        self.svc = make_service()

    def test_final_below_expected_reprices_down_exact(self):
        event = make_event(self.svc, expected=200, guaranteed=50)
        quote = self.svc.create_quote(event["id"], per_guest_cents=10000)
        self.assertEqual(quote["gross_cents"], 2_360_000)
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        self.svc.set_final_guests(event["id"], 60)
        balance = self.svc.event_balance(event["id"])
        # max(60, 50) = 60 guests x 10000 x 1.18.
        self.assertEqual(balance["amount_due_cents"], 708_000)
        self.assertEqual(balance["balance_cents"], 0)

    def test_final_below_guaranteed_bills_guaranteed_and_refund_due(self):
        event = make_event(self.svc, expected=200, guaranteed=50)
        quote = self.svc.create_quote(event["id"], per_guest_cents=10000)
        # Pay in full up front, then only 30 guests arrive.
        self.svc.accept_quote(quote["id"],
                              deposit_cents=quote["gross_cents"])
        self.svc.set_final_guests(event["id"], 30)
        balance = self.svc.event_balance(event["id"])
        self.assertEqual(balance["amount_due_cents"], 590_000)
        self.assertEqual(balance["refund_due_cents"], 2_360_000 - 590_000)
        self.svc.record_payment(event["id"], balance["refund_due_cents"],
                                kind="refund")
        self.assertEqual(
            self.svc.event_balance(event["id"])["balance_cents"], 0)

    def test_reports_use_effective_guests_and_gross(self):
        event = make_event(self.svc, expected=200, guaranteed=50)
        quote = self.svc.create_quote(event["id"], per_guest_cents=10000)
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        self.svc.set_final_guests(event["id"], 60)
        rows = reports.revenue_by_event_type(
            self.svc, include_confirmed=True)
        self.assertEqual(rows[0]["guests_billed"], 60)
        self.assertEqual(rows[0]["gross_cents"], 708_000)
        self.assertEqual(rows[0]["net_cents"], 600_000)


class OverpayTests(unittest.TestCase):
    """Major 2: accept_quote ceiling and no-quote payment block."""

    def setUp(self):
        self.svc = make_service()

    def test_accept_deposit_above_gross_blocked(self):
        event = make_event(self.svc)
        quote = self.svc.create_quote(event["id"], per_guest_cents=10000)
        with self.assertRaises(ConflictError):
            self.svc.accept_quote(
                quote["id"],
                deposit_cents=quote["gross_cents"] + 500_000)
        self.assertEqual(self.svc.get_event(event["id"])["status"],
                         "quoted")
        self.assertEqual(self.svc.list_payments(event["id"]), [])

    def test_payment_without_any_quote_blocked(self):
        event = make_event(self.svc)
        with self.assertRaises(ConflictError):
            self.svc.record_payment(event["id"], 10**11, kind="deposit")
        with self.assertRaises(ConflictError):
            self.svc.record_payment(event["id"], 100, kind="deposit")
        self.assertEqual(self.svc.list_payments(event["id"]), [])

    def test_payment_after_quote_rejected_blocked(self):
        event = make_event(self.svc)
        quote = self.svc.create_quote(event["id"], per_guest_cents=10000)
        self.svc.reject_quote(quote["id"])
        with self.assertRaises(ConflictError):
            self.svc.record_payment(event["id"], 100, kind="deposit")


class EquipmentDamageTests(unittest.TestCase):
    """Major 3: damage charge persists; damaged units unavailable."""

    def setUp(self):
        self.svc = make_service()
        self.event, _ = confirmed_event(self.svc, days=30)
        self.tables = self.svc.add_equipment(
            "Table", quantity_total=10, replacement_cost_cents=45000)

    def test_damaged_units_unavailable_until_repaired(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 10)
        damaged = self.svc.update_reservation(reservation["id"], "damaged")
        self.assertEqual(damaged["damage_charge_cents"], 450_000)
        availability = self.svc.equipment_availability(
            self.tables["id"], self.event["start_at"],
            self.event["end_at"])
        self.assertEqual(availability["available"], 0)
        self.assertEqual(availability["damaged_out_of_service"], 10)
        other, _ = confirmed_event(self.svc, days=30)
        with self.assertRaises(ConflictError):
            self.svc.reserve_equipment(other["id"], self.tables["id"], 1)
        # Returning the damaged units does not erase the charge or
        # put them back in service.
        self.svc.update_reservation(reservation["id"], "returned")
        balance = self.svc.event_balance(self.event["id"])
        self.assertEqual(balance["damage_charges_cents"], 450_000)
        availability = self.svc.equipment_availability(
            self.tables["id"], self.event["start_at"],
            self.event["end_at"])
        self.assertEqual(availability["available"], 0)
        # Explicit repair returns them to service; charge stays owed.
        self.svc.update_reservation(reservation["id"], "repaired")
        availability = self.svc.equipment_availability(
            self.tables["id"], self.event["start_at"],
            self.event["end_at"])
        self.assertEqual(availability["available"], 10)
        balance = self.svc.event_balance(self.event["id"])
        self.assertEqual(balance["damage_charges_cents"], 450_000)
        self.svc.reserve_equipment(other["id"], self.tables["id"], 10)

    def test_explicit_zero_charge_is_not_replaced_on_remark(self):
        reservation = self.svc.reserve_equipment(
            self.event["id"], self.tables["id"], 2)
        damaged = self.svc.update_reservation(
            reservation["id"], "damaged", damage_charge_cents=0)
        self.assertEqual(damaged["damage_charge_cents"], 0)
        remarked = self.svc.update_reservation(reservation["id"], "damaged")
        self.assertEqual(remarked["damage_charge_cents"], 0)
        self.assertEqual(
            self.svc.event_balance(self.event["id"])
            ["damage_charges_cents"], 0)


class MoveEventTests(unittest.TestCase):
    """Major 4: moving an event shifts and re-checks staff/equipment."""

    def setUp(self):
        self.svc = make_service()
        self.first, _ = confirmed_event(self.svc, days=30)
        self.second, _ = confirmed_event(self.svc, days=40)
        self.member = self.svc.add_staff(
            "Waiter", role="waiter", phone=unique_phone(),
            hourly_rate_cents=5000)
        self.tables = self.svc.add_equipment("Table", quantity_total=10)
        for event in (self.first, self.second):
            self.svc.assign_staff(event["id"], self.member["id"])
            self.svc.reserve_equipment(event["id"], self.tables["id"], 10)
        self.svc.generate_prep_plan(self.second["id"])

    def test_move_onto_conflicting_event_blocked_atomically(self):
        with self.assertRaises(ConflictError):
            self.svc.update_event(
                self.second["id"], start_at=future(30),
                end_at=future(30) + timedelta(hours=5))
        event = self.svc.get_event(self.second["id"])
        self.assertEqual(event["start_at"], self.second["start_at"])
        assignment = self.svc.list_assignments(
            event_id=self.second["id"])[0]
        self.assertEqual(assignment["start_at"], self.second["start_at"])
        reservation = self.svc.list_reservations(
            event_id=self.second["id"])[0]
        self.assertEqual(reservation["start_at"], self.second["start_at"])

    def test_move_shifts_assignment_reservation_and_prep(self):
        moved = self.svc.update_event(
            self.second["id"], start_at=future(41),
            end_at=future(41) + timedelta(hours=5))
        self.assertEqual(moved["start_at"],
                         future(41).strftime("%Y-%m-%dT%H:%M:%S"))
        assignment = self.svc.list_assignments(
            event_id=self.second["id"])[0]
        self.assertEqual(assignment["start_at"], moved["start_at"])
        reservation = self.svc.list_reservations(
            event_id=self.second["id"])[0]
        self.assertEqual(reservation["start_at"], moved["start_at"])
        tasks = self.svc.list_prep_tasks(self.second["id"])
        self.assertEqual(tasks[-1]["due_at"], moved["start_at"])


class GuaranteedCapacityTests(unittest.TestCase):
    """Major 5: guaranteed <= expected and capacity always."""

    def setUp(self):
        self.svc = make_service()

    def test_guaranteed_above_expected_with_final_blocked(self):
        venue = self.svc.add_venue("Hall", capacity=100)
        event = make_event(self.svc, venue=venue, expected=100,
                           guaranteed=80)
        with self.assertRaises(ValidationError):
            self.svc.update_event(event["id"], guaranteed_guests=500,
                                  final_guests=90)
        self.assertEqual(
            self.svc.get_event(event["id"])["guaranteed_guests"], 80)

    def test_capacity_checked_over_all_guest_counts(self):
        venue = self.svc.add_venue("Hall", capacity=100)
        event = make_event(self.svc, venue=venue, expected=90,
                           guaranteed=90)
        with self.assertRaises(ConflictError):
            self.svc.update_event(event["id"], final_guests=101)


class CancellationDamageTests(unittest.TestCase):
    """Major 6: cancellation fee on effective gross plus damage."""

    def setUp(self):
        self.svc = make_service()

    def test_cancel_fee_uses_effective_gross_plus_damage(self):
        event, quote = confirmed_event(
            self.svc, days=2, expected=100, guaranteed=80, price=10000)
        self.assertEqual(quote["gross_cents"], 1_180_000)
        self.svc.set_final_guests(event["id"], 60)  # bills 80
        tables = self.svc.add_equipment(
            "Table", quantity_total=20, replacement_cost_cents=45000)
        damaged = self.svc.reserve_equipment(event["id"], tables["id"], 2)
        self.svc.update_reservation(
            damaged["id"], "damaged", damage_charge_cents=50_000)
        checked = self.svc.reserve_equipment(event["id"], tables["id"], 3)
        self.svc.update_reservation(checked["id"], "checked_out")
        reserved = self.svc.reserve_equipment(event["id"], tables["id"], 1)
        result = self.svc.cancel_event(event["id"])
        # 75% of effective 944,000 = 708,000, plus 50,000 damage.
        self.assertEqual(result["effective_gross_cents"], 944_000)
        self.assertEqual(result["cancellation_fee_cents"], 708_000)
        self.assertEqual(result["damage_charges_cents"], 50_000)
        self.assertEqual(result["total_due_cents"], 758_000)
        self.assertEqual(result["balance_due_cents"],
                         758_000 - result["paid_cents"])
        self.assertEqual(result["reservations_still_checked_out"],
                         [checked["id"]])
        statuses = {r["id"]: r["status"]
                    for r in self.svc.list_reservations(
                        event_id=event["id"])}
        self.assertEqual(statuses[reserved["id"]], "cancelled")
        self.assertEqual(statuses[checked["id"]], "checked_out")
        self.assertEqual(statuses[damaged["id"]], "damaged")
        # Damage recorded after cancellation joins the amount due.
        self.svc.update_reservation(
            checked["id"], "damaged", damage_charge_cents=10_000)
        balance = self.svc.event_balance(event["id"])
        self.assertEqual(balance["amount_due_cents"], 768_000)

    def test_free_early_cancellation_still_owes_damage(self):
        event, _quote = confirmed_event(self.svc, days=60)
        tables = self.svc.add_equipment(
            "Table", quantity_total=5, replacement_cost_cents=10000)
        reservation = self.svc.reserve_equipment(
            event["id"], tables["id"], 1)
        self.svc.update_reservation(
            reservation["id"], "lost", damage_charge_cents=10_000)
        result = self.svc.cancel_event(event["id"])
        self.assertEqual(result["cancellation_fee_cents"], 0)
        self.assertEqual(result["total_due_cents"], 10_000)


class ImportInvariantTests(unittest.TestCase):
    """Major 7: snapshot/CSV import validates every invariant."""

    def setUp(self):
        self.svc = make_service()
        self.svc.seed_demo()
        self.snapshot = json.loads(export_snapshot(self.svc.store))

    def assert_snapshot_rejected(self, mutate):
        data = copy.deepcopy(self.snapshot)
        mutate(data["tables"])
        target = CateringService(Store(":memory:"))
        make_client(target, "Existing Client")
        before = target.store.counts()
        with self.assertRaises(ValidationError):
            import_snapshot(target.store, json.dumps(data))
        self.assertEqual(target.store.counts(), before)

    def test_deleted_extras_rows_rejected(self):
        self.assert_snapshot_rejected(
            lambda t: t.__setitem__("quote_extras", []))

    def test_expected_guests_zero_rejected(self):
        def mutate(t):
            t["events"][0]["expected_guests"] = 0
        self.assert_snapshot_rejected(mutate)

    def test_negative_final_guests_rejected(self):
        def mutate(t):
            t["events"][0]["final_guests"] = -50
        self.assert_snapshot_rejected(mutate)

    def test_guaranteed_above_expected_rejected(self):
        def mutate(t):
            t["events"][0]["guaranteed_guests"] = 500
            t["events"][0]["final_guests"] = 90
        self.assert_snapshot_rejected(mutate)

    def test_huge_refund_and_bad_date_rejected(self):
        def mutate(t):
            t["payments"][0]["kind"] = "refund"
            t["payments"][0]["amount_cents"] = -(10**15)
            t["payments"][0]["paid_on"] = "not-a-date"
        self.assert_snapshot_rejected(mutate)

    def test_payment_amount_above_max_cents_rejected(self):
        def mutate(t):
            t["payments"][0]["amount_cents"] = 10**12 + 1
        self.assert_snapshot_rejected(mutate)

    def test_bad_statuses_and_kinds_rejected(self):
        for table, column in (
                ("staff_assignments", "status"),
                ("equipment_reservations", "status"),
                ("prep_tasks", "status"),
                ("payments", "kind"),
                ("payments", "method"),
                ("events", "event_type")):
            with self.subTest(table=table, column=column):
                def mutate(t, table=table, column=column):
                    t[table][0][column] = "bogus"
                self.assert_snapshot_rejected(mutate)

    def test_bad_assignment_and_reservation_dates_rejected(self):
        def mutate_assignment(t):
            t["staff_assignments"][0]["start_at"] = "not-a-date"
        self.assert_snapshot_rejected(mutate_assignment)

        def mutate_reservation(t):
            row = t["equipment_reservations"][0]
            row["end_at"] = row["start_at"]
        self.assert_snapshot_rejected(mutate_reservation)

    def test_duplicate_accepted_quote_rejected(self):
        def mutate(t):
            accepted = [q for q in t["quotes"]
                        if q["status"] == "accepted"][0]
            duplicate = copy.deepcopy(accepted)
            duplicate["id"] = 999
            t["quotes"].append(duplicate)
        self.assert_snapshot_rejected(mutate)

    def test_staff_overlap_rejected(self):
        def mutate(t):
            duplicate = copy.deepcopy(t["staff_assignments"][0])
            duplicate["id"] = 999
            t["staff_assignments"].append(duplicate)
        self.assert_snapshot_rejected(mutate)

    def test_equipment_over_reserve_rejected(self):
        def mutate(t):
            t["equipment_reservations"][0]["qty"] = 10_000
        self.assert_snapshot_rejected(mutate)

    def test_overpay_rejected(self):
        def mutate(t):
            gross = [q["gross_cents"] for q in t["quotes"]
                     if q["status"] == "accepted"][0]
            t["payments"][0]["amount_cents"] = gross + 500_000
        self.assert_snapshot_rejected(mutate)

    def test_payment_without_quote_rejected(self):
        def mutate(t):
            t["payments"][0]["quote_id"] = None
        self.assert_snapshot_rejected(mutate)

    def test_csv_extras_sum_checked_unconditionally(self):
        target = CateringService(Store(":memory:"))
        for table in ("clients", "venues", "menu_items", "menu_packages",
                      "package_items", "ingredients", "recipe_lines",
                      "events", "quotes"):
            import_csv(target.store, table,
                       export_csv(self.svc.store, table))
        header_only = export_csv(
            self.svc.store, "quote_extras").splitlines()[0] + "\n"
        with self.assertRaises(ValidationError):
            import_csv(target.store, "quote_extras", header_only)
        self.assertEqual(target.store.counts()["quote_extras"], 0)


class MinorRegressionTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_csv_formula_round_trip_lossless(self):
        names = ["''=2+2", "'=2+2", "=2+2", "''hello", "'hello",
                 "+2+2"]
        for name in names:
            with self.subTest(name=name):
                svc = make_service()
                client = svc.add_client(name, phone=unique_phone())
                text = export_csv(svc.store, "clients")
                target = CateringService(Store(":memory:"))
                import_csv(target.store, "clients", text)
                self.assertEqual(
                    target.get_client(client["id"])["name"], name)

    def test_formula_protection_whitespace_and_quotes(self):
        from cateringdesk.io_csv import _protect, _unprotect
        for value in ("  =SUM(A1)", "''=2+2", "'=2+2", "=2+2",
                      "'''@cmd", "'hello", "plain", "+5", "-5.5"):
            with self.subTest(value=value):
                self.assertEqual(_unprotect(_protect(value)), value)

    def test_equipment_utilization_date_filter(self):
        event, _ = confirmed_event(self.svc, days=10)
        tables = self.svc.add_equipment("Table", quantity_total=10)
        self.svc.reserve_equipment(event["id"], tables["id"], 5)
        outside = reports.equipment_utilization(
            self.svc, date_from=future(40).date(),
            date_to=future(50).date())
        self.assertEqual(outside[0]["reservations"], 0)
        self.assertEqual(outside[0]["utilization_per_mille"], 0)
        inside = reports.equipment_utilization(
            self.svc, date_from=future(0).date(),
            date_to=future(30).date())
        self.assertEqual(inside[0]["reservations"], 1)
        self.assertGreater(inside[0]["utilization_per_mille"], 0)

    def test_update_client_cannot_clear_all_contacts(self):
        client = make_client(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_client(client["id"], phone="", email="")

    def test_client_search_escapes_like_wildcards(self):
        self.svc.add_client("100% Club", phone=unique_phone())
        self.svc.add_client("1000 Club", phone=unique_phone())
        self.svc.add_client("100_Club", phone=unique_phone())
        self.assertEqual(
            [c["name"] for c in self.svc.list_clients(search="100%")],
            ["100% Club"])
        self.assertEqual(
            [c["name"] for c in self.svc.list_clients(search="100_")],
            ["100_Club"])

    def test_add_prep_task_on_cancelled_event_blocked(self):
        event = make_event(self.svc)
        self.svc.cancel_event(event["id"])
        with self.assertRaises(ConflictError):
            self.svc.add_prep_task(event["id"], "Too late",
                                   offset_minutes=-60)

    def test_staff_shift_far_from_event_blocked_setup_allowed(self):
        event, _ = confirmed_event(self.svc, days=30)
        member = self.svc.add_staff(
            "Waiter", phone=unique_phone(), hourly_rate_cents=5000)
        # Setup shift starting two hours before doors is intentional.
        setup_start = future(30, hour=16)
        assignment = self.svc.assign_staff(
            event["id"], member["id"], start_at=setup_start,
            end_at=setup_start + timedelta(hours=2))
        self.assertEqual(assignment["status"], "assigned")
        far_start = future(60, hour=16)
        with self.assertRaises(ValidationError):
            self.svc.assign_staff(
                event["id"], member["id"], start_at=far_start,
                end_at=far_start + timedelta(hours=2))

    def test_arrears_bucket_91_plus_and_future_cancellation_label(self):
        client = make_client(self.svc)
        start = future(-100)
        event = self.svc.create_event(
            client["id"], start, start + timedelta(hours=5),
            expected_guests=100, guaranteed_guests=80)
        package = make_package(self.svc, price=10000)
        quote = self.svc.create_quote(event["id"],
                                      package_id=package["id"])
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        self.svc.start_production(event["id"])
        self.svc.complete_event(event["id"])
        aging = reports.arrears_aging(self.svc)
        self.assertIn("91+", aging["buckets_cents"])
        self.assertNotIn("90+", aging["buckets_cents"])
        self.assertGreater(aging["buckets_cents"]["91+"], 0)
        # Future cancellation: fee due now, age labelled honestly.
        future_event, _ = confirmed_event(self.svc, days=2)
        self.svc.cancel_event(future_event["id"])
        balances = reports.unpaid_balances(self.svc)
        cancelled = [b for b in balances
                     if b["event_id"] == future_event["id"]][0]
        self.assertLess(cancelled["days_since_event"], 0)
        self.assertIn("cancelled", cancelled["age_label"])

    def test_shopping_list_orders_for_guaranteed_when_final_lower(self):
        event = make_event(self.svc, days=10, expected=100,
                           guaranteed=80)
        package = make_package(self.svc, with_recipe=True)
        quote = self.svc.create_quote(event["id"],
                                      package_id=package["id"])
        self.svc.accept_quote(
            quote["id"], deposit_cents=quote["deposit_required_cents"])
        self.svc.set_final_guests(event["id"], 50)
        result = self.svc.shopping_list(
            future(0).date(), future(30).date())
        self.assertEqual(result["events_included"][0]["guests"], 80)
        self.assertEqual(result["items"][0]["qty"], "20")

    def test_readme_deposit_example_and_bat_files(self):
        with open(os.path.join(PRODUCT_DIR, "README.md"),
                  encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn("--deposit-cents 729240", readme)
        self.assertNotIn("1157580", readme)
        with open(os.path.join(PRODUCT_DIR, "install.bat"),
                  encoding="utf-8") as handle:
            install = handle.read()
        self.assertNotIn("pip install --upgrade", install)
        self.assertIn("(3, 11)", install)
        with open(os.path.join(PRODUCT_DIR, "run.bat"),
                  encoding="utf-8") as handle:
            run_bat = handle.read()
        self.assertIn('if not "%EXIT_CODE%"=="0"', run_bat)


class CliMinorTests(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.unlink(self.db_path)

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--db", self.db_path, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_item_ids_garbage_is_clean_error(self):
        code, _out, err = self.run_cli(
            "add-package", "--name", "Pkg", "--item-ids", "1,abc")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)

    def test_missing_import_file_is_clean_error(self):
        for argv in (("import-csv", "clients", "/nonexistent/x.csv"),
                     ("import-snapshot", "/nonexistent/x.json")):
            code, _out, err = self.run_cli(*argv)
            self.assertEqual(code, 1)
            self.assertIn("Error:", err)
            self.assertNotIn("Traceback", err)

    def test_extra_json_supported_and_validated(self):
        self.run_cli("add-client", "--name", "CLI Client",
                     "--phone", "050-1111111")
        start = (future(20)).date().isoformat()
        self.run_cli("add-event", "--client-id", "1",
                     "--start", f"{start} 18:00",
                     "--end", f"{start} 23:00",
                     "--expected-guests", "100",
                     "--guaranteed-guests", "80")
        code, out, _err = self.run_cli(
            "create-quote", "1", "--per-guest-cents", "10000",
            "--extra-json",
            '{"kind": "bar", "description": "Wine: red", "qty": 10,'
            ' "unit_price_cents": 8000}')
        self.assertEqual(code, 0)
        self.assertIn("Wine: red", out)
        code, _out, err = self.run_cli(
            "create-quote", "1", "--per-guest-cents", "10000",
            "--extra-json", "not json")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
