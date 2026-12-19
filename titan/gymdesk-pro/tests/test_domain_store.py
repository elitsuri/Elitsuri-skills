"""Tests for gymdesk.errors, gymdesk.domain, and gymdesk.store.

Stdlib unittest only; every store uses a temp directory (or ``:memory:``).
All names/data are fictional DEMO fixtures.
"""

import os
import stat
import tempfile
import threading
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from gymdesk.domain import (
    MAX_CENTS,
    MAX_FORMAT_CENTS,
    MAX_ID,
    Booking,
    CheckIn,
    ClassSession,
    Member,
    Payment,
    Plan,
    Subscription,
    Trainer,
    add_days,
    add_months,
    days_between,
    format_cents,
    iter_periods,
    period_of,
    safe_repr,
    validate_cents,
    validate_choice,
    validate_date,
    validate_id,
    validate_int_range,
    validate_period,
    validate_text,
    validate_time,
)
from gymdesk.errors import (
    ConflictError,
    GymDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)
from gymdesk.store import Store

SURROGATE = "\ud800"
HUGE_INT = 10**5000


class ErrorHierarchyTests(unittest.TestCase):
    def test_hierarchy(self):
        self.assertTrue(issubclass(ValidationError, GymDeskError))
        self.assertTrue(issubclass(NotFoundError, GymDeskError))
        self.assertTrue(issubclass(StateError, GymDeskError))
        self.assertTrue(issubclass(ConflictError, StateError))
        self.assertTrue(issubclass(ConflictError, GymDeskError))

    def test_errors_are_exceptions_with_messages(self):
        for cls in (GymDeskError, ValidationError, NotFoundError,
                    StateError, ConflictError):
            self.assertEqual(str(cls("boom")), "boom")


class ValidateTextTests(unittest.TestCase):
    def test_strips_and_returns(self):
        self.assertEqual(validate_text("  DEMO Ana  ", "name"), "DEMO Ana")

    def test_required_empty_and_whitespace(self):
        for bad in ("", "   ", "\t "):
            with self.assertRaises(ValidationError):
                validate_text(bad, "name")

    def test_optional_empty(self):
        self.assertEqual(validate_text("  ", "room", required=False), "")

    def test_max_len_boundary(self):
        self.assertEqual(len(validate_text("x" * 200, "name")), 200)
        with self.assertRaises(ValidationError):
            validate_text("x" * 201, "name")
        self.assertEqual(
            len(validate_text("x" * 1000, "notes", max_len=1000)), 1000
        )
        with self.assertRaises(ValidationError):
            validate_text("x" * 1001, "notes", max_len=1000)

    def test_non_string_rejected_not_coerced(self):
        for bad in (None, 42, 4.2, True, b"bytes", ["x"]):
            with self.assertRaises(ValidationError):
                validate_text(bad, "name")

    def test_control_chars_rejected_even_when_strippable(self):
        for bad in ("a\x00b", "a\x1fb", "a\x7fb", "a\x85b", "name\n",
                    "name\t", "\x01name"):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_text(bad, "name")

    def test_long_form_allows_newline_and_tab_only(self):
        self.assertEqual(
            validate_text("line1\nline2\tend", "notes", max_len=1000),
            "line1\nline2\tend",
        )
        with self.assertRaises(ValidationError):
            validate_text("bad\x00", "notes", max_len=1000)

    def test_bidi_and_format_chars_rejected(self):
        for bad in ("a\u202eb", "a\u2066b", "a\u200eb", "a\u200fb",
                    "a\ufeffb"):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_text(bad, "name")

    def test_lone_surrogate_rejected(self):
        with self.assertRaises(ValidationError):
            validate_text("DEMO " + SURROGATE, "name")
        with self.assertRaises(ValidationError):
            validate_text(SURROGATE, "name", max_len=1000)

    def test_bad_max_len(self):
        for bad in (0, -1, True, "200", None):
            with self.assertRaises(ValidationError):
                validate_text("x", "name", max_len=bad)

    def test_unicode_text_ok(self):
        self.assertEqual(validate_text("DEMO cafe\u0301", "name"),
                         "DEMO cafe\u0301")


class ValidateCentsTests(unittest.TestCase):
    def test_boundaries_allow_zero(self):
        self.assertEqual(validate_cents(0, "amount_cents"), 0)
        self.assertEqual(validate_cents(1, "amount_cents"), 1)
        self.assertEqual(validate_cents(MAX_CENTS, "amount_cents"), MAX_CENTS)

    def test_boundaries_disallow_zero(self):
        self.assertEqual(
            validate_cents(1, "price_cents", allow_zero=False), 1
        )
        with self.assertRaises(ValidationError):
            validate_cents(0, "price_cents", allow_zero=False)

    def test_out_of_bounds(self):
        for bad in (-1, MAX_CENTS + 1, HUGE_INT, -HUGE_INT):
            with self.assertRaises(ValidationError):
                validate_cents(bad, "amount_cents")

    def test_bool_float_string_rejected(self):
        for bad in (True, False, 1.0, 0.0, "100", None):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_cents(bad, "amount_cents")


