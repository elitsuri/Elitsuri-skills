"""Tests for dentaldesk.domain, dentaldesk.errors and dentaldesk.store."""

import sqlite3

import pytest

from dentaldesk import domain
from dentaldesk.errors import (
    ConflictError,
    DentalDeskError,
    NotFoundError,
    ValidationError,
)
from dentaldesk.store import TABLES, Store


# ---------------------------------------------------------------- money

@pytest.mark.parametrize(
    "text,expected",
    [
        ("0", 0),
        ("0.00", 0),
        ("0.01", 1),
        ("0.1", 10),
        ("12", 1200),
        ("12.3", 1230),
        ("12.34", 1234),
        (" 12.34 ", 1234),
        ("007.05", 705),
        ("1000000.00", 100_000_000),
        ("999999.99", 99_999_999),
    ],
)
def test_parse_money_valid(text, expected):
    assert domain.parse_money_to_cents(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "abc",
        "12a",
        "-1",
        "-0.01",
        "+12",
        "12.345",
        "12.",
        ".5",
        "1,000.00",
        "1 000",
        "12.34.56",
        "1e3",
        "NaN",
        "inf",
        "1000000.01",
        "999999999999999999",
        "12,34",
    ],
)
def test_parse_money_invalid(text):
    with pytest.raises(ValidationError):
        domain.parse_money_to_cents(text)


@pytest.mark.parametrize("value", [12, 12.34, None, True, b"12.00", ["12"]])
def test_parse_money_rejects_non_strings(value):
    with pytest.raises(ValidationError):
        domain.parse_money_to_cents(value)


@pytest.mark.parametrize(
    "cents,expected",
    [
        (0, "0.00"),
        (1, "0.01"),
        (10, "0.10"),
        (99, "0.99"),
        (100, "1.00"),
        (1234, "12.34"),
        (100_000_000, "1000000.00"),
        (-1, "-0.01"),
        (-50, "-0.50"),
        (-12345, "-123.45"),
    ],
)
def test_format_cents(cents, expected):
    assert domain.format_cents(cents) == expected


@pytest.mark.parametrize("value", [12.34, "1234", None, True, False])
def test_format_cents_rejects_non_ints(value):
    with pytest.raises(ValidationError):
        domain.format_cents(value)


@pytest.mark.parametrize("cents", [0, 5, 1234, 100_000_000])
def test_money_round_trip(cents):
    assert domain.parse_money_to_cents(domain.format_cents(cents)) == cents


# ---------------------------------------------------------------- teeth

@pytest.mark.parametrize(
    "tooth", [11, 18, 21, 28, 31, 38, 41, 48, 16, 26, 36, 46,
              51, 55, 61, 65, 71, 75, 81, 85]
)
def test_validate_tooth_valid(tooth):
    assert domain.validate_tooth(tooth) == tooth


@pytest.mark.parametrize(
    "tooth", [0, 10, 19, 20, 29, 39, 40, 49, 56, 66, 76, 86,
              50, 59, 99, -11, 100]
)
def test_validate_tooth_invalid(tooth):
    with pytest.raises(ValidationError):
        domain.validate_tooth(tooth)


@pytest.mark.parametrize("tooth", ["16", 16.0, None, True])
def test_validate_tooth_rejects_non_ints(tooth):
    with pytest.raises(ValidationError):
        domain.validate_tooth(tooth)


def test_all_fdi_teeth_count():
    assert len(domain.VALID_TEETH) == 52  # 32 permanent + 20 deciduous


# -------------------------------------------------------------- surfaces

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", ""),
        ("M", "M"),
        ("MOD", "MOD"),
        ("mod", "MOD"),
        ("MoDbL", "MODBL"),
        (" BL ", "BL"),
    ],
)
def test_validate_surfaces_valid(raw, expected):
    assert domain.validate_surfaces(raw) == expected


