"""Tests for hoteldesk.errors, hoteldesk.domain and hoteldesk.store.

These tests import only those three modules (plus the standard library),
so they can run before the rest of the package exists.
"""

import sqlite3
import sys
import threading
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hoteldesk import domain  # noqa: E402
from hoteldesk.domain import (  # noqa: E402
    MAX_CENTS,
    cancellation_fee_cents,
    date_range,
    format_cents,
    nights_between,
    overlaps,
    parse_money_to_cents,
    percent_of_cents,
    today_iso,
    validate_choice,
    validate_date,
    validate_email,
    validate_int,
    validate_text,
)
from hoteldesk.errors import (  # noqa: E402
    ConflictError,
    HotelDeskError,
    NotFoundError,
    ValidationError,
)
from hoteldesk.store import SCHEMA_VERSION, Store  # noqa: E402


# ---------------------------------------------------------------- errors


def test_error_hierarchy():
    for cls in (ValidationError, NotFoundError, ConflictError):
        assert issubclass(cls, HotelDeskError)
        assert issubclass(cls, Exception)
    assert str(ValidationError("bad input")) == "bad input"


def test_error_classes_are_distinct():
    with pytest.raises(ValidationError):
        raise ValidationError("x")
    with pytest.raises(HotelDeskError):
        raise ConflictError("x")
    assert not issubclass(ValidationError, ConflictError)


# ---------------------------------------------------------------- constants


def test_constants_match_spec():
    assert domain.MAX_CENTS == 10**12
    assert domain.MIN_YEAR == 2000
    assert domain.MAX_YEAR == 2100
    assert domain.RESERVATION_STATUSES == (
        "reserved", "checked_in", "checked_out", "cancelled", "no_show",
    )
    assert domain.ROOM_STATUSES == ("clean", "dirty", "cleaning", "out_of_order")
    assert domain.HOUSEKEEPING_STATUSES == ("pending", "in_progress", "done")
    assert domain.MAINTENANCE_STATUSES == ("open", "in_progress", "resolved")
    assert domain.MAINTENANCE_PRIORITIES == ("low", "normal", "high", "urgent")
    assert domain.CHARGE_KINDS == (
        "room", "breakfast", "minibar", "laundry", "parking", "other",
        "cancellation_fee", "tax",
    )
    assert domain.PAYMENT_METHODS == ("cash", "card", "transfer", "other")
    assert domain.CHANNELS == ("direct", "phone", "walk_in", "ota", "other")


# ---------------------------------------------------------------- money


@pytest.mark.parametrize(
    "text,expected",
    [
        ("0", 0),
        ("0.00", 0),
        ("0.01", 1),
        ("0.1", 10),
        ("1", 100),
        ("12.34", 1234),
        ("12.3", 1230),
        ("007.50", 750),
        (" 42.00 ", 4200),
        ("9999999999.99", 999_999_999_999),
        ("10000000000.00", MAX_CENTS),
    ],
)
def test_parse_money_valid(text, expected):
    assert parse_money_to_cents(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "abc",
        "12a",
        "a12",
        "12.345",
        "12.",
        ".50",
        "1,000.00",
        "1_000",
        "1 000",
        "$12.00",
        "12.00 USD",
        "1e3",
        "+12.00",
        "--12",
        "12..00",
        "12.0.0",
        "-1.00",
        "-0.01",
        "10000000000.01",  # one cent over MAX_CENTS
        "99999999999999.99",
        "١٢.٠٠",  # non-ASCII digits
    ],
)
def test_parse_money_rejects_bad_strings(text):
    with pytest.raises(ValidationError):
        parse_money_to_cents(text)


@pytest.mark.parametrize("value", [None, True, False, 12, 12.34, 0, ["1.00"], b"1.00"])
def test_parse_money_rejects_non_strings(value):
    with pytest.raises(ValidationError):
        parse_money_to_cents(value)


def test_parse_money_negative_only_when_allowed():
    assert parse_money_to_cents("-12.34", allow_negative=True) == -1234
    assert parse_money_to_cents("-0.00", allow_negative=True) == 0
    assert parse_money_to_cents("12.34", allow_negative=True) == 1234
    with pytest.raises(ValidationError):
        parse_money_to_cents("-10000000000.01", allow_negative=True)