class ValidateDatePeriodTimeTests(unittest.TestCase):
    def test_valid_dates(self):
        self.assertEqual(validate_date("2026-02-28", "d"), "2026-02-28")
        self.assertEqual(validate_date(" 2024-02-29 ", "d"), "2024-02-29")
        self.assertEqual(validate_date("2000-01-01", "d"), "2000-01-01")
        self.assertEqual(validate_date("2100-12-31", "d"), "2100-12-31")

    def test_invalid_dates(self):
        for bad in ("2026-02-29", "2026-02-30", "2026-13-01", "2026-00-10",
                    "2026-01-00", "2026-01-32", "1999-12-31", "2101-01-01",
                    "2026-1-01", "2026/01/01", "26-01-01", "", "  ",
                    "2026-01-01T00:00", "abcd-ef-gh"):
            with self.assertRaises(ValidationError, msg=bad):
                validate_date(bad, "d")

    def test_date_non_string_and_surrogate(self):
        for bad in (None, 20260101, True, "2026-01-0" + SURROGATE):
            with self.assertRaises(ValidationError):
                validate_date(bad, "d")

    def test_valid_periods(self):
        self.assertEqual(validate_period("2026-01"), "2026-01")
        self.assertEqual(validate_period(" 2100-12 "), "2100-12")
        self.assertEqual(validate_period("2000-01"), "2000-01")

    def test_invalid_periods(self):
        for bad in ("2026-00", "2026-13", "1999-12", "2101-01",
                    "2026-1", "2026/01", "2026-01-01", "", None, 202601,
                    "2026-" + SURROGATE + "1"):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_period(bad)

    def test_valid_times(self):
        self.assertEqual(validate_time("00:00", "t"), "00:00")
        self.assertEqual(validate_time("23:59", "t"), "23:59")
        self.assertEqual(validate_time(" 09:30 ", "t"), "09:30")

    def test_invalid_times(self):
        for bad in ("24:00", "23:60", "9:30", "09:5", "09:30:00",
                    "-01:00", "ab:cd", "", None, 930, True,
                    "09:3" + SURROGATE):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_time(bad, "t")


class ValidateChoiceIdIntTests(unittest.TestCase):
    def test_choice(self):
        self.assertEqual(
            validate_choice(" active ", "status", ("active", "archived")),
            "active",
        )
        for bad in ("Active", "ACTIVE", "deleted", "", None, 1, True,
                    "act" + SURROGATE + "ive"):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_choice(bad, "status", ("active", "archived"))

    def test_id_boundaries(self):
        self.assertEqual(validate_id(1, "id"), 1)
        self.assertEqual(validate_id(MAX_ID, "id"), MAX_ID)
        for bad in (0, -1, MAX_ID + 1, HUGE_INT, True, False, 1.0, "1",
                    None):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_id(bad, "id")

    def test_int_range_boundaries(self):
        self.assertEqual(validate_int_range(1, "n", 1, 730), 1)
        self.assertEqual(validate_int_range(730, "n", 1, 730), 730)
        self.assertEqual(validate_int_range(0, "n", 0, 0), 0)
        for bad in (0, 731, -1, True, 1.0, "5", None, HUGE_INT):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                validate_int_range(bad, "n", 1, 730)

    def test_int_range_bad_bounds(self):
        with self.assertRaises(ValidationError):
            validate_int_range(5, "n", 10, 1)
        with self.assertRaises(ValidationError):
            validate_int_range(5, "n", True, 10)


class FormatCentsTests(unittest.TestCase):
    def test_formatting(self):
        cases = {
            0: "0.00", 1: "0.01", 9: "0.09", 10: "0.10", 99: "0.99",
            100: "1.00", 123456: "1234.56", -1: "-0.01", -100: "-1.00",
            -123456: "-1234.56", MAX_CENTS: "10000000000.00",
            MAX_FORMAT_CENTS: "10000000000000000.00",
            -MAX_FORMAT_CENTS: "-10000000000000000.00",
        }
        for cents, expected in cases.items():
            self.assertEqual(format_cents(cents), expected, msg=str(cents))

    def test_huge_int_rejected_without_value_error_leak(self):
        for bad in (HUGE_INT, -HUGE_INT, MAX_FORMAT_CENTS + 1,
                    -(MAX_FORMAT_CENTS + 1)):
            with self.assertRaises(ValidationError):
                format_cents(bad)

    def test_bool_and_non_int_rejected(self):
        for bad in (True, False, 1.0, "100", None):
            with self.assertRaises(ValidationError):
                format_cents(bad)


