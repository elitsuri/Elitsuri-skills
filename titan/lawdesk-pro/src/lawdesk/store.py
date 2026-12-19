"""SQLite storage. One local file, WAL, foreign keys on."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    id_number TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS matters (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    title TEXT NOT NULL,
    area TEXT NOT NULL DEFAULT 'other',
    status TEXT NOT NULL DEFAULT 'open',
    court TEXT NOT NULL DEFAULT '',
    case_number TEXT NOT NULL DEFAULT '',
    opposing_party TEXT NOT NULL DEFAULT '',
    attorney TEXT NOT NULL DEFAULT '',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    opened_on TEXT NOT NULL,
    closed_on TEXT,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS deadlines (
    id INTEGER PRIMARY KEY,
    matter_id INTEGER NOT NULL REFERENCES matters(id),
    kind TEXT NOT NULL DEFAULT 'other',
    title TEXT NOT NULL,
    due_at TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL DEFAULT 60,
    priority TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'pending',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS time_entries (
    id INTEGER PRIMARY KEY,
    matter_id INTEGER NOT NULL REFERENCES matters(id),
    worked_on TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    billable INTEGER NOT NULL DEFAULT 1,
    billed_charge_id INTEGER REFERENCES charges(id)
);
CREATE TABLE IF NOT EXISTS charges (
    id INTEGER PRIMARY KEY,
    matter_id INTEGER NOT NULL REFERENCES matters(id),
    kind TEXT NOT NULL DEFAULT 'fee',
    description TEXT NOT NULL DEFAULT '',
    net_cents INTEGER NOT NULL,
    vat_cents INTEGER NOT NULL DEFAULT 0,
    issued_on TEXT NOT NULL,
    due_on TEXT,
    voided INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    matter_id INTEGER NOT NULL REFERENCES matters(id),
    amount_cents INTEGER NOT NULL,
    method TEXT NOT NULL DEFAULT 'bank_transfer',
    paid_on TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS trust_entries (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    matter_id INTEGER REFERENCES matters(id),
    kind TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    entry_on TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_matters_client ON matters(client_id);
CREATE INDEX IF NOT EXISTS idx_deadlines_matter ON deadlines(matter_id, status, due_at);
CREATE INDEX IF NOT EXISTS idx_time_matter ON time_entries(matter_id, billed_charge_id);
CREATE INDEX IF NOT EXISTS idx_charges_matter ON charges(matter_id, voided);
CREATE INDEX IF NOT EXISTS idx_payments_matter ON payments(matter_id);
CREATE INDEX IF NOT EXISTS idx_trust_client ON trust_entries(client_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_clients_id_number
    ON clients(id_number) WHERE id_number<>'';
"""


class Store:
    def __init__(self, path):
        self.path = str(Path(path).expanduser()) if str(path) != ":memory:" else ":memory:"
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._tx_depth = 0
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @contextmanager
    def transaction(self):
        """Atomic check+write: BEGIN IMMEDIATE serializes writers across
        threads and processes; reentrant within one thread."""
        with self._lock:
            if self._tx_depth:
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            finally:
                self._tx_depth = 0

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def query_one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def insert(self, sql, params=()):
        with self.transaction() as conn:
            cur = conn.execute(sql, params)
            return cur.lastrowid

    def close(self):
        with self._lock:
            self.conn.close()