@pytest.mark.parametrize(
    "cents,expected",
    [
        (0, "0.00"),
        (1, "0.01"),
        (10, "0.10"),
        (99, "0.99"),
        (100, "1.00"),
        (1234, "12.34"),
        (-1, "-0.01"),
        (-1234, "-12.34"),
        (MAX_CENTS, "10000000000.00"),
    ],
)
def test_format_cents(cents, expected):
    assert format_cents(cents) == expected


@pytest.mark.parametrize("value", [True, False, 12.34, "12.34", None, [100]])
def test_format_cents_rejects_non_ints(value):
    with pytest.raises(ValidationError):
        format_cents(value)


@pytest.mark.parametrize("cents", [0, 1, 50, 999, 123456, MAX_CENTS, -1, -98765])
def test_money_round_trip(cents):
    assert parse_money_to_cents(format_cents(cents), allow_negative=True) == cents


# ---------------------------------------------------------------- dates


@pytest.mark.parametrize(
    "text", ["2000-01-01", "2100-12-31", "2026-02-28", "2024-02-29", "2026-12-19"]
)
def test_validate_date_valid(text):
    assert validate_date(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "1999-12-31",
        "2101-01-01",
        "2026-02-30",
        "2023-02-29",  # not a leap year
        "2026-13-01",
        "2026-00-10",
        "2026-01-00",
        "2026-1-01",
        "2026-01-1",
        "26-01-01",
        "2026/01/01",
        "20260101",
        "",
        "not-a-date",
        "2026-01-01T00:00:00",
    ],
)
def test_validate_date_rejects(text):
    with pytest.raises(ValidationError):
        validate_date(text)


@pytest.mark.parametrize("value", [None, 20260101, True, date(2026, 1, 1)])
def test_validate_date_rejects_non_strings(value):
    with pytest.raises(ValidationError):
        validate_date(value)


def test_validate_date_field_name_in_message():
    with pytest.raises(ValidationError, match="check_in"):
        validate_date("bogus", field="check_in")


def test_today_iso():
    assert today_iso() == date.today().isoformat()
    assert validate_date(today_iso()) == today_iso()


# ---------------------------------------------------------------- text / email / int / choice


def test_validate_text_strips_and_returns():
    assert validate_text("  Sea View  ", "name") == "Sea View"
    assert validate_text("", "notes", required=False) == ""
    assert validate_text("   ", "notes", required=False) == ""
    assert validate_text("x" * 200, "name") == "x" * 200


@pytest.mark.parametrize("value", ["", "   ", None, 42, True, ["x"]])
def test_validate_text_required_rejects(value):
    with pytest.raises(ValidationError):
        validate_text(value, "name")


def test_validate_text_max_len():
    with pytest.raises(ValidationError):
        validate_text("x" * 201, "name")
    assert validate_text("abc", "name", max_len=3) == "abc"
    with pytest.raises(ValidationError):
        validate_text("abcd", "name", max_len=3)


@pytest.mark.parametrize("value", ["a\tb", "a\nb", "a\rb", "a\x00b", "a\x7fb", "\n"])
def test_validate_text_rejects_control_chars(value):
    with pytest.raises(ValidationError):
        validate_text(value, "name", required=False)


@pytest.mark.parametrize(
    "email",
    ["", "  ", "guest@example.com", "first.last+tag@sub.example.co.uk", "a@b.io"],
)
def test_validate_email_valid(email):
    assert validate_email(email) == email.strip()


@pytest.mark.parametrize(
    "email",
    [
        "plainaddress",
        "a@@example.com",
        "a@example",  # no dot in domain
        "@example.com",
        "a@.com",
        "a@example.",
        "a@example.c",
        "a b@example.com",
        "a@exam ple.com",
        ".a@example.com",
        "a.@example.com",
        "a..b@example.com",
        "a@-example.com",
        "a@example-.com",
        "a@example.123",
        None,
        42,
        True,
    ],
)
def test_validate_email_rejects(email):
    with pytest.raises(ValidationError):
        validate_email(email)


