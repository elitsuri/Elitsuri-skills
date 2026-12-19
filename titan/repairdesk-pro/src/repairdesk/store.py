"""SQLite storage layer for RepairDesk Pro.

The store owns the schema and plain CRUD. It performs only minimal
validation (types and bounds via :mod:`repairdesk.domain`, existence of
referenced rows, uniqueness); business rules such as status transitions,
capacity checks, and archive guards live in the service layer.

Conventions:

- Rows are returned as plain ``dict`` objects; boolean columns are the
  integers 0/1 exactly as stored.
- Foreign keys are enforced (``PRAGMA foreign_keys = ON``).
- Unique indexes: customer email (case-insensitive, non-empty only),
  part SKU (case-insensitive), device serial (non-empty only), and the
  ``ticket_parts`` primary key ``(ticket_id, part_id)``.
- Uniqueness violations raise :class:`ConflictError`; references to
  missing rows raise :class:`NotFoundError`; bad input raises
  :class:`ValidationError`.
- The connection runs in autocommit mode. Use :meth:`Store.transaction`
  to group several writes atomically; nested transactions use savepoints.
  A re-entrant lock serializes access so one Store can be shared between
  threads (e.g. the local web UI).
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from . import domain
from .errors import (
    ConflictError,
    DatabaseBusyError,
    NotFoundError,
    ValidationError,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    email_norm TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);

CREATE TABLE IF NOT EXISTS technicians (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    specialty TEXT NOT NULL DEFAULT '',
    max_open_tickets INTEGER NOT NULL DEFAULT 20
        CHECK (max_open_tickets BETWEEN 1 AND 200),
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers (id),
    kind TEXT NOT NULL,
    brand TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    serial TEXT NOT NULL DEFAULT '',
    serial_norm TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_devices_customer ON devices (customer_id);

CREATE TABLE IF NOT EXISTS parts (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL,
    sku_norm TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    unit_price_cents INTEGER NOT NULL
        CHECK (unit_price_cents BETWEEN 0 AND 100000000),
    stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    reorder_level INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY,
    device_id INTEGER NOT NULL REFERENCES devices (id),
    technician_id INTEGER REFERENCES technicians (id),
    issue TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'normal'
        CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    status TEXT NOT NULL DEFAULT 'received'
        CHECK (status IN ('received', 'diagnosing', 'awaiting_approval',
                          'in_repair', 'quality_check', 'ready',
                          'delivered', 'cancelled')),
    received_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    estimate_cents INTEGER
        CHECK (estimate_cents IS NULL
               OR estimate_cents BETWEEN 0 AND 100000000),
    estimate_approved INTEGER NOT NULL DEFAULT 0
        CHECK (estimate_approved IN (0, 1)),
    labor_cents INTEGER NOT NULL DEFAULT 0
        CHECK (labor_cents BETWEEN 0 AND 100000000),
    warranty_days INTEGER NOT NULL DEFAULT 90
        CHECK (warranty_days BETWEEN 0 AND 3650),
    delivered_on TEXT,
    warranty_of_ticket_id INTEGER REFERENCES tickets (id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tickets_device ON tickets (device_id);
CREATE INDEX IF NOT EXISTS idx_tickets_technician ON tickets (technician_id);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets (status);

CREATE TABLE IF NOT EXISTS ticket_parts (
    ticket_id INTEGER NOT NULL REFERENCES tickets (id),
    part_id INTEGER NOT NULL REFERENCES parts (id),
    qty INTEGER NOT NULL CHECK (qty BETWEEN 1 AND 100000),
    unit_price_cents INTEGER NOT NULL
        CHECK (unit_price_cents BETWEEN 0 AND 100000000),
    stock_returned INTEGER NOT NULL DEFAULT 0
        CHECK (stock_returned IN (0, 1)),
    PRIMARY KEY (ticket_id, part_id)
);
CREATE INDEX IF NOT EXISTS idx_ticket_parts_part ON ticket_parts (part_id);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets (id),
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND 100000000),
    paid_on TEXT NOT NULL,
    method TEXT NOT NULL
        CHECK (method IN ('cash', 'card', 'transfer', 'other')),
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_payments_ticket ON payments (ticket_id);

CREATE TABLE IF NOT EXISTS ticket_events (
    id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets (id),
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ticket_events_ticket
    ON ticket_events (ticket_id);
"""

