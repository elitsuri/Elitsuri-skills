"""StockDesk Pro SQLite storage layer.

``Store`` wraps a single ``sqlite3`` connection: idempotent schema, active
foreign keys, validation via ``domain`` before any write, and Hebrew errors from
``errors`` types. Money in agorot (``int``), integer quantities, ``created_at`` is
ISO UTC in seconds generated in code.

Transactions: the connection is in autocommit mode (``isolation_level=None``) and each complex
operation runs inside ``transaction()`` — ``BEGIN IMMEDIATE`` when there is no open
transaction, or ``SAVEPOINT`` when one already exists. This allows the services layer to wrap
multiple Store calls in a single transaction (e.g., receiving a purchase order) and get a full
rollback on failure, without methods here conflicting with the outer transaction.
"""

from __future__ import annotations

import contextlib
import datetime
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

from . import domain
from .errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    StockDeskError,
    ValidationError,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    lead_time_days INTEGER NOT NULL DEFAULT 7 CHECK (lead_time_days >= 0),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    sku TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    supplier_id INTEGER REFERENCES suppliers(id),
    cost_agorot INTEGER NOT NULL DEFAULT 0 CHECK (cost_agorot >= 0),
    price_agorot INTEGER NOT NULL DEFAULT 0 CHECK (price_agorot >= 0),
    reorder_point INTEGER NOT NULL DEFAULT 0 CHECK (reorder_point >= 0),
    reorder_qty INTEGER NOT NULL DEFAULT 0 CHECK (reorder_qty >= 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    kind TEXT NOT NULL,
    qty_delta INTEGER NOT NULL CHECK (qty_delta != 0),
    unit_cost_agorot INTEGER NOT NULL DEFAULT 0 CHECK (unit_cost_agorot >= 0),
    ref TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    id INTEGER PRIMARY KEY,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    status TEXT NOT NULL DEFAULT 'draft',
    expected_date TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    received_at TEXT
);
CREATE TABLE IF NOT EXISTS purchase_order_items (
    id INTEGER PRIMARY KEY,
    po_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_ordered INTEGER NOT NULL CHECK (qty_ordered > 0),
    qty_received INTEGER NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
    unit_cost_agorot INTEGER NOT NULL CHECK (unit_cost_agorot >= 0),
    UNIQUE (po_id, product_id)
);
CREATE INDEX IF NOT EXISTS idx_stock_movements_product
    ON stock_movements (product_id);
CREATE INDEX IF NOT EXISTS idx_purchase_order_items_po
    ON purchase_order_items (po_id);
"""

_SUPPLIER_FIELDS = {"name", "contact_name", "email", "phone", "lead_time_days", "notes"}
_PRODUCT_FIELDS = {
    "sku", "name", "category", "supplier_id", "cost_agorot", "price_agorot",
    "reorder_point", "reorder_qty", "active",
}
_PO_ITEM_FIELDS = {"product_id", "qty_ordered", "unit_cost_agorot"}


def _now_iso() -> str:
    """ISO UTC timestamp in seconds, e.g. ``2026-12-19T06:00:00+00:00``."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _optional_text(value: object, field: str, max_len: int = 500) -> str:
    """Optional text: ``None``/empty -> ``""``, otherwise strip with length limit."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"השדה '{field}' חייב להיות טקסט")
    text = value.strip()
    if len(text) > max_len:
        raise ValidationError(f"השדה '{field}' ארוך מדי (מקסימום {max_len} תווים)")
    return text


def _check_unknown(data: dict, allowed: set[str], what: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ValidationError(
            f"שדות לא מוכרים ב{what}: {', '.join(unknown)}"
        )


def _validate_active(value: object) -> int:
    """``active`` accepts True/False or 0/1 and is returned as 0/1 for storage."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    raise ValidationError("השדה 'active' חייב להיות 0 או 1")