@pytest.mark.parametrize(
    "value,expected",
    [(1, 1), ("1", 1), (" 42 ", 42), ("007", 7), (0, 0), ("-3", -3), (-3, -3)],
)
def test_validate_int_valid(value, expected):
    assert validate_int(value, "n", minimum=-10, maximum=100) == expected


@pytest.mark.parametrize(
    "value", [True, False, 1.0, 1.5, "1.0", "1,000", "", " ", "abc", "+5", None, [1]]
)
def test_validate_int_rejects(value):
    with pytest.raises(ValidationError):
        validate_int(value, "n", minimum=-10, maximum=100)


def test_validate_int_bounds():
    with pytest.raises(ValidationError):
        validate_int(0, "capacity", minimum=1, maximum=20)
    with pytest.raises(ValidationError):
        validate_int(21, "capacity", minimum=1, maximum=20)
    assert validate_int(20, "capacity", minimum=1, maximum=20) == 20


def test_validate_choice():
    assert validate_choice("clean", domain.ROOM_STATUSES, "status") == "clean"
    for bad in ("Clean", "CLEAN", "unknown", "", None, 3, True):
        with pytest.raises(ValidationError):
            validate_choice(bad, domain.ROOM_STATUSES, "status")


# ---------------------------------------------------------------- stay math


def test_nights_between():
    assert nights_between("2026-12-19", "2026-12-20") == 1
    assert nights_between("2026-12-19", "2026-12-26") == 7
    assert nights_between("2024-02-28", "2024-03-01") == 2  # leap year
    assert nights_between("2026-12-31", "2027-01-02") == 2


@pytest.mark.parametrize(
    "check_in,check_out",
    [("2026-12-19", "2026-12-19"), ("2026-12-20", "2026-12-19"), ("bad", "2026-12-19")],
)
def test_nights_between_rejects(check_in, check_out):
    with pytest.raises(ValidationError):
        nights_between(check_in, check_out)


def test_date_range_half_open():
    assert date_range("2026-12-19", "2026-12-22") == [
        "2026-12-19",
        "2026-12-20",
        "2026-12-21",
    ]
    assert date_range("2026-12-31", "2027-01-02") == ["2026-12-31", "2027-01-01"]
    with pytest.raises(ValidationError):
        date_range("2026-12-22", "2026-12-22")


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (("2026-01-01", "2026-01-05"), ("2026-01-03", "2026-01-07"), True),
        (("2026-01-03", "2026-01-07"), ("2026-01-01", "2026-01-05"), True),
        (("2026-01-01", "2026-01-10"), ("2026-01-03", "2026-01-04"), True),
        (("2026-01-03", "2026-01-04"), ("2026-01-01", "2026-01-10"), True),
        (("2026-01-01", "2026-01-05"), ("2026-01-01", "2026-01-05"), True),
        # Back-to-back stays do not overlap (half-open).
        (("2026-01-01", "2026-01-05"), ("2026-01-05", "2026-01-07"), False),
        (("2026-01-05", "2026-01-07"), ("2026-01-01", "2026-01-05"), False),
        (("2026-01-01", "2026-01-03"), ("2026-01-05", "2026-01-07"), False),
    ],
)
def test_overlaps(a, b, expected):
    assert overlaps(a[0], a[1], b[0], b[1]) is expected


def test_overlaps_rejects_empty_ranges():
    with pytest.raises(ValidationError):
        overlaps("2026-01-05", "2026-01-05", "2026-01-01", "2026-01-02")
    with pytest.raises(ValidationError):
        overlaps("2026-01-01", "2026-01-02", "2026-01-05", "2026-01-04")


# ---------------------------------------------------------------- fees / percent


@pytest.mark.parametrize(
    "cancel_date,expected",
    [
        ("2026-01-01", 0),       # 9 days before
        ("2026-01-03", 0),       # exactly 7 days before
        ("2026-01-04", 5001),    # 6 days: 50% of 10001, half up
        ("2026-01-08", 5001),    # 2 days
        ("2026-01-09", 4000),    # 1 day: first night
        ("2026-01-10", 4000),    # same day
        ("2026-01-12", 4000),    # after check-in
    ],
)
def test_cancellation_fee_tiers(cancel_date, expected):
    fee = cancellation_fee_cents(10001, 4000, "2026-01-10", cancel_date)
    assert fee == expected