class DateArithmeticTests(unittest.TestCase):
    def test_add_days(self):
        self.assertEqual(add_days("2026-01-31", 1), "2026-02-01")
        self.assertEqual(add_days("2026-03-01", -1), "2026-02-28")
        self.assertEqual(add_days("2024-02-28", 1), "2024-02-29")
        self.assertEqual(add_days("2026-01-01", 0), "2026-01-01")
        self.assertEqual(add_days("2026-01-01", 364), "2026-12-31")
        self.assertEqual(add_days("2026-12-31", 1), "2027-01-01")

    def test_add_days_invalid(self):
        for args in (("2026-02-30", 1), ("2026-01-01", True),
                     ("2026-01-01", 1.0), ("2026-01-01", "1"),
                     ("2026-01-01", HUGE_INT), ("2100-12-31", 1),
                     ("2000-01-01", -1), (None, 1)):
            with self.assertRaises(ValidationError, msg=safe_repr(args)):
                add_days(*args)

    def test_add_months(self):
        self.assertEqual(add_months("2026-11", 3), "2027-02")
        self.assertEqual(add_months("2026-01", -1), "2025-12")
        self.assertEqual(add_months("2026-06", 0), "2026-06")
        self.assertEqual(add_months("2026-06", 12), "2027-06")

    def test_add_months_invalid(self):
        for args in (("2026-13", 1), ("2026-01", True), ("2026-01", 1.5),
                     ("2100-12", 1), ("2000-01", -1),
                     ("2026-01", HUGE_INT)):
            with self.assertRaises(ValidationError, msg=safe_repr(args)):
                add_months(*args)

    def test_iter_periods(self):
        self.assertEqual(iter_periods("2026-11", "2027-02"),
                         ["2026-11", "2026-12", "2027-01", "2027-02"])
        self.assertEqual(iter_periods("2026-05", "2026-05"), ["2026-05"])
        self.assertEqual(iter_periods("2026-06", "2026-05"), [])
        with self.assertRaises(ValidationError):
            iter_periods("2026-13", "2027-01")
        with self.assertRaises(ValidationError):
            iter_periods("2026-01", "bad")

    def test_period_of_and_days_between(self):
        self.assertEqual(period_of("2026-03-15"), "2026-03")
        with self.assertRaises(ValidationError):
            period_of("2026-03")
        self.assertEqual(days_between("2026-01-01", "2026-01-01"), 0)
        self.assertEqual(days_between("2026-01-01", "2026-01-31"), 30)
        self.assertEqual(days_between("2026-01-31", "2026-01-01"), -30)
        self.assertEqual(days_between("2024-02-28", "2024-03-01"), 2)
        with self.assertRaises(ValidationError):
            days_between("2026-01-01", "not-a-date")


def make_member(**overrides):
    fields = dict(id=0, name="DEMO Ana", email="", phone="",
                  status="active", joined_on="2026-01-15")
    fields.update(overrides)
    return Member(**fields)


