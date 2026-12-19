"""Tests for vetdesk.domain and vetdesk.store (unittest style, pytest-safe)."""

import math
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "src")
)

from vetdesk import __version__  # noqa: E402
from vetdesk import domain  # noqa: E402
from vetdesk.domain import (  # noqa: E402
    add_months,
    age_years,
    can_transition,
    csv_safe_cell,
    format_cents,
    overlaps,
    parse_money_to_cents,
    validate_cents,
    validate_choice,
    validate_date,
    validate_datetime,
    validate_positive_int,
    validate_text,
    validate_weight_kg,
)
from vetdesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    ValidationError,
    VetDeskError,
)
from vetdesk.store import Store  # noqa: E402


class TestConstantsAndErrors(unittest.TestCase):
    def test_version(self):
        self.assertEqual(__version__, "1.0.0")

    def test_error_hierarchy(self):
        for cls in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(cls, VetDeskError))
            self.assertTrue(issubclass(cls, Exception))

    def test_species_and_sexes(self):
        self.assertEqual(
            domain.SPECIES,
            ("dog", "cat", "bird", "rabbit", "reptile", "other"),
        )
        self.assertEqual(domain.SEXES, ("male", "female", "unknown"))

    def test_roles_and_payment_methods(self):
        self.assertEqual(domain.ROLES, ("vet", "nurse", "receptionist"))
        self.assertEqual(
            domain.PAYMENT_METHODS, ("cash", "card", "transfer", "other")
        )

    def test_vaccine_defaults_cover_all_types(self):
        self.assertEqual(
            set(domain.DEFAULT_VACCINE_VALIDITY_MONTHS),
            set(domain.VACCINE_TYPES),
        )
        self.assertEqual(domain.DEFAULT_VACCINE_VALIDITY_MONTHS["rabies"], 36)
        self.assertEqual(
            domain.DEFAULT_VACCINE_VALIDITY_MONTHS["bordetella"], 6
        )

    def test_bounds(self):
        self.assertEqual(domain.MAX_CENTS, 10**12)
        self.assertEqual(domain.MAX_TEXT, 500)
        self.assertEqual(domain.MAX_NOTES, 5000)

    def test_active_statuses_subset(self):
        for status in domain.ACTIVE_APPOINTMENT_STATUSES:
            self.assertIn(status, domain.APPOINTMENT_STATUSES)


class TestValidateText(unittest.TestCase):
    def test_strips_whitespace(self):
        self.assertEqual(validate_text("  Rex  ", "name"), "Rex")

    def test_required_empty_rejected(self):
        for bad in ("", "   ", None):
            with self.assertRaises(ValidationError):
                validate_text(bad, "name")

    def test_optional_empty_returns_empty(self):
        self.assertEqual(validate_text("", "notes", required=False), "")
        self.assertEqual(validate_text(None, "notes", required=False), "")
        self.assertEqual(validate_text("  ", "notes", required=False), "")

    def test_non_string_rejected(self):
        for bad in (42, 4.2, True, ["x"], {"x": 1}):
            with self.assertRaises(ValidationError):
                validate_text(bad, "name")

    def test_max_len_enforced(self):
        self.assertEqual(validate_text("x" * 5, "name", max_len=5), "xxxxx")
        with self.assertRaises(ValidationError):
            validate_text("x" * 6, "name", max_len=5)

    def test_default_max_len(self):
        with self.assertRaises(ValidationError):
            validate_text("x" * (domain.MAX_TEXT + 1), "name")


class TestValidateChoice(unittest.TestCase):
    def test_valid_choice_returned(self):
        self.assertEqual(validate_choice("dog", "species", domain.SPECIES), "dog")

    def test_invalid_choice_rejected(self):
        with self.assertRaises(ValidationError):
            validate_choice("fish", "species", domain.SPECIES)

    def test_case_sensitive(self):
        with self.assertRaises(ValidationError):
            validate_choice("Dog", "species", domain.SPECIES)

    def test_none_rejected(self):
        with self.assertRaises(ValidationError):
            validate_choice(None, "species", domain.SPECIES)