def test_cancellation_fee_even_total_and_zero():
    assert cancellation_fee_cents(10000, 4000, "2026-01-10", "2026-01-05") == 5000
    assert cancellation_fee_cents(0, 0, "2026-01-10", "2026-01-10") == 0


@pytest.mark.parametrize(
    "total,first",
    [(-1, 100), (100, -1), (True, 100), (100, 10.5), ("100", 100), (MAX_CENTS + 1, 0)],
)
def test_cancellation_fee_rejects_bad_amounts(total, first):
    with pytest.raises(ValidationError):
        cancellation_fee_cents(total, first, "2026-01-10", "2026-01-01")


def test_cancellation_fee_rejects_bad_dates():
    with pytest.raises(ValidationError):
        cancellation_fee_cents(100, 100, "2026-13-10", "2026-01-01")


@pytest.mark.parametrize(
    "cents,bp,expected",
    [
        (10000, 10000, 10000),   # 100%
        (10000, 0, 0),
        (10000, 1700, 1700),     # 17% tax
        (999, 1700, 170),        # 169.83 -> 170
        (50, 100, 1),            # 0.5 -> 1 (half up)
        (49, 100, 0),            # 0.49 -> 0
        (150, 100, 2),           # 1.5 -> 2
        (0, 5000, 0),
        (-10000, 1700, -1700),
        (-50, 100, 0),           # -0.5 -> 0 (half up toward +inf)
    ],
)
def test_percent_of_cents(cents, bp, expected):
    assert percent_of_cents(cents, bp) == expected


@pytest.mark.parametrize(
    "cents,bp",
    [(True, 100), (100, True), (100.0, 100), (100, 1.5), (100, -1), ("100", 100)],
)
def test_percent_of_cents_rejects(cents, bp):
    with pytest.raises(ValidationError):
        percent_of_cents(cents, bp)


# ---------------------------------------------------------------- store


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "hotel.db") as s:
        yield s


def _seed_room(store):
    cur = store.execute(
        "INSERT INTO room_types(name, capacity, base_rate_cents) VALUES (?, ?, ?)",
        ("Double", 2, 12000),
    )
    type_id = cur.lastrowid
    cur = store.execute(
        "INSERT INTO rooms(room_type_id, number) VALUES (?, ?)", (type_id, "101")
    )
    return type_id, cur.lastrowid


def _seed_guest(store):
    cur = store.execute(
        "INSERT INTO guests(full_name) VALUES (?)", ("Demo Guest",)
    )
    return cur.lastrowid


