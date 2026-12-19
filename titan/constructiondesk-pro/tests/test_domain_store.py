"""Tests for constructiondesk.domain, errors and store."""

import os
import sqlite3
import stat
import sys
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from constructiondesk import domain  # noqa: E402
from constructiondesk.errors import (  # noqa: E402
    ConflictError,
    ConstructionDeskError,
    NotFoundError,
    ValidationError,
)
from constructiondesk.store import TABLES, Store  # noqa: E402


# -- parse_money_to_cents -------------------------------------------------

@pytest.mark.parametrize("text,cents", [
    ("0", 0), ("0.00", 0), ("1", 100), ("12.3", 1230),
    ("12.34", 1234), (" 12.34 ", 1234), ("0007.05", 705),
    ("-12.34", -1234), ("-0.50", -50), ("10000000000.00", 10**12),
])
def test_parse_money_ok(text, cents):
    assert domain.parse_money_to_cents(text) == cents


@pytest.mark.parametrize("bad", [
    "", " ", "abc", "12.345", "1,234.56", "12.", ".5", "+12",
    "1e3", "--12", "12.34.5", "10000000000.01", "99999999999999",
    "-10000000000.01", "12,34", "$12.00",
])
def test_parse_money_rejects_bad_strings(bad):
    with pytest.raises(ValidationError):
        domain.parse_money_to_cents(bad)


@pytest.mark.parametrize("bad", [12.34, 12, 0, True, False, None, b"12.34",
                                 Decimal("12.34")])
def test_parse_money_rejects_non_strings(bad):
    with pytest.raises(ValidationError):
        domain.parse_money_to_cents(bad)


@pytest.mark.parametrize("cents,text", [
    (0, "0.00"), (5, "0.05"), (50, "0.50"), (1234, "12.34"),
    (-50, "-0.50"), (-123456, "-1234.56"), (10**12, "10000000000.00"),
])
def test_format_cents(cents, text):
    assert domain.format_cents(cents) == text
    assert domain.parse_money_to_cents(text) == cents


@pytest.mark.parametrize("bad", [12.34, "1234", True, None])
def test_format_cents_rejects(bad):
    with pytest.raises(ValidationError):
        domain.format_cents(bad)


# -- quantities -------------------------------------------------------------

@pytest.mark.parametrize("value,milli", [
    ("12", 12000), ("12.5", 12500), ("12.125", 12125), ("0.001", 1),
    (" 3.25 ", 3250), (7, 7000), (Decimal("2.5"), 2500),
    (Decimal("2.500"), 2500), ("1000000000", 10**12),
])
def test_parse_qty_ok(value, milli):
    assert domain.parse_qty_to_milli(value) == milli


@pytest.mark.parametrize("bad", [
    "", "abc", "1.2345", "-1", "1,5", ".5", "5.", 1.5, True, None,
    Decimal("1.2345"), Decimal("NaN"), Decimal("Infinity"),
    "1000000000.001", -3, "0", "0.000", 0, Decimal("0"),
])
def test_parse_qty_rejects(bad):
    with pytest.raises(ValidationError):
        domain.parse_qty_to_milli(bad)


def test_parse_qty_allow_zero():
    assert domain.parse_qty_to_milli("0", allow_zero=True) == 0
    assert domain.parse_qty_to_milli(0, allow_zero=True) == 0


@pytest.mark.parametrize("milli,text", [
    (0, "0"), (12000, "12"), (12500, "12.5"), (12125, "12.125"),
    (1, "0.001"), (1010, "1.01"), (-2500, "-2.5"),
])
def test_format_milli(milli, text):
    assert domain.format_milli(milli) == text
    assert domain.format_qty(milli) == text


@pytest.mark.parametrize("bad", [1.5, "12", True, None])
def test_format_milli_rejects(bad):
    with pytest.raises(ValidationError):
        domain.format_milli(bad)


# -- dates ------------------------------------------------------------------

@pytest.mark.parametrize("value", ["2026-01-05", "2000-01-01",
                                   "2100-12-31", "2024-02-29"])
def test_validate_date_ok(value):
    assert domain.validate_date(value) == value


def test_validate_date_accepts_date_object_and_strips():
    assert domain.validate_date(date(2026, 3, 4)) == "2026-03-04"
    assert domain.validate_date(" 2026-03-04 ") == "2026-03-04"