class TestValidateCents(unittest.TestCase):
    def test_positive_ok(self):
        self.assertEqual(validate_cents(4990, "amount"), 4990)

    def test_zero_rejected_by_default(self):
        with self.assertRaises(ValidationError):
            validate_cents(0, "amount")

    def test_zero_allowed_when_requested(self):
        self.assertEqual(validate_cents(0, "amount", allow_zero=True), 0)

    def test_negative_rejected_by_default(self):
        with self.assertRaises(ValidationError):
            validate_cents(-1, "amount")

    def test_negative_allowed_when_requested(self):
        self.assertEqual(
            validate_cents(-500, "balance", allow_negative=True), -500
        )

    def test_bool_rejected(self):
        for bad in (True, False):
            with self.assertRaises(ValidationError):
                validate_cents(bad, "amount", allow_zero=True)

    def test_non_int_rejected(self):
        for bad in (49.9, "4990", None, [4990]):
            with self.assertRaises(ValidationError):
                validate_cents(bad, "amount")

    def test_max_bound(self):
        self.assertEqual(
            validate_cents(domain.MAX_CENTS, "amount"), domain.MAX_CENTS
        )
        with self.assertRaises(ValidationError):
            validate_cents(domain.MAX_CENTS + 1, "amount")
        with self.assertRaises(ValidationError):
            validate_cents(-domain.MAX_CENTS - 1, "amount", allow_negative=True)


class TestValidatePositiveInt(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_positive_int(3, "qty"), 3)

    def test_zero_and_negative_rejected(self):
        for bad in (0, -1):
            with self.assertRaises(ValidationError):
                validate_positive_int(bad, "qty")

    def test_bool_and_float_rejected(self):
        for bad in (True, 2.0, "2", None):
            with self.assertRaises(ValidationError):
                validate_positive_int(bad, "qty")

    def test_max_value(self):
        self.assertEqual(validate_positive_int(10, "qty", max_value=10), 10)
        with self.assertRaises(ValidationError):
            validate_positive_int(11, "qty", max_value=10)


class TestValidateWeight(unittest.TestCase):
    def test_int_and_float_ok(self):
        self.assertEqual(validate_weight_kg(12), 12.0)
        self.assertIsInstance(validate_weight_kg(12), float)
        self.assertEqual(validate_weight_kg(4.25), 4.25)

    def test_upper_bound_inclusive(self):
        self.assertEqual(validate_weight_kg(500), 500.0)
        with self.assertRaises(ValidationError):
            validate_weight_kg(500.01)

    def test_non_positive_rejected(self):
        for bad in (0, -0.5, -10):
            with self.assertRaises(ValidationError):
                validate_weight_kg(bad)

    def test_bool_nan_inf_rejected(self):
        for bad in (True, math.nan, math.inf, -math.inf):
            with self.assertRaises(ValidationError):
                validate_weight_kg(bad)

    def test_string_rejected(self):
        with self.assertRaises(ValidationError):
            validate_weight_kg("12.5")


class TestValidateDate(unittest.TestCase):
    def test_valid_string(self):
        self.assertEqual(validate_date("2026-12-19", "d"), "2026-12-19")

    def test_date_object(self):
        self.assertEqual(validate_date(date(2026, 1, 5), "d"), "2026-01-05")

    def test_datetime_object_uses_date_part(self):
        self.assertEqual(
            validate_date(datetime(2026, 1, 5, 23, 59), "d"), "2026-01-05"
        )

    def test_impossible_date_rejected(self):
        for bad in ("2026-02-30", "2026-13-01", "2026-00-10", "2026-04-31"):
            with self.assertRaises(ValidationError):
                validate_date(bad, "d")

    def test_malformed_rejected(self):
        for bad in ("19/12/2026", "2026-12-19T10:00", "20261219", "", None, 20261219):
            with self.assertRaises(ValidationError):
                validate_date(bad, "d")

    def test_leap_day(self):
        self.assertEqual(validate_date("2028-02-29", "d"), "2028-02-29")
        with self.assertRaises(ValidationError):
            validate_date("2026-02-29", "d")