def test_store_creates_schema_and_default_settings(store):
    tables = {
        row["name"]
        for row in store.all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {
        "settings", "room_types", "rooms", "rate_rules", "guests",
        "reservations", "charges", "payments", "housekeeping_tasks",
        "maintenance_tickets",
    } <= tables
    settings = {row["key"]: row["value"] for row in store.all("SELECT * FROM settings")}
    assert settings == {"property_name": "My Hotel", "currency": "USD", "tax_bp": "0"}
    assert store.one("PRAGMA user_version")[0] == SCHEMA_VERSION == 1
    assert store.one("PRAGMA foreign_keys")[0] == 1


def test_store_column_order_matches_spec(store):
    expected = {
        "settings": ["key", "value"],
        "room_types": ["id", "name", "capacity", "base_rate_cents", "description", "created_at"],
        "rooms": ["id", "room_type_id", "number", "floor", "status", "notes", "created_at"],
        "rate_rules": [
            "id", "room_type_id", "name", "start_date", "end_date",
            "nightly_rate_cents", "priority", "created_at",
        ],
        "guests": ["id", "full_name", "email", "phone", "country", "notes", "created_at"],
        "reservations": [
            "id", "guest_id", "room_id", "check_in", "check_out", "adults",
            "children", "status", "channel", "total_room_cents", "tax_cents",
            "deposit_cents", "cancellation_fee_cents", "first_night_cents",
            "notes", "created_at",
        ],
        "charges": [
            "id", "reservation_id", "kind", "description", "amount_cents",
            "charge_date", "voided", "created_at",
        ],
        "payments": [
            "id", "reservation_id", "amount_cents", "method", "paid_date",
            "reference", "voided", "created_at",
        ],
        "housekeeping_tasks": [
            "id", "room_id", "reservation_id", "task_date", "status",
            "assignee", "notes", "created_at",
        ],
        "maintenance_tickets": [
            "id", "room_id", "title", "priority", "status", "reported_date",
            "resolved_date", "notes", "created_at",
        ],
    }
    for table, columns in expected.items():
        actual = [row["name"] for row in store.all(f"PRAGMA table_info({table})")]
        assert actual == columns, table


def test_store_indexes_exist(store):
    indexes = {
        row["name"]
        for row in store.all("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert "idx_reservations_room_dates" in indexes
    assert "idx_reservations_status" in indexes
    assert "idx_rooms_status" in indexes
    assert "idx_charges_reservation_id" in indexes
    assert "idx_payments_reservation_id" in indexes
    assert "idx_housekeeping_status" in indexes
    assert "idx_maintenance_status" in indexes


def test_store_row_factory_and_helpers(store):
    _seed_room(store)
    row = store.one("SELECT * FROM rooms WHERE number = ?", ("101",))
    assert isinstance(row, sqlite3.Row)
    assert row["number"] == "101"
    assert row["status"] == "clean"
    assert row["floor"] == 0
    assert row["created_at"]
    assert dict(row)["number"] == "101"
    assert store.one("SELECT * FROM rooms WHERE number = ?", ("999",)) is None
    assert len(store.all("SELECT * FROM rooms")) == 1
    cursor = store.execute("UPDATE rooms SET floor = 2 WHERE number = '101'")
    assert cursor.rowcount == 1


def test_store_reopen_preserves_data_and_settings(tmp_path):
    path = tmp_path / "hotel.db"
    with Store(path) as s:
        s.execute("UPDATE settings SET value = 'Seaside Inn' WHERE key = 'property_name'")
        _seed_room(s)
    with Store(path) as s:
        assert s.one("SELECT value FROM settings WHERE key='property_name'")[0] == "Seaside Inn"
        assert s.one("SELECT COUNT(*) FROM rooms")[0] == 1
        # Defaults are seeded once, not duplicated.
        assert s.one("SELECT COUNT(*) FROM settings")[0] == 3


def test_store_memory_database():
    with Store(":memory:") as s:
        assert s.one("SELECT value FROM settings WHERE key='currency'")[0] == "USD"


def test_store_creates_parent_directories(tmp_path):
    path = tmp_path / "nested" / "deeper" / "hotel.db"
    with Store(path) as s:
        assert s.one("SELECT COUNT(*) FROM settings")[0] == 3
    assert path.exists()


def test_store_transaction_commits(store):
    with store.transaction():
        _seed_room(store)
    assert store.one("SELECT COUNT(*) FROM rooms")[0] == 1


def test_store_transaction_rolls_back_on_exception(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            _seed_room(store)
            raise RuntimeError("boom")
    assert store.one("SELECT COUNT(*) FROM rooms")[0] == 0
    assert store.one("SELECT COUNT(*) FROM room_types")[0] == 0


def test_store_nested_transaction_savepoint_rollback(store):
    with store.transaction():
        store.execute(
            "INSERT INTO room_types(name, capacity, base_rate_cents) VALUES ('A', 1, 100)"
        )
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.execute(
                    "INSERT INTO room_types(name, capacity, base_rate_cents) "
                    "VALUES ('B', 1, 100)"
                )
                raise RuntimeError("inner failure")
        # Outer transaction may continue after the inner rollback.
        store.execute(
            "INSERT INTO room_types(name, capacity, base_rate_cents) VALUES ('C', 1, 100)"
        )
    names = [row["name"] for row in store.all("SELECT name FROM room_types ORDER BY id")]
    assert names == ["A", "C"]


def test_store_nested_transaction_commit_and_outer_rollback(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            with store.transaction():
                store.execute(
                    "INSERT INTO room_types(name, capacity, base_rate_cents) "
                    "VALUES ('A', 1, 100)"
                )
            raise RuntimeError("outer failure")
    assert store.one("SELECT COUNT(*) FROM room_types")[0] == 0


def test_store_autocommit_outside_transaction(store):
    # isolation_level=None: a bare statement is committed immediately.
    assert store.conn.isolation_level is None
    _seed_room(store)
    assert not store.conn.in_transaction


def test_store_unique_constraints_case_insensitive(store):
    type_id, _room_id = _seed_room(store)
    with pytest.raises(sqlite3.IntegrityError):
        store.execute(
            "INSERT INTO room_types(name, capacity, base_rate_cents) VALUES ('double', 2, 1)"
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.execute(
            "INSERT INTO rooms(room_type_id, number) VALUES (?, '101')", (type_id,)
        )
    store.execute("INSERT INTO rooms(room_type_id, number) VALUES (?, '1A')", (type_id,))
    with pytest.raises(sqlite3.IntegrityError):
        store.execute(
            "INSERT INTO rooms(room_type_id, number) VALUES (?, '1a')", (type_id,)
        )


def test_store_foreign_keys_enforced(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.execute("INSERT INTO rooms(room_type_id, number) VALUES (999, '201')")
    type_id, room_id = _seed_room(store)
    with pytest.raises(sqlite3.IntegrityError):
        store.execute("DELETE FROM room_types WHERE id = ?", (type_id,))


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO room_types(name, capacity, base_rate_cents) VALUES ('X', 0, 100)",
        "INSERT INTO room_types(name, capacity, base_rate_cents) VALUES ('X', 1, -1)",
        "INSERT INTO rooms(room_type_id, number, status) VALUES ({t}, '9', 'messy')",
        "INSERT INTO rate_rules(room_type_id, name, start_date, end_date, "
        "nightly_rate_cents) VALUES ({t}, 'r', '2026-02-01', '2026-01-01', 100)",
        "INSERT INTO rate_rules(room_type_id, name, start_date, end_date, "
        "nightly_rate_cents) VALUES ({t}, 'r', '2026-01-01', '2026-02-01', -5)",
    ],
)
def test_store_check_constraints_room_side(store, sql):
    type_id, _room_id = _seed_room(store)
    with pytest.raises(sqlite3.IntegrityError):
        store.execute(sql.format(t=type_id))


def test_store_reservation_defaults_and_checks(store):
    _type_id, room_id = _seed_room(store)
    guest_id = _seed_guest(store)
    cur = store.execute(
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out) "
        "VALUES (?, ?, '2026-12-20', '2026-12-22')",
        (guest_id, room_id),
    )
    row = store.one("SELECT * FROM reservations WHERE id = ?", (cur.lastrowid,))
    assert row["status"] == "reserved"
    assert row["channel"] == "direct"
    assert row["adults"] == 1
    assert row["children"] == 0
    assert row["total_room_cents"] == 0
    assert row["cancellation_fee_cents"] == 0
    bad_statements = [
        # check_out must be after check_in
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out) "
        f"VALUES ({guest_id}, {room_id}, '2026-12-22', '2026-12-22')",
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out, adults) "
        f"VALUES ({guest_id}, {room_id}, '2026-12-20', '2026-12-22', 0)",
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out, status) "
        f"VALUES ({guest_id}, {room_id}, '2026-12-20', '2026-12-22', 'pending')",
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out, channel) "
        f"VALUES ({guest_id}, {room_id}, '2026-12-20', '2026-12-22', 'carrier_pigeon')",
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out, tax_cents) "
        f"VALUES ({guest_id}, {room_id}, '2026-12-20', '2026-12-22', -1)",
    ]
    for sql in bad_statements:
        with pytest.raises(sqlite3.IntegrityError):
            store.execute(sql)