@pytest.mark.parametrize(
    "raw", ["X", "MM", "modm", "M O", "M-O", "123", "MODBLM"]
)
def test_validate_surfaces_invalid(raw):
    with pytest.raises(ValidationError):
        domain.validate_surfaces(raw)


def test_validate_surfaces_none_is_empty():
    assert domain.validate_surfaces(None) == ""


@pytest.mark.parametrize("raw", [5, ["M"], True])
def test_validate_surfaces_rejects_non_strings(raw):
    with pytest.raises(ValidationError):
        domain.validate_surfaces(raw)


# ----------------------------------------------------------------- dates

@pytest.mark.parametrize(
    "text", ["2026-01-05", "2024-02-29", "1999-12-31", "2026-12-19"]
)
def test_validate_date_valid(text):
    assert domain.validate_date(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "2026-02-29",   # 2026 is not a leap year
        "2026-13-01",
        "2026-00-10",
        "2026-01-32",
        "2026-1-05",
        "05-01-2026",
        "2026/01/05",
        "2026-01-05T09:00",
        "",
        "today",
    ],
)
def test_validate_date_invalid(text):
    with pytest.raises(ValidationError):
        domain.validate_date(text)


@pytest.mark.parametrize("value", [None, 20260105, True])
def test_validate_date_rejects_non_strings(value):
    with pytest.raises(ValidationError):
        domain.validate_date(value)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-01-05T09:30", "2026-01-05T09:30:00"),
        ("2026-01-05T09:30:15", "2026-01-05T09:30:15"),
        ("2026-01-05 09:30", "2026-01-05T09:30:00"),
        ("2024-02-29T23:59:59", "2024-02-29T23:59:59"),
    ],
)
def test_validate_datetime_valid(raw, expected):
    assert domain.validate_datetime(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "2026-01-05",
        "09:30",
        "2026-01-05T24:00",
        "2026-01-05T09:60",
        "2026-01-05T09:30:60",
        "2026-02-29T09:30",
        "2026-01-05T09:30+02:00",
        "2026-01-05T09:30:00.5",
        "2026-01-05T9:30",
        "",
    ],
)
def test_validate_datetime_invalid(raw):
    with pytest.raises(ValidationError):
        domain.validate_datetime(raw)


# -------------------------------------------------------------- overlaps

@pytest.mark.parametrize(
    "a,b,expected",
    [
        # Identical intervals overlap.
        (("2026-01-05T09:00", "2026-01-05T10:00"),
         ("2026-01-05T09:00", "2026-01-05T10:00"), True),
        # Partial overlap on both sides.
        (("2026-01-05T09:00", "2026-01-05T10:00"),
         ("2026-01-05T09:30", "2026-01-05T10:30"), True),
        (("2026-01-05T09:30", "2026-01-05T10:30"),
         ("2026-01-05T09:00", "2026-01-05T10:00"), True),
        # One inside the other.
        (("2026-01-05T09:00", "2026-01-05T11:00"),
         ("2026-01-05T09:30", "2026-01-05T10:00"), True),
        # Back-to-back does not overlap.
        (("2026-01-05T09:00", "2026-01-05T10:00"),
         ("2026-01-05T10:00", "2026-01-05T11:00"), False),
        (("2026-01-05T10:00", "2026-01-05T11:00"),
         ("2026-01-05T09:00", "2026-01-05T10:00"), False),
        # Disjoint.
        (("2026-01-05T09:00", "2026-01-05T10:00"),
         ("2026-01-05T11:00", "2026-01-05T12:00"), False),
        # One second of overlap counts.
        (("2026-01-05T09:00:00", "2026-01-05T10:00:00"),
         ("2026-01-05T09:59:59", "2026-01-05T11:00:00"), True),
        # Different days.
        (("2026-01-05T09:00", "2026-01-05T10:00"),
         ("2026-01-06T09:00", "2026-01-06T10:00"), False),
    ],
)
def test_overlaps(a, b, expected):
    assert domain.overlaps(a[0], a[1], b[0], b[1]) is expected