class TestValidateDatetime(unittest.TestCase):
    def test_t_separator(self):
        self.assertEqual(
            validate_datetime("2026-12-19T09:30", "starts_at"),
            "2026-12-19T09:30",
        )

    def test_space_separator_normalized(self):
        self.assertEqual(
            validate_datetime("2026-12-19 09:30", "starts_at"),
            "2026-12-19T09:30",
        )

    def test_zero_seconds_accepted_and_dropped(self):
        self.assertEqual(
            validate_datetime("2026-12-19T09:30:00", "starts_at"),
            "2026-12-19T09:30",
        )

    def test_nonzero_seconds_rejected(self):
        with self.assertRaises(ValidationError):
            validate_datetime("2026-12-19T09:30:15", "starts_at")

    def test_datetime_object(self):
        self.assertEqual(
            validate_datetime(datetime(2026, 12, 19, 9, 30), "starts_at"),
            "2026-12-19T09:30",
        )
        with self.assertRaises(ValidationError):
            validate_datetime(datetime(2026, 12, 19, 9, 30, 5), "starts_at")

    def test_invalid_time_rejected(self):
        for bad in ("2026-12-19T24:00", "2026-12-19T09:60",
                    "2026-02-30T09:00", "2026-12-19", "09:30", None, 123):
            with self.assertRaises(ValidationError):
                validate_datetime(bad, "starts_at")


class TestAddMonths(unittest.TestCase):
    def test_simple_addition(self):
        self.assertEqual(add_months("2026-01-15", 3), "2026-04-15")

    def test_year_rollover(self):
        self.assertEqual(add_months("2026-11-15", 3), "2027-02-15")
        self.assertEqual(add_months("2026-12-31", 12), "2027-12-31")

    def test_clamp_to_february_non_leap(self):
        self.assertEqual(add_months("2026-01-31", 1), "2026-02-28")

    def test_clamp_to_february_leap(self):
        self.assertEqual(add_months("2028-01-31", 1), "2028-02-29")

    def test_clamp_to_30_day_month(self):
        self.assertEqual(add_months("2026-03-31", 1), "2026-04-30")

    def test_negative_months(self):
        self.assertEqual(add_months("2026-03-31", -1), "2026-02-28")
        self.assertEqual(add_months("2026-01-15", -2), "2025-11-15")

    def test_zero_months(self):
        self.assertEqual(add_months("2026-06-15", 0), "2026-06-15")

    def test_vaccine_horizons(self):
        self.assertEqual(add_months("2026-06-15", 36), "2029-06-15")
        self.assertEqual(add_months("2026-08-31", 6), "2027-02-28")

    def test_invalid_inputs(self):
        with self.assertRaises(ValidationError):
            add_months("not-a-date", 1)
        with self.assertRaises(ValidationError):
            add_months("2026-01-15", 1.5)
        with self.assertRaises(ValidationError):
            add_months("2026-01-15", True)


class TestAgeYears(unittest.TestCase):
    def test_exact_years_approx(self):
        self.assertEqual(age_years("2020-01-01", "2026-01-01"), 6.0)

    def test_same_day_zero(self):
        self.assertEqual(age_years("2026-01-01", "2026-01-01"), 0.0)

    def test_half_year(self):
        self.assertEqual(age_years("2026-01-01", "2026-07-02"), 0.5)

    def test_future_birth_rejected(self):
        with self.assertRaises(ValidationError):
            age_years("2027-01-01", "2026-01-01")


class TestTransitions(unittest.TestCase):
    def test_happy_path(self):
        self.assertTrue(can_transition("scheduled", "checked_in"))
        self.assertTrue(can_transition("checked_in", "in_progress"))
        self.assertTrue(can_transition("in_progress", "completed"))

    def test_cancellation_and_no_show(self):
        self.assertTrue(can_transition("scheduled", "cancelled"))
        self.assertTrue(can_transition("scheduled", "no_show"))
        self.assertTrue(can_transition("checked_in", "cancelled"))
        self.assertTrue(can_transition("checked_in", "no_show"))
        self.assertTrue(can_transition("in_progress", "cancelled"))

    def test_illegal_jumps(self):
        self.assertFalse(can_transition("scheduled", "in_progress"))
        self.assertFalse(can_transition("scheduled", "completed"))
        self.assertFalse(can_transition("checked_in", "completed"))
        self.assertFalse(can_transition("in_progress", "no_show"))
        self.assertFalse(can_transition("in_progress", "checked_in"))

    def test_terminal_states(self):
        for terminal in ("completed", "cancelled", "no_show"):
            for target in domain.APPOINTMENT_STATUSES:
                self.assertFalse(can_transition(terminal, target))

    def test_self_transition_not_allowed(self):
        for status in domain.APPOINTMENT_STATUSES:
            self.assertFalse(can_transition(status, status))

    def test_unknown_status_false(self):
        self.assertFalse(can_transition("bogus", "scheduled"))
        self.assertFalse(can_transition("scheduled", "bogus"))


