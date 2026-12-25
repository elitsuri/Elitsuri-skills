"""SQLite storage for SkiDesk Pro.

One file, WAL journal.  All access is serialized through one
re-entrant lock so web threads and the CLI can share a Store safely.
Service mutations run inside BEGIN IMMEDIATE transactions: if the
body raises, everything rolls back, so a rejected operation never
leaves half-written records and a second checkout of the same asset
fails cleanly instead of double-booking it.

Sequence numbers (rental contract, invoice, gift-card code) come from
a ``counters`` high-water table that only ever moves forward, so a
number is never reissued -- not after a void or a cancellation.  A
corrupt or foreign file is refused instead of being silently
replaced.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 2
APP_MARKER = "skidesk-pro"

TABLE_COLUMNS = {
    "settings": ("key", "value"),
    "counters": ("name", "value"),
    "customers": ("id", "name", "phone", "email", "height_cm",
                  "weight_kg", "boot_size", "ability_level",
                  "waiver_signed", "waiver_signed_on", "notes",
                  "active", "created_at"),
    "staff": ("id", "name", "role", "email", "phone",
              "hourly_rate_cents", "active", "notes", "created_at"),
    "equipment": ("id", "asset_code", "equip_type", "brand", "model",
                  "size_label", "length_cm", "condition", "status",
                  "purchase_cost_cents", "rate_half_day_cents",
                  "rate_day_cents", "rate_weekend_cents",
                  "rate_week_cents", "deposit_cents", "din_min_x10",
                  "din_max_x10", "rental_count",
                  "rentals_since_service", "notes", "created_at"),
    "service_catalog": ("id", "code", "name", "price_cents",
                        "estimated_minutes", "active", "notes",
                        "created_at"),
    "products": ("id", "sku", "name", "category", "stock",
                 "reorder_point", "cost_cents", "price_cents",
                 "active", "notes", "created_at"),
    "stock_moves": ("id", "product_id", "delta", "balance_after",
                    "reason", "ref_type", "ref_id", "created_at"),
    "rentals": ("id", "contract_number", "customer_id", "status",
                "start_at", "end_at", "checked_out_at", "returned_at",
                "cancelled_at", "subtotal_cents", "discount_cents",
                "discount_reason", "late_fee_cents", "damage_cents",
                "tax_bps", "tax_cents", "total_cents",
                "deposit_required_cents", "notes", "created_at"),
    "rental_items": ("id", "rental_id", "equipment_id", "rate_plan",
                     "units", "unit_rate_cents", "line_total_cents",
                     "deposit_cents", "returned_at",
                     "return_condition", "damage_cents",
                     "damage_notes"),
    "service_jobs": ("id", "ticket_number", "customer_id",
                     "equipment_id", "customer_equipment", "status",
                     "technician_id", "promised_on", "rush_fee_cents",
                     "discount_cents", "discount_reason",
                     "services_cents", "parts_cents", "tax_bps",
                     "tax_cents", "total_cents", "labor_minutes",
                     "received_at", "ready_at", "picked_up_at",
                     "cancelled_at", "notes", "created_at"),
    "job_services": ("id", "job_id", "service_id", "service_code",
                     "description", "quantity", "unit_price_cents",
                     "line_total_cents", "estimated_minutes"),
    "job_parts": ("id", "job_id", "product_id", "sku", "description",
                  "quantity", "unit_price_cents", "line_total_cents",
                  "returned_quantity"),
    "sales": ("id", "customer_id", "status", "subtotal_cents",
              "discount_cents", "discount_reason", "tax_bps",
              "tax_cents", "total_cents", "refunded_cents", "notes",
              "created_at"),
    "sale_items": ("id", "sale_id", "product_id", "sku", "description",
                   "quantity", "unit_price_cents", "line_total_cents",
                   "returned_quantity"),
    "payments": ("id", "ref_type", "ref_id", "kind", "method",
                 "amount_cents", "gift_card_code", "notes",
                 "created_at"),
    "gift_cards": ("id", "code", "initial_cents", "balance_cents",
                   "issued_on", "expires_on", "voided", "void_reason",
                   "created_at"),
    "gift_ledger": ("id", "gift_card_id", "delta_cents",
                    "balance_after", "reason", "ref_type", "ref_id",
                    "created_at"),
    "invoices": ("id", "number", "ref_type", "ref_id", "customer_id",
                 "subtotal_cents", "discount_cents", "tax_bps",
                 "tax_cents", "total_cents", "status", "void_reason",
                 "issued_at", "voided_at", "lines_json"),
}

_DDL = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '', height_cm INTEGER NOT NULL DEFAULT 0,
  weight_kg INTEGER NOT NULL DEFAULT 0, boot_size TEXT NOT NULL DEFAULT '',
  ability_level TEXT NOT NULL DEFAULT 'unknown',
  waiver_signed INTEGER NOT NULL DEFAULT 0, waiver_signed_on TEXT,
  notes TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS staff(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL,
  email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
  hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equipment(
  id INTEGER PRIMARY KEY, asset_code TEXT NOT NULL UNIQUE,
  equip_type TEXT NOT NULL, brand TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '', size_label TEXT NOT NULL DEFAULT '',
  length_cm INTEGER NOT NULL DEFAULT 0,
  condition TEXT NOT NULL DEFAULT 'good',
  status TEXT NOT NULL DEFAULT 'available',
  purchase_cost_cents INTEGER NOT NULL DEFAULT 0,
  rate_half_day_cents INTEGER NOT NULL DEFAULT 0,
  rate_day_cents INTEGER NOT NULL DEFAULT 0,
  rate_weekend_cents INTEGER NOT NULL DEFAULT 0,
  rate_week_cents INTEGER NOT NULL DEFAULT 0,
  deposit_cents INTEGER NOT NULL DEFAULT 0,
  din_min_x10 INTEGER, din_max_x10 INTEGER,
  rental_count INTEGER NOT NULL DEFAULT 0,
  rentals_since_service INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS service_catalog(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  price_cents INTEGER NOT NULL, estimated_minutes INTEGER NOT NULL DEFAULT 30,
  active INTEGER NOT NULL DEFAULT 1, notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'other', stock INTEGER NOT NULL DEFAULT 0,
  reorder_point INTEGER NOT NULL DEFAULT 0,
  cost_cents INTEGER NOT NULL DEFAULT 0,
  price_cents INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stock_moves(
  id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, delta INTEGER NOT NULL,
  balance_after INTEGER NOT NULL, reason TEXT NOT NULL,
  ref_type TEXT NOT NULL DEFAULT '', ref_id INTEGER,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rentals(
  id INTEGER PRIMARY KEY, contract_number TEXT NOT NULL UNIQUE,
  customer_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'reserved',
  start_at TEXT NOT NULL, end_at TEXT NOT NULL, checked_out_at TEXT,
  returned_at TEXT, cancelled_at TEXT,
  subtotal_cents INTEGER NOT NULL DEFAULT 0,
  discount_cents INTEGER NOT NULL DEFAULT 0,
  discount_reason TEXT NOT NULL DEFAULT '',
  late_fee_cents INTEGER NOT NULL DEFAULT 0,
  damage_cents INTEGER NOT NULL DEFAULT 0,
  tax_bps INTEGER NOT NULL DEFAULT 0, tax_cents INTEGER NOT NULL DEFAULT 0,
  total_cents INTEGER NOT NULL DEFAULT 0,
  deposit_required_cents INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rental_items(
  id INTEGER PRIMARY KEY, rental_id INTEGER NOT NULL,
  equipment_id INTEGER NOT NULL, rate_plan TEXT NOT NULL,
  units INTEGER NOT NULL, unit_rate_cents INTEGER NOT NULL,
  line_total_cents INTEGER NOT NULL, deposit_cents INTEGER NOT NULL DEFAULT 0,
  returned_at TEXT, return_condition TEXT, damage_cents INTEGER NOT NULL DEFAULT 0,
  damage_notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS service_jobs(
  id INTEGER PRIMARY KEY, ticket_number TEXT NOT NULL UNIQUE,
  customer_id INTEGER, equipment_id INTEGER,
  customer_equipment TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'received', technician_id INTEGER,
  promised_on TEXT, rush_fee_cents INTEGER NOT NULL DEFAULT 0,
  discount_cents INTEGER NOT NULL DEFAULT 0,
  discount_reason TEXT NOT NULL DEFAULT '',
  services_cents INTEGER NOT NULL DEFAULT 0,
  parts_cents INTEGER NOT NULL DEFAULT 0,
  tax_bps INTEGER NOT NULL DEFAULT 0, tax_cents INTEGER NOT NULL DEFAULT 0,
  total_cents INTEGER NOT NULL DEFAULT 0,
  labor_minutes INTEGER NOT NULL DEFAULT 0,
  received_at TEXT NOT NULL, ready_at TEXT, picked_up_at TEXT,
  cancelled_at TEXT, notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job_services(
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, service_id INTEGER,
  service_code TEXT NOT NULL, description TEXT NOT NULL,
  quantity INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL,
  line_total_cents INTEGER NOT NULL,
  estimated_minutes INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS job_parts(
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  sku TEXT NOT NULL, description TEXT NOT NULL, quantity INTEGER NOT NULL,
  unit_price_cents INTEGER NOT NULL, line_total_cents INTEGER NOT NULL,
  returned_quantity INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sales(
  id INTEGER PRIMARY KEY, customer_id INTEGER,
  status TEXT NOT NULL DEFAULT 'completed',
  subtotal_cents INTEGER NOT NULL DEFAULT 0,
  discount_cents INTEGER NOT NULL DEFAULT 0,
  discount_reason TEXT NOT NULL DEFAULT '',
  tax_bps INTEGER NOT NULL DEFAULT 0, tax_cents INTEGER NOT NULL DEFAULT 0,
  total_cents INTEGER NOT NULL DEFAULT 0,
  refunded_cents INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sale_items(
  id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL,
  product_id INTEGER NOT NULL, sku TEXT NOT NULL,
  description TEXT NOT NULL, quantity INTEGER NOT NULL,
  unit_price_cents INTEGER NOT NULL, line_total_cents INTEGER NOT NULL,
  returned_quantity INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, ref_type TEXT NOT NULL, ref_id INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'charge', method TEXT NOT NULL,
  amount_cents INTEGER NOT NULL, gift_card_code TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gift_cards(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
  initial_cents INTEGER NOT NULL, balance_cents INTEGER NOT NULL,
  issued_on TEXT NOT NULL, expires_on TEXT,
  voided INTEGER NOT NULL DEFAULT 0, void_reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gift_ledger(
  id INTEGER PRIMARY KEY, gift_card_id INTEGER NOT NULL,
  delta_cents INTEGER NOT NULL, balance_after INTEGER NOT NULL,
  reason TEXT NOT NULL, ref_type TEXT NOT NULL DEFAULT '', ref_id INTEGER,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE,
  ref_type TEXT NOT NULL, ref_id INTEGER NOT NULL, customer_id INTEGER,
  subtotal_cents INTEGER NOT NULL, discount_cents INTEGER NOT NULL DEFAULT 0,
  tax_bps INTEGER NOT NULL DEFAULT 0, tax_cents INTEGER NOT NULL DEFAULT 0,
  total_cents INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'issued',
  void_reason TEXT NOT NULL DEFAULT '', issued_at TEXT NOT NULL,
  voided_at TEXT,
  lines_json TEXT NOT NULL DEFAULT '{"lines":[],"returns_cents":0}');
CREATE INDEX IF NOT EXISTS idx_rental_items_equip ON rental_items(equipment_id);
CREATE INDEX IF NOT EXISTS idx_payments_ref ON payments(ref_type, ref_id);
CREATE INDEX IF NOT EXISTS idx_rentals_customer ON rentals(customer_id);
"""