def test_overlaps_rejects_inverted_interval():
    with pytest.raises(ValidationError):
        domain.overlaps(
            "2026-01-05T10:00", "2026-01-05T09:00",
            "2026-01-05T09:00", "2026-01-05T10:00",
        )


def test_overlaps_rejects_zero_length_interval():
    with pytest.raises(ValidationError):
        domain.overlaps(
            "2026-01-05T09:00", "2026-01-05T09:00",
            "2026-01-05T09:00", "2026-01-05T10:00",
        )


def test_overlaps_rejects_garbage():
    with pytest.raises(ValidationError):
        domain.overlaps("soon", "later", "2026-01-05T09:00",
                        "2026-01-05T10:00")


# ------------------------------------------------------------ clean_text

def test_clean_text_strips():
    assert domain.clean_text("  hello  ", "name", 20) == "hello"


def test_clean_text_none_is_empty():
    assert domain.clean_text(None, "notes", 20) == ""


def test_clean_text_required():
    with pytest.raises(ValidationError):
        domain.clean_text("   ", "name", 20, required=True)
    with pytest.raises(ValidationError):
        domain.clean_text(None, "name", 20, required=True)


def test_clean_text_max_len():
    assert domain.clean_text("abc", "name", 3) == "abc"
    with pytest.raises(ValidationError):
        domain.clean_text("abcd", "name", 3)


@pytest.mark.parametrize("value", [5, 5.5, True, ["x"]])
def test_clean_text_rejects_non_strings(value):
    with pytest.raises(ValidationError):
        domain.clean_text(value, "name", 20)


# ------------------------------------------------------- ids and amounts

@pytest.mark.parametrize("value", [1, 42, 2**62])
def test_validate_id_valid(value):
    assert domain.validate_id(value) == value


@pytest.mark.parametrize("value", [0, -1, True, False, "1", 1.0, None])
def test_validate_id_invalid(value):
    with pytest.raises(ValidationError):
        domain.validate_id(value)


def test_validate_cents_bounds():
    assert domain.validate_cents(1) == 1
    assert domain.validate_cents(domain.MAX_CENTS) == domain.MAX_CENTS
    assert domain.validate_cents(0, allow_zero=True) == 0
    with pytest.raises(ValidationError):
        domain.validate_cents(0)
    with pytest.raises(ValidationError):
        domain.validate_cents(-5, allow_zero=True)
    with pytest.raises(ValidationError):
        domain.validate_cents(domain.MAX_CENTS + 1)
    with pytest.raises(ValidationError):
        domain.validate_cents(True)
    with pytest.raises(ValidationError):
        domain.validate_cents(12.5)


# ---------------------------------------------------------------- errors

def test_error_hierarchy():
    for cls in (ValidationError, NotFoundError, ConflictError):
        assert issubclass(cls, DentalDeskError)
        assert issubclass(cls, Exception)


# ----------------------------------------------------------------- store

@pytest.fixture()
def store(tmp_path):
    instance = Store(tmp_path / "clinic.db")
    yield instance
    instance.close()