class TestOverlaps(unittest.TestCase):
    def test_partial_overlap(self):
        self.assertTrue(overlaps(
            "2026-12-19T09:00", "2026-12-19T09:30",
            "2026-12-19T09:15", "2026-12-19T09:45",
        ))

    def test_containment(self):
        self.assertTrue(overlaps(
            "2026-12-19T09:00", "2026-12-19T10:00",
            "2026-12-19T09:15", "2026-12-19T09:30",
        ))

    def test_identical(self):
        self.assertTrue(overlaps(
            "2026-12-19T09:00", "2026-12-19T09:30",
            "2026-12-19T09:00", "2026-12-19T09:30",
        ))

    def test_touching_endpoints_do_not_overlap(self):
        self.assertFalse(overlaps(
            "2026-12-19T09:00", "2026-12-19T09:30",
            "2026-12-19T09:30", "2026-12-19T10:00",
        ))
        self.assertFalse(overlaps(
            "2026-12-19T09:30", "2026-12-19T10:00",
            "2026-12-19T09:00", "2026-12-19T09:30",
        ))

    def test_disjoint(self):
        self.assertFalse(overlaps(
            "2026-12-19T09:00", "2026-12-19T09:30",
            "2026-12-19T10:00", "2026-12-19T10:30",
        ))
        self.assertFalse(overlaps(
            "2026-12-19T09:00", "2026-12-19T09:30",
            "2026-12-20T09:00", "2026-12-20T09:30",
        ))


class TestMoney(unittest.TestCase):
    def test_parse_variants(self):
        self.assertEqual(parse_money_to_cents("49.90"), 4990)
        self.assertEqual(parse_money_to_cents("49"), 4900)
        self.assertEqual(parse_money_to_cents("49.9"), 4990)
        self.assertEqual(parse_money_to_cents("0.05"), 5)
        self.assertEqual(parse_money_to_cents("0"), 0)
        self.assertEqual(parse_money_to_cents(" 12.34 "), 1234)
        self.assertEqual(parse_money_to_cents("007.50"), 750)

    def test_parse_rejects_junk(self):
        for bad in ("", "  ", "abc", "49.999", "-5", "+5", "1,000.00",
                    "$49.90", "49.", ".90", "4 9", "49.9.0", None, 49.9, 49):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_money_to_cents(bad)

    def test_parse_max_bound(self):
        with self.assertRaises(ValidationError):
            parse_money_to_cents("99999999999.99")

    def test_format(self):
        self.assertEqual(format_cents(4990), "49.90")
        self.assertEqual(format_cents(4900), "49.00")
        self.assertEqual(format_cents(5), "0.05")
        self.assertEqual(format_cents(0), "0.00")
        self.assertEqual(format_cents(100), "1.00")

    def test_format_negative(self):
        self.assertEqual(format_cents(-105), "-1.05")
        self.assertEqual(format_cents(-5), "-0.05")
        self.assertEqual(format_cents(-4900), "-49.00")

    def test_format_rejects_non_int(self):
        for bad in (49.9, "4990", True, None):
            with self.assertRaises(ValidationError):
                format_cents(bad)

    def test_round_trip(self):
        for cents in (0, 1, 99, 100, 4990, 123456789):
            self.assertEqual(
                parse_money_to_cents(format_cents(cents)), cents
            )


class TestCsvSafeCell(unittest.TestCase):
    def test_formula_prefixes_escaped(self):
        for bad in ("=2+2", "+2+2", "-2+2", "@SUM(A1)", "\t=2+2", "\r=2+2"):
            self.assertEqual(csv_safe_cell(bad), "'" + bad)

    def test_plain_text_unchanged(self):
        self.assertEqual(csv_safe_cell("Rex"), "Rex")
        self.assertEqual(csv_safe_cell(""), "")
        self.assertEqual(csv_safe_cell("a=b"), "a=b")

    def test_none_and_numbers(self):
        self.assertEqual(csv_safe_cell(None), "")
        self.assertEqual(csv_safe_cell(42), "42")
        self.assertEqual(csv_safe_cell(-42), "'-42")


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def make_owner_pet_vet(self):
        owner_id = self.store.insert("owners", name="Owner One")
        pet_id = self.store.insert(
            "pets", owner_id=owner_id, name="Rex", species="dog"
        )
        vet_id = self.store.insert("staff", name="Dr. A", role="vet")
        return owner_id, pet_id, vet_id

    def make_appointment(self, pet_id, vet_id, start, end, status="scheduled"):
        return self.store.insert(
            "appointments", pet_id=pet_id, vet_id=vet_id,
            starts_at=start, ends_at=end, status=status,
        )