@pytest.mark.parametrize("bad", [
    "", "2026-13-01", "2026-02-30", "2023-02-29", "1999-12-31",
    "2101-01-01", "05/01/2026", "2026-1-5", "20260105", None, 20260105,
    True,
])
def test_validate_date_rejects(bad):
    with pytest.raises(ValidationError):
        domain.validate_date(bad)


# -- clean_text ---------------------------------------------------------------

def test_clean_text_strips_and_defaults_required():
    assert domain.clean_text("  hello ", "name") == "hello"
    with pytest.raises(ValidationError):
        domain.clean_text("", "name")
    with pytest.raises(ValidationError):
        domain.clean_text(None, "name")
    assert domain.clean_text(None, "name", required=False) == ""
    assert domain.clean_text("", "name", required=False) == ""


def test_clean_text_max_len():
    assert domain.clean_text("abc", "name", max_len=3) == "abc"
    with pytest.raises(ValidationError):
        domain.clean_text("abcd", "name", max_len=3)


def test_clean_text_positional_max_len_compatibility():
    assert domain.clean_text("abc", "name", 3) == "abc"
    assert domain.clean_text("", "name", 3) == ""
    with pytest.raises(ValidationError):
        domain.clean_text("abcd", "name", 3)


@pytest.mark.parametrize("bad", [123, 1.5, True, ["x"], b"x"])
def test_clean_text_rejects_non_strings(bad):
    with pytest.raises(ValidationError):
        domain.clean_text(bad, "name", required=False)


@pytest.mark.parametrize("bad", ["a\nb", "a\tb", "a\x1bb", "a\x7fb"])
def test_clean_text_rejects_control_characters(bad):
    with pytest.raises(ValidationError):
        domain.clean_text(bad, "name")


# -- ids, cents, percent -------------------------------------------------------

@pytest.mark.parametrize("value", [1, 42, 2**63 - 1])
def test_validate_id_ok(value):
    assert domain.validate_id(value) == value


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.0, "1", None,
                                 2**63])
def test_validate_id_rejects(bad):
    with pytest.raises(ValidationError):
        domain.validate_id(bad, "project_id")


def test_validate_cents_rules():
    assert domain.validate_cents(1, "amount_cents") == 1
    assert domain.validate_cents(10**12, "amount_cents") == 10**12
    assert domain.validate_cents(0, "x", allow_zero=True) == 0
    assert domain.validate_cents(-5, "x", allow_negative=True) == -5
    assert domain.validate_cents(
        0, "x", allow_zero=True, allow_negative=True) == 0
    for kwargs, value in [
            ({}, 0), ({}, -1), ({"allow_negative": True}, 0),
            ({"allow_zero": True}, -1), ({}, 10**12 + 1),
            ({"allow_negative": True}, -(10**12 + 1))]:
        with pytest.raises(ValidationError):
            domain.validate_cents(value, "x", **kwargs)


@pytest.mark.parametrize("bad", [1.5, "100", True, None])
def test_validate_cents_rejects_non_ints(bad):
    with pytest.raises(ValidationError):
        domain.validate_cents(bad, "x")


@pytest.mark.parametrize("value", [0, 1, 50, 100])
def test_validate_percent_ok(value):
    assert domain.validate_percent(value) == value


@pytest.mark.parametrize("bad", [-1, 101, 50.0, "50", True, None])
def test_validate_percent_rejects(bad):
    with pytest.raises(ValidationError):
        domain.validate_percent(bad)


# -- errors -------------------------------------------------------------------

def test_error_hierarchy():
    for cls in (ValidationError, NotFoundError, ConflictError):
        assert issubclass(cls, ConstructionDeskError)
        assert issubclass(cls, Exception)


# -- store ----------------------------------------------------------------------

