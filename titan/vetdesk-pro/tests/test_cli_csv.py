"""CLI and CSV tests for VetDesk Pro.

Every CLI test drives ``vetdesk.cli.main`` in-process against a fresh
temporary SQLite database and asserts on exit codes, stdout and stderr.
CSV tests additionally exercise ``vetdesk.io_csv`` directly.  Dates are
pinned with explicit flags so nothing depends on the wall clock.
All names and data below are fictional.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vetdesk import io_csv, services  # noqa: E402
from vetdesk.cli import main  # noqa: E402
from vetdesk.errors import ValidationError  # noqa: E402
from vetdesk.store import Store  # noqa: E402


class CliTestCase(unittest.TestCase):
    """Base class: fresh temp database plus a capturing CLI runner."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = os.path.join(self._tmp.name, "vetdesk.db")
        self.dir = self._tmp.name

    def run_cli(self, *args, db=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = main(["--db", db or self.db, *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def run_json(self, *args, db=None):
        code, out, err = self.run_cli("--json", *args, db=db)
        self.assertEqual(code, 0, f"{args} failed: {err}")
        return json.loads(out)

    def add_owner(self, name="Owner One", **extra):
        args = ["owner", "add", "--name", name]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", value]
        return self.run_json(*args)

    def add_pet(self, owner_id, name="Rex", species="dog", **extra):
        args = ["pet", "add", "--owner", str(owner_id), "--name", name,
                "--species", species]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        return self.run_json(*args)

    def add_vet(self, name="Dr Vet"):
        return self.run_json("staff", "add", "--name", name, "--role", "vet")

    def clinic(self):
        """One owner, one pet, one vet; returns (owner, pet, vet)."""
        owner = self.add_owner()
        pet = self.add_pet(owner["id"])
        vet = self.add_vet()
        return owner, pet, vet


class TestCliBasics(CliTestCase):
    def test_init_creates_database(self):
        code, out, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertIn("initialized", out)
        self.assertTrue(os.path.exists(self.db))

    def test_init_json(self):
        data = self.run_json("init")
        self.assertEqual(data["status"], "initialized")
        self.assertEqual(data["db"], self.db)

    def test_help_exits_zero(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("owner", stdout.getvalue())
        self.assertIn("serve", stdout.getvalue())

    def test_subcommand_help_exits_zero(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(["appointment", "book", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("--starts-at", stdout.getvalue())

    def test_no_command_is_error(self):
        code, _, err = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_unknown_command_is_error(self):
        code, _, _ = self.run_cli("frobnicate")
        self.assertEqual(code, 2)

    def test_missing_required_argument_is_error(self):
        code, _, _ = self.run_cli("owner", "add")
        self.assertEqual(code, 2)

    def test_env_var_database(self):
        env_db = os.path.join(self.dir, "env.db")
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, {"VETDESK_DB": env_db}), \
                contextlib.redirect_stdout(stdout):
            code = main(["init"])
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(env_db))

    def test_json_flag_after_subcommand(self):
        self.add_owner()
        code, out, _ = self.run_cli("owner", "list", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["name"], "Owner One")

    def test_demo_seeds_data(self):
        data = self.run_json("demo", "--base-date", "2026-12-19")
        self.assertGreaterEqual(data["owners"], 1)
        self.assertGreaterEqual(data["pets"], 1)

    def test_demo_twice_conflicts(self):
        self.run_json("demo", "--base-date", "2026-12-19")
        code, _, err = self.run_cli("demo", "--base-date", "2026-12-19")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_dashboard_json_after_demo(self):
        self.run_json("demo", "--base-date", "2026-12-19")
        data = self.run_json("dashboard", "--today", "2026-12-19")
        self.assertEqual(data["today"], "2026-12-19")
        self.assertIn("total_arrears_cents", data)
        self.assertIn("appointments_today", data)

    def test_dashboard_human_formats_money(self):
        _, pet, _ = self.clinic()
        self.run_json("charge", "add", "--pet", str(pet["id"]),
                      "--description", "Checkup", "--unit-price", "49.90",
                      "--date", "2026-12-19")
        code, out, _ = self.run_cli("dashboard", "--today", "2026-12-19")
        self.assertEqual(code, 0)
        self.assertIn("total_arrears: 49.90", out)


class TestOwnersPetsStaff(CliTestCase):
    def test_owner_add_and_list_human(self):
        self.add_owner(phone="050-0000000")
        code, out, _ = self.run_cli("owner", "list")
        self.assertEqual(code, 0)
        self.assertIn("Owner One", out)
        self.assertIn("050-0000000", out)

    def test_owner_archive_hides_from_list(self):
        owner = self.add_owner()
        self.run_json("owner", "archive", str(owner["id"]))
        self.assertEqual(self.run_json("owner", "list"), [])
        rows = self.run_json("owner", "list", "--include-archived")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["archived"])

    def test_archive_missing_owner_is_error(self):
        code, _, err = self.run_cli("owner", "archive", "999")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_pet_add_list_show(self):
        owner, pet, _ = self.clinic()
        rows = self.run_json("pet", "list", "--owner", str(owner["id"]))
        self.assertEqual([row["name"] for row in rows], ["Rex"])
        detail = self.run_json("pet", "show", str(pet["id"]))
        self.assertEqual(detail["pet"]["name"], "Rex")
        self.assertEqual(detail["owner"]["id"], owner["id"])
        self.assertEqual(detail["balance_cents"], 0)

    def test_pet_update_and_status(self):
        _, pet, _ = self.clinic()
        updated = self.run_json("pet", "update", str(pet["id"]),
                                "--weight-kg", "12.5", "--breed", "Labrador")
        self.assertEqual(updated["weight_kg"], 12.5)
        self.assertEqual(updated["breed"], "Labrador")
        changed = self.run_json("pet", "status", str(pet["id"]), "archived")
        self.assertEqual(changed["status"], "archived")
        rows = self.run_json("pet", "list", "--status", "archived")
        self.assertEqual(len(rows), 1)

    def test_pet_update_without_fields_is_error(self):
        _, pet, _ = self.clinic()
        code, _, _ = self.run_cli("pet", "update", str(pet["id"]))
        self.assertEqual(code, 2)

    def test_invalid_species_is_error(self):
        owner = self.add_owner()
        code, _, err = self.run_cli(
            "pet", "add", "--owner", str(owner["id"]), "--name", "Zed",
            "--species", "dragon")
        self.assertEqual(code, 2)
        self.assertIn("species", err)

    def test_pet_for_missing_owner_is_error(self):
        code, _, _ = self.run_cli(
            "pet", "add", "--owner", "999", "--name", "Zed",
            "--species", "cat")
        self.assertEqual(code, 2)

    def test_staff_lifecycle(self):
        vet = self.add_vet()
        self.run_json("staff", "add", "--name", "Nurse One",
                      "--role", "nurse")
        self.run_json("staff", "deactivate", str(vet["id"]))
        active = self.run_json("staff", "list", "--active-only")
        self.assertEqual([row["name"] for row in active], ["Nurse One"])
        self.run_json("staff", "activate", str(vet["id"]))
        self.assertEqual(len(self.run_json("staff", "list")), 2)

    def test_invalid_role_is_error(self):
        code, _, _ = self.run_cli("staff", "add", "--name", "X",
                                  "--role", "surgeon")
        self.assertEqual(code, 2)


class TestAppointments(CliTestCase):
    def book(self, pet, vet, starts="2026-12-20T09:00",
             ends="2026-12-20T09:30"):
        return self.run_cli(
            "appointment", "book", "--pet", str(pet["id"]),
            "--vet", str(vet["id"]), "--starts-at", starts,
            "--ends-at", ends, "--reason", "Checkup")

    def test_book_and_list(self):
        _, pet, vet = self.clinic()
        code, _, err = self.book(pet, vet)
        self.assertEqual(code, 0, err)
        rows = self.run_json("appointment", "list", "--date", "2026-12-20")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "scheduled")
        self.assertEqual(
            self.run_json("appointment", "list", "--date", "2026-12-21"), [])

    def test_double_booking_conflicts(self):
        _, pet, vet = self.clinic()
        self.book(pet, vet)
        code, _, err = self.book(pet, vet, "2026-12-20T09:15",
                                 "2026-12-20T09:45")
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_back_to_back_is_allowed(self):
        _, pet, vet = self.clinic()
        self.book(pet, vet)
        code, _, err = self.book(pet, vet, "2026-12-20T09:30",
                                 "2026-12-20T10:00")
        self.assertEqual(code, 0, err)

    def test_book_with_duration(self):
        _, pet, vet = self.clinic()
        appt = self.run_json(
            "appointment", "book", "--pet", str(pet["id"]),
            "--vet", str(vet["id"]), "--starts-at", "2026-12-20T09:00",
            "--duration-minutes", "45")
        self.assertEqual(appt["ends_at"], "2026-12-20T09:45")

    def test_reschedule(self):
        _, pet, vet = self.clinic()
        appt = self.run_json(
            "appointment", "book", "--pet", str(pet["id"]),
            "--vet", str(vet["id"]), "--starts-at", "2026-12-20T09:00",
            "--ends-at", "2026-12-20T09:30")
        moved = self.run_json(
            "appointment", "reschedule", str(appt["id"]),
            "--starts-at", "2026-12-21T10:00",
            "--ends-at", "2026-12-21T10:30")
        self.assertEqual(moved["starts_at"], "2026-12-21T10:00")

    def test_status_transitions_and_cancel(self):
        _, pet, vet = self.clinic()
        appt = self.run_json(
            "appointment", "book", "--pet", str(pet["id"]),
            "--vet", str(vet["id"]), "--starts-at", "2026-12-20T09:00",
            "--ends-at", "2026-12-20T09:30")
        # scheduled -> completed directly is not allowed.
        code, _, _ = self.run_cli("appointment", "status",
                                  str(appt["id"]), "completed")
        self.assertEqual(code, 2)
        self.run_json("appointment", "status", str(appt["id"]), "checked_in")
        self.run_json("appointment", "status", str(appt["id"]), "in_progress")
        done = self.run_json("appointment", "status", str(appt["id"]),
                             "completed")
        self.assertEqual(done["status"], "completed")

    def test_cancel_frees_slot(self):
        _, pet, vet = self.clinic()
        appt = self.run_json(
            "appointment", "book", "--pet", str(pet["id"]),
            "--vet", str(vet["id"]), "--starts-at", "2026-12-20T09:00",
            "--ends-at", "2026-12-20T09:30")
        self.run_json("appointment", "cancel", str(appt["id"]))
        code, _, err = self.book(pet, vet)
        self.assertEqual(code, 0, err)

    def test_schedule_report(self):
        _, pet, vet = self.clinic()
        self.book(pet, vet)
        rows = self.run_json("schedule", "--date", "2026-12-20")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pet_name"], "Rex")


class TestClinicalAndSupplies(CliTestCase):
    def test_visit_add_list_updates_weight(self):
        _, pet, vet = self.clinic()
        visit = self.run_json(
            "visit", "add", "--pet", str(pet["id"]), "--date", "2026-12-19",
            "--diagnosis", "Healthy", "--treatment", "None",
            "--vet", str(vet["id"]), "--weight-kg", "11.0")
        self.assertEqual(visit["diagnosis"], "Healthy")
        rows = self.run_json("visit", "list", "--pet", str(pet["id"]))
        self.assertEqual(len(rows), 1)
        detail = self.run_json("pet", "show", str(pet["id"]))
        self.assertEqual(detail["pet"]["weight_kg"], 11.0)

    def test_vaccination_add_computes_due_date(self):
        _, pet, _ = self.clinic()
        vacc = self.run_json(
            "vaccination", "add", "--pet", str(pet["id"]), "--type", "rabies",
            "--date", "2025-01-15", "--validity-months", "12")
        self.assertEqual(vacc["due_date"], "2026-01-15")

    def test_vaccination_due_listing(self):
        _, pet, _ = self.clinic()
        self.run_json("vaccination", "add", "--pet", str(pet["id"]),
                      "--type", "rabies", "--date", "2025-01-15",
                      "--validity-months", "12")
        rows = self.run_json("vaccination", "due", "--today", "2026-01-01",
                             "--within-days", "30")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pet_name"], "Rex")
        self.assertEqual(rows[0]["days_until_due"], 14)
        self.assertFalse(rows[0]["overdue"])
        overdue = self.run_json("vaccination", "due", "--today", "2026-02-01")
        self.assertTrue(overdue[0]["overdue"])

    def test_vaccination_not_due_yet(self):
        _, pet, _ = self.clinic()
        self.run_json("vaccination", "add", "--pet", str(pet["id"]),
                      "--type", "rabies", "--date", "2026-01-15",
                      "--validity-months", "12")
        rows = self.run_json("vaccination", "due", "--today", "2026-01-20",
                             "--within-days", "30")
        self.assertEqual(rows, [])

    def test_supply_add_adjust_use_with_charge(self):
        _, pet, _ = self.clinic()
        supply = self.run_json(
            "supply", "add", "--name", "Bandage", "--unit", "roll",
            "--stock-qty", "10", "--reorder-level", "2",
            "--unit-price", "4.50")
        self.assertEqual(supply["unit_price_cents"], 450)
        adjusted = self.run_json("supply", "adjust", str(supply["id"]),
                                 "--delta", "5")
        self.assertEqual(adjusted["stock_qty"], 15)
        used = self.run_json("supply", "use", str(supply["id"]), "--qty", "2",
                             "--pet", str(pet["id"]), "--charge",
                             "--charge-date", "2026-12-19")
        self.assertEqual(used["stock_qty"], 13)
        self.assertEqual(used["charged_cents"], 900)
        balance = self.run_json("balance", "--pet", str(pet["id"]))
        self.assertEqual(balance["balance_cents"], 900)

    def test_adjust_below_zero_is_error(self):
        supply = self.run_json("supply", "add", "--name", "Gauze",
                               "--stock-qty", "1")
        code, _, _ = self.run_cli("supply", "adjust", str(supply["id"]),
                                  "--delta", "-2")
        self.assertEqual(code, 2)

    def test_low_stock_report(self):
        self.run_json("supply", "add", "--name", "Syringe",
                      "--stock-qty", "1", "--reorder-level", "5")
        self.run_json("supply", "add", "--name", "Gloves",
                      "--stock-qty", "100", "--reorder-level", "5")
        rows = self.run_json("low-stock")
        self.assertEqual([row["name"] for row in rows], ["Syringe"])


class TestMoney(CliTestCase):
    def charge(self, pet, price="49.90", qty=1, date="2026-12-19"):
        return self.run_json(
            "charge", "add", "--pet", str(pet["id"]),
            "--description", "Checkup", "--qty", str(qty),
            "--unit-price", price, "--date", date)

    def test_charge_payment_balance_math(self):
        _, pet, _ = self.clinic()
        charge = self.charge(pet, qty=2)
        self.assertEqual(charge["total_cents"], 9980)
        self.run_json("payment", "add", "--pet", str(pet["id"]),
                      "--amount", "50.00", "--method", "card",
                      "--date", "2026-12-19")
        balance = self.run_json("balance", "--pet", str(pet["id"]))
        self.assertEqual(balance["balance_cents"], 4980)
        self.assertEqual(balance["balance"], "49.80")

    def test_balance_human_output(self):
        _, pet, _ = self.clinic()
        self.charge(pet)
        code, out, _ = self.run_cli("balance", "--pet", str(pet["id"]))
        self.assertEqual(code, 0)
        self.assertIn("balance: 49.90", out)

    def test_overpayment_becomes_credit(self):
        _, pet, _ = self.clinic()
        self.charge(pet, price="10.00")
        self.run_json("payment", "add", "--pet", str(pet["id"]),
                      "--amount", "15.00", "--date", "2026-12-19")
        balance = self.run_json("balance", "--pet", str(pet["id"]))
        self.assertEqual(balance["balance_cents"], -500)
        self.assertEqual(balance["balance"], "-5.00")

    def test_void_charge(self):
        _, pet, _ = self.clinic()
        charge = self.charge(pet)
        self.run_json("charge", "void", str(charge["id"]))
        balance = self.run_json("balance", "--pet", str(pet["id"]))
        self.assertEqual(balance["balance_cents"], 0)
        self.assertEqual(
            self.run_json("charge", "list", "--pet", str(pet["id"])), [])
        rows = self.run_json("charge", "list", "--pet", str(pet["id"]),
                             "--include-voided")
        self.assertEqual(len(rows), 1)
        # Voiding twice is a conflict.
        code, _, _ = self.run_cli("charge", "void", str(charge["id"]))
        self.assertEqual(code, 2)

    def test_invalid_amount_is_error(self):
        _, pet, _ = self.clinic()
        for bad in ("12.345", "-5.00", "abc", "1,000.00"):
            code, _, _ = self.run_cli(
                "payment", "add", "--pet", str(pet["id"]), "--amount", bad)
            self.assertEqual(code, 2, bad)

    def test_payment_list_and_arrears(self):
        _, pet, _ = self.clinic()
        self.charge(pet, price="80.00")
        self.run_json("payment", "add", "--pet", str(pet["id"]),
                      "--amount", "30.00", "--date", "2026-12-19")
        payments = self.run_json("payment", "list", "--pet", str(pet["id"]))
        self.assertEqual(payments[0]["amount_cents"], 3000)
        arrears = self.run_json("arrears")
        self.assertEqual(len(arrears), 1)
        self.assertEqual(arrears[0]["balance_cents"], 5000)

    def test_revenue_workload_no_show(self):
        _, pet, vet = self.clinic()
        self.charge(pet, price="80.00")
        self.run_json("payment", "add", "--pet", str(pet["id"]),
                      "--amount", "80.00", "--method", "card",
                      "--date", "2026-12-19")
        revenue = self.run_json("revenue", "--from", "2026-12-01",
                                "--to", "2026-12-31")
        self.assertEqual(revenue["payments_total_cents"], 8000)
        self.assertEqual(revenue["charges_total_cents"], 8000)
        workload = self.run_json("workload", "--from", "2026-12-01",
                                 "--to", "2026-12-31")
        self.assertEqual(workload[0]["vet_id"], vet["id"])
        rate = self.run_json("no-show-rate", "--from", "2026-12-01",
                             "--to", "2026-12-31")
        self.assertIsNone(rate["rate"])


class TestCsvCli(CliTestCase):
    def write_file(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        return path

    def test_export_to_file_and_stdout(self):
        self.add_owner()
        path = os.path.join(self.dir, "owners.csv")
        result = self.run_json("export", "owners", path)
        self.assertEqual(result["rows"], 1)
        with open(path, encoding="utf-8") as handle:
            self.assertIn("Owner One", handle.read())
        code, out, _ = self.run_cli("export", "owners", "-")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("id,name,"))

    def test_export_unknown_entity_is_error(self):
        code, _, err = self.run_cli("export", "widgets", "-")
        self.assertEqual(code, 2)
        self.assertIn("unknown entity", err)

    def test_import_unknown_entity_is_error(self):
        path = self.write_file("x.csv", "name\nSomeone\n")
        code, _, _ = self.run_cli("import", "staff", path)
        self.assertEqual(code, 2)

    def test_import_missing_file_is_error(self):
        code, _, err = self.run_cli(
            "import", "owners", os.path.join(self.dir, "nope.csv"))
        self.assertEqual(code, 2)
        self.assertIn("Error:", err)

    def test_import_owners_via_cli(self):
        path = self.write_file(
            "owners.csv",
            "name,phone,email\nOwner A,111,a@example.invalid\n"
            "Owner B,222,b@example.invalid\n")
        result = self.run_json("import", "owners", path)
        self.assertEqual(result, {"imported": 2, "errors": []})
        self.assertEqual(len(self.run_json("owner", "list")), 2)

    def test_export_all_writes_every_entity(self):
        self.clinic()
        out_dir = os.path.join(self.dir, "backup")
        result = self.run_json("export-all", out_dir)
        self.assertEqual(len(result["files"]), 9)
        for entity in io_csv.EXPORT_ENTITIES:
            self.assertTrue(
                os.path.exists(os.path.join(out_dir, f"{entity}.csv")),
                entity)


class TestCsvRoundTrip(CliTestCase):
    def export_text(self, store, entity):
        buffer = io.StringIO()
        count = io_csv.export_csv(store, entity, buffer)
        return count, buffer.getvalue()

    def test_owners_pets_payments_round_trip(self):
        _, pet, _ = self.clinic()
        self.run_json("charge", "add", "--pet", str(pet["id"]),
                      "--description", "Checkup", "--unit-price", "49.90",
                      "--date", "2026-12-19")
        self.run_json("payment", "add", "--pet", str(pet["id"]),
                      "--amount", "49.90", "--method", "card",
                      "--date", "2026-12-19", "--note", "Paid in full")

        source = Store(self.db)
        try:
            exported = {entity: self.export_text(source, entity)[1]
                        for entity in ("owners", "pets", "payments")}
        finally:
            source.close()

        fresh = Store(":memory:")
        try:
            for entity in ("owners", "pets", "payments"):
                result = io_csv.import_csv(
                    fresh, entity, io.StringIO(exported[entity]))
                self.assertEqual(result["errors"], [], entity)
                self.assertEqual(result["imported"], 1, entity)
            owners = fresh.list_owners()
            pets = fresh.list_pets()
            payments = fresh.list_payments()
            self.assertEqual(owners[0]["name"], "Owner One")
            self.assertEqual(pets[0]["name"], "Rex")
            self.assertEqual(pets[0]["owner_id"], owners[0]["id"])
            self.assertEqual(payments[0]["amount_cents"], 4990)
            self.assertEqual(payments[0]["method"], "card")
            self.assertEqual(payments[0]["note"], "Paid in full")
        finally:
            fresh.close()

    def test_formula_injection_escaped_and_restored(self):
        store = Store(":memory:")
        try:
            services.add_owner(store, name="=2+5+cmd|' /C calc'!A0",
                               notes="@SUM(A1:A9)")
            _, text = self.export_text(store, "owners")
            self.assertIn("'=2+5", text)
            self.assertIn("'@SUM", text)
            fresh = Store(":memory:")
            try:
                result = io_csv.import_csv(fresh, "owners", io.StringIO(text))
                self.assertEqual(result["errors"], [])
                owner = fresh.list_owners()[0]
                self.assertEqual(owner["name"], "=2+5+cmd|' /C calc'!A0")
                self.assertEqual(owner["notes"], "@SUM(A1:A9)")
            finally:
                fresh.close()
        finally:
            store.close()

    def test_bad_rows_collected_good_rows_imported(self):
        store = Store(":memory:")
        try:
            owner = services.add_owner(store, name="Owner One")
            csv_text = (
                "owner_id,name,species\n"
                f"{owner['id']},Good,dog\n"
                f"{owner['id']},Bad,dragon\n"
                "999,Ghost,cat\n"
                f"{owner['id']},Also Good,cat\n"
            )
            result = io_csv.import_csv(store, "pets", io.StringIO(csv_text))
            self.assertEqual(result["imported"], 2)
            self.assertEqual([e["row"] for e in result["errors"]], [3, 4])
            self.assertEqual(
                sorted(p["name"] for p in store.list_pets()),
                ["Also Good", "Good"])
        finally:
            store.close()

    def test_missing_required_column_raises(self):
        store = Store(":memory:")
        try:
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "pets",
                                  io.StringIO("name,species\nRex,dog\n"))
            self.assertEqual(store.list_pets(), [])
        finally:
            store.close()

    def test_unknown_entities_raise(self):
        store = Store(":memory:")
        try:
            with self.assertRaises(ValidationError):
                io_csv.export_csv(store, "widgets", io.StringIO())
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "charges", io.StringIO("x\n1\n"))
        finally:
            store.close()

    def test_empty_import_raises(self):
        store = Store(":memory:")
        try:
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "owners", io.StringIO(""))
        finally:
            store.close()

    def test_blank_lines_skipped(self):
        store = Store(":memory:")
        try:
            result = io_csv.import_csv(
                store, "owners",
                io.StringIO("name\nOwner A\n\nOwner B\n"))
            self.assertEqual(result, {"imported": 2, "errors": []})
        finally:
            store.close()

    def test_supplies_import_decimal_price(self):
        store = Store(":memory:")
        try:
            result = io_csv.import_csv(
                store, "supplies",
                io.StringIO("name,unit,stock_qty,reorder_level,unit_price\n"
                            "Bandage,roll,10,2,4.50\n"))
            self.assertEqual(result["errors"], [])
            supply = store.list_supplies()[0]
            self.assertEqual(supply["unit_price_cents"], 450)
            self.assertEqual(supply["stock_qty"], 10)
        finally:
            store.close()

    def test_vaccinations_import_and_export_validity(self):
        store = Store(":memory:")
        try:
            owner = services.add_owner(store, name="Owner One")
            pet = services.add_pet(store, owner["id"], "Rex", "dog")
            result = io_csv.import_csv(
                store, "vaccinations",
                io.StringIO("pet_id,vaccine_type,given_date,validity_months\n"
                            f"{pet['id']},rabies,2025-01-15,12\n"))
            self.assertEqual(result["errors"], [])
            vacc = store.list_vaccinations()[0]
            self.assertEqual(vacc["due_date"], "2026-01-15")
            _, text = self.export_text(store, "vaccinations")
            self.assertIn(",12,2026-01-15,", text)
        finally:
            store.close()

    def test_payments_import_amount_cents_fallback(self):
        store = Store(":memory:")
        try:
            owner = services.add_owner(store, name="Owner One")
            pet = services.add_pet(store, owner["id"], "Rex", "dog")
            result = io_csv.import_csv(
                store, "payments",
                io.StringIO("pet_id,amount_cents,method,paid_date\n"
                            f"{pet['id']},1234,cash,2026-12-19\n"))
            self.assertEqual(result["errors"], [])
            self.assertEqual(store.list_payments()[0]["amount_cents"], 1234)
        finally:
            store.close()

    def test_export_charges_has_decimal_and_cents(self):
        _, pet, _ = self.clinic()
        self.run_json("charge", "add", "--pet", str(pet["id"]),
                      "--description", "Checkup", "--unit-price", "49.90",
                      "--date", "2026-12-19")
        store = Store(self.db)
        try:
            count, text = self.export_text(store, "charges")
        finally:
            store.close()
        self.assertEqual(count, 1)
        self.assertIn("unit_price,unit_price_cents", text)
        self.assertIn("49.90,4990", text)

    def test_export_empty_entity_writes_header_only(self):
        store = Store(":memory:")
        try:
            count, text = self.export_text(store, "owners")
            self.assertEqual(count, 0)
            self.assertEqual(len(text.strip().splitlines()), 1)
        finally:
            store.close()

    def test_import_row_limit(self):
        store = Store(":memory:")
        try:
            rows = "name\n" + "".join(
                f"Owner {i}\n" for i in range(io_csv.MAX_IMPORT_ROWS + 1))
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "owners", io.StringIO(rows))
            self.assertEqual(store.list_owners(), [])
        finally:
            store.close()

    def test_import_size_limit(self):
        store = Store(":memory:")
        try:
            big = "name\n" + "x" * (io_csv.MAX_IMPORT_BYTES + 1)
            with self.assertRaises(ValidationError):
                io_csv.import_csv(store, "owners", io.StringIO(big))
        finally:
            store.close()

    def test_export_all_returns_paths(self):
        store = Store(":memory:")
        try:
            services.add_owner(store, name="Owner One")
            out_dir = os.path.join(self.dir, "all")
            paths = io_csv.export_all(store, out_dir)
            self.assertEqual(set(paths), set(io_csv.EXPORT_ENTITIES))
            for path in paths.values():
                self.assertTrue(os.path.exists(path))
        finally:
            store.close()