def test_store_creates_all_tables(store):
    names = {
        row["name"]
        for row in store.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    for table in TABLES:
        assert table in names


def test_store_pragmas(store):
    assert store.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert store.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_store_row_factory_dict_like(store):
    store.conn.execute("INSERT INTO patients (name) VALUES ('Test Person')")
    row = store.conn.execute("SELECT * FROM patients").fetchone()
    assert row["name"] == "Test Person"
    assert dict(row)["name"] == "Test Person"


def test_store_creates_parent_directories(tmp_path):
    path = tmp_path / "nested" / "deeper" / "clinic.db"
    with Store(path) as instance:
        assert instance.conn.execute("SELECT 1").fetchone()[0] == 1
    assert path.exists()


def test_store_memory_database():
    with Store(":memory:") as instance:
        instance.conn.execute(
            "INSERT INTO dentists (name) VALUES ('Dr. Example')"
        )
        count = instance.conn.execute(
            "SELECT COUNT(*) FROM dentists"
        ).fetchone()[0]
        assert count == 1


def test_store_close_is_idempotent(tmp_path):
    instance = Store(tmp_path / "clinic.db")
    instance.close()
    instance.close()


def test_store_context_manager_closes(tmp_path):
    with Store(tmp_path / "clinic.db") as instance:
        conn = instance.conn
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_store_reopen_keeps_data(tmp_path):
    path = tmp_path / "clinic.db"
    with Store(path) as instance:
        instance.conn.execute(
            "INSERT INTO patients (name) VALUES ('Persistent Person')"
        )
    with Store(path) as instance:
        names = [
            row["name"]
            for row in instance.conn.execute("SELECT name FROM patients")
        ]
        assert names == ["Persistent Person"]


def test_transaction_commits(store):
    with store.transaction():
        store.conn.execute(
            "INSERT INTO patients (name) VALUES ('Committed Person')"
        )
    count = store.conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    assert count == 1


def test_transaction_rolls_back_on_error(store):
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.conn.execute(
                "INSERT INTO patients (name) VALUES ('Rolled Back')"
            )
            raise RuntimeError("boom")
    count = store.conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    assert count == 0


def test_nested_transaction_inner_rollback_keeps_outer(store):
    with store.transaction():
        store.conn.execute(
            "INSERT INTO patients (name) VALUES ('Outer Person')"
        )
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.conn.execute(
                    "INSERT INTO patients (name) VALUES ('Inner Person')"
                )
                raise RuntimeError("boom")
    names = [
        row["name"]
        for row in store.conn.execute("SELECT name FROM patients")
    ]
    assert names == ["Outer Person"]


def test_transaction_uses_begin_immediate(store, tmp_path):
    # A second connection must not be able to start a write transaction
    # while the first holds BEGIN IMMEDIATE.
    other = Store(tmp_path / "clinic.db")
    try:
        other.conn.execute("PRAGMA busy_timeout = 100")
        with store.transaction():
            with pytest.raises(sqlite3.OperationalError):
                other.conn.execute("BEGIN IMMEDIATE")
    finally:
        other.close()


def test_foreign_keys_enforced(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO appointments"
            " (patient_id, dentist_id, start_at, end_at)"
            " VALUES (999, 999, '2026-01-05T09:00:00',"
            "         '2026-01-05T10:00:00')"
        )


def test_unique_patient_email_case_insensitive(store):
    store.conn.execute(
        "INSERT INTO patients (name, email)"
        " VALUES ('First Person', 'person@example.com')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO patients (name, email)"
            " VALUES ('Second Person', 'PERSON@example.com')"
        )


def test_empty_patient_emails_can_repeat(store):
    store.conn.execute(
        "INSERT INTO patients (name, email) VALUES ('One Person', '')"
    )
    store.conn.execute(
        "INSERT INTO patients (name, email) VALUES ('Two Person', '')"
    )
    count = store.conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    assert count == 2


def test_unique_supply_name_case_insensitive(store):
    store.conn.execute("INSERT INTO supplies (name) VALUES ('Gloves')")
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute("INSERT INTO supplies (name) VALUES ('GLOVES')")


def test_appointment_status_check_constraint(store):
    store.conn.execute("INSERT INTO patients (name) VALUES ('P Person')")
    store.conn.execute("INSERT INTO dentists (name) VALUES ('D Person')")
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO appointments"
            " (patient_id, dentist_id, start_at, end_at, status)"
            " VALUES (1, 1, '2026-01-05T09:00:00',"
            "         '2026-01-05T10:00:00', 'bogus')"
        )