def test_store_charges_and_payments_checks(store):
    _type_id, room_id = _seed_room(store)
    guest_id = _seed_guest(store)
    reservation_id = store.execute(
        "INSERT INTO reservations(guest_id, room_id, check_in, check_out) "
        "VALUES (?, ?, '2026-12-20', '2026-12-22')",
        (guest_id, room_id),
    ).lastrowid
    # Negative charge amounts are allowed (adjustments); zero is not.
    store.execute(
        "INSERT INTO charges(reservation_id, kind, amount_cents, charge_date) "
        "VALUES (?, 'other', -500, '2026-12-20')",
        (reservation_id,),
    )
    row = store.one("SELECT * FROM charges")
    assert row["amount_cents"] == -500
    assert row["voided"] == 0
    bad = [
        "INSERT INTO charges(reservation_id, kind, amount_cents, charge_date) "
        f"VALUES ({reservation_id}, 'other', 0, '2026-12-20')",
        "INSERT INTO charges(reservation_id, kind, amount_cents, charge_date) "
        f"VALUES ({reservation_id}, 'spa', 100, '2026-12-20')",
        "INSERT INTO charges(reservation_id, kind, amount_cents, charge_date, voided) "
        f"VALUES ({reservation_id}, 'other', 100, '2026-12-20', 2)",
        "INSERT INTO payments(reservation_id, amount_cents, paid_date) "
        f"VALUES ({reservation_id}, 0, '2026-12-20')",
        "INSERT INTO payments(reservation_id, amount_cents, method, paid_date) "
        f"VALUES ({reservation_id}, 100, 'barter', '2026-12-20')",
    ]
    for sql in bad:
        with pytest.raises(sqlite3.IntegrityError):
            store.execute(sql)
    store.execute(
        "INSERT INTO payments(reservation_id, amount_cents, paid_date) "
        "VALUES (?, 1000, '2026-12-20')",
        (reservation_id,),
    )
    assert store.one("SELECT method FROM payments")[0] == "card"


