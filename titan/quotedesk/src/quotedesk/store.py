"""SQLite persistence. Decimals are stored as TEXT to stay exact."""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from .domain import LineItem, Totals, quote_number
from .errors import NotFoundError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    business_name TEXT NOT NULL DEFAULT '',
    dealer_number TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    logo_path TEXT NOT NULL DEFAULT '',
    number_prefix TEXT NOT NULL DEFAULT 'QD',
    default_payment_terms TEXT NOT NULL DEFAULT '',
    default_validity_days INTEGER NOT NULL DEFAULT 30,
    default_vat_rate TEXT NOT NULL DEFAULT '18'
);
CREATE TABLE IF NOT EXISTS catalog_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT '',
    unit_price TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS counters (
    year INTEGER PRIMARY KEY,
    seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT NOT NULL UNIQUE,
    client_name TEXT NOT NULL,
    client_phone TEXT NOT NULL DEFAULT '',
    client_email TEXT NOT NULL DEFAULT '',
    client_address TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    issue_date TEXT NOT NULL,
    valid_until TEXT,
    sent_date TEXT,
    decided_date TEXT,
    payment_terms TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    discount_percent TEXT NOT NULL DEFAULT '0',
    discount_amount TEXT NOT NULL DEFAULT '0',
    vat_rate TEXT NOT NULL DEFAULT '18',
    vat_included INTEGER NOT NULL DEFAULT 0,
    subtotal TEXT NOT NULL,
    discount_total TEXT NOT NULL,
    net_total TEXT NOT NULL,
    vat_total TEXT NOT NULL,
    grand_total TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quote_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id INTEGER NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
    catalog_id INTEGER,
    description TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT '',
    quantity TEXT NOT NULL,
    unit_price TEXT NOT NULL,
    line_total TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_quotes_status ON quotes(status);
CREATE INDEX IF NOT EXISTS idx_items_quote ON quote_items(quote_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _d(value) -> Decimal:
    return Decimal(str(value))


class Store:
    """Thread-safe wrapper around one SQLite database file."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(_SCHEMA)
            self._conn.execute(
                "INSERT OR IGNORE INTO profile (id) VALUES (1)")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- profile ---------------------------------------------------------
    def get_profile(self) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM profile WHERE id = 1").fetchone()
        return dict(row)

    def update_profile(self, fields: dict) -> dict:
        allowed = {"business_name", "dealer_number", "phone", "email",
                   "address", "logo_path", "number_prefix",
                   "default_payment_terms", "default_validity_days",
                   "default_vat_rate"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            with self._lock:
                self._conn.execute(
                    f"UPDATE profile SET {assignments} WHERE id = 1",
                    list(updates.values()))
                self._conn.commit()
        return self.get_profile()

    # -- catalog ---------------------------------------------------------
    def add_catalog_item(self, name, unit_price: Decimal, description="",
                         category="", unit="") -> dict:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO catalog_items"
                " (name, description, category, unit, unit_price, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (name, description, category, unit, str(unit_price), _now()))
            self._conn.commit()
            item_id = cur.lastrowid
        return self.get_catalog_item(item_id)

    def get_catalog_item(self, item_id: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM catalog_items WHERE id = ?",
                (item_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"catalog item {item_id} not found")
        return self._catalog_dict(row)

    def list_catalog(self, *, include_inactive=False, search="") -> list:
        sql = "SELECT * FROM catalog_items"
        clauses, params = [], []
        if not include_inactive:
            clauses.append("active = 1")
        if search:
            clauses.append("(name LIKE ? OR category LIKE ? OR description LIKE ?)")
            like = f"%{search}%"
            params += [like, like, like]
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY category, name, id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._catalog_dict(r) for r in rows]

    def update_catalog_item(self, item_id: int, fields: dict) -> dict:
        self.get_catalog_item(item_id)
        allowed = {"name", "description", "category", "unit",
                   "unit_price", "active"}
        updates = {k: (str(v) if k == "unit_price" else v)
                   for k, v in fields.items() if k in allowed}
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            with self._lock:
                self._conn.execute(
                    f"UPDATE catalog_items SET {assignments} WHERE id = ?",
                    [*updates.values(), item_id])
                self._conn.commit()
        return self.get_catalog_item(item_id)

    def delete_catalog_item(self, item_id: int) -> None:
        self.get_catalog_item(item_id)
        with self._lock:
            self._conn.execute(
                "DELETE FROM catalog_items WHERE id = ?", (item_id,))
            self._conn.commit()

    @staticmethod
    def _catalog_dict(row) -> dict:
        data = dict(row)
        data["unit_price"] = _d(data["unit_price"])
        data["active"] = bool(data["active"])
        return data

    # -- quotes ----------------------------------------------------------
    def create_quote(self, *, client: dict, items: list[LineItem],
                     totals: Totals, issue_date: date,
                     valid_until: Optional[date], payment_terms: str,
                     notes: str, discount_percent: Decimal,
                     discount_amount: Decimal, status: str = "draft",
                     sent_date: Optional[date] = None,
                     decided_date: Optional[date] = None,
                     prefix: str = "QD") -> dict:
        """Insert quote + items and allocate its number atomically."""
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                year = issue_date.year
                row = self._conn.execute(
                    "SELECT seq FROM counters WHERE year = ?",
                    (year,)).fetchone()
                seq = (row["seq"] + 1) if row else 1
                if row:
                    self._conn.execute(
                        "UPDATE counters SET seq = ? WHERE year = ?",
                        (seq, year))
                else:
                    self._conn.execute(
                        "INSERT INTO counters (year, seq) VALUES (?, ?)",
                        (year, seq))
                number = quote_number(prefix, year, seq)
                now = _now()
                cur = self._conn.execute(
                    "INSERT INTO quotes (number, client_name, client_phone,"
                    " client_email, client_address, status, issue_date,"
                    " valid_until, sent_date, decided_date, payment_terms,"
                    " notes, discount_percent, discount_amount, vat_rate,"
                    " vat_included, subtotal, discount_total, net_total,"
                    " vat_total, grand_total, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (number, client["name"], client.get("phone", ""),
                     client.get("email", ""), client.get("address", ""),
                     status, issue_date.isoformat(),
                     valid_until.isoformat() if valid_until else None,
                     sent_date.isoformat() if sent_date else None,
                     decided_date.isoformat() if decided_date else None,
                     payment_terms, notes, str(discount_percent),
                     str(discount_amount), str(totals.vat_rate),
                     1 if totals.vat_included else 0, str(totals.subtotal),
                     str(totals.discount_amount), str(totals.net),
                     str(totals.vat_amount), str(totals.total), now, now))
                quote_id = cur.lastrowid
                for index, item in enumerate(items):
                    self._conn.execute(
                        "INSERT INTO quote_items (quote_id, catalog_id,"
                        " description, unit, quantity, unit_price,"
                        " line_total, sort_order) VALUES (?,?,?,?,?,?,?,?)",
                        (quote_id, item.catalog_id, item.description,
                         item.unit, str(item.quantity),
                         str(item.unit_price), str(item.line_total), index))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self.get_quote(quote_id)

    def get_quote(self, quote_id) -> dict:
        """Fetch by numeric id or by quote number (e.g. QD-2026-0001)."""
        with self._lock:
            if isinstance(quote_id, int) or str(quote_id).isdigit():
                row = self._conn.execute(
                    "SELECT * FROM quotes WHERE id = ?",
                    (int(quote_id),)).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM quotes WHERE number = ?",
                    (str(quote_id),)).fetchone()
            if row is None:
                raise NotFoundError(f"quote {quote_id} not found")
            items = self._conn.execute(
                "SELECT * FROM quote_items WHERE quote_id = ?"
                " ORDER BY sort_order, id", (row["id"],)).fetchall()
        return self._quote_dict(row, items)

    def list_quotes(self, *, status: str = "", search: str = "",
                    limit: int = 500) -> list:
        sql = "SELECT * FROM quotes"
        clauses, params = [], []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if search:
            clauses.append("(client_name LIKE ? OR number LIKE ?)")
            params += [f"%{search}%", f"%{search}%"]
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY issue_date DESC, id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 5000)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._quote_dict(r, None) for r in rows]

    def update_quote_status(self, quote_id: int, status: str,
                            sent_date=None, decided_date=None) -> dict:
        with self._lock:
            self._conn.execute(
                "UPDATE quotes SET status = ?,"
                " sent_date = COALESCE(?, sent_date),"
                " decided_date = ?, updated_at = ? WHERE id = ?",
                (status,
                 sent_date.isoformat() if sent_date else None,
                 decided_date.isoformat() if decided_date else None,
                 _now(), quote_id))
            self._conn.commit()
        return self.get_quote(quote_id)

    def delete_quote(self, quote_id: int) -> None:
        self.get_quote(quote_id)
        with self._lock:
            self._conn.execute("DELETE FROM quotes WHERE id = ?", (quote_id,))
            self._conn.commit()

    def count_quotes(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) AS c FROM quotes").fetchone()["c"]

    @staticmethod
    def _quote_dict(row, item_rows) -> dict:
        data = dict(row)
        for key in ("discount_percent", "discount_amount", "vat_rate",
                    "subtotal", "discount_total", "net_total", "vat_total",
                    "grand_total"):
            data[key] = _d(data[key])
        data["vat_included"] = bool(data["vat_included"])
        for key in ("issue_date", "valid_until", "sent_date", "decided_date"):
            data[key] = date.fromisoformat(data[key]) if data[key] else None
        if item_rows is not None:
            items = []
            for r in item_rows:
                item = dict(r)
                item["quantity"] = _d(item["quantity"])
                item["unit_price"] = _d(item["unit_price"])
                item["line_total"] = _d(item["line_total"])
                items.append(item)
            data["items"] = items
        return data