class Store:
    def __init__(self, path="skidesk.db"):
        self.path = path
        self.lock = threading.RLock()
        self._local = threading.local()
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > 0:
                self._check_existing(path)
        self.conn = sqlite3.connect(path, check_same_thread=False,
                                    isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(_DDL)
            self._migrate()
            for key, value in DEFAULT_SETTINGS.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO settings(key,value) "
                    "VALUES(?,?)", (key, value))
            self.conn.execute(
                "INSERT OR IGNORE INTO settings(key,value) "
                "VALUES('app_marker',?)", (APP_MARKER,))
            self.conn.execute(
                "INSERT INTO settings(key,value) "
                "VALUES('schema_version',?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value", (str(SCHEMA_VERSION),))

    def _migrate(self):
        """Bring an older database file up to the current schema.
        v1 -> v2: invoices gain the frozen lines_json snapshot."""
        columns = {row[1] for row in self.conn.execute(
            "PRAGMA table_info(invoices)")}
        if "lines_json" not in columns:
            self.conn.execute(
                "ALTER TABLE invoices ADD COLUMN lines_json "
                "TEXT NOT NULL DEFAULT "
                "'{\"lines\":[],\"returns_cents\":0}'")

    @staticmethod
    def _check_existing(path):
        try:
            probe = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                row = probe.execute(
                    "SELECT value FROM settings WHERE key='app_marker'"
                ).fetchone()
                version_row = probe.execute(
                    "SELECT value FROM settings "
                    "WHERE key='schema_version'").fetchone()
            finally:
                probe.close()
        except sqlite3.Error:
            raise ValidationError(
                f"{path} is not a SkiDesk Pro database file")
        if not row or row[0] != APP_MARKER:
            raise ValidationError(
                f"{path} is not a SkiDesk Pro database file")
        if version_row is not None:
            try:
                version = int(version_row[0])
            except (TypeError, ValueError):
                raise ValidationError(
                    f"{path} has a corrupt schema version")
            if version > SCHEMA_VERSION:
                raise ValidationError(
                    f"{path} was created by a newer version of "
                    "SkiDesk Pro; upgrade before opening it")

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE write transaction, re-entrant per thread.

        Service mutations wrap their whole check-then-act sequence in
        one of these, so validation reads and the writes they guard
        are serialized against other threads *and* other processes
        sharing the database file.  Nested calls (a mutation calling
        another mutation) join the outer transaction instead of
        issuing a second BEGIN."""
        with self.lock:
            depth = getattr(self._local, "depth", 0)
            if depth:
                self._local.depth = depth + 1
                try:
                    yield self.conn
                finally:
                    self._local.depth = depth
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._local.depth = 1
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
            finally:
                self._local.depth = 0

    def query(self, sql, params=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params)]

    def query_one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def next_counter(self, conn, name):
        conn.execute(
            "INSERT INTO counters(name,value) VALUES(?,1) "
            "ON CONFLICT(name) DO UPDATE SET value=value+1", (name,))
        return conn.execute(
            "SELECT value FROM counters WHERE name=?",
            (name,)).fetchone()[0]

    def get_setting(self, key):
        row = self.query_one(
            "SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else DEFAULT_SETTINGS.get(key, "")

    def close(self):
        with self.lock:
            self.conn.close()