class TestStoreCrud(StoreTestCase):
    def test_insert_and_get(self):
        owner_id = self.store.insert(
            "owners", name="Owner One", phone="050-0000000"
        )
        row = self.store.get("owners", owner_id)
        self.assertEqual(row["name"], "Owner One")
        self.assertEqual(row["phone"], "050-0000000")
        self.assertEqual(row["archived"], 0)
        self.assertTrue(row["created_at"])

    def test_get_missing_returns_none(self):
        self.assertIsNone(self.store.get("owners", 9999))

    def test_defaults_applied(self):
        owner_id, pet_id, _ = self.make_owner_pet_vet()
        pet = self.store.get("pets", pet_id)
        self.assertEqual(pet["status"], "active")
        self.assertEqual(pet["sex"], "unknown")
        self.assertIsNone(pet["birth_date"])
        self.assertIsNone(pet["weight_kg"])

    def test_update(self):
        owner_id = self.store.insert("owners", name="Before")
        changed = self.store.update("owners", owner_id, name="After")
        self.assertEqual(changed, 1)
        self.assertEqual(self.store.get("owners", owner_id)["name"], "After")

    def test_update_missing_returns_zero(self):
        self.assertEqual(self.store.update("owners", 9999, name="X"), 0)

    def test_update_no_fields_noop(self):
        owner_id = self.store.insert("owners", name="Same")
        self.assertEqual(self.store.update("owners", owner_id), 0)

    def test_update_id_forbidden(self):
        owner_id = self.store.insert("owners", name="Same")
        with self.assertRaises(ValidationError):
            self.store.update("owners", owner_id, id=123)

    def test_list_rows_order_and_filter(self):
        self.store.insert("owners", name="Beta")
        self.store.insert("owners", name="Alpha")
        self.store.insert("owners", name="Gone", archived=1)
        names = [r["name"] for r in self.store.list_rows("owners", order="name")]
        self.assertEqual(names, ["Alpha", "Beta", "Gone"])
        active = self.store.list_rows(
            "owners", "archived = ?", (0,), order="name DESC"
        )
        self.assertEqual([r["name"] for r in active], ["Beta", "Alpha"])

    def test_log_and_list_events(self):
        event_id = self.store.log_event("pet", 7, "created", "first visit")
        events = self.store.list_events()
        self.assertEqual(events[0]["id"], event_id)
        self.assertEqual(events[0]["entity"], "pet")
        self.assertEqual(events[0]["detail"], "first visit")

    def test_list_events_newest_first_and_limit(self):
        for i in range(5):
            self.store.log_event("pet", i, "tick")
        events = self.store.list_events(limit=3)
        self.assertEqual([e["entity_id"] for e in events], [4, 3, 2])
        with self.assertRaises(ValidationError):
            self.store.list_events(limit=0)

    def test_context_manager_closes(self):
        with Store(":memory:") as store:
            store.insert("owners", name="Temp")
        with self.assertRaises(sqlite3.ProgrammingError):
            store.list_owners()