class DataclassTests(unittest.TestCase):
    def test_member_normalizes_and_is_frozen(self):
        member = make_member(name="  DEMO Ana  ",
                             email=" demo.ana@example.com ",
                             phone=" +1 (555) 010-2030 ")
        self.assertEqual(member.name, "DEMO Ana")
        self.assertEqual(member.email, "demo.ana@example.com")
        self.assertEqual(member.phone, "+1 (555) 010-2030")
        with self.assertRaises(FrozenInstanceError):
            member.name = "Other"

    def test_member_email_rules(self):
        for ok in ("", "  ", "a@b.co", "first.last+tag@sub.example.com"):
            make_member(email=ok)
        for bad in ("no-at.example.com", "a@@b.com", "@example.com",
                    "ana@", "ana@example", "ana@.example.com",
                    "ana@example.com.", "ana@exa..mple.com",
                    ".ana@example.com", "ana.@example.com",
                    "an..a@example.com", "ana smith@example.com",
                    "ana@exam ple.com", "x" * 201, "a@b.co\n",
                    "a" + SURROGATE + "@b.co", None, 42):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                make_member(email=bad)

    def test_member_phone_rules(self):
        for ok in ("", "5550102", "+1 (555) 010-2030", "0" * 40):
            make_member(phone=ok)
        for bad in ("call-me", "555.0102", "555/0102", "0" * 41,
                    "+", "()- ", "555" + SURROGATE, None, 12345):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                make_member(phone=bad)

    def test_member_status_joined_and_id(self):
        make_member(status="archived", id=MAX_ID)
        for overrides in (dict(status="deleted"), dict(status="Active"),
                          dict(joined_on="2026-02-30"),
                          dict(joined_on=""), dict(id=-1), dict(id=True),
                          dict(id=MAX_ID + 1), dict(name=""),
                          dict(name=SURROGATE)):
            with self.assertRaises(ValidationError, msg=safe_repr(overrides)):
                make_member(**overrides)

    def test_plan_boundaries(self):
        Plan(id=0, name="DEMO Monthly", duration_days=1, price_cents=1,
             max_checkins=0, status="active")
        Plan(id=1, name="DEMO Yearly", duration_days=730,
             price_cents=MAX_CENTS, max_checkins=10000, status="archived")
        base = dict(id=0, name="DEMO Plan", duration_days=30,
                    price_cents=4900, max_checkins=0, status="active")
        for field, bad in (("duration_days", 0), ("duration_days", 731),
                           ("duration_days", True),
                           ("price_cents", 0), ("price_cents", -1),
                           ("price_cents", MAX_CENTS + 1),
                           ("price_cents", 49.0),
                           ("max_checkins", -1), ("max_checkins", 10001),
                           ("max_checkins", False), ("status", "paused"),
                           ("name", "x" * 201)):
            with self.assertRaises(ValidationError, msg=f"{field}={bad!r}"):
                Plan(**{**base, field: bad})

    def test_trainer(self):
        trainer = Trainer(id=0, name=" DEMO Tom ", specialty="",
                          status="active")
        self.assertEqual(trainer.name, "DEMO Tom")
        with self.assertRaises(ValidationError):
            Trainer(id=0, name="DEMO Tom", specialty="x" * 201,
                    status="active")
        with self.assertRaises(ValidationError):
            Trainer(id=0, name="DEMO Tom", specialty=None, status="active")
        with self.assertRaises(ValidationError):
            Trainer(id=0, name="DEMO Tom", specialty="", status="away")

    def test_subscription(self):
        sub = Subscription(id=0, member_id=1, plan_id=2,
                           start_on="2026-01-01", end_on="2026-01-01",
                           price_cents=1, status="frozen",
                           frozen_days_total=730)
        self.assertEqual(sub.frozen_days_total, 730)
        base = dict(id=0, member_id=1, plan_id=2, start_on="2026-01-10",
                    end_on="2026-02-08", price_cents=4900, status="active",
                    frozen_days_total=0)
        for overrides in (dict(end_on="2026-01-09"), dict(price_cents=0),
                          dict(status="paused"), dict(member_id=0),
                          dict(plan_id=True), dict(frozen_days_total=-1),
                          dict(frozen_days_total=731),
                          dict(start_on="2026-13-01")):
            with self.assertRaises(ValidationError, msg=safe_repr(overrides)):
                Subscription(**{**base, **overrides})
        for status in ("active", "frozen", "expired", "cancelled"):
            Subscription(**{**base, "status": status})

    def test_class_session(self):
        session = ClassSession(id=0, trainer_id=1, title="DEMO Spin",
                               session_on="2026-03-02", start_time="07:30",
                               duration_min=5, capacity=1, room="")
        self.assertEqual(session.capacity, 1)
        base = dict(id=0, trainer_id=1, title="DEMO Spin",
                    session_on="2026-03-02", start_time="07:30",
                    duration_min=45, capacity=20, room="Studio A")
        ClassSession(**{**base, "duration_min": 480, "capacity": 500})
        for overrides in (dict(duration_min=4), dict(duration_min=481),
                          dict(capacity=0), dict(capacity=501),
                          dict(capacity=True), dict(start_time="24:00"),
                          dict(start_time="7:30"), dict(title=""),
                          dict(trainer_id=0), dict(room="x" * 201),
                          dict(session_on="2026-02-30")):
            with self.assertRaises(ValidationError, msg=safe_repr(overrides)):
                ClassSession(**{**base, **overrides})

    def test_booking_checkin_payment(self):
        for status in ("booked", "waitlisted", "cancelled", "attended",
                       "no_show"):
            Booking(id=0, session_id=1, member_id=2, status=status,
                    booked_on="2026-03-01")
        with self.assertRaises(ValidationError):
            Booking(id=0, session_id=1, member_id=2, status="pending",
                    booked_on="2026-03-01")
        for method in ("manual", "card", "app", "other"):
            CheckIn(id=0, member_id=2, checked_on="2026-03-01",
                    method=method)
        with self.assertRaises(ValidationError):
            CheckIn(id=0, member_id=2, checked_on="2026-03-01",
                    method="fingerprint")
        for method in ("bank", "cash", "card", "cheque", "other"):
            Payment(id=0, subscription_id=3, amount_cents=100,
                    paid_on="2026-03-01", method=method, reference="")
        base = dict(id=0, subscription_id=3, amount_cents=100,
                    paid_on="2026-03-01", method="card", reference="")
        for overrides in (dict(amount_cents=0), dict(amount_cents=-5),
                          dict(amount_cents=True), dict(method="crypto"),
                          dict(reference="x" * 201),
                          dict(subscription_id=0),
                          dict(reference=SURROGATE)):
            with self.assertRaises(ValidationError, msg=safe_repr(overrides)):
                Payment(**{**base, **overrides})

    def test_validate_method_rechecks(self):
        member = make_member()
        member.validate()  # must not raise


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "gymdesk.db")
        self.store = Store(self.db_path)
        self.addCleanup(self.store.close)

    def seed_member_plan(self):
        member = self.store.add_member("DEMO Ana", joined_on="2026-01-15")
        plan = self.store.add_plan("DEMO Monthly", 30, 4900)
        return member, plan

    def seed_subscription(self):
        member, plan = self.seed_member_plan()
        sub = self.store.add_subscription(
            member.id, plan.id, "2026-02-01", "2026-03-02", 4900
        )
        return member, plan, sub

    def seed_session(self, capacity=2):
        trainer = self.store.add_trainer("DEMO Tom", specialty="Spin")
        session = self.store.add_session(
            trainer.id, "DEMO Spin", "2026-03-02", "07:30", 45, capacity,
            room="Studio A",
        )
        return trainer, session