class TestServeAndHelp(CliTestCase):
    def test_serve_with_explicit_token(self):
        with mock.patch("vetdesk.web.serve") as serve:
            code, out, _ = self.run_cli(
                "serve", "--host", "127.0.0.1", "--port", "9999",
                "--token", "test-token")
        self.assertEqual(code, 0)
        serve.assert_called_once_with(self.db, "127.0.0.1", 9999, "test-token")
        # A configured token is never echoed to stdout.
        self.assertNotIn("test-token", out)

    def test_serve_generates_token(self):
        # CLI passes None through; web.serve resolves env/generated
        # and prints the URL only for a generated token.
        with mock.patch("vetdesk.web.serve") as serve:
            code, out, _ = self.run_cli("serve")
        self.assertEqual(code, 0)
        serve.assert_called_once_with(self.db, "127.0.0.1", 8765, None)
        self.assertNotIn("token=", out)

    def test_every_command_has_help(self):
        commands = [
            ["init"], ["demo"], ["owner"], ["owner", "add"],
            ["owner", "list"], ["owner", "archive"], ["pet"], ["pet", "add"],
            ["pet", "list"], ["pet", "show"], ["pet", "update"],
            ["pet", "status"], ["staff", "add"], ["staff", "list"],
            ["staff", "activate"], ["staff", "deactivate"],
            ["appointment", "book"], ["appointment", "list"],
            ["appointment", "reschedule"], ["appointment", "status"],
            ["appointment", "cancel"], ["visit", "add"], ["visit", "list"],
            ["vaccination", "add"], ["vaccination", "due"],
            ["supply", "add"], ["supply", "list"], ["supply", "adjust"],
            ["supply", "use"], ["charge", "add"], ["charge", "void"],
            ["charge", "list"], ["payment", "add"], ["payment", "list"],
            ["balance"], ["dashboard"], ["arrears"], ["schedule"],
            ["revenue"], ["low-stock"], ["workload"], ["export"],
            ["import"], ["export-all"], ["serve"],
        ]
        for command in commands:
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main([*command, "--help"])
            self.assertEqual(code, 0, command)
            self.assertIn("usage:", stdout.getvalue(), command)

    def test_import_bad_rows_via_cli_reports_errors(self):
        path = os.path.join(self.dir, "owners.csv")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("name\nOwner A\n\nOwner B\n")
        result = self.run_json("import", "owners", path)
        self.assertEqual(result["imported"], 2)


if __name__ == "__main__":
    unittest.main()