class TestStoreWhitelist(StoreTestCase):
    def test_unknown_table_rejected_everywhere(self):
        for call in (
            lambda: self.store.insert("secrets", name="x"),
            lambda: self.store.get("secrets", 1),
            lambda: self.store.update("secrets", 1, name="x"),
            lambda: self.store.list_rows("secrets"),
        ):
            with self.assertRaises(ValidationError):
                call()

    def test_unknown_column_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.insert("owners", name="x", password="hunter2")
        owner_id = self.store.insert("owners", name="x")
        with self.assertRaises(ValidationError):
            self.store.update("owners", owner_id, is_admin=1)

    def test_injection_in_table_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.insert("owners; DROP TABLE owners", name="x")
        with self.assertRaises(ValidationError):
            self.store.list_rows("owners WHERE 1=1; --")

    def test_injection_in_column_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.insert("owners", **{"name) VALUES ('x'); --": "y"})

    def test_injection_in_order_rejected(self):
        for bad_order in (
            "name; DROP TABLE owners",
            "(CASE WHEN 1 THEN name END)",
            "name DESC; DELETE FROM owners",
            "nonexistent_column",
            "name SIDEWAYS",
        ):
            with self.assertRaises(ValidationError, msg=bad_order):
                self.store.list_rows("owners", order=bad_order)

    def test_values_are_bound_not_interpolated(self):
        evil = "Robert'); DROP TABLE owners; --"
        owner_id = self.store.insert("owners", name=evil)
        self.assertEqual(self.store.get("owners", owner_id)["name"], evil)
        self.assertEqual(len(self.store.list_owners()), 1)

    def test_bad_id_rejected(self):
        for bad in ("1 OR 1=1", 1.5, True, None):
            with self.assertRaises(ValidationError):
                self.store.get("owners", bad)


