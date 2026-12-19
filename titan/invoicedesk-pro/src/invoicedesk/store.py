"""SQLite storage layer for InvoiceDesk Pro.

One database file (or ``:memory:``), WAL journaling, foreign keys on,
and parameterized SQL only -- values are never interpolated into SQL
strings.  A single connection is guarded by a re-entrant lock, so a
``Store`` instance is safe to share between threads.

Transactions: :meth:`Store.transaction` issues ``BEGIN IMMEDIATE``
for the outermost block and a ``SAVEPOINT`` for nested blocks, and
rolls back on exception.  Every mutating method runs inside a
transaction (its own, or the caller's via savepoint nesting), so
multi-step service operations are atomic.

Auditing: mutating methods append to ``audit_log`` with only the
table name, record id, action, and timestamp -- never field values,
so the audit trail cannot leak client or financial data.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone

from .domain import (
    DOCUMENT_KINDS,
    DOCUMENT_STATUSES,
    NUMBER_PREFIXES,
    CatalogItem,
    Client,
    Document,
    DocumentLine,
    LineInput,
    Payment,
    RecurringLine,
    RecurringTemplate,
    compute_line,
    validate_int,
)
from .errors import ConflictError, NotFoundError, StoreError, ValidationError

__all__ = ["Store"]

_AUDIT_TABLES = frozenset(
    {
        "clients",
        "catalog_items",
        "documents",
        "document_lines",
        "payments",
        "recurring_templates",
        "recurring_lines",
        "sequences",
    }
)
_AUDIT_ACTION_RE = re.compile(r"^[a-z][a-z_]{0,31}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    email TEXT NOT NULL DEFAULT '' CHECK (length(email) <= 254),
    phone TEXT NOT NULL DEFAULT '' CHECK (length(phone) <= 40),
    address TEXT NOT NULL DEFAULT '' CHECK (length(address) <= 500),
    tax_id TEXT NOT NULL DEFAULT '' CHECK (length(tax_id) <= 40),
    payment_terms_days INTEGER NOT NULL DEFAULT 30
        CHECK (payment_terms_days BETWEEN 0 AND 365),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 2000)
);

CREATE TABLE IF NOT EXISTS catalog_items (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE CHECK (length(sku) BETWEEN 1 AND 64),
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    unit_price_cents INTEGER NOT NULL
        CHECK (unit_price_cents BETWEEN 0 AND 1000000000000),
    tax_bps INTEGER NOT NULL DEFAULT 0 CHECK (tax_bps BETWEEN 0 AND 10000),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS recurring_templates (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    frequency TEXT NOT NULL CHECK (frequency IN ('weekly', 'monthly')),
    next_run TEXT NOT NULL CHECK (length(next_run) = 10),
    currency TEXT NOT NULL DEFAULT 'USD'
        CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    payment_terms_days INTEGER NOT NULL DEFAULT 30
        CHECK (payment_terms_days BETWEEN 0 AND 365),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 2000)
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('quote', 'invoice', 'credit_note')),
    status TEXT NOT NULL CHECK (status IN
        ('draft', 'sent', 'accepted', 'rejected', 'expired', 'issued', 'void')),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    number TEXT NOT NULL DEFAULT '' CHECK (length(number) <= 32),
    currency TEXT NOT NULL DEFAULT 'USD'
        CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    issue_date TEXT NOT NULL DEFAULT ''
        CHECK (length(issue_date) IN (0, 10)),
    due_date TEXT NOT NULL DEFAULT '' CHECK (length(due_date) IN (0, 10)),
    valid_until TEXT NOT NULL DEFAULT ''
        CHECK (length(valid_until) IN (0, 10)),
    notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 2000),
    source_document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    recurring_template_id INTEGER
        REFERENCES recurring_templates(id) ON DELETE SET NULL,
    period_start TEXT NOT NULL DEFAULT ''
        CHECK (length(period_start) IN (0, 10)),
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    CHECK (issue_date = '' OR due_date = '' OR due_date >= issue_date)
);

CREATE TABLE IF NOT EXISTS document_lines (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL
        REFERENCES documents(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    description TEXT NOT NULL CHECK (length(description) BETWEEN 1 AND 200),
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    unit_price_cents INTEGER NOT NULL
        CHECK (unit_price_cents BETWEEN 0 AND 1000000000000),
    discount_bps INTEGER NOT NULL DEFAULT 0
        CHECK (discount_bps BETWEEN 0 AND 10000),
    tax_bps INTEGER NOT NULL DEFAULT 0 CHECK (tax_bps BETWEEN 0 AND 10000),
    net_cents INTEGER NOT NULL CHECK (net_cents >= 0),
    tax_cents INTEGER NOT NULL CHECK (tax_cents >= 0),
    gross_cents INTEGER NOT NULL CHECK (gross_cents >= 0),
    CHECK (gross_cents = net_cents + tax_cents),
    UNIQUE (document_id, position)
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL
        REFERENCES documents(id) ON DELETE CASCADE,
    amount_cents INTEGER NOT NULL
        CHECK (amount_cents BETWEEN 1 AND 1000000000000),
    method TEXT NOT NULL CHECK (method IN
        ('cash', 'card', 'bank_transfer', 'check', 'other')),
    paid_on TEXT NOT NULL CHECK (length(paid_on) = 10),
    reference TEXT NOT NULL DEFAULT '' CHECK (length(reference) <= 200)
);

CREATE TABLE IF NOT EXISTS recurring_lines (
    id INTEGER PRIMARY KEY,
    template_id INTEGER NOT NULL
        REFERENCES recurring_templates(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    description TEXT NOT NULL CHECK (length(description) BETWEEN 1 AND 200),
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    unit_price_cents INTEGER NOT NULL
        CHECK (unit_price_cents BETWEEN 0 AND 1000000000000),
    discount_bps INTEGER NOT NULL DEFAULT 0
        CHECK (discount_bps BETWEEN 0 AND 10000),
    tax_bps INTEGER NOT NULL DEFAULT 0 CHECK (tax_bps BETWEEN 0 AND 10000),
    UNIQUE (template_id, position)
);

CREATE TABLE IF NOT EXISTS sequences (
    kind TEXT NOT NULL CHECK (kind IN ('quote', 'invoice', 'credit_note')),
    year INTEGER NOT NULL CHECK (year BETWEEN 1 AND 9999),
    next_value INTEGER NOT NULL CHECK (next_value >= 1),
    PRIMARY KEY (kind, year)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    table_name TEXT NOT NULL,
    record_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_number
    ON documents(number) WHERE number <> '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_recurring_period
    ON documents(recurring_template_id, period_start)
    WHERE recurring_template_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_documents_client ON documents(client_id);
CREATE INDEX IF NOT EXISTS idx_documents_source
    ON documents(source_document_id);
CREATE INDEX IF NOT EXISTS idx_documents_kind_status
    ON documents(kind, status);
CREATE INDEX IF NOT EXISTS idx_payments_document ON payments(document_id);
CREATE INDEX IF NOT EXISTS idx_templates_client
    ON recurring_templates(client_id);
"""