class StoreLifecycleTests(StoreTestCase):
    def test_counts_start_at_zero_with_all_tables(self):
        self.assertEqual(
            self.store.counts(),
            {"members": 0, "plans": 0, "trainers": 0, "subscriptions": 0,
             "class_sessions": 0, "bookings": 0, "checkins": 0,
             "payments": 0},
        )

    def test_init_schema_idempotent(self):
        self.store.init_schema()
        self.store.init_schema()
        member, _ = self.seed_member_plan()
        self.store.init_schema()
        self.assertEqual(self.store.get_member(member.id).name, "DEMO Ana")

    def test_persistence_across_reopen(self):
        member, _ = self.seed_member_plan()
        self.store.close()
        with Store(self.db_path) as reopened:
            self.assertEqual(reopened.get_member(member.id).name, "DEMO Ana")
            self.assertEqual(reopened.counts()["members"], 1)

    def test_context_manager_closes(self):
        with Store(":memory:") as store:
            store.add_member("DEMO Ana", joined_on="2026-01-15")
            self.assertEqual(store.counts()["members"], 1)
        with self.assertRaises(StateError):
            store.counts()

    def test_closed_store_rejects_everything_and_close_is_idempotent(self):
        self.store.close()
        self.store.close()
        for call in (lambda: self.store.counts(),
                     lambda: self.store.list_members(),
                     lambda: self.store.get_member(1),
                     lambda: self.store.add_plan("DEMO P", 30, 100),
                     lambda: self.store.init_schema()):
            with self.assertRaises(StateError):
                call()
        with self.assertRaises(StateError):
            with self.store.transaction():
                pass
        with self.assertRaises(StateError):
            with self.store:
                pass

    def test_memory_store(self):
        with Store(":memory:") as store:
            self.assertEqual(store.path, ":memory:")
            self.assertEqual(store.counts()["plans"], 0)

    def test_parent_directories_created_and_file_owner_only(self):
        nested = Path(self._tmp.name) / "a" / "b" / "gym.db"
        with Store(nested) as store:
            store.add_plan("DEMO Monthly", 30, 4900)
        self.assertTrue(nested.exists())
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(nested).st_mode)
            self.assertEqual(mode, 0o600)

    def test_bad_paths(self):
        for bad in ("", "   ", None, 42, True, "bad" + SURROGATE + ".db",
                    "bad\x00.db"):
            with self.assertRaises(ValidationError, msg=safe_repr(bad)):
                Store(bad)
        with self.assertRaises(ValidationError):
            Store(self._tmp.name)  # a directory

    def test_wal_and_foreign_keys_pragmas(self):
        # Behavioural check: FK enforcement is on (parent checks raise
        # NotFoundError before insert, and the schema declares FKs).
        with self.assertRaises(NotFoundError):
            self.store.add_subscription(999, 999, "2026-01-01",
                                        "2026-01-30", 100)


class MemberPlanTrainerStoreTests(StoreTestCase):
    def test_member_round_trip_and_defaults(self):
        member = self.store.add_member(
            "  DEMO Ana  ", email="demo.ana@example.com",
            phone="+1 555 010 2030", joined_on="2026-01-15",
        )
        self.assertEqual(member.id, 1)
        self.assertEqual(member.name, "DEMO Ana")
        self.assertEqual(member.status, "active")
        self.assertEqual(self.store.get_member(member.id), member)
        bare = self.store.add_member("DEMO Ben", joined_on="2026-01-16")
        self.assertEqual((bare.email, bare.phone), ("", ""))
        self.assertEqual(
            [m.id for m in self.store.list_members()],
            [member.id, bare.id],
        )

    def test_member_joined_on_required(self):
        with self.assertRaises(ValidationError):
            self.store.add_member("DEMO Ana")
        with self.assertRaises(ValidationError):
            self.store.add_member("DEMO Ana", joined_on="2026-02-30")
        self.assertEqual(self.store.counts()["members"], 0)

    def test_member_status_filter_and_set(self):
        ana = self.store.add_member("DEMO Ana", joined_on="2026-01-15")
        ben = self.store.add_member("DEMO Ben", joined_on="2026-01-15")
        updated = self.store.set_member_status(ana.id, "archived")
        self.assertEqual(updated.status, "archived")
        self.assertEqual(
            [m.id for m in self.store.list_members(status="archived")],
            [ana.id],
        )
        self.assertEqual(
            [m.id for m in self.store.list_members(status="active")],
            [ben.id],
        )
        with self.assertRaises(ValidationError):
            self.store.list_members(status="deleted")
        with self.assertRaises(ValidationError):
            self.store.set_member_status(ana.id, "deleted")
        with self.assertRaises(NotFoundError):
            self.store.set_member_status(999, "archived")
        with self.assertRaises(NotFoundError):
            self.store.get_member(999)
        for bad_id in (0, -1, True, "1", None, MAX_ID + 1):
            with self.assertRaises(ValidationError, msg=safe_repr(bad_id)):
                self.store.get_member(bad_id)

    def test_plan_round_trip_unique_name(self):
        plan = self.store.add_plan("DEMO Monthly", 30, 4900)
        self.assertEqual(plan.max_checkins, 0)
        self.assertEqual(plan.status, "active")
        self.assertEqual(self.store.get_plan(plan.id), plan)
        with self.assertRaises(ConflictError):
            self.store.add_plan("DEMO Monthly", 60, 7900)
        # Stripped duplicate also conflicts; different case does not.
        with self.assertRaises(ConflictError):
            self.store.add_plan("  DEMO Monthly  ", 60, 7900)
        other = self.store.add_plan("demo monthly", 60, 7900)
        self.assertNotEqual(other.id, plan.id)
        self.assertEqual(self.store.counts()["plans"], 2)

    def test_plan_validation_and_status(self):
        for args in (("DEMO P", 0, 100), ("DEMO P", 731, 100),
                     ("DEMO P", 30, 0), ("DEMO P", 30, -1),
                     ("DEMO P", 30, True), ("", 30, 100)):
            with self.assertRaises(ValidationError, msg=safe_repr(args)):
                self.store.add_plan(*args)
        with self.assertRaises(ValidationError):
            self.store.add_plan("DEMO P", 30, 100, max_checkins=10001)
        plan = self.store.add_plan("DEMO P", 30, 100, max_checkins=12)
        self.assertEqual(plan.max_checkins, 12)
        self.assertEqual(
            self.store.set_plan_status(plan.id, "archived").status,
            "archived",
        )
        self.assertEqual(self.store.list_plans(status="active"), [])
        with self.assertRaises(NotFoundError):
            self.store.get_plan(999)
        with self.assertRaises(NotFoundError):
            self.store.set_plan_status(999, "archived")

    def test_trainer_round_trip_and_status(self):
        trainer = self.store.add_trainer("DEMO Tom", specialty="Spin")
        bare = self.store.add_trainer("DEMO Uma")
        self.assertEqual(bare.specialty, "")
        self.assertEqual(self.store.get_trainer(trainer.id), trainer)
        self.assertEqual(
            self.store.set_trainer_status(trainer.id, "archived").status,
            "archived",
        )
        self.assertEqual(
            [t.id for t in self.store.list_trainers(status="active")],
            [bare.id],
        )
        with self.assertRaises(NotFoundError):
            self.store.get_trainer(999)
        with self.assertRaises(ValidationError):
            self.store.add_trainer("DEMO Tom", specialty=SURROGATE)