class TestStoreIntegrity(StoreTestCase):
    def test_foreign_key_enforced_on_pet(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("pets", owner_id=9999, name="Ghost")

    def test_foreign_key_enforced_on_appointment(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        with self.assertRaises(sqlite3.IntegrityError):
            self.make_appointment(
                pet_id, 9999, "2026-12-19T09:00", "2026-12-19T09:30"
            )

    def test_foreign_key_enforced_on_charge_and_payment(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert(
                "charges", pet_id=9999, total_cents=100,
                charge_date="2026-12-19",
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert(
                "payments", pet_id=9999, amount_cents=100,
                paid_date="2026-12-19",
            )

    def test_supply_name_unique(self):
        self.store.insert("supplies", name="Bandages", unit="box")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert("supplies", name="Bandages", unit="pack")

    def test_pet_status_check_constraint(self):
        owner_id = self.store.insert("owners", name="Owner One")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.insert(
                "pets", owner_id=owner_id, name="Rex", status="undead"
            )

    def test_schema_creation_idempotent_on_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "clinic.db")
            with Store(path) as store:
                store.insert("owners", name="Persisted")
            with Store(path) as store:
                self.assertEqual(store.list_owners()[0]["name"], "Persisted")
                mode = store.conn.execute(
                    "PRAGMA journal_mode"
                ).fetchone()[0]
                self.assertEqual(mode.lower(), "wal")


class TestStoreTransactions(StoreTestCase):
    def test_commit_persists(self):
        with self.store.transaction():
            self.store.insert("owners", name="Committed")
        self.assertEqual(len(self.store.list_owners()), 1)

    def test_rollback_on_error(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.insert("owners", name="Rolled Back")
                raise RuntimeError("boom")
        self.assertEqual(self.store.list_owners(), [])

    def test_rollback_restores_updates(self):
        owner_id = self.store.insert("owners", name="Original")
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.update("owners", owner_id, name="Changed")
                raise RuntimeError("boom")
        self.assertEqual(self.store.get("owners", owner_id)["name"], "Original")

    def test_nested_savepoint_rollback(self):
        with self.store.transaction():
            self.store.insert("owners", name="Outer")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.store.insert("owners", name="Inner")
                    raise RuntimeError("boom")
        names = [r["name"] for r in self.store.list_owners()]
        self.assertEqual(names, ["Outer"])


class TestStoreListHelpers(StoreTestCase):
    def test_list_owners_archived_filter(self):
        self.store.insert("owners", name="Visible")
        self.store.insert("owners", name="Hidden", archived=1)
        self.assertEqual(
            [r["name"] for r in self.store.list_owners()], ["Visible"]
        )
        self.assertEqual(len(self.store.list_owners(include_archived=True)), 2)

    def test_list_pets_filters(self):
        owner_a = self.store.insert("owners", name="A")
        owner_b = self.store.insert("owners", name="B")
        self.store.insert("pets", owner_id=owner_a, name="Rex")
        self.store.insert(
            "pets", owner_id=owner_b, name="Misty", status="deceased"
        )
        self.assertEqual(len(self.store.list_pets()), 2)
        self.assertEqual(
            [p["name"] for p in self.store.list_pets(owner_id=owner_a)],
            ["Rex"],
        )
        self.assertEqual(
            [p["name"] for p in self.store.list_pets(status="deceased")],
            ["Misty"],
        )
        self.assertEqual(
            self.store.list_pets(owner_id=owner_a, status="deceased"), []
        )

    def test_list_staff_active_filter(self):
        self.store.insert("staff", name="Active Vet", role="vet")
        self.store.insert(
            "staff", name="Former Nurse", role="nurse", active=0
        )
        self.assertEqual(len(self.store.list_staff()), 2)
        self.assertEqual(
            [s["name"] for s in self.store.list_staff(active_only=True)],
            ["Active Vet"],
        )

    def test_list_appointments_filters(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        other_vet = self.store.insert("staff", name="Dr. B", role="vet")
        self.make_appointment(
            pet_id, vet_id, "2026-12-19T09:00", "2026-12-19T09:30"
        )
        self.make_appointment(
            pet_id, other_vet, "2026-12-19T10:00", "2026-12-19T10:30"
        )
        self.make_appointment(
            pet_id, vet_id, "2026-12-20T09:00", "2026-12-20T09:30"
        )
        self.assertEqual(len(self.store.list_appointments()), 3)
        self.assertEqual(
            len(self.store.list_appointments(vet_id=vet_id)), 2
        )
        self.assertEqual(
            len(self.store.list_appointments(date="2026-12-19")), 2
        )
        self.assertEqual(
            len(self.store.list_appointments(
                vet_id=vet_id, date="2026-12-19")), 1
        )
        self.assertEqual(
            len(self.store.list_appointments(pet_id=pet_id)), 3
        )

    def test_list_visits_and_vaccinations(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        self.store.insert(
            "visits", pet_id=pet_id, vet_id=vet_id,
            visit_date="2026-12-19", diagnosis="Checkup",
        )
        self.store.insert(
            "vaccinations", pet_id=pet_id, vaccine_type="rabies",
            given_date="2026-12-19", due_date="2029-12-19",
        )
        self.assertEqual(len(self.store.list_visits(pet_id=pet_id)), 1)
        self.assertEqual(len(self.store.list_visits()), 1)
        self.assertEqual(self.store.list_visits(pet_id=9999), [])
        vacc = self.store.list_vaccinations(pet_id=pet_id)
        self.assertEqual(vacc[0]["vaccine_type"], "rabies")

    def test_list_supplies_sorted(self):
        self.store.insert("supplies", name="Syringes", stock_qty=10)
        self.store.insert("supplies", name="Bandages", stock_qty=5)
        self.assertEqual(
            [s["name"] for s in self.store.list_supplies()],
            ["Bandages", "Syringes"],
        )

    def test_list_charges_voided_filter(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        self.store.insert(
            "charges", pet_id=pet_id, description="Exam", qty=1,
            unit_price_cents=5000, total_cents=5000,
            charge_date="2026-12-19",
        )
        self.store.insert(
            "charges", pet_id=pet_id, description="Mistake", qty=1,
            unit_price_cents=100, total_cents=100,
            charge_date="2026-12-19", voided=1,
        )
        self.assertEqual(len(self.store.list_charges(pet_id=pet_id)), 1)
        self.assertEqual(
            len(self.store.list_charges(pet_id=pet_id, include_voided=True)),
            2,
        )

    def test_list_payments(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        self.store.insert(
            "payments", pet_id=pet_id, amount_cents=2500, method="card",
            paid_date="2026-12-19",
        )
        payments = self.store.list_payments(pet_id=pet_id)
        self.assertEqual(payments[0]["amount_cents"], 2500)
        self.assertEqual(self.store.list_payments(pet_id=9999), [])


class TestPetBalance(StoreTestCase):
    def add_charge(self, pet_id, total, voided=0):
        return self.store.insert(
            "charges", pet_id=pet_id, description="Item", qty=1,
            unit_price_cents=total, total_cents=total,
            charge_date="2026-12-19", voided=voided,
        )

    def add_payment(self, pet_id, amount):
        return self.store.insert(
            "payments", pet_id=pet_id, amount_cents=amount, method="cash",
            paid_date="2026-12-19",
        )

    def test_zero_balance_no_activity(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        self.assertEqual(self.store.pet_balance_cents(pet_id), 0)

    def test_charges_minus_payments(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        self.add_charge(pet_id, 5000)
        self.add_charge(pet_id, 4990)
        self.add_payment(pet_id, 5000)
        self.assertEqual(self.store.pet_balance_cents(pet_id), 4990)

    def test_voided_charges_excluded(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        self.add_charge(pet_id, 5000)
        self.add_charge(pet_id, 9999, voided=1)
        self.assertEqual(self.store.pet_balance_cents(pet_id), 5000)

    def test_overpayment_is_negative_credit(self):
        _, pet_id, _ = self.make_owner_pet_vet()
        self.add_charge(pet_id, 1000)
        self.add_payment(pet_id, 1500)
        self.assertEqual(self.store.pet_balance_cents(pet_id), -500)

    def test_balance_is_per_pet(self):
        owner_id, pet_id, _ = self.make_owner_pet_vet()
        other_pet = self.store.insert(
            "pets", owner_id=owner_id, name="Misty", species="cat"
        )
        self.add_charge(pet_id, 7000)
        self.add_charge(other_pet, 3000)
        self.add_payment(other_pet, 3000)
        self.assertEqual(self.store.pet_balance_cents(pet_id), 7000)
        self.assertEqual(self.store.pet_balance_cents(other_pet), 0)


class TestConflictingAppointments(StoreTestCase):
    def test_overlap_detected(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        existing = self.make_appointment(
            pet_id, vet_id, "2026-12-19T09:00", "2026-12-19T09:30"
        )
        conflicts = self.store.conflicting_appointments(
            vet_id, "2026-12-19T09:15", "2026-12-19T09:45"
        )
        self.assertEqual([c["id"] for c in conflicts], [existing])

    def test_touching_endpoints_not_conflict(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        self.make_appointment(
            pet_id, vet_id, "2026-12-19T09:00", "2026-12-19T09:30"
        )
        self.assertEqual(
            self.store.conflicting_appointments(
                vet_id, "2026-12-19T09:30", "2026-12-19T10:00"
            ),
            [],
        )
        self.assertEqual(
            self.store.conflicting_appointments(
                vet_id, "2026-12-19T08:30", "2026-12-19T09:00"
            ),
            [],
        )

    def test_cancelled_and_terminal_excluded(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        for status in ("cancelled", "completed", "no_show"):
            self.make_appointment(
                pet_id, vet_id,
                "2026-12-19T09:00", "2026-12-19T09:30", status=status,
            )
        self.assertEqual(
            self.store.conflicting_appointments(
                vet_id, "2026-12-19T09:00", "2026-12-19T09:30"
            ),
            [],
        )

    def test_all_active_statuses_conflict(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        ids = [
            self.make_appointment(
                pet_id, vet_id,
                "2026-12-19T09:00", "2026-12-19T09:30", status=status,
            )
            for status in domain.ACTIVE_APPOINTMENT_STATUSES
        ]
        conflicts = self.store.conflicting_appointments(
            vet_id, "2026-12-19T09:10", "2026-12-19T09:20"
        )
        self.assertEqual(sorted(c["id"] for c in conflicts), sorted(ids))

    def test_other_vet_not_conflict(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        other_vet = self.store.insert("staff", name="Dr. B", role="vet")
        self.make_appointment(
            pet_id, other_vet, "2026-12-19T09:00", "2026-12-19T09:30"
        )
        self.assertEqual(
            self.store.conflicting_appointments(
                vet_id, "2026-12-19T09:00", "2026-12-19T09:30"
            ),
            [],
        )

    def test_exclude_id_for_reschedule(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        existing = self.make_appointment(
            pet_id, vet_id, "2026-12-19T09:00", "2026-12-19T09:30"
        )
        self.assertEqual(
            self.store.conflicting_appointments(
                vet_id, "2026-12-19T09:00", "2026-12-19T09:30",
                exclude_id=existing,
            ),
            [],
        )

    def test_containing_interval_conflicts(self):
        _, pet_id, vet_id = self.make_owner_pet_vet()
        self.make_appointment(
            pet_id, vet_id, "2026-12-19T09:15", "2026-12-19T09:30"
        )
        conflicts = self.store.conflicting_appointments(
            vet_id, "2026-12-19T09:00", "2026-12-19T10:00"
        )
        self.assertEqual(len(conflicts), 1)


if __name__ == "__main__":
    unittest.main()