def test_store_housekeeping_and_maintenance_defaults(store):
    _type_id, room_id = _seed_room(store)
    store.execute(
        "INSERT INTO housekeeping_tasks(room_id, task_date) VALUES (?, '2026-12-20')",
        (room_id,),
    )
    task = store.one("SELECT * FROM housekeeping_tasks")
    assert task["status"] == "pending"
    assert task["reservation_id"] is None
    store.execute(
        "INSERT INTO maintenance_tickets(room_id, title, reported_date) "
        "VALUES (?, 'Leaky tap', '2026-12-20')",
        (room_id,),
    )
    ticket = store.one("SELECT * FROM maintenance_tickets")
    assert ticket["priority"] == "normal"
    assert ticket["status"] == "open"
    assert ticket["resolved_date"] == ""
    with pytest.raises(sqlite3.IntegrityError):
        store.execute(
            "INSERT INTO maintenance_tickets(room_id, title, priority, reported_date) "
            "VALUES (?, 'x', 'whenever', '2026-12-20')",
            (room_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.execute(
            "INSERT INTO housekeeping_tasks(room_id, task_date, status) "
            "VALUES (?, '2026-12-20', 'skipped')",
            (room_id,),
        )


def test_store_close_idempotent_and_blocks_use(tmp_path):
    store = Store(tmp_path / "hotel.db")
    store.close()
    store.close()  # second close is a no-op
    with pytest.raises(HotelDeskError):
        store.one("SELECT 1")
    with pytest.raises(HotelDeskError):
        with store.transaction():
            pass


def test_store_context_manager_closes(tmp_path):
    with Store(tmp_path / "hotel.db") as store:
        assert store.one("SELECT 1")[0] == 1
    with pytest.raises(HotelDeskError):
        store.execute("SELECT 1")


def test_store_rejects_newer_schema_version(tmp_path):
    path = tmp_path / "hotel.db"
    with Store(path):
        pass
    raw = sqlite3.connect(str(path))
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    raw.close()
    with pytest.raises(HotelDeskError):
        Store(path)


def test_store_concurrent_writers_serialize(store):
    errors = []

    def writer(prefix):
        try:
            for i in range(20):
                with store.transaction():
                    store.execute(
                        "INSERT INTO guests(full_name) VALUES (?)", (f"{prefix} {i}",)
                    )
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(f"Guest {n}",)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert store.one("SELECT COUNT(*) FROM guests")[0] == 80
