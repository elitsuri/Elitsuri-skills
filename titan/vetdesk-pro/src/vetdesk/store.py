"""SQLite persistence layer for VetDesk Pro.

One database file, standard library only. The :class:`Store` owns the
connection, creates the schema idempotently, and exposes:

* generic CRUD helpers guarded by a table/column whitelist, so identifiers
  can never be smuggled into SQL (values are always bound parameters);
* typed list/query helpers used by the service and CLI layers;
* balance and appointment-conflict queries implementing the domain rules
  (non-voided charges minus payments; half-open interval overlap over
  active appointment statuses only).

Money columns are integer cents. Dates/datetimes are normalized text
(``YYYY-MM-DD`` / ``YYYY-MM-DDTHH:MM``) as defined in
:mod:`vetdesk.domain`, which makes lexical comparison chronological.
"""

import sqlite3
from contextlib import contextmanager

from vetdesk.domain import ACTIVE_APPOINTMENT_STATUSES
from vetdesk.errors import ValidationError

# Whitelist of every table and column the generic helpers may touch.
# Anything outside this mapping is rejected before SQL is built.
SCHEMA = {
    "owners": (
        "id", "name", "phone", "email", "address", "notes",
        "archived", "created_at",
    ),
    "pets": (
        "id", "owner_id", "name", "species", "breed", "sex", "birth_date",
        "weight_kg", "microchip", "allergies", "notes", "status",
        "created_at",
    ),
    "staff": (
        "id", "name", "role", "phone", "email", "active", "created_at",
    ),
    "appointments": (
        "id", "pet_id", "vet_id", "starts_at", "ends_at", "reason",
        "status", "notes", "created_at",
    ),
    "visits": (
        "id", "pet_id", "vet_id", "appointment_id", "visit_date",
        "diagnosis", "treatment", "weight_kg", "notes", "created_at",
    ),
    "vaccinations": (
        "id", "pet_id", "vaccine_type", "given_date", "due_date", "batch",
        "vet_id", "notes", "created_at",
    ),
    "supplies": (
        "id", "name", "unit", "stock_qty", "reorder_level",
        "unit_price_cents", "created_at",
    ),
    "charges": (
        "id", "pet_id", "visit_id", "description", "qty",
        "unit_price_cents", "total_cents", "charge_date", "voided",
        "created_at",
    ),
    "payments": (
        "id", "pet_id", "amount_cents", "method", "paid_date", "note",
        "created_at",
    ),
    "events": (
        "id", "entity", "entity_id", "action", "detail", "created_at",
    ),
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS owners (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS pets (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES owners(id),
    name TEXT NOT NULL,
    species TEXT NOT NULL DEFAULT 'other',
    breed TEXT NOT NULL DEFAULT '',
    sex TEXT NOT NULL DEFAULT 'unknown',
    birth_date TEXT,
    weight_kg REAL,
    microchip TEXT NOT NULL DEFAULT '',
    allergies TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'deceased', 'archived')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'receptionist',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    vet_id INTEGER NOT NULL REFERENCES staff(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS visits (
    id INTEGER PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    vet_id INTEGER REFERENCES staff(id),
    appointment_id INTEGER REFERENCES appointments(id),
    visit_date TEXT NOT NULL,
    diagnosis TEXT NOT NULL DEFAULT '',
    treatment TEXT NOT NULL DEFAULT '',
    weight_kg REAL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS vaccinations (
    id INTEGER PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    vaccine_type TEXT NOT NULL DEFAULT 'other',
    given_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    batch TEXT NOT NULL DEFAULT '',
    vet_id INTEGER REFERENCES staff(id),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS supplies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    unit TEXT NOT NULL DEFAULT '',
    stock_qty INTEGER NOT NULL DEFAULT 0,
    reorder_level INTEGER NOT NULL DEFAULT 0,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    visit_id INTEGER REFERENCES visits(id),
    description TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL DEFAULT 1,
    unit_price_cents INTEGER NOT NULL DEFAULT 0,
    total_cents INTEGER NOT NULL DEFAULT 0,
    charge_date TEXT NOT NULL,
    voided INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pets(id),
    amount_cents INTEGER NOT NULL DEFAULT 0,
    method TEXT NOT NULL DEFAULT 'cash',
    paid_date TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    entity TEXT NOT NULL,
    entity_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_pets_owner ON pets(owner_id);
CREATE INDEX IF NOT EXISTS idx_appointments_vet_start
    ON appointments(vet_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_appointments_pet ON appointments(pet_id);
CREATE INDEX IF NOT EXISTS idx_visits_pet ON visits(pet_id);
CREATE INDEX IF NOT EXISTS idx_vaccinations_pet_due
    ON vaccinations(pet_id, due_date);
CREATE INDEX IF NOT EXISTS idx_charges_pet ON charges(pet_id);
CREATE INDEX IF NOT EXISTS idx_payments_pet ON payments(pet_id);
"""


class Store:
    """A single-file SQLite store for one clinic's data.

    ``path`` may be a filesystem path or ``":memory:"`` for tests. The
    connection runs in autocommit mode; multi-statement atomicity is opt-in
    via :meth:`transaction`.
    """

    def __init__(self, path):
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        if path != ":memory:":
            # WAL lets readers proceed while a write is in flight; it does
            # not apply to in-memory databases.
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(_SCHEMA_SQL)
        self._create_unique_indexes()

    def _create_unique_indexes(self):
        """Create uniqueness indexes backing the service-level checks.

        A partial unique index enforces one non-archived pet per
        microchip; a NOCASE unique index enforces supply-name
        uniqueness. On a pre-existing database that already contains
        duplicates, unique-index creation fails with IntegrityError;
        in that case fall back to a plain (non-unique) index and rely
        on the transactional service checks to reject new duplicates.
        """
        attempts = (
            ("idx_pets_microchip_unique",
             "CREATE UNIQUE INDEX IF NOT EXISTS idx_pets_microchip_unique"
             " ON pets(microchip)"
             " WHERE microchip <> '' AND status <> 'archived'",
             "CREATE INDEX IF NOT EXISTS idx_pets_microchip_unique"
             " ON pets(microchip)"),
            ("idx_supplies_name_nocase_unique",
             "CREATE UNIQUE INDEX IF NOT EXISTS"
             " idx_supplies_name_nocase_unique"
             " ON supplies(name COLLATE NOCASE)",
             "CREATE INDEX IF NOT EXISTS idx_supplies_name_nocase_unique"
             " ON supplies(name COLLATE NOCASE)"),
        )
        for _name, unique_sql, fallback_sql in attempts:
            try:
                self.conn.execute(unique_sql)
            except sqlite3.IntegrityError:
                self.conn.execute(fallback_sql)

    # -- lifecycle ---------------------------------------------------------

    def close(self):
        """Close the underlying connection. Safe to call more than once."""
        # sqlite3 connection close() is idempotent; keeping the reference
        # means use-after-close raises ProgrammingError instead of failing
        # obscurely on None.
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    @contextmanager
    def transaction(self):
        """Run the block atomically: commit on success, roll back on error.

        Uses ``BEGIN IMMEDIATE`` so writers serialize up front instead of
        failing mid-transaction. Nested blocks use a savepoint, so an inner
        failure rolls back only the inner work if the caller catches it.
        """
        if self.conn.in_transaction:
            self.conn.execute("SAVEPOINT vetdesk_tx")
            try:
                yield self
            except BaseException:
                self.conn.execute("ROLLBACK TO SAVEPOINT vetdesk_tx")
                self.conn.execute("RELEASE SAVEPOINT vetdesk_tx")
                raise
            else:
                self.conn.execute("RELEASE SAVEPOINT vetdesk_tx")
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    # -- whitelist validation ----------------------------------------------

    @staticmethod
    def _check_table(table):
        if table not in SCHEMA:
            raise ValidationError(f"unknown table: {table!r}")
        return table

    @classmethod
    def _check_columns(cls, table, fields):
        cls._check_table(table)
        unknown = [name for name in fields if name not in SCHEMA[table]]
        if unknown:
            raise ValidationError(
                f"unknown column(s) for {table}: {', '.join(sorted(unknown))}"
            )

    @classmethod
    def _check_order(cls, table, order):
        """Validate an ORDER BY fragment against the column whitelist.

        Accepts comma-separated ``column`` / ``column ASC|DESC`` terms only;
        anything else (expressions, subqueries, comments) is rejected.
        """
        cls._check_table(table)
        terms = []
        for raw in str(order).split(","):
            parts = raw.strip().split()
            if len(parts) == 1:
                column, direction = parts[0], "ASC"
            elif len(parts) == 2 and parts[1].upper() in ("ASC", "DESC"):
                column, direction = parts[0], parts[1].upper()
            else:
                raise ValidationError(f"invalid order term: {raw!r}")
            if column not in SCHEMA[table]:
                raise ValidationError(
                    f"unknown order column for {table}: {column!r}"
                )
            terms.append(f"{column} {direction}")
        if not terms:
            raise ValidationError("order must name at least one column.")
        return ", ".join(terms)

    @staticmethod
    def _check_id(record_id):
        if isinstance(record_id, bool):
            raise ValidationError("id must be a whole number.")
        if isinstance(record_id, str) and record_id.strip().isdigit():
            record_id = int(record_id.strip())
        if not isinstance(record_id, int):
            raise ValidationError("id must be a whole number.")
        if abs(record_id) > 10**18:
            raise ValidationError("id is out of the allowed range.")
        return record_id

    # -- generic CRUD --------------------------------------------------------

    def insert(self, table, **fields):
        """Insert a row built from whitelisted ``fields``; return its id."""
        self._check_columns(table, fields)
        if fields:
            columns = ", ".join(fields)
            placeholders = ", ".join("?" for _ in fields)
            sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
            cursor = self.conn.execute(sql, tuple(fields.values()))
        else:
            cursor = self.conn.execute(f"INSERT INTO {table} DEFAULT VALUES")
        return cursor.lastrowid

    def get(self, table, record_id):
        """Return one row as a dict, or None when it does not exist."""
        self._check_table(table)
        row = self.conn.execute(
            f"SELECT * FROM {table} WHERE id = ?",
            (self._check_id(record_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def update(self, table, record_id, **fields):
        """Update whitelisted ``fields`` on one row; return rows changed.

        Updating with no fields is a no-op returning 0. The ``id`` column
        itself cannot be reassigned through this helper.
        """
        self._check_columns(table, fields)
        if "id" in fields:
            raise ValidationError("id cannot be updated.")
        if not fields:
            return 0
        assignments = ", ".join(f"{name} = ?" for name in fields)
        cursor = self.conn.execute(
            f"UPDATE {table} SET {assignments} WHERE id = ?",
            (*fields.values(), self._check_id(record_id)),
        )
        return cursor.rowcount

    def list_rows(self, table, where="", params=(), order="id"):
        """Return rows as dicts, optionally filtered by a SQL fragment.

        ``where`` is an internal, caller-written fragment (never raw user
        input) whose values must be passed through ``params``; ``order`` is
        validated against the column whitelist.
        """
        self._check_table(table)
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        sql += f" ORDER BY {self._check_order(table, order)}"
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def log_event(self, entity, entity_id, action, detail=""):
        """Append an audit event; returns the new event id."""
        return self.insert(
            "events",
            entity=entity,
            entity_id=entity_id,
            action=action,
            detail=detail,
        )

    # -- typed list helpers --------------------------------------------------

    def list_owners(self, include_archived=False):
        if include_archived:
            return self.list_rows("owners", order="name")
        return self.list_rows("owners", "archived = 0", order="name")

    def list_pets(self, owner_id=None, status=None):
        clauses, params = [], []
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        return self.list_rows(
            "pets", " AND ".join(clauses), tuple(params), order="name"
        )

    def list_staff(self, active_only=False):
        if active_only:
            return self.list_rows("staff", "active = 1", order="name")
        return self.list_rows("staff", order="name")

    def list_appointments(self, vet_id=None, pet_id=None, date=None):
        """List appointments, optionally filtered by vet, pet, or day.

        ``date`` is a ``YYYY-MM-DD`` string matched as a prefix of
        ``starts_at``, i.e. every appointment starting that day.
        """
        clauses, params = [], []
        if vet_id is not None:
            clauses.append("vet_id = ?")
            params.append(vet_id)
        if pet_id is not None:
            clauses.append("pet_id = ?")
            params.append(pet_id)
        if date is not None:
            clauses.append("substr(starts_at, 1, 10) = ?")
            params.append(date)
        return self.list_rows(
            "appointments", " AND ".join(clauses), tuple(params),
            order="starts_at, id",
        )

    def list_visits(self, pet_id=None):
        if pet_id is None:
            return self.list_rows("visits", order="visit_date, id")
        return self.list_rows(
            "visits", "pet_id = ?", (pet_id,), order="visit_date, id"
        )

    def list_vaccinations(self, pet_id=None):
        if pet_id is None:
            return self.list_rows("vaccinations", order="due_date, id")
        return self.list_rows(
            "vaccinations", "pet_id = ?", (pet_id,), order="due_date, id"
        )

    def list_supplies(self):
        return self.list_rows("supplies", order="name")

    def list_charges(self, pet_id=None, include_voided=False):
        clauses, params = [], []
        if pet_id is not None:
            clauses.append("pet_id = ?")
            params.append(pet_id)
        if not include_voided:
            clauses.append("voided = 0")
        return self.list_rows(
            "charges", " AND ".join(clauses), tuple(params),
            order="charge_date, id",
        )

    def list_payments(self, pet_id=None):
        if pet_id is None:
            return self.list_rows("payments", order="paid_date, id")
        return self.list_rows(
            "payments", "pet_id = ?", (pet_id,), order="paid_date, id"
        )

    def list_events(self, limit=100):
        """Return the most recent audit events, newest first."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValidationError("limit must be a positive whole number.")
        rows = self.conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    # -- money and scheduling queries ----------------------------------------

    def pet_balance_cents(self, pet_id):
        """Outstanding balance for a pet, in integer cents.

        Total of non-voided charges minus total payments. A negative result
        means the clinic holds credit for the pet.
        """
        row = self.conn.execute(
            """
            SELECT
                (SELECT COALESCE(SUM(total_cents), 0) FROM charges
                  WHERE pet_id = ? AND voided = 0)
                -
                (SELECT COALESCE(SUM(amount_cents), 0) FROM payments
                  WHERE pet_id = ?)
            """,
            (pet_id, pet_id),
        ).fetchone()
        return int(row[0])

    def conflicting_appointments(self, vet_id, starts_at, ends_at,
                                 exclude_id=None):
        """Active appointments for ``vet_id`` overlapping [starts_at, ends_at).

        Half-open semantics: an appointment ending exactly at ``starts_at``
        (or starting exactly at ``ends_at``) is not a conflict. Cancelled,
        completed, and no-show appointments never conflict. ``exclude_id``
        omits one appointment, for rescheduling checks.
        """
        placeholders = ", ".join("?" for _ in ACTIVE_APPOINTMENT_STATUSES)
        sql = (
            "SELECT * FROM appointments"
            " WHERE vet_id = ?"
            f" AND status IN ({placeholders})"
            " AND starts_at < ? AND ends_at > ?"
        )
        params = [vet_id, *ACTIVE_APPOINTMENT_STATUSES, ends_at, starts_at]
        if exclude_id is not None:
            sql += " AND id != ?"
            params.append(exclude_id)
        sql += " ORDER BY starts_at, id"
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]