def test_store_memory_schema_and_pragmas():
    store = Store(":memory:")
    try:
        names = {row[0] for row in store.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert set(TABLES) <= names
        assert store.conn.execute(
            "PRAGMA foreign_keys").fetchone()[0] == 1
        assert store.conn.execute(
            "PRAGMA user_version").fetchone()[0] == 1
        assert isinstance(store.lock, type(threading.RLock()))
    finally:
        store.close()


def test_store_file_permissions_0600(tmp_path):
    path = tmp_path / "nested" / "desk.db"
    store = Store(path)
    try:
        store.conn.execute(
            "INSERT INTO clients (name) VALUES ('Acme')")
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert mode == 0o600
    finally:
        store.close()
    # Reopening keeps data and permissions.
    store = Store(str(path))
    try:
        assert store.conn.execute(
            "SELECT name FROM clients").fetchone()[0] == "Acme"
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    finally:
        store.close()


def test_store_foreign_keys_enforced():
    store = Store(":memory:")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            store.conn.execute(
                "INSERT INTO projects (client_id, name, contract_cents)"
                " VALUES (999, 'Ghost', 100)")
    finally:
        store.close()


def test_store_transaction_commits_and_rolls_back():
    store = Store(":memory:")
    try:
        with store.transaction() as conn:
            conn.execute("INSERT INTO clients (name) VALUES ('Kept')")
        with pytest.raises(RuntimeError):
            with store.transaction() as conn:
                conn.execute(
                    "INSERT INTO clients (name) VALUES ('Dropped')")
                raise RuntimeError("boom")
        names = [row[0] for row in store.conn.execute(
            "SELECT name FROM clients ORDER BY id")]
        assert names == ["Kept"]
    finally:
        store.close()


def test_store_nested_transaction_savepoint_rollback():
    store = Store(":memory:")
    try:
        with store.transaction() as conn:
            conn.execute("INSERT INTO clients (name) VALUES ('Outer')")
            with pytest.raises(RuntimeError):
                with store.transaction() as inner:
                    inner.execute(
                        "INSERT INTO clients (name) VALUES ('Inner')")
                    raise RuntimeError("boom")
            conn.execute("INSERT INTO clients (name) VALUES ('After')")
        names = [row[0] for row in store.conn.execute(
            "SELECT name FROM clients ORDER BY id")]
        assert names == ["Outer", "After"]
    finally:
        store.close()


def test_store_read_transaction_snapshot():
    store = Store(":memory:")
    try:
        with store.transaction() as conn:
            conn.execute("INSERT INTO clients (name) VALUES ('One')")
        with store.read_transaction() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM clients").fetchone()[0] == 1
        # Nested inside a write transaction it is a no-op wrapper.
        with store.transaction():
            with store.read_transaction() as conn:
                assert conn.execute(
                    "SELECT COUNT(*) FROM clients").fetchone()[0] == 1
    finally:
        store.close()


def test_store_close_idempotent_and_blocks_transactions():
    store = Store(":memory:")
    store.close()
    store.close()
    with pytest.raises(ConstructionDeskError):
        with store.transaction():
            pass


def test_store_context_manager():
    with Store(":memory:") as store:
        store.conn.execute("INSERT INTO clients (name) VALUES ('Ctx')")
    with pytest.raises(ConstructionDeskError):
        with store.transaction():
            pass


def test_store_migration_adds_missing_columns(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute(
        "CREATE TABLE clients (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT NOT NULL)")
    raw.execute("INSERT INTO clients (name) VALUES ('Legacy Co')")
    raw.execute(
        "CREATE TABLE projects (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " client_id INTEGER NOT NULL REFERENCES clients (id),"
        " name TEXT NOT NULL)")
    raw.execute(
        "INSERT INTO projects (client_id, name) VALUES (1, 'Old job')")
    raw.commit()
    raw.close()

    store = Store(path)
    try:
        client = dict(store.conn.execute(
            "SELECT * FROM clients").fetchone())
        assert client["name"] == "Legacy Co"
        assert client["email"] == ""
        project = dict(store.conn.execute(
            "SELECT * FROM projects").fetchone())
        assert project["status"] == "planned"
        assert project["contract_cents"] == 0
    finally:
        store.close()
    # Migrating again is a no-op.
    store = Store(path)
    try:
        assert store.conn.execute(
            "SELECT COUNT(*) FROM clients").fetchone()[0] == 1
    finally:
        store.close()


def test_store_lock_is_reentrant_across_transactions():
    store = Store(":memory:")
    try:
        with store.lock:
            with store.transaction() as conn:
                conn.execute(
                    "INSERT INTO clients (name) VALUES ('Locked')")
        assert store.conn.execute(
            "SELECT COUNT(*) FROM clients").fetchone()[0] == 1
    finally:
        store.close()