_TABLES = {
    "customers": "customers",
    "technicians": "technicians",
    "devices": "devices",
    "parts": "parts",
    "tickets": "tickets",
    "ticket_parts": "ticket_parts",
    "payments": "payments",
    "ticket_events": "ticket_events",
    "events": "ticket_events",
}

Validator = Callable[[Any], Any]

# Case-insensitive uniqueness (including non-ASCII, where SQLite lower()
# is ASCII-only) is enforced on Python-casefolded shadow columns.
_NORM_COLUMNS = {
    "customers": ("email", "email_norm"),
    "devices": ("serial", "serial_norm"),
    "parts": ("sku", "sku_norm"),
}


class Store:
    """A RepairDesk database backed by a single SQLite file.

    ``path`` may be a filesystem path or ``":memory:"``. The schema is
    created on open; :meth:`init_schema` is idempotent and safe to call
    again (the CLI ``init`` command does).
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            parent = Path(self.path).expanduser().parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 10000")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self.init_schema()

    # -- lifecycle -------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def init_schema(self) -> None:
        """Create tables and indexes if missing. Idempotent.

        Also migrates pre-existing databases: adds the ``*_norm``
        casefold shadow columns when absent, backfills them in Python
        (SQLite ``lower()`` is ASCII-only), and creates unique partial
        indexes on them. If a legacy database already contains
        casefold-duplicates, index creation is skipped rather than
        making the database unopenable; the Python-side checks in the
        add/update paths still reject new duplicates.
        """
        with self._lock:
            try:
                self._conn.executescript(_SCHEMA)
                for table, (column, norm) in _NORM_COLUMNS.items():
                    columns = {
                        row[1]
                        for row in self._conn.execute(
                            f"PRAGMA table_info({table})"
                        )
                    }
                    if norm not in columns:
                        self._conn.execute(
                            f"ALTER TABLE {table} ADD COLUMN {norm}"
                            " TEXT NOT NULL DEFAULT ''"
                        )
                    rows = self._conn.execute(
                        f"SELECT id, {column}, {norm} FROM {table}"
                    ).fetchall()
                    for record_id, value, current in rows:
                        expected = (value or "").casefold()
                        if current != expected:
                            self._conn.execute(
                                f"UPDATE {table} SET {norm} = ? WHERE id = ?",
                                (expected, record_id),
                            )
                    try:
                        self._conn.execute(
                            f"CREATE UNIQUE INDEX IF NOT EXISTS"
                            f" idx_{table}_{norm}_unique"
                            f" ON {table} ({norm}) WHERE {norm} <> ''"
                        )
                    except sqlite3.IntegrityError:
                        # Legacy casefold-duplicates: keep the DB openable.
                        pass
            except sqlite3.OperationalError as exc:
                raise self._map_operational(exc) from exc

    @contextmanager
    def transaction(self) -> Iterator["Store"]:
        """Group writes atomically.

        The outermost transaction issues ``BEGIN IMMEDIATE`` and commits
        on success / rolls back on any exception. Nested transactions use
        savepoints, so service code can wrap store calls that themselves
        open a transaction.
        """
        with self._lock:
            depth = self._tx_depth
            savepoint = f"repairdesk_sp_{depth}"
            try:
                if depth == 0:
                    self._conn.execute("BEGIN IMMEDIATE")
                else:
                    self._conn.execute(f"SAVEPOINT {savepoint}")
            except sqlite3.OperationalError as exc:
                raise self._map_operational(exc) from exc
            self._tx_depth = depth + 1
            try:
                yield self
            except BaseException:
                self._tx_depth = depth
                try:
                    if depth == 0:
                        self._conn.execute("ROLLBACK")
                    else:
                        self._conn.execute(
                            f"ROLLBACK TO SAVEPOINT {savepoint}")
                        self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                except sqlite3.OperationalError:
                    pass  # original exception is the one that matters
                raise
            else:
                self._tx_depth = depth
                try:
                    if depth == 0:
                        self._conn.execute("COMMIT")
                    else:
                        self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                except sqlite3.OperationalError as exc:
                    raise self._map_operational(exc) from exc

    # -- low-level helpers -------------------------------------------------

    @staticmethod
    def _map_operational(exc: sqlite3.OperationalError) -> Exception:
        message = str(exc).lower()
        if "locked" in message or "busy" in message:
            return DatabaseBusyError(
                "the database is busy (locked by another connection); "
                "please retry"
            )
        return exc

    def _execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        try:
            return self._conn.execute(sql, params)
        except sqlite3.OperationalError as exc:
            raise self._map_operational(exc) from exc
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "UNIQUE constraint failed" in message:
                raise ConflictError(
                    "a record with the same unique value already exists"
                ) from exc
            if "FOREIGN KEY constraint failed" in message:
                raise NotFoundError("a referenced record does not exist") from exc
            raise ValidationError(f"invalid record: {message}") from exc

    @staticmethod
    def _public(row: sqlite3.Row) -> dict:
        # *_norm shadow columns are an internal uniqueness mechanism.
        return {k: row[k] for k in row.keys() if not k.endswith("_norm")}

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        with self._lock:
            row = self._execute(sql, params).fetchone()
            return self._public(row) if row is not None else None

    def _all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [self._public(row)
                    for row in self._execute(sql, params).fetchall()]

    def _insert(self, sql: str, params: tuple) -> int:
        with self._lock:
            cursor = self._execute(sql, params)
            return int(cursor.lastrowid)

    @staticmethod
    def _check_id(value: Any, field: str = "id") -> int:
        return domain.validate_int(
            value, field, min_value=1, max_value=domain.MAX_ID)

    def _require(self, table: str, record_id: Any, label: str) -> dict:
        record_id = self._check_id(record_id, f"{label}_id")
        row = self._one(f"SELECT * FROM {table} WHERE id = ?", (record_id,))
        if row is None:
            raise NotFoundError(f"{label} {record_id} not found")
        return row

    def _update(
        self,
        table: str,
        label: str,
        record_id: Any,
        fields: dict[str, Any],
        validators: dict[str, Validator],
    ) -> dict:
        """Validate and apply a partial update; returns the fresh row."""
        record_id = self._check_id(record_id, f"{label}_id")
        if not fields:
            raise ValidationError("no fields to update")
        unknown = sorted(set(fields) - set(validators))
        if unknown:
            raise ValidationError(
                f"unknown {label} field(s): {', '.join(unknown)}"
            )
        with self.transaction():
            cleaned = {
                name: validators[name](value)
                for name, value in fields.items()
            }
            norm_pair = _NORM_COLUMNS.get(table)
            if norm_pair and norm_pair[0] in cleaned:
                column, norm = norm_pair
                norm_value = (cleaned[column] or "").casefold()
                if norm_value:
                    clash = self._one(
                        f"SELECT id FROM {table}"
                        f" WHERE {norm} = ? AND id <> ?",
                        (norm_value, record_id),
                    )
                    if clash is not None:
                        raise ConflictError(
                            "a record with the same unique value "
                            "already exists"
                        )
                cleaned[norm] = norm_value
            if table == "tickets":
                cleaned["updated_at"] = domain.now_iso()
            assignments = ", ".join(f"{name} = ?" for name in cleaned)
            cursor = self._execute(
                f"UPDATE {table} SET {assignments} WHERE id = ?",
                (*cleaned.values(), record_id),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(f"{label} {record_id} not found")
            return self._require(table, record_id, label)

    def count(self, table: str) -> int:
        """Row count for a known table (``events`` aliases ticket_events)."""
        real = _TABLES.get(str(table).lower())
        if real is None:
            raise ValidationError(f"unknown table: {table}")
        row = self._one(f"SELECT COUNT(*) AS n FROM {real}")
        return int(row["n"]) if row else 0

    # -- customers ---------------------------------------------------------

    def add_customer(self, name: str, email: str = "", phone: str = "") -> int:
        name = domain.clean_text(name, "name", required=True,
                                 max_length=domain.MAX_NAME_LENGTH)
        email = domain.clean_email(email)
        phone = domain.clean_phone(phone)
        with self.transaction():
            if email and self.find_customer_by_email(email) is not None:
                raise ConflictError(
                    "a record with the same unique value already exists")
            return self._insert(
                "INSERT INTO customers (name, email, email_norm, phone)"
                " VALUES (?, ?, ?, ?)",
                (name, email, email.casefold(), phone),
            )

    def get_customer(self, customer_id: int) -> dict | None:
        return self._one("SELECT * FROM customers WHERE id = ?",
                         (self._check_id(customer_id, "customer_id"),))

    def list_customers(self, include_archived: bool = False) -> list[dict]:
        sql = "SELECT * FROM customers"
        if not include_archived:
            sql += " WHERE archived = 0"
        return self._all(sql + " ORDER BY id")

    def update_customer(self, customer_id: int, **fields: Any) -> dict:
        return self._update("customers", "customer", customer_id, fields, {
            "name": lambda v: domain.clean_text(
                v, "name", required=True, max_length=domain.MAX_NAME_LENGTH),
            "email": domain.clean_email,
            "phone": domain.clean_phone,
            "archived": lambda v: domain.validate_bool(v, "archived"),
        })

    def find_customer_by_email(self, email: str) -> dict | None:
        email = domain.clean_email(email)
        if not email:
            return None
        return self._one(
            "SELECT * FROM customers WHERE email_norm = ?",
            (email.casefold(),),
        )

    # -- technicians ---------------------------------------------------------

    def add_technician(
        self,
        name: str,
        specialty: str = "",
        max_open_tickets: int = domain.DEFAULT_MAX_OPEN_TICKETS,
    ) -> int:
        name = domain.clean_text(name, "name", required=True,
                                 max_length=domain.MAX_NAME_LENGTH)
        specialty = domain.clean_text(specialty, "specialty",
                                      max_length=domain.MAX_NAME_LENGTH)
        max_open_tickets = domain.validate_int(
            max_open_tickets, "max_open_tickets",
            min_value=domain.MIN_MAX_OPEN_TICKETS,
            max_value=domain.MAX_MAX_OPEN_TICKETS,
        )
        return self._insert(
            "INSERT INTO technicians (name, specialty, max_open_tickets)"
            " VALUES (?, ?, ?)",
            (name, specialty, max_open_tickets),
        )

    def get_technician(self, technician_id: int) -> dict | None:
        return self._one("SELECT * FROM technicians WHERE id = ?",
                         (self._check_id(technician_id, "technician_id"),))

    def list_technicians(self, include_archived: bool = False) -> list[dict]:
        sql = "SELECT * FROM technicians"
        if not include_archived:
            sql += " WHERE archived = 0"
        return self._all(sql + " ORDER BY id")

    def update_technician(self, technician_id: int, **fields: Any) -> dict:
        return self._update("technicians", "technician", technician_id, fields, {
            "name": lambda v: domain.clean_text(
                v, "name", required=True, max_length=domain.MAX_NAME_LENGTH),
            "specialty": lambda v: domain.clean_text(
                v, "specialty", max_length=domain.MAX_NAME_LENGTH),
            "max_open_tickets": lambda v: domain.validate_int(
                v, "max_open_tickets",
                min_value=domain.MIN_MAX_OPEN_TICKETS,
                max_value=domain.MAX_MAX_OPEN_TICKETS),
            "archived": lambda v: domain.validate_bool(v, "archived"),
        })

    # -- devices -------------------------------------------------------------

    def add_device(
        self,
        customer_id: int,
        kind: str,
        brand: str = "",
        model: str = "",
        serial: str = "",
    ) -> int:
        kind = domain.clean_text(kind, "kind", required=True,
                                 max_length=domain.MAX_KIND_LENGTH)
        brand = domain.clean_text(brand, "brand",
                                  max_length=domain.MAX_NAME_LENGTH)
        model = domain.clean_text(model, "model",
                                  max_length=domain.MAX_NAME_LENGTH)
        serial = domain.clean_text(serial, "serial",
                                   max_length=domain.MAX_SERIAL_LENGTH)
        with self.transaction():
            customer = self._require("customers", customer_id, "customer")
            if serial and self.find_device_by_serial(serial) is not None:
                raise ConflictError(
                    "a record with the same unique value already exists")
            return self._insert(
                "INSERT INTO devices (customer_id, kind, brand, model,"
                " serial, serial_norm) VALUES (?, ?, ?, ?, ?, ?)",
                (int(customer["id"]), kind, brand, model, serial,
                 serial.casefold()),
            )

    def get_device(self, device_id: int) -> dict | None:
        return self._one("SELECT * FROM devices WHERE id = ?",
                         (self._check_id(device_id, "device_id"),))

    def list_devices(
        self, customer_id: int | None = None, include_archived: bool = False
    ) -> list[dict]:
        clauses, params = [], []
        if customer_id is not None:
            clauses.append("customer_id = ?")
            params.append(self._check_id(customer_id, "customer_id"))
        if not include_archived:
            clauses.append("archived = 0")
        sql = "SELECT * FROM devices"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return self._all(sql + " ORDER BY id", tuple(params))

    def update_device(self, device_id: int, **fields: Any) -> dict:
        def customer_ref(value: Any) -> int:
            return int(self._require("customers", value, "customer")["id"])

        return self._update("devices", "device", device_id, fields, {
            "customer_id": customer_ref,
            "kind": lambda v: domain.clean_text(
                v, "kind", required=True, max_length=domain.MAX_KIND_LENGTH),
            "brand": lambda v: domain.clean_text(
                v, "brand", max_length=domain.MAX_NAME_LENGTH),
            "model": lambda v: domain.clean_text(
                v, "model", max_length=domain.MAX_NAME_LENGTH),
            "serial": lambda v: domain.clean_text(
                v, "serial", max_length=domain.MAX_SERIAL_LENGTH),
            "archived": lambda v: domain.validate_bool(v, "archived"),
        })

    def find_device_by_serial(self, serial: str) -> dict | None:
        serial = domain.clean_text(serial, "serial",
                                   max_length=domain.MAX_SERIAL_LENGTH)
        if not serial:
            return None
        return self._one(
            "SELECT * FROM devices WHERE serial_norm = ?",
            (serial.casefold(),),
        )

    # -- parts -----------------------------------------------------------------

    def add_part(
        self,
        sku: str,
        name: str,
        unit_price_cents: int,
        stock_qty: int = 0,
        reorder_level: int = 0,
    ) -> int:
        sku = domain.clean_text(sku, "sku", required=True,
                                max_length=domain.MAX_SKU_LENGTH)
        name = domain.clean_text(name, "name", required=True,
                                 max_length=domain.MAX_NAME_LENGTH)
        unit_price_cents = domain.validate_money_cents(
            unit_price_cents, "unit_price_cents")
        stock_qty = domain.validate_int(stock_qty, "stock_qty", min_value=0,
                                        max_value=domain.MAX_STOCK_QTY)
        reorder_level = domain.validate_int(
            reorder_level, "reorder_level", min_value=0,
            max_value=domain.MAX_STOCK_QTY)
        with self.transaction():
            if self.find_part_by_sku(sku) is not None:
                raise ConflictError(
                    "a record with the same unique value already exists")
            return self._insert(
                "INSERT INTO parts (sku, sku_norm, name,"
                " unit_price_cents, stock_qty, reorder_level)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (sku, sku.casefold(), name, unit_price_cents, stock_qty,
                 reorder_level),
            )

    def get_part(self, part_id: int) -> dict | None:
        return self._one("SELECT * FROM parts WHERE id = ?",
                         (self._check_id(part_id, "part_id"),))

    def list_parts(self, include_archived: bool = False) -> list[dict]:
        sql = "SELECT * FROM parts"
        if not include_archived:
            sql += " WHERE archived = 0"
        return self._all(sql + " ORDER BY id")

    def update_part(self, part_id: int, **fields: Any) -> dict:
        return self._update("parts", "part", part_id, fields, {
            "sku": lambda v: domain.clean_text(
                v, "sku", required=True, max_length=domain.MAX_SKU_LENGTH),
            "name": lambda v: domain.clean_text(
                v, "name", required=True, max_length=domain.MAX_NAME_LENGTH),
            "unit_price_cents": lambda v: domain.validate_money_cents(
                v, "unit_price_cents"),
            "stock_qty": lambda v: domain.validate_int(
                v, "stock_qty", min_value=0, max_value=domain.MAX_STOCK_QTY),
            "reorder_level": lambda v: domain.validate_int(
                v, "reorder_level", min_value=0,
                max_value=domain.MAX_STOCK_QTY),
            "archived": lambda v: domain.validate_bool(v, "archived"),
        })

    def find_part_by_sku(self, sku: str) -> dict | None:
        sku = domain.clean_text(sku, "sku", max_length=domain.MAX_SKU_LENGTH)
        if not sku:
            return None
        return self._one(
            "SELECT * FROM parts WHERE sku_norm = ?", (sku.casefold(),)
        )

    def adjust_stock(
        self, part_id: int, delta: int, *, allow_above_cap: bool = False
    ) -> int:
        """Atomically add ``delta`` (may be negative) to a part's stock.

        Returns the new stock quantity. Raises :class:`ConflictError` if
        the result would go negative (stock is left unchanged) and
        :class:`NotFoundError` if the part does not exist. The guarded
        UPDATE makes the check-and-decrement a single atomic statement.

        The ``MAX_STOCK_QTY`` cap applies only to stock increases via
        restock/add paths. Decreases are never cap-blocked, and stock
        returns (``allow_above_cap=True``, used when a part line is
        removed or a ticket is cancelled) may push stock above the cap:
        returning physical stock must always succeed.
        """
        part_id = self._check_id(part_id, "part_id")
        delta = domain.validate_int(
            delta, "delta",
            min_value=-domain.MAX_STOCK_QTY, max_value=domain.MAX_STOCK_QTY)
        with self._lock:
            # The stock cap applies only to increases (restock/add paths).
            # Decreases and stock returns (negative delta) must never be
            # blocked by the cap, even if returns pushed stock above it.
            cursor = self._execute(
                "UPDATE parts SET stock_qty = stock_qty + ?"
                " WHERE id = ? AND stock_qty + ? >= 0"
                " AND (? <= 0 OR ? = 1 OR stock_qty + ? <= ?)",
                (delta, part_id, delta, delta,
                 1 if allow_above_cap else 0, delta,
                 domain.MAX_STOCK_QTY),
            )
            if cursor.rowcount == 0:
                part = self.get_part(part_id)
                if part is None:
                    raise NotFoundError(f"part {part_id} not found")
                if delta > 0:
                    raise ConflictError(
                        f"stock for part {part['sku']} would exceed the "
                        f"maximum of {domain.MAX_STOCK_QTY}: "
                        f"have {part['stock_qty']}, adding {delta}"
                    )
                raise ConflictError(
                    f"insufficient stock for part {part['sku']}: "
                    f"have {part['stock_qty']}, need {-delta}"
                )
            return int(self.get_part(part_id)["stock_qty"])

    # -- tickets -----------------------------------------------------------------

    def add_ticket(
        self,
        device_id: int,
        issue: str,
        priority: str,
        received_on: str,
        due_on: str,
        technician_id: int | None = None,
        warranty_days: int = domain.DEFAULT_WARRANTY_DAYS,
        warranty_of_ticket_id: int | None = None,
    ) -> int:
        self._require("devices", device_id, "device")
        if technician_id is not None:
            self._require("technicians", technician_id, "technician")
        if warranty_of_ticket_id is not None:
            self._require("tickets", warranty_of_ticket_id, "ticket")
        issue = domain.clean_text(issue, "issue", required=True,
                                  max_length=domain.MAX_ISSUE_LENGTH)
        priority = domain.validate_priority(priority)
        received_on = domain.validate_date(received_on, "received_on")
        due_on = domain.validate_date(due_on, "due_on")
        if due_on < received_on:
            raise ValidationError(
                "due_on must not be before received_on", field="due_on")
        warranty_days = domain.validate_int(
            warranty_days, "warranty_days",
            min_value=domain.MIN_WARRANTY_DAYS,
            max_value=domain.MAX_WARRANTY_DAYS)
        now = domain.now_iso()
        return self._insert(
            "INSERT INTO tickets (device_id, technician_id, issue, priority,"
            " status, received_on, due_on, warranty_days,"
            " warranty_of_ticket_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'received', ?, ?, ?, ?, ?, ?)",
            (int(device_id),
             int(technician_id) if technician_id is not None else None,
             issue, priority, received_on, due_on, warranty_days,
             int(warranty_of_ticket_id)
             if warranty_of_ticket_id is not None else None,
             now, now),
        )

    def get_ticket(self, ticket_id: int) -> dict | None:
        return self._one("SELECT * FROM tickets WHERE id = ?",
                         (self._check_id(ticket_id, "ticket_id"),))

    def list_tickets(
        self,
        status: str | None = None,
        technician_id: int | None = None,
        customer_id: int | None = None,
    ) -> list[dict]:
        clauses, params = [], []
        if status is not None:
            clauses.append("t.status = ?")
            params.append(domain.validate_status(status))
        if technician_id is not None:
            clauses.append("t.technician_id = ?")
            params.append(self._check_id(technician_id, "technician_id"))
        if customer_id is not None:
            clauses.append("d.customer_id = ?")
            params.append(self._check_id(customer_id, "customer_id"))
        sql = ("SELECT t.* FROM tickets t"
               " JOIN devices d ON d.id = t.device_id")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return self._all(sql + " ORDER BY t.id", tuple(params))

    def update_ticket(self, ticket_id: int, **fields: Any) -> dict:
        def device_ref(value: Any) -> int:
            return int(self._require("devices", value, "device")["id"])

        def technician_ref(value: Any) -> int | None:
            if value is None:
                return None
            return int(self._require("technicians", value, "technician")["id"])

        def warranty_ref(value: Any) -> int | None:
            if value is None:
                return None
            return int(self._require("tickets", value, "ticket")["id"])

        def optional_money(value: Any) -> int | None:
            if value is None:
                return None
            return domain.validate_money_cents(value, "estimate_cents")

        def optional_date(value: Any) -> str | None:
            if value is None:
                return None
            return domain.validate_date(value, "delivered_on")

        return self._update("tickets", "ticket", ticket_id, fields, {
            "device_id": device_ref,
            "technician_id": technician_ref,
            "issue": lambda v: domain.clean_text(
                v, "issue", required=True, max_length=domain.MAX_ISSUE_LENGTH),
            "priority": domain.validate_priority,
            "status": domain.validate_status,
            "received_on": lambda v: domain.validate_date(v, "received_on"),
            "due_on": lambda v: domain.validate_date(v, "due_on"),
            "estimate_cents": optional_money,
            "estimate_approved": lambda v: domain.validate_bool(
                v, "estimate_approved"),
            "labor_cents": lambda v: domain.validate_money_cents(
                v, "labor_cents"),
            "warranty_days": lambda v: domain.validate_int(
                v, "warranty_days", min_value=domain.MIN_WARRANTY_DAYS,
                max_value=domain.MAX_WARRANTY_DAYS),
            "delivered_on": optional_date,
            "warranty_of_ticket_id": warranty_ref,
        })

    # -- ticket parts --------------------------------------------------------------

    def add_ticket_part(
        self, ticket_id: int, part_id: int, qty: int, unit_price_cents: int
    ) -> dict:
        """Insert a part line; returns the stored row.

        A second line for the same (ticket, part) raises ConflictError:
        merging quantities is a service-layer decision.
        """
        self._require("tickets", ticket_id, "ticket")
        self._require("parts", part_id, "part")
        qty = domain.validate_qty(qty)
        unit_price_cents = domain.validate_money_cents(
            unit_price_cents, "unit_price_cents")
        self._insert(
            "INSERT INTO ticket_parts (ticket_id, part_id, qty,"
            " unit_price_cents) VALUES (?, ?, ?, ?)",
            (int(ticket_id), int(part_id), qty, unit_price_cents),
        )
        row = self.get_ticket_part(ticket_id, part_id)
        assert row is not None
        return row

    def get_ticket_part(self, ticket_id: int, part_id: int) -> dict | None:
        return self._one(
            "SELECT * FROM ticket_parts WHERE ticket_id = ? AND part_id = ?",
            (self._check_id(ticket_id, "ticket_id"),
             self._check_id(part_id, "part_id")),
        )

    def list_ticket_parts(self, ticket_id: int) -> list[dict]:
        return self._all(
            "SELECT * FROM ticket_parts WHERE ticket_id = ? ORDER BY part_id",
            (self._check_id(ticket_id, "ticket_id"),),
        )

    def update_ticket_part(
        self, ticket_id: int, part_id: int, **fields: Any
    ) -> dict:
        ticket_id = self._check_id(ticket_id, "ticket_id")
        part_id = self._check_id(part_id, "part_id")
        validators: dict[str, Validator] = {
            "qty": domain.validate_qty,
            "unit_price_cents": lambda v: domain.validate_money_cents(
                v, "unit_price_cents"),
            "stock_returned": lambda v: domain.validate_bool(
                v, "stock_returned"),
        }
        if not fields:
            raise ValidationError("no fields to update")
        unknown = sorted(set(fields) - set(validators))
        if unknown:
            raise ValidationError(
                f"unknown ticket part field(s): {', '.join(unknown)}")
        cleaned = {name: validators[name](value)
                   for name, value in fields.items()}
        assignments = ", ".join(f"{name} = ?" for name in cleaned)
        with self._lock:
            cursor = self._execute(
                f"UPDATE ticket_parts SET {assignments}"
                " WHERE ticket_id = ? AND part_id = ?",
                (*cleaned.values(), ticket_id, part_id),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(
                    f"ticket part (ticket {ticket_id}, part {part_id})"
                    " not found")
        row = self.get_ticket_part(ticket_id, part_id)
        assert row is not None
        return row

    def delete_ticket_part(self, ticket_id: int, part_id: int) -> None:
        ticket_id = self._check_id(ticket_id, "ticket_id")
        part_id = self._check_id(part_id, "part_id")
        with self._lock:
            cursor = self._execute(
                "DELETE FROM ticket_parts WHERE ticket_id = ? AND part_id = ?",
                (ticket_id, part_id),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(
                    f"ticket part (ticket {ticket_id}, part {part_id})"
                    " not found")

    # -- payments --------------------------------------------------------------------

    def add_payment(
        self,
        ticket_id: int,
        amount_cents: int,
        paid_on: str,
        method: str,
        note: str = "",
    ) -> int:
        self._require("tickets", ticket_id, "ticket")
        amount_cents = domain.validate_money_cents(
            amount_cents, "amount_cents", allow_zero=False)
        paid_on = domain.validate_date(paid_on, "paid_on")
        method = domain.validate_payment_method(method)
        note = domain.clean_text(note, "note",
                                 max_length=domain.MAX_NOTE_LENGTH)
        return self._insert(
            "INSERT INTO payments (ticket_id, amount_cents, paid_on, method,"
            " note) VALUES (?, ?, ?, ?, ?)",
            (int(ticket_id), amount_cents, paid_on, method, note),
        )

    def list_payments(self, ticket_id: int | None = None) -> list[dict]:
        if ticket_id is None:
            return self._all("SELECT * FROM payments ORDER BY paid_on, id")
        return self._all(
            "SELECT * FROM payments WHERE ticket_id = ?"
            " ORDER BY paid_on, id",
            (self._check_id(ticket_id, "ticket_id"),),
        )

    def find_payment(
        self,
        ticket_id: int,
        amount_cents: int,
        paid_on: str,
        method: str,
        note: str,
    ) -> dict | None:
        """Exact-duplicate lookup used by CSV import deduplication."""
        return self._one(
            "SELECT * FROM payments WHERE ticket_id = ?"
            " AND amount_cents = ? AND paid_on = ? AND method = ?"
            " AND note = ? ORDER BY id LIMIT 1",
            (self._check_id(ticket_id, "ticket_id"),
             domain.validate_money_cents(amount_cents, "amount_cents",
                                         allow_zero=False),
             domain.validate_date(paid_on, "paid_on"),
             domain.validate_payment_method(method),
             domain.clean_text(note, "note",
                               max_length=domain.MAX_NOTE_LENGTH)),
        )

    # -- events ------------------------------------------------------------------------

    def add_event(self, ticket_id: int, kind: str, detail: str = "") -> int:
        self._require("tickets", ticket_id, "ticket")
        kind = domain.clean_text(kind, "kind", required=True,
                                 max_length=domain.MAX_KIND_LENGTH)
        detail = domain.clean_text(detail, "detail",
                                   max_length=domain.MAX_DETAIL_LENGTH)
        return self._insert(
            "INSERT INTO ticket_events (ticket_id, kind, detail, created_at)"
            " VALUES (?, ?, ?, ?)",
            (int(ticket_id), kind, detail, domain.now_iso()),
        )

    def list_events(self, ticket_id: int) -> list[dict]:
        return self._all(
            "SELECT * FROM ticket_events WHERE ticket_id = ? ORDER BY id",
            (self._check_id(ticket_id, "ticket_id"),),
        )