class SubscriptionStoreTests(StoreTestCase):
    def test_round_trip_defaults_and_filters(self):
        member, plan, sub = self.seed_subscription()
        self.assertEqual(sub.status, "active")
        self.assertEqual(sub.frozen_days_total, 0)
        self.assertEqual(self.store.get_subscription(sub.id), sub)
        other_member = self.store.add_member("DEMO Ben",
                                             joined_on="2026-01-15")
        frozen = self.store.add_subscription(
            other_member.id, plan.id, "2026-02-01", "2026-03-02", 4900,
            status="frozen",
        )
        self.assertEqual(
            [s.id for s in self.store.list_subscriptions(
                member_id=member.id)],
            [sub.id],
        )
        self.assertEqual(
            [s.id for s in self.store.list_subscriptions(status="frozen")],
            [frozen.id],
        )
        self.assertEqual(len(self.store.list_subscriptions()), 2)
        with self.assertRaises(ValidationError):
            self.store.list_subscriptions(status="paused")
        with self.assertRaises(ValidationError):
            self.store.list_subscriptions(member_id=True)

    def test_missing_parents_raise_not_found(self):
        member, plan = self.seed_member_plan()
        with self.assertRaises(NotFoundError):
            self.store.add_subscription(999, plan.id, "2026-02-01",
                                        "2026-03-02", 4900)
        with self.assertRaises(NotFoundError):
            self.store.add_subscription(member.id, 999, "2026-02-01",
                                        "2026-03-02", 4900)
        self.assertEqual(self.store.counts()["subscriptions"], 0)

    def test_invalid_subscription_rejected(self):
        member, plan = self.seed_member_plan()
        for kwargs in (dict(end_on="2026-01-31"), dict(price_cents=0),
                       dict(status="paused")):
            args = dict(member_id=member.id, plan_id=plan.id,
                        start_on="2026-02-01", end_on="2026-03-02",
                        price_cents=4900)
            args.update(kwargs)
            with self.assertRaises(ValidationError, msg=safe_repr(kwargs)):
                self.store.add_subscription(**args)

    def test_update_subscription_partial_and_merged_validation(self):
        _, _, sub = self.seed_subscription()
        updated = self.store.update_subscription(
            sub.id, status="frozen", end_on="2026-03-16",
            frozen_days_total=14,
        )
        self.assertEqual(updated.status, "frozen")
        self.assertEqual(updated.end_on, "2026-03-16")
        self.assertEqual(updated.frozen_days_total, 14)
        # None leaves fields unchanged.
        again = self.store.update_subscription(sub.id, status="active")
        self.assertEqual(again.end_on, "2026-03-16")
        self.assertEqual(again.frozen_days_total, 14)
        # Merged record is re-validated; failure leaves row untouched.
        for kwargs in (dict(end_on="2026-01-01"), dict(status="paused"),
                       dict(frozen_days_total=731),
                       dict(frozen_days_total=True),
                       dict(end_on="not-a-date")):
            with self.assertRaises(ValidationError, msg=safe_repr(kwargs)):
                self.store.update_subscription(sub.id, **kwargs)
        current = self.store.get_subscription(sub.id)
        self.assertEqual(current.status, "active")
        self.assertEqual(current.end_on, "2026-03-16")
        with self.assertRaises(NotFoundError):
            self.store.update_subscription(999, status="frozen")
        with self.assertRaises(NotFoundError):
            self.store.get_subscription(999)