def _utc_now() -> str:
    """Current UTC time as an ISO-8601 string ending in ``Z``."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Store:
    """Thread-safe SQLite store.  Open with ``Store(path)`` or
    ``Store.open(path)``; use as a context manager or call
    :meth:`close`.  ``path`` may be a filesystem path or
    ``":memory:"``.
    """

    def __init__(self, path):
        if isinstance(path, os.PathLike):
            path = os.fspath(path)
        if not isinstance(path, str) or path == "":
            raise ValidationError("database path must be a non-empty string.")
        self.path = path
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._savepoint_counter = 0
        self._closed = False
        try:
            if path != ":memory:":
                parent = os.path.dirname(os.path.abspath(path))
                os.makedirs(parent, exist_ok=True)
            self._conn = sqlite3.connect(
                path,
                check_same_thread=False,
                isolation_level=None,  # transactions are explicit
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.executescript(_SCHEMA)
            self._conn.execute("PRAGMA user_version = 1")
            if path != ":memory:":
                # The database holds billing data: owner-only access
                # where the filesystem supports it.  Best effort --
                # some filesystems ignore POSIX modes.
                for suffix in ("", "-wal", "-shm"):
                    try:
                        os.chmod(path + suffix, 0o600)
                    except OSError:
                        pass
        except (sqlite3.Error, OSError):
            raise StoreError("Could not open the database.") from None

    @classmethod
    def open(cls, path) -> "Store":
        """Open (creating if needed) the database at ``path``."""
        return cls(path)

    def __enter__(self) -> "Store":
        with self._lock:
            self._check_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        """Close the connection.  Safe to call more than once."""
        with self._lock:
            if self._closed:
                return
            if self._tx_depth > 0:
                raise StoreError("Cannot close the store inside a transaction.")
            self._closed = True
            try:
                self._conn.close()
            except sqlite3.Error:
                raise StoreError("Could not close the database.") from None

    # -- internals ---------------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise StoreError("The store is closed.")

    def _execute(self, sql, params=()):
        """Run one parameterized statement, mapping SQLite errors.

        Integrity violations become :class:`ConflictError`; anything
        else becomes :class:`StoreError`.  SQL text and values are
        never included in the message.
        """
        self._check_open()
        try:
            return self._conn.execute(sql, params)
        except sqlite3.IntegrityError:
            raise ConflictError(
                "The operation conflicts with existing data."
            ) from None
        except sqlite3.Error:
            raise StoreError("A database operation failed.") from None

    def _fetchone(self, sql, params=()):
        return self._execute(sql, params).fetchone()

    def _fetchall(self, sql, params=()):
        return self._execute(sql, params).fetchall()

    def _exists(self, table, record_id) -> bool:
        # Table names here are internal constants, never user input.
        row = self._fetchone(f"SELECT 1 FROM {table} WHERE id = ?", (record_id,))
        return row is not None

    @staticmethod
    def _lookup_id(value, field) -> int:
        """Validate an id used for lookup.

        Non-integers are a :class:`ValidationError`.  Integers outside
        ``1..2**63 - 1`` cannot exist in SQLite (binding them would
        raise ``OverflowError``), so they are simply not found.
        """
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(f"{field} must be a whole number.")
        if not 1 <= value <= 2**63 - 1:
            raise NotFoundError(f"{field} not found.")
        return value

    @staticmethod
    def _require_type(value, expected, field):
        if not isinstance(value, expected):
            raise ValidationError(f"{field} has the wrong type.")
        return value

    @contextmanager
    def transaction(self):
        """Run a block atomically.

        The outermost block uses ``BEGIN IMMEDIATE``; nested blocks
        use savepoints, so an inner failure rolls back only the inner
        work if the caller catches the exception.  The store lock is
        held for the whole transaction, serializing writers.
        """
        with self._lock:
            self._check_open()
            if self._tx_depth == 0:
                self._execute("BEGIN IMMEDIATE")
                self._tx_depth = 1
                try:
                    yield self
                except BaseException:
                    self._tx_depth = 0
                    self._rollback_quietly()
                    raise
                self._tx_depth = 0
                try:
                    self._conn.execute("COMMIT")
                except sqlite3.Error:
                    self._rollback_quietly()
                    raise StoreError("Could not commit the transaction.") from None
            else:
                self._savepoint_counter += 1
                name = f"sp_{self._savepoint_counter}"
                self._execute(f"SAVEPOINT {name}")
                self._tx_depth += 1
                try:
                    yield self
                except BaseException:
                    self._tx_depth -= 1
                    try:
                        self._conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                        self._conn.execute(f"RELEASE SAVEPOINT {name}")
                    except sqlite3.Error:
                        raise StoreError(
                            "Could not roll back the transaction."
                        ) from None
                    raise
                self._tx_depth -= 1
                self._execute(f"RELEASE SAVEPOINT {name}")

    def _rollback_quietly(self) -> None:
        try:
            self._conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    def audit(self, table, record_id, action) -> None:
        """Append an audit row: table, record id, and action only.

        Field values are never recorded.  Called by every mutating
        method inside the same transaction as the change itself.
        """
        if not isinstance(table, str) or table not in _AUDIT_TABLES:
            raise ValidationError("audit table is not recognized.")
        record_id = validate_int(
            record_id, "record_id", min_value=1, max_value=2**63 - 1
        )
        if not isinstance(action, str) or not _AUDIT_ACTION_RE.match(action):
            raise ValidationError("audit action is not recognized.")
        with self._lock:
            self._execute(
                "INSERT INTO audit_log (table_name, record_id, action, created_at)"
                " VALUES (?, ?, ?, ?)",
                (table, record_id, action, _utc_now()),
            )

    # -- clients -----------------------------------------------------------

    def add_client(self, client: Client) -> Client:
        self._require_type(client, Client, "client")
        with self.transaction():
            cursor = self._execute(
                "INSERT INTO clients"
                " (id, name, email, phone, address, tax_id,"
                "  payment_terms_days, notes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    client.id,
                    client.name,
                    client.email,
                    client.phone,
                    client.address,
                    client.tax_id,
                    client.payment_terms_days,
                    client.notes,
                ),
            )
            saved = replace(client, id=cursor.lastrowid)
            self.audit("clients", saved.id, "insert")
            return saved

    def get_client(self, client_id) -> Client:
        client_id = self._lookup_id(client_id, "client id")
        with self._lock:
            row = self._fetchone("SELECT * FROM clients WHERE id = ?", (client_id,))
            if row is None:
                raise NotFoundError("Client not found.")
            return self._client_from_row(row)

    def list_clients(self) -> list[Client]:
        with self._lock:
            rows = self._fetchall("SELECT * FROM clients ORDER BY id")
            return [self._client_from_row(row) for row in rows]

    def update_client(self, client: Client) -> Client:
        self._require_type(client, Client, "client")
        if client.id is None:
            raise ValidationError("client id is required for update.")
        with self.transaction():
            cursor = self._execute(
                "UPDATE clients SET name = ?, email = ?, phone = ?,"
                " address = ?, tax_id = ?, payment_terms_days = ?, notes = ?"
                " WHERE id = ?",
                (
                    client.name,
                    client.email,
                    client.phone,
                    client.address,
                    client.tax_id,
                    client.payment_terms_days,
                    client.notes,
                    client.id,
                ),
            )
            if cursor.rowcount == 0:
                raise NotFoundError("Client not found.")
            self.audit("clients", client.id, "update")
            return client

    def delete_client(self, client_id) -> None:
        client_id = self._lookup_id(client_id, "client id")
        with self.transaction():
            if not self._exists("clients", client_id):
                raise NotFoundError("Client not found.")
            referenced = self._fetchone(
                "SELECT (SELECT COUNT(*) FROM documents WHERE client_id = ?)"
                " + (SELECT COUNT(*) FROM recurring_templates"
                "    WHERE client_id = ?)",
                (client_id, client_id),
            )[0]
            if referenced:
                raise ConflictError(
                    "Client cannot be deleted while documents or recurring"
                    " templates reference it."
                )
            self._execute("DELETE FROM clients WHERE id = ?", (client_id,))
            self.audit("clients", client_id, "delete")

    @staticmethod
    def _client_from_row(row) -> Client:
        return Client(
            id=row["id"],
            name=row["name"],
            email=row["email"],
            phone=row["phone"],
            address=row["address"],
            tax_id=row["tax_id"],
            payment_terms_days=row["payment_terms_days"],
            notes=row["notes"],
        )

    # -- catalog items -----------------------------------------------------

    def add_item(self, item: CatalogItem) -> CatalogItem:
        self._require_type(item, CatalogItem, "item")
        with self.transaction():
            if self._fetchone(
                "SELECT 1 FROM catalog_items WHERE sku = ?", (item.sku,)
            ):
                raise ConflictError("A catalog item with this SKU already exists.")
            cursor = self._execute(
                "INSERT INTO catalog_items"
                " (id, sku, name, unit_price_cents, tax_bps, active)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    item.id,
                    item.sku,
                    item.name,
                    item.unit_price_cents,
                    item.tax_bps,
                    1 if item.active else 0,
                ),
            )
            saved = replace(item, id=cursor.lastrowid)
            self.audit("catalog_items", saved.id, "insert")
            return saved

    def get_item(self, item_id) -> CatalogItem:
        item_id = self._lookup_id(item_id, "item id")
        with self._lock:
            row = self._fetchone(
                "SELECT * FROM catalog_items WHERE id = ?", (item_id,)
            )
            if row is None:
                raise NotFoundError("Catalog item not found.")
            return self._item_from_row(row)

    def get_item_by_sku(self, sku) -> CatalogItem:
        if not isinstance(sku, str) or sku.strip() == "":
            raise ValidationError("sku must be non-empty text.")
        with self._lock:
            row = self._fetchone(
                "SELECT * FROM catalog_items WHERE sku = ?", (sku.strip(),)
            )
            if row is None:
                raise NotFoundError("Catalog item not found.")
            return self._item_from_row(row)

    def list_items(self, active_only=False) -> list[CatalogItem]:
        if not isinstance(active_only, bool):
            raise ValidationError("active_only must be true or false.")
        with self._lock:
            if active_only:
                rows = self._fetchall(
                    "SELECT * FROM catalog_items WHERE active = 1 ORDER BY id"
                )
            else:
                rows = self._fetchall("SELECT * FROM catalog_items ORDER BY id")
            return [self._item_from_row(row) for row in rows]

    def update_item(self, item: CatalogItem) -> CatalogItem:
        self._require_type(item, CatalogItem, "item")
        if item.id is None:
            raise ValidationError("item id is required for update.")
        with self.transaction():
            if self._fetchone(
                "SELECT 1 FROM catalog_items WHERE sku = ? AND id <> ?",
                (item.sku, item.id),
            ):
                raise ConflictError("A catalog item with this SKU already exists.")
            cursor = self._execute(
                "UPDATE catalog_items SET sku = ?, name = ?,"
                " unit_price_cents = ?, tax_bps = ?, active = ? WHERE id = ?",
                (
                    item.sku,
                    item.name,
                    item.unit_price_cents,
                    item.tax_bps,
                    1 if item.active else 0,
                    item.id,
                ),
            )
            if cursor.rowcount == 0:
                raise NotFoundError("Catalog item not found.")
            self.audit("catalog_items", item.id, "update")
            return item

    def delete_item(self, item_id) -> None:
        item_id = self._lookup_id(item_id, "item id")
        with self.transaction():
            cursor = self._execute(
                "DELETE FROM catalog_items WHERE id = ?", (item_id,)
            )
            if cursor.rowcount == 0:
                raise NotFoundError("Catalog item not found.")
            self.audit("catalog_items", item_id, "delete")

    @staticmethod
    def _item_from_row(row) -> CatalogItem:
        return CatalogItem(
            id=row["id"],
            sku=row["sku"],
            name=row["name"],
            unit_price_cents=row["unit_price_cents"],
            tax_bps=row["tax_bps"],
            active=bool(row["active"]),
        )

    # -- documents ---------------------------------------------------------

    def add_document(self, document: Document, lines) -> Document:
        """Insert a document and its lines (amounts computed here).

        ``lines`` is a list of :class:`LineInput` (stored
        :class:`DocumentLine` objects are also accepted and their
        computed amounts are recomputed).  Positions start at 0 in
        list order.
        """
        self._require_type(document, Document, "document")
        normalized = self._normalize_lines(lines)
        with self.transaction():
            self._check_document_references(document)
            self._check_document_uniqueness(document, exclude_id=None)
            now = _utc_now()
            created_at = document.created_at or now
            updated_at = document.updated_at or created_at
            cursor = self._execute(
                "INSERT INTO documents"
                " (id, kind, status, client_id, number, currency,"
                "  issue_date, due_date, valid_until, notes,"
                "  source_document_id, recurring_template_id, period_start,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    document.id,
                    document.kind,
                    document.status,
                    document.client_id,
                    document.number,
                    document.currency,
                    document.issue_date,
                    document.due_date,
                    document.valid_until,
                    document.notes,
                    document.source_document_id,
                    document.recurring_template_id,
                    document.period_start,
                    created_at,
                    updated_at,
                ),
            )
            saved = replace(
                document,
                id=cursor.lastrowid,
                created_at=created_at,
                updated_at=updated_at,
            )
            self._insert_lines(saved.id, normalized)
            self.audit("documents", saved.id, "insert")
            return saved

    def get_document(self, document_id) -> Document:
        document_id = self._lookup_id(document_id, "document id")
        with self._lock:
            row = self._fetchone(
                "SELECT * FROM documents WHERE id = ?", (document_id,)
            )
            if row is None:
                raise NotFoundError("Document not found.")
            return self._document_from_row(row)

    def list_documents(self, kind=None, status=None, client_id=None) -> list[Document]:
        clauses = []
        params = []
        if kind is not None:
            if not isinstance(kind, str) or kind not in DOCUMENT_KINDS:
                raise ValidationError("kind filter is not recognized.")
            clauses.append("kind = ?")
            params.append(kind)
        if status is not None:
            if not isinstance(status, str) or status not in DOCUMENT_STATUSES:
                raise ValidationError("status filter is not recognized.")
            clauses.append("status = ?")
            params.append(status)
        if client_id is not None:
            clauses.append("client_id = ?")
            params.append(self._lookup_id(client_id, "client id"))
        sql = "SELECT * FROM documents"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._fetchall(sql, params)
            return [self._document_from_row(row) for row in rows]

    def get_lines(self, document_id) -> list[DocumentLine]:
        document_id = self._lookup_id(document_id, "document id")
        with self._lock:
            if not self._exists("documents", document_id):
                raise NotFoundError("Document not found.")
            rows = self._fetchall(
                "SELECT * FROM document_lines WHERE document_id = ?"
                " ORDER BY position",
                (document_id,),
            )
            return [self._line_from_row(row) for row in rows]

    def credit_notes_for_source(
        self, source_document_id, status=None
    ) -> list[Document]:
        """Credit notes whose ``source_document_id`` is the given id.

        Targeted query (indexed by ``idx_documents_source``) so
        balance/void checks never scan unrelated credit notes.
        ``status`` optionally filters by stored status.
        """
        source_document_id = self._lookup_id(
            source_document_id, "document id"
        )
        sql = (
            "SELECT * FROM documents"
            " WHERE kind = 'credit_note' AND source_document_id = ?"
        )
        params: list = [source_document_id]
        if status is not None:
            if not isinstance(status, str) or status not in DOCUMENT_STATUSES:
                raise ValidationError("status filter is not recognized.")
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._fetchall(sql, params)
            return [self._document_from_row(row) for row in rows]

    def issued_credit_gross_cents(self, source_document_id) -> int:
        """Gross total of issued credit notes against one invoice."""
        source_document_id = self._lookup_id(
            source_document_id, "document id"
        )
        with self._lock:
            row = self._fetchone(
                "SELECT COALESCE(SUM(l.gross_cents), 0)"
                " FROM documents d"
                " JOIN document_lines l ON l.document_id = d.id"
                " WHERE d.kind = 'credit_note' AND d.status = 'issued'"
                " AND d.source_document_id = ?",
                (source_document_id,),
            )
            return int(row[0])

    def replace_lines(self, document_id, lines) -> list[DocumentLine]:
        """Replace all lines of a document (store-level operation;
        the service layer enforces draft-only editing)."""
        document_id = self._lookup_id(document_id, "document id")
        normalized = self._normalize_lines(lines)
        with self.transaction():
            if not self._exists("documents", document_id):
                raise NotFoundError("Document not found.")
            self._execute(
                "DELETE FROM document_lines WHERE document_id = ?", (document_id,)
            )
            self._insert_lines(document_id, normalized)
            self._touch_document(document_id)
            self.audit("document_lines", document_id, "update")
            return self.get_lines(document_id)

    def update_document(self, document: Document) -> Document:
        self._require_type(document, Document, "document")
        if document.id is None:
            raise ValidationError("document id is required for update.")
        with self.transaction():
            existing = self._fetchone(
                "SELECT created_at FROM documents WHERE id = ?", (document.id,)
            )
            if existing is None:
                raise NotFoundError("Document not found.")
            self._check_document_references(document)
            self._check_document_uniqueness(document, exclude_id=document.id)
            created_at = document.created_at or existing["created_at"]
            updated_at = _utc_now()
            self._execute(
                "UPDATE documents SET kind = ?, status = ?, client_id = ?,"
                " number = ?, currency = ?, issue_date = ?, due_date = ?,"
                " valid_until = ?, notes = ?, source_document_id = ?,"
                " recurring_template_id = ?, period_start = ?,"
                " created_at = ?, updated_at = ? WHERE id = ?",
                (
                    document.kind,
                    document.status,
                    document.client_id,
                    document.number,
                    document.currency,
                    document.issue_date,
                    document.due_date,
                    document.valid_until,
                    document.notes,
                    document.source_document_id,
                    document.recurring_template_id,
                    document.period_start,
                    created_at,
                    updated_at,
                    document.id,
                ),
            )
            self.audit("documents", document.id, "update")
            return replace(document, created_at=created_at, updated_at=updated_at)

    def delete_document(self, document_id) -> None:
        """Delete a document with its lines and payments (FK cascade).

        Store-level operation; the service layer enforces which
        documents may be deleted.  Documents that referenced this one
        as their source keep existing with the link cleared.
        """
        document_id = self._lookup_id(document_id, "document id")
        with self.transaction():
            cursor = self._execute(
                "DELETE FROM documents WHERE id = ?", (document_id,)
            )
            if cursor.rowcount == 0:
                raise NotFoundError("Document not found.")
            self.audit("documents", document_id, "delete")

    def _check_document_references(self, document: Document) -> None:
        if not self._exists("clients", document.client_id):
            raise NotFoundError("Client not found.")
        if document.source_document_id is not None and not self._exists(
            "documents", document.source_document_id
        ):
            raise NotFoundError("Source document not found.")
        if document.recurring_template_id is not None and not self._exists(
            "recurring_templates", document.recurring_template_id
        ):
            raise NotFoundError("Recurring template not found.")

    def _check_document_uniqueness(self, document: Document, exclude_id) -> None:
        if document.number != "":
            row = self._fetchone(
                "SELECT id FROM documents WHERE number = ?", (document.number,)
            )
            if row is not None and row["id"] != exclude_id:
                raise ConflictError("A document with this number already exists.")
        if document.recurring_template_id is not None:
            row = self._fetchone(
                "SELECT id FROM documents"
                " WHERE recurring_template_id = ? AND period_start = ?",
                (document.recurring_template_id, document.period_start),
            )
            if row is not None and row["id"] != exclude_id:
                raise ConflictError(
                    "A document already exists for this recurring period."
                )

    @staticmethod
    def _normalize_lines(lines) -> list[LineInput]:
        if not isinstance(lines, (list, tuple)):
            raise ValidationError("lines must be a list.")
        normalized = []
        for line in lines:
            if isinstance(line, LineInput):
                normalized.append(line)
            elif isinstance(line, (DocumentLine, RecurringLine)):
                normalized.append(
                    LineInput(
                        description=line.description,
                        quantity=line.quantity,
                        unit_price_cents=line.unit_price_cents,
                        discount_bps=line.discount_bps,
                        tax_bps=line.tax_bps,
                    )
                )
            else:
                raise ValidationError("each line must be a LineInput.")
        return normalized

    def _insert_lines(self, document_id, lines) -> None:
        for position, line in enumerate(lines):
            net, tax, gross = compute_line(line)
            self._execute(
                "INSERT INTO document_lines"
                " (document_id, position, description, quantity,"
                "  unit_price_cents, discount_bps, tax_bps,"
                "  net_cents, tax_cents, gross_cents)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    document_id,
                    position,
                    line.description,
                    line.quantity,
                    line.unit_price_cents,
                    line.discount_bps,
                    line.tax_bps,
                    net,
                    tax,
                    gross,
                ),
            )

    def _touch_document(self, document_id) -> None:
        self._execute(
            "UPDATE documents SET updated_at = ? WHERE id = ?",
            (_utc_now(), document_id),
        )

    @staticmethod
    def _document_from_row(row) -> Document:
        return Document(
            id=row["id"],
            kind=row["kind"],
            status=row["status"],
            client_id=row["client_id"],
            number=row["number"],
            currency=row["currency"],
            issue_date=row["issue_date"],
            due_date=row["due_date"],
            valid_until=row["valid_until"],
            notes=row["notes"],
            source_document_id=row["source_document_id"],
            recurring_template_id=row["recurring_template_id"],
            period_start=row["period_start"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _line_from_row(row) -> DocumentLine:
        return DocumentLine(
            id=row["id"],
            document_id=row["document_id"],
            position=row["position"],
            description=row["description"],
            quantity=row["quantity"],
            unit_price_cents=row["unit_price_cents"],
            discount_bps=row["discount_bps"],
            tax_bps=row["tax_bps"],
            net_cents=row["net_cents"],
            tax_cents=row["tax_cents"],
            gross_cents=row["gross_cents"],
        )

    # -- payments ----------------------------------------------------------

    def add_payment(self, payment: Payment) -> Payment:
        self._require_type(payment, Payment, "payment")
        with self.transaction():
            if not self._exists("documents", payment.document_id):
                raise NotFoundError("Document not found.")
            cursor = self._execute(
                "INSERT INTO payments"
                " (id, document_id, amount_cents, method, paid_on, reference)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    payment.id,
                    payment.document_id,
                    payment.amount_cents,
                    payment.method,
                    payment.paid_on,
                    payment.reference,
                ),
            )
            saved = replace(payment, id=cursor.lastrowid)
            self.audit("payments", saved.id, "insert")
            return saved

    def list_payments(self, document_id) -> list[Payment]:
        document_id = self._lookup_id(document_id, "document id")
        with self._lock:
            if not self._exists("documents", document_id):
                raise NotFoundError("Document not found.")
            rows = self._fetchall(
                "SELECT * FROM payments WHERE document_id = ?"
                " ORDER BY paid_on, id",
                (document_id,),
            )
            return [
                Payment(
                    id=row["id"],
                    document_id=row["document_id"],
                    amount_cents=row["amount_cents"],
                    method=row["method"],
                    paid_on=row["paid_on"],
                    reference=row["reference"],
                )
                for row in rows
            ]

    def delete_payment(self, payment_id) -> None:
        payment_id = self._lookup_id(payment_id, "payment id")
        with self.transaction():
            cursor = self._execute(
                "DELETE FROM payments WHERE id = ?", (payment_id,)
            )
            if cursor.rowcount == 0:
                raise NotFoundError("Payment not found.")
            self.audit("payments", payment_id, "delete")

    # -- recurring templates ----------------------------------------------

    def add_template(self, template: RecurringTemplate, lines) -> RecurringTemplate:
        """Insert a template and its lines.

        ``lines`` may contain :class:`LineInput` or
        :class:`RecurringLine` objects; positions are assigned from
        list order starting at 0.
        """
        self._require_type(template, RecurringTemplate, "template")
        normalized = self._normalize_lines(lines)
        with self.transaction():
            if not self._exists("clients", template.client_id):
                raise NotFoundError("Client not found.")
            cursor = self._execute(
                "INSERT INTO recurring_templates"
                " (id, client_id, name, frequency, next_run, currency,"
                "  payment_terms_days, active, notes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    template.id,
                    template.client_id,
                    template.name,
                    template.frequency,
                    template.next_run,
                    template.currency,
                    template.payment_terms_days,
                    1 if template.active else 0,
                    template.notes,
                ),
            )
            saved = replace(template, id=cursor.lastrowid)
            self._insert_template_lines(saved.id, normalized)
            self.audit("recurring_templates", saved.id, "insert")
            return saved

    def get_template(self, template_id) -> RecurringTemplate:
        template_id = self._lookup_id(template_id, "template id")
        with self._lock:
            row = self._fetchone(
                "SELECT * FROM recurring_templates WHERE id = ?", (template_id,)
            )
            if row is None:
                raise NotFoundError("Recurring template not found.")
            return self._template_from_row(row)

    def list_templates(self, active_only=False) -> list[RecurringTemplate]:
        if not isinstance(active_only, bool):
            raise ValidationError("active_only must be true or false.")
        with self._lock:
            if active_only:
                rows = self._fetchall(
                    "SELECT * FROM recurring_templates WHERE active = 1 ORDER BY id"
                )
            else:
                rows = self._fetchall(
                    "SELECT * FROM recurring_templates ORDER BY id"
                )
            return [self._template_from_row(row) for row in rows]

    def get_template_lines(self, template_id) -> list[RecurringLine]:
        template_id = self._lookup_id(template_id, "template id")
        with self._lock:
            if not self._exists("recurring_templates", template_id):
                raise NotFoundError("Recurring template not found.")
            rows = self._fetchall(
                "SELECT * FROM recurring_lines WHERE template_id = ?"
                " ORDER BY position",
                (template_id,),
            )
            return [
                RecurringLine(
                    id=row["id"],
                    template_id=row["template_id"],
                    position=row["position"],
                    description=row["description"],
                    quantity=row["quantity"],
                    unit_price_cents=row["unit_price_cents"],
                    discount_bps=row["discount_bps"],
                    tax_bps=row["tax_bps"],
                )
                for row in rows
            ]

    def update_template(self, template: RecurringTemplate) -> RecurringTemplate:
        self._require_type(template, RecurringTemplate, "template")
        if template.id is None:
            raise ValidationError("template id is required for update.")
        with self.transaction():
            if not self._exists("recurring_templates", template.id):
                raise NotFoundError("Recurring template not found.")
            if not self._exists("clients", template.client_id):
                raise NotFoundError("Client not found.")
            self._execute(
                "UPDATE recurring_templates SET client_id = ?, name = ?,"
                " frequency = ?, next_run = ?, currency = ?,"
                " payment_terms_days = ?, active = ?, notes = ? WHERE id = ?",
                (
                    template.client_id,
                    template.name,
                    template.frequency,
                    template.next_run,
                    template.currency,
                    template.payment_terms_days,
                    1 if template.active else 0,
                    template.notes,
                    template.id,
                ),
            )
            self.audit("recurring_templates", template.id, "update")
            return template

    def delete_template(self, template_id) -> None:
        """Delete a template and its lines (FK cascade).  Documents
        already generated from it keep existing with the template
        link cleared."""
        template_id = self._lookup_id(template_id, "template id")
        with self.transaction():
            cursor = self._execute(
                "DELETE FROM recurring_templates WHERE id = ?", (template_id,)
            )
            if cursor.rowcount == 0:
                raise NotFoundError("Recurring template not found.")
            self.audit("recurring_templates", template_id, "delete")

    def _insert_template_lines(self, template_id, lines) -> None:
        for position, line in enumerate(lines):
            self._execute(
                "INSERT INTO recurring_lines"
                " (template_id, position, description, quantity,"
                "  unit_price_cents, discount_bps, tax_bps)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    template_id,
                    position,
                    line.description,
                    line.quantity,
                    line.unit_price_cents,
                    line.discount_bps,
                    line.tax_bps,
                ),
            )

    @staticmethod
    def _template_from_row(row) -> RecurringTemplate:
        return RecurringTemplate(
            id=row["id"],
            client_id=row["client_id"],
            name=row["name"],
            frequency=row["frequency"],
            next_run=row["next_run"],
            currency=row["currency"],
            payment_terms_days=row["payment_terms_days"],
            active=bool(row["active"]),
            notes=row["notes"],
        )

    # -- document numbering -------------------------------------------------

    def allocate_number(self, kind, year) -> str:
        """Allocate the next document number for ``kind`` and ``year``.

        Runs inside the caller's transaction when there is one (so a
        rollback also rolls back the allocation and no number is
        burned); otherwise it wraps itself in a transaction.  Format
        is ``INV-YYYY-NNNN`` / ``QTE-...`` / ``CRN-...`` with the
        sequence zero-padded to four digits and growing naturally
        past 9999.  Sequences are independent per kind and year, and
        the store lock makes concurrent allocation safe.  Each
        allocation writes an audit row (table ``sequences``, record id
        = the allocated sequence value, action ``allocate``) inside
        the same transaction, so a rollback leaves no audit row and
        burns no number.
        """
        if not isinstance(kind, str) or kind not in NUMBER_PREFIXES:
            raise ValidationError("kind is not recognized.")
        year = validate_int(year, "year", min_value=1, max_value=9999)
        with self.transaction():
            row = self._fetchone(
                "SELECT next_value FROM sequences WHERE kind = ? AND year = ?",
                (kind, year),
            )
            if row is None:
                value = 1
                self._execute(
                    "INSERT INTO sequences (kind, year, next_value)"
                    " VALUES (?, ?, ?)",
                    (kind, year, 2),
                )
            else:
                value = row["next_value"]
                self._execute(
                    "UPDATE sequences SET next_value = ?"
                    " WHERE kind = ? AND year = ?",
                    (value + 1, kind, year),
                )
            self.audit("sequences", value, "allocate")
            return f"{NUMBER_PREFIXES[kind]}-{year:04d}-{value:04d}"