class Store:
    """StockDesk Pro repository over a SQLite file (or ``:memory:`` for testing)."""

    def __init__(self, path: str | Path = "stockdesk.db") -> None:
        self.path = str(path)
        # check_same_thread=False + transaction locking: the web server shares
        # a single instance (especially ":memory:") across request threads.
        self.conn = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False
        )
        self._lock = threading.RLock()
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._closed = False
        self._savepoint_seq = 0
        self.init_schema()

    # -- Infrastructure ---------------------------------------------------------

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Closes the connection; repeated calls are safe."""
        if not self._closed:
            self._closed = True
            self.conn.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise StockDeskError("המאגר סגור")

    def init_schema(self) -> None:
        """Creates tables if missing; safe to call repeatedly."""
        self._ensure_open()
        self.conn.executescript(_SCHEMA)

    @contextlib.contextmanager
    def transaction(self) -> Iterator[None]:
        """Single transaction: BEGIN IMMEDIATE, or SAVEPOINT within an existing transaction.

        On failure, a rollback is performed (full, or up to the savepoint) and the exception is propagated.
        """
        self._ensure_open()
        with self._lock:
            yield from self._transaction_locked()

    def _transaction_locked(self) -> Iterator[None]:
        if self.conn.in_transaction:
            self._savepoint_seq += 1
            name = f"sp_{self._savepoint_seq}"
            self.conn.execute(f"SAVEPOINT {name}")
            try:
                yield
            except BaseException:
                self.conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                self.conn.execute(f"RELEASE SAVEPOINT {name}")
                raise
            else:
                self.conn.execute(f"RELEASE SAVEPOINT {name}")
        else:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def _fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def _fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    # -- Suppliers ----------------------------------------------------------

    def add_supplier(self, data: dict) -> dict:
        """Adds a validated supplier; duplicate name -> ``ConflictError``."""
        self._ensure_open()
        if not isinstance(data, dict):
            raise ValidationError("נתוני ספק חייבים להיות מילון")
        _check_unknown(data, _SUPPLIER_FIELDS, "ספק")
        values = {
            "name": domain.require_text(data.get("name"), "name"),
            "contact_name": _optional_text(data.get("contact_name"), "contact_name"),
            "email": domain.validate_email(data.get("email", "")),
            "phone": _optional_text(data.get("phone"), "phone", max_len=50),
            "lead_time_days": domain.require_int(
                data.get("lead_time_days", 7), "lead_time_days", min_value=0
            ),
            "notes": _optional_text(data.get("notes"), "notes", max_len=1000),
        }
        try:
            cur = self.conn.execute(
                "INSERT INTO suppliers (name, contact_name, email, phone,"
                " lead_time_days, notes, created_at) VALUES (?,?,?,?,?,?,?)",
                (*values.values(), _now_iso()),
            )
        except sqlite3.IntegrityError:
            raise ConflictError(f"כבר קיים ספק בשם '{values['name']}'") from None
        return self.get_supplier(cur.lastrowid)

    def get_supplier(self, supplier_id: int) -> dict:
        self._ensure_open()
        sid = domain.require_int(supplier_id, "supplier_id", min_value=1)
        row = self._fetchone("SELECT * FROM suppliers WHERE id=?", (sid,))
        if row is None:
            raise NotFoundError(f"ספק {sid} לא נמצא")
        return row

    def list_suppliers(self) -> list[dict]:
        self._ensure_open()
        return self._fetchall("SELECT * FROM suppliers ORDER BY id")

    # -- Products ---------------------------------------------------------

    def _validate_product_values(self, data: dict, partial: bool) -> dict:
        """Validates product fields; in partial mode, only submitted fields are checked and returned."""
        values: dict = {}

        def present(field: str) -> bool:
            return field in data or not partial

        if present("sku"):
            values["sku"] = domain.validate_sku(data.get("sku"))
        if present("name"):
            values["name"] = domain.require_text(data.get("name"), "name")
        if present("category"):
            values["category"] = _optional_text(data.get("category"), "category")
        if present("supplier_id"):
            supplier_id = data.get("supplier_id")
            if supplier_id is not None:
                supplier_id = domain.require_int(
                    supplier_id, "supplier_id", min_value=1
                )
                self.get_supplier(supplier_id)  # NotFoundError if no such supplier exists
            values["supplier_id"] = supplier_id
        if present("cost_agorot"):
            values["cost_agorot"] = domain.validate_agorot(
                data.get("cost_agorot", 0), "cost_agorot"
            )
        if present("price_agorot"):
            values["price_agorot"] = domain.validate_agorot(
                data.get("price_agorot", 0), "price_agorot"
            )
        if present("reorder_point"):
            values["reorder_point"] = domain.require_int(
                data.get("reorder_point", 0), "reorder_point", min_value=0
            )
        if present("reorder_qty"):
            values["reorder_qty"] = domain.require_int(
                data.get("reorder_qty", 0), "reorder_qty", min_value=0
            )
        if present("active"):
            values["active"] = _validate_active(data.get("active", 1))
        return values

    def add_product(self, data: dict) -> dict:
        """Adds a validated product; duplicate SKU -> ``ConflictError``."""
        self._ensure_open()
        if not isinstance(data, dict):
            raise ValidationError("נתוני מוצר חייבים להיות מילון")
        _check_unknown(data, _PRODUCT_FIELDS, "מוצר")
        values = self._validate_product_values(data, partial=False)
        cols = list(values)
        try:
            cur = self.conn.execute(
                f"INSERT INTO products ({', '.join(cols)}, created_at)"
                f" VALUES ({', '.join('?' for _ in cols)}, ?)",
                (*[values[c] for c in cols], _now_iso()),
            )
        except sqlite3.IntegrityError:
            raise ConflictError(f"כבר קיים מוצר עם מק\"ט '{values['sku']}'") from None
        return self.get_product(cur.lastrowid)

    def get_product(self, product_id: int) -> dict:
        self._ensure_open()
        pid = domain.require_int(product_id, "product_id", min_value=1)
        row = self._fetchone("SELECT * FROM products WHERE id=?", (pid,))
        if row is None:
            raise NotFoundError(f"מוצר {pid} לא נמצא")
        return row

    def get_product_by_sku(self, sku: str) -> dict:
        self._ensure_open()
        normalized = domain.validate_sku(sku)
        row = self._fetchone("SELECT * FROM products WHERE sku=?", (normalized,))
        if row is None:
            raise NotFoundError(f"מוצר עם מק\"ט '{normalized}' לא נמצא")
        return row

    def list_products(self, active_only: bool = False) -> list[dict]:
        self._ensure_open()
        sql = "SELECT * FROM products"
        if active_only:
            sql += " WHERE active=1"
        return self._fetchall(sql + " ORDER BY id")

    def update_product(self, product_id: int, data: dict) -> dict:
        """Updates only allowed fields; an empty dictionary returns the product as-is."""
        self._ensure_open()
        product = self.get_product(product_id)
        if not isinstance(data, dict):
            raise ValidationError("נתוני עדכון מוצר חייבים להיות מילון")
        _check_unknown(data, _PRODUCT_FIELDS, "עדכון מוצר")
        values = self._validate_product_values(data, partial=True)
        if not values:
            return product
        assignments = ", ".join(f"{col}=?" for col in values)
        try:
            self.conn.execute(
                f"UPDATE products SET {assignments} WHERE id=?",
                (*values.values(), product["id"]),
            )
        except sqlite3.IntegrityError:
            raise ConflictError(
                f"כבר קיים מוצר עם מק\"ט '{values.get('sku')}'"
            ) from None
        return self.get_product(product["id"])

    def deactivate_product(self, product_id: int) -> dict:
        """Marks a product as inactive (does not delete movement history)."""
        product = self.get_product(product_id)
        self.conn.execute(
            "UPDATE products SET active=0 WHERE id=?", (product["id"],)
        )
        return self.get_product(product["id"])

    # -- Inventory and Movements ----------------------------------------------------

    def on_hand(self, product_id: int) -> int:
        """Stock balance = sum of all ``qty_delta``; 0 when there are no movements."""
        self._ensure_open()
        product = self.get_product(product_id)
        row = self.conn.execute(
            "SELECT COALESCE(SUM(qty_delta), 0) AS total"
            " FROM stock_movements WHERE product_id=?",
            (product["id"],),
        ).fetchone()
        return int(row["total"])

    def list_movements(
        self, product_id: int | None = None, limit: int = 100
    ) -> list[dict]:
        """Movements from newest to oldest, with a quantity limit."""
        self._ensure_open()
        limit = domain.require_int(limit, "limit", min_value=1, max_value=10000)
        if product_id is None:
            return self._fetchall(
                "SELECT * FROM stock_movements ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        product = self.get_product(product_id)
        return self._fetchall(
            "SELECT * FROM stock_movements WHERE product_id=?"
            " ORDER BY id DESC LIMIT ?",
            (product["id"], limit),
        )

    def add_movement(
        self,
        product_id: int,
        kind: str,
        qty_delta: int,
        unit_cost_agorot: int = 0,
        ref: str = "",
        note: str = "",
    ) -> dict:
        """Records a stock movement in a transaction.

        The sign is enforced by type: ``purchase``/``return`` positive,
        ``sale``/``damage`` negative, ``adjustment``/``count`` any sign.
        If the balance after the movement is negative — ``InsufficientStockError``
        and nothing is written.
        """
        self._ensure_open()
        if kind not in domain.MOVEMENT_KINDS:
            raise ValidationError(
                f"סוג תנועה לא תקין: '{kind}'"
                f" (מותר: {', '.join(domain.MOVEMENT_KINDS)})"
            )
        qty_delta = domain.require_int(qty_delta, "qty_delta")
        if qty_delta == 0:
            raise ValidationError("השדה 'qty_delta' לא יכול להיות אפס")
        # Sign according to type: purchase/return add, sale/damage subtract,
        # adjustment/count are corrections/counts and thus carry any sign.
        if kind in ("purchase", "return") and qty_delta < 0:
            raise ValidationError(
                f"תנועת '{kind}' חייבת להיות חיובית (התקבל {qty_delta})"
            )
        if kind in ("sale", "damage") and qty_delta > 0:
            raise ValidationError(
                f"תנועת '{kind}' חייבת להיות שלילית (התקבל {qty_delta})"
            )
        unit_cost_agorot = domain.validate_agorot(
            unit_cost_agorot, "unit_cost_agorot"
        )
        ref = _optional_text(ref, "ref")
        note = _optional_text(note, "note", max_len=1000)
        with self.transaction():
            product = self.get_product(product_id)
            current = self.on_hand(product["id"])
            if current + qty_delta < 0:
                raise InsufficientStockError(
                    f"מלאי לא מספיק למוצר '{product['sku']}':"
                    f" יש {current}, ביקשו להוריד {-qty_delta}"
                )
            cur = self.conn.execute(
                "INSERT INTO stock_movements (product_id, kind, qty_delta,"
                " unit_cost_agorot, ref, note, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (product["id"], kind, qty_delta, unit_cost_agorot,
                 ref, note, _now_iso()),
            )
            movement_id = cur.lastrowid
        row = self._fetchone(
            "SELECT * FROM stock_movements WHERE id=?", (movement_id,)
        )
        assert row is not None
        return row

    # -- Purchase Orders ------------------------------------------------------

    def create_po(
        self,
        supplier_id: int,
        items: list[dict],
        expected_date: str | None = None,
        note: str = "",
    ) -> dict:
        """Creates a purchase order in draft status with items, in a single transaction.

        Each item: ``product_id``, ``qty_ordered`` (>0), and ``unit_cost_agorot``
        (if missing — current product cost). At least one item, no duplicate products.
        """
        self._ensure_open()
        supplier = self.get_supplier(supplier_id)
        if expected_date is not None and expected_date != "":
            expected = domain.validate_date(expected_date, "expected_date")
        else:
            expected = None
        note = _optional_text(note, "note", max_len=1000)
        if not isinstance(items, list) or not items:
            raise ValidationError("הזמנת רכש חייבת לכלול לפחות פריט אחד")
        seen: set[int] = set()
        clean_items: list[tuple[int, int, int]] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("פריט הזמנת רכש חייב להיות מילון")
            _check_unknown(item, _PO_ITEM_FIELDS, "פריט הזמנת רכש")
            product = self.get_product(item.get("product_id"))
            if product["id"] in seen:
                raise ValidationError(
                    f"מוצר '{product['sku']}' מופיע פעמיים באותה הזמנה"
                )
            seen.add(product["id"])
            qty_ordered = domain.require_int(
                item.get("qty_ordered"), "qty_ordered", min_value=1
            )
            unit_cost = item.get("unit_cost_agorot")
            if unit_cost is None:
                unit_cost = product["cost_agorot"]
            unit_cost = domain.validate_agorot(unit_cost, "unit_cost_agorot")
            clean_items.append((product["id"], qty_ordered, unit_cost))
        with self.transaction():
            cur = self.conn.execute(
                "INSERT INTO purchase_orders (supplier_id, status,"
                " expected_date, note, created_at) VALUES (?, 'draft', ?, ?, ?)",
                (supplier["id"], expected, note, _now_iso()),
            )
            po_id = cur.lastrowid
            self.conn.executemany(
                "INSERT INTO purchase_order_items (po_id, product_id,"
                " qty_ordered, qty_received, unit_cost_agorot)"
                " VALUES (?, ?, ?, 0, ?)",
                [(po_id, pid, qty, cost) for pid, qty, cost in clean_items],
            )
        return self.get_po(po_id)

    def get_po(self, po_id: int) -> dict:
        """Purchase order with ``items`` and ``total_agorot`` (ordered sum)."""
        self._ensure_open()
        pid = domain.require_int(po_id, "po_id", min_value=1)
        po = self._fetchone("SELECT * FROM purchase_orders WHERE id=?", (pid,))
        if po is None:
            raise NotFoundError(f"הזמנת רכש {pid} לא נמצאה")
        items = self._fetchall(
            "SELECT * FROM purchase_order_items WHERE po_id=? ORDER BY id",
            (pid,),
        )
        po["items"] = items
        po["total_agorot"] = sum(
            item["qty_ordered"] * item["unit_cost_agorot"] for item in items
        )
        return po

    def list_pos(self, status: str | None = None) -> list[dict]:
        """All purchase orders (with items and sum), optionally by status."""
        self._ensure_open()
        if status is None:
            rows = self._fetchall("SELECT id FROM purchase_orders ORDER BY id")
        else:
            if status not in domain.PO_STATUSES:
                raise ValidationError(f"סטטוס הזמנת רכש לא תקין: '{status}'")
            rows = self._fetchall(
                "SELECT id FROM purchase_orders WHERE status=? ORDER BY id",
                (status,),
            )
        return [self.get_po(row["id"]) for row in rows]

    def set_po_status(self, po_id: int, status: str) -> dict:
        """Transitions status according to ``po_transition_allowed``; not allowed -> ConflictError.

        Transition to ``received`` is rejected (``ConflictError``) if not all items
        were received in full — closing is done only via ``services.receive_po``.
        """
        self._ensure_open()
        if status not in domain.PO_STATUSES:
            raise ValidationError(f"סטטוס הזמנת רכש לא תקין: '{status}'")
        with self.transaction():
            po = self.get_po(po_id)
            if not domain.po_transition_allowed(po["status"], status):
                raise ConflictError(
                    f"אי אפשר לעבור מהסטטוס '{po['status']}' ל־'{status}'"
                )
            if status == "received" and any(
                item["qty_received"] < item["qty_ordered"]
                for item in po["items"]
            ):
                # Close as "received" only when goods are actually fully received
                # via receive_po — not by manual status switching.
                raise ConflictError(
                    "אי אפשר לסמן הזמנה כהתקבלה לפני שכל הפריטים "
                    "התקבלו במלואם (קבלת סחורה דרך receive_po)"
                )
            if status == "received" and po["received_at"] is None:
                self.conn.execute(
                    "UPDATE purchase_orders SET status=?, received_at=?"
                    " WHERE id=?",
                    (status, _now_iso(), po["id"]),
                )
            else:
                self.conn.execute(
                    "UPDATE purchase_orders SET status=? WHERE id=?",
                    (status, po["id"]),
                )
        return self.get_po(po_id)