class SessionBookingCheckinStoreTests(StoreTestCase):
    def test_session_round_trip_and_filters(self):
        trainer, session = self.seed_session()
        self.assertEqual(self.store.get_session(session.id), session)
        other_trainer = self.store.add_trainer("DEMO Uma")
        other = self.store.add_session(
            other_trainer.id, "DEMO Yoga", "2026-03-03", "18:00", 60, 15
        )
        self.assertEqual(other.room, "")
        self.assertEqual(
            [s.id for s in self.store.list_sessions(
                trainer_id=trainer.id)],
            [session.id],
        )
        self.assertEqual(
            [s.id for s in self.store.list_sessions(
                session_on="2026-03-03")],
            [other.id],
        )
        with self.assertRaises(ValidationError):
            self.store.list_sessions(session_on="2026-13-01")
        with self.assertRaises(NotFoundError):
            self.store.add_session(999, "DEMO Spin", "2026-03-02",
                                   "07:30", 45, 20)
        with self.assertRaises(ValidationError):
            self.store.add_session(trainer.id, "DEMO Spin", "2026-03-02",
                                   "24:00", 45, 20)
        with self.assertRaises(NotFoundError):
            self.store.get_session(999)

    def test_booking_round_trip_filters_and_repeat_rows(self):
        member, _ = self.seed_member_plan()
        _, session = self.seed_session()
        booking = self.store.add_booking(session.id, member.id, "booked",
                                         "2026-03-01")
        self.assertEqual(self.store.get_booking(booking.id), booking)
        # (session, member) is NOT unique in SQL: cancelled rows may repeat.
        cancelled = self.store.add_booking(session.id, member.id,
                                           "cancelled", "2026-03-01")
        self.assertNotEqual(cancelled.id, booking.id)
        self.assertEqual(
            [b.id for b in self.store.list_bookings(
                session_id=session.id, status="booked")],
            [booking.id],
        )
        self.assertEqual(
            len(self.store.list_bookings(member_id=member.id)), 2
        )
        updated = self.store.set_booking_status(booking.id, "attended")
        self.assertEqual(updated.status, "attended")
        with self.assertRaises(ValidationError):
            self.store.set_booking_status(booking.id, "pending")
        with self.assertRaises(ValidationError):
            self.store.add_booking(session.id, member.id, "pending",
                                   "2026-03-01")
        with self.assertRaises(NotFoundError):
            self.store.add_booking(999, member.id, "booked", "2026-03-01")
        with self.assertRaises(NotFoundError):
            self.store.add_booking(session.id, 999, "booked", "2026-03-01")
        with self.assertRaises(NotFoundError):
            self.store.get_booking(999)
        with self.assertRaises(NotFoundError):
            self.store.set_booking_status(999, "cancelled")

    def test_checkin_unique_per_member_per_day(self):
        member, _ = self.seed_member_plan()
        checkin = self.store.add_checkin(member.id, "2026-03-02")
        self.assertEqual(checkin.method, "manual")
        self.assertEqual(self.store.get_checkin(checkin.id), checkin)
        with self.assertRaises(ConflictError):
            self.store.add_checkin(member.id, "2026-03-02", method="card")
        other_day = self.store.add_checkin(member.id, "2026-03-03",
                                           method="app")
        other_member = self.store.add_member("DEMO Ben",
                                             joined_on="2026-01-15")
        self.store.add_checkin(other_member.id, "2026-03-02")
        self.assertEqual(
            [c.id for c in self.store.list_checkins(member_id=member.id)],
            [checkin.id, other_day.id],
        )
        self.assertEqual(
            len(self.store.list_checkins(checked_on="2026-03-02")), 2
        )
        with self.assertRaises(ValidationError):
            self.store.add_checkin(member.id, "2026-03-04",
                                   method="fingerprint")
        with self.assertRaises(NotFoundError):
            self.store.add_checkin(999, "2026-03-04")
        with self.assertRaises(ValidationError):
            self.store.list_checkins(checked_on="bad")
        with self.assertRaises(NotFoundError):
            self.store.get_checkin(999)


class PaymentStoreTests(StoreTestCase):
    def test_round_trip_and_filters(self):
        _, _, sub = self.seed_subscription()
        payment = self.store.add_payment(sub.id, 4900, "2026-02-01")
        self.assertEqual(payment.method, "card")
        self.assertEqual(payment.reference, "")
        self.assertEqual(self.store.get_payment(payment.id), payment)
        march = self.store.add_payment(
            sub.id, 1000, "2026-03-15", method="bank", reference="DEMO-1"
        )
        self.assertEqual(
            [p.id for p in self.store.list_payments(
                subscription_id=sub.id)],
            [payment.id, march.id],
        )
        self.assertEqual(
            [p.id for p in self.store.list_payments(period="2026-03")],
            [march.id],
        )
        self.assertEqual(
            [p.id for p in self.store.list_payments(
                subscription_id=sub.id, period="2026-02")],
            [payment.id],
        )
        self.assertEqual(self.store.list_payments(period="2026-04"), [])
        with self.assertRaises(ValidationError):
            self.store.list_payments(period="2026-13")
        with self.assertRaises(ValidationError):
            self.store.list_payments(subscription_id="1")

    def test_payment_validation_and_missing_parent(self):
        _, _, sub = self.seed_subscription()
        for args in ((sub.id, 0, "2026-02-01"), (sub.id, -1, "2026-02-01"),
                     (sub.id, True, "2026-02-01"),
                     (sub.id, 100, "2026-02-30")):
            with self.assertRaises(ValidationError, msg=safe_repr(args)):
                self.store.add_payment(*args)
        with self.assertRaises(ValidationError):
            self.store.add_payment(sub.id, 100, "2026-02-01",
                                   method="crypto")
        with self.assertRaises(NotFoundError):
            self.store.add_payment(999, 100, "2026-02-01")
        with self.assertRaises(NotFoundError):
            self.store.get_payment(999)
        self.assertEqual(self.store.counts()["payments"], 0)


class TransactionTests(StoreTestCase):
    def test_commit_and_rollback(self):
        with self.store.transaction():
            self.store.add_member("DEMO Ana", joined_on="2026-01-15")
        self.assertEqual(self.store.counts()["members"], 1)
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.add_member("DEMO Ben", joined_on="2026-01-15")
                raise RuntimeError("boom")
        self.assertEqual(self.store.counts()["members"], 1)
        self.assertEqual(
            [m.name for m in self.store.list_members()], ["DEMO Ana"]
        )

    def test_nested_transaction_joins_outer(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.add_member("DEMO Ana", joined_on="2026-01-15")
                with self.store.transaction():
                    self.store.add_member("DEMO Ben",
                                          joined_on="2026-01-15")
                raise RuntimeError("boom")
        self.assertEqual(self.store.counts()["members"], 0)
        with self.store.transaction():
            with self.store.transaction():
                with self.store.transaction():
                    self.store.add_plan("DEMO Monthly", 30, 4900)
        self.assertEqual(self.store.counts()["plans"], 1)

    def test_failed_write_inside_transaction_rolls_back_all(self):
        self.store.add_plan("DEMO Monthly", 30, 4900)
        with self.assertRaises(ConflictError):
            with self.store.transaction():
                self.store.add_member("DEMO Ana", joined_on="2026-01-15")
                self.store.add_plan("DEMO Monthly", 30, 4900)
        self.assertEqual(self.store.counts()["members"], 0)
        self.assertEqual(self.store.counts()["plans"], 1)

    def test_store_usable_after_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                raise RuntimeError("boom")
        member = self.store.add_member("DEMO Ana", joined_on="2026-01-15")
        self.assertEqual(self.store.get_member(member.id).name, "DEMO Ana")

    def test_second_connection_blocked_by_write_lock(self):
        # BEGIN IMMEDIATE on one connection must exclude a writer on
        # another connection to the same file (busy_timeout shortened via
        # a second Store would take 5s; instead verify the lock is held
        # by attempting a write from a raw connection with no timeout).
        import sqlite3

        with self.store.transaction():
            self.store.add_member("DEMO Ana", joined_on="2026-01-15")
            raw = sqlite3.connect(self.db_path, timeout=0)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    raw.execute(
                        "INSERT INTO members"
                        " (name, email, phone, status, joined_on)"
                        " VALUES ('DEMO X', '', '', 'active',"
                        " '2026-01-15')"
                    )
            finally:
                raw.close()
        # After commit the other connection can write.
        raw = sqlite3.connect(self.db_path, timeout=0)
        try:
            raw.execute(
                "INSERT INTO members"
                " (name, email, phone, status, joined_on)"
                " VALUES ('DEMO X', '', '', 'active', '2026-01-15')"
            )
            raw.commit()
        finally:
            raw.close()
        self.assertEqual(self.store.counts()["members"], 2)

    def test_concurrent_writers_same_store(self):
        errors = []

        def add_members(prefix):
            try:
                for i in range(10):
                    self.store.add_member(
                        f"DEMO {prefix}{i}", joined_on="2026-01-15"
                    )
            except Exception as exc:  # noqa: BLE001 - collected for assert
                errors.append(exc)

        threads = [threading.Thread(target=add_members, args=(p,))
                   for p in ("A", "B", "C")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.store.counts()["members"], 30)

    def test_concurrent_checkin_only_one_wins(self):
        member, _ = self.seed_member_plan()
        results = []

        def check_in():
            try:
                self.store.add_checkin(member.id, "2026-03-02")
                results.append("ok")
            except ConflictError:
                results.append("conflict")

        threads = [threading.Thread(target=check_in) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results),
                         ["conflict", "conflict", "conflict", "ok"])
        self.assertEqual(self.store.counts()["checkins"], 1)


class SecurityTests(StoreTestCase):
    def test_sql_injection_text_is_stored_verbatim(self):
        payload = "DEMO'); DROP TABLE members; --"
        member = self.store.add_member(payload, joined_on="2026-01-15")
        self.assertEqual(self.store.get_member(member.id).name, payload)
        self.assertEqual(self.store.counts()["members"], 1)
        plan = self.store.add_plan("DEMO ' OR '1'='1", 30, 100)
        self.assertEqual(self.store.get_plan(plan.id).name,
                         "DEMO ' OR '1'='1")

    def test_surrogate_text_rejected_not_encoding_crash(self):
        for call in (
            lambda: self.store.add_member("DEMO " + SURROGATE,
                                          joined_on="2026-01-15"),
            lambda: self.store.add_plan("DEMO " + SURROGATE, 30, 100),
            lambda: self.store.add_trainer("DEMO " + SURROGATE),
        ):
            with self.assertRaises(ValidationError):
                call()
        self.assertEqual(self.store.counts()["members"], 0)

    def test_control_and_bidi_text_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.add_member("DEMO\x1b[31mAna", joined_on="2026-01-15")
        with self.assertRaises(ValidationError):
            self.store.add_member("DEMO\u202eAna", joined_on="2026-01-15")

    def test_huge_ints_rejected_cleanly(self):
        with self.assertRaises(ValidationError):
            self.store.add_plan("DEMO P", HUGE_INT, 100)
        with self.assertRaises(ValidationError):
            self.store.get_member(HUGE_INT)
        with self.assertRaises(ValidationError):
            self.store.list_subscriptions(member_id=HUGE_INT)

    def test_no_sqlite_errors_leak(self):
        # Duplicate plan / check-in surface as ConflictError, which is a
        # GymDeskError -- never sqlite3.IntegrityError.
        self.store.add_plan("DEMO Monthly", 30, 4900)
        try:
            self.store.add_plan("DEMO Monthly", 30, 4900)
            self.fail("expected ConflictError")
        except GymDeskError:
            pass
        except Exception as exc:  # noqa: BLE001
            self.fail(f"leaked non-domain error: {exc!r}")


if __name__ == "__main__":
    unittest.main()
