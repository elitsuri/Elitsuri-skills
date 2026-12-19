"""SQLite persistence for TimeDesk (standard library only).

One local database file holds clients, projects, time entries, the
singleton running timer, and settings. Money columns are stored as
TEXT (exact Decimal strings) so no float ever touches an amount.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from decimal import Decimal
from typing import Optional

from .errors import NotFoundError, ValidationError

__all__ = ["Store", "SCHEMA_VERSION"]

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    email      TEXT,
    notes      TEXT NOT NULL DEFAULT '',
    archived   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_clients_name
    ON clients (lower(name));

CREATE TABLE IF NOT EXISTS projects (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id        INTEGER NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
    name             TEXT NOT NULL,
    hourly_rate      TEXT NOT NULL,
    rounding_minutes INTEGER NOT NULL DEFAULT 0,
    archived         INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_client_name
    ON projects (client_id, lower(name));

CREATE TABLE IF NOT EXISTS entries (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    description      TEXT NOT NULL DEFAULT '',
    started_at       TEXT NOT NULL,
    ended_at         TEXT NOT NULL,
    entry_date       TEXT NOT NULL,
    raw_seconds      INTEGER NOT NULL,
    billable_seconds INTEGER NOT NULL,
    hourly_rate      TEXT NOT NULL,
    amount           TEXT NOT NULL,
    billable         INTEGER NOT NULL DEFAULT 1,
    billed           INTEGER NOT NULL DEFAULT 0,
    source           TEXT NOT NULL DEFAULT 'manual',
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entries_date ON entries (entry_date);
CREATE INDEX IF NOT EXISTS idx_entries_project ON entries (project_id);

CREATE TABLE IF NOT EXISTS timer (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    description TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _client_row(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "notes": row["notes"],
        "archived": bool(row["archived"]),
        "created_at": row["created_at"],
    }


def _project_row(row: sqlite3.Row) -> dict:
    data = {
        "id": row["id"],
        "client_id": row["client_id"],
        "name": row["name"],
        "hourly_rate": Decimal(row["hourly_rate"]),
        "rounding_minutes": row["rounding_minutes"],
        "archived": bool(row["archived"]),
        "created_at": row["created_at"],
    }
    if "client_name" in row.keys():
        data["client_name"] = row["client_name"]
    return data


def _entry_row(row: sqlite3.Row) -> dict:
    data = {
        "id": row["id"],
        "project_id": row["project_id"],
        "description": row["description"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "entry_date": row["entry_date"],
        "raw_seconds": row["raw_seconds"],
        "billable_seconds": row["billable_seconds"],
        "hourly_rate": Decimal(row["hourly_rate"]),
        "amount": Decimal(row["amount"]),
        "billable": bool(row["billable"]),
        "billed": bool(row["billed"]),
        "source": row["source"],
        "created_at": row["created_at"],
    }
    keys = row.keys()
    if "project_name" in keys:
        data["project_name"] = row["project_name"]
    if "client_id" in keys:
        data["client_id"] = row["client_id"]
    if "client_name" in keys:
        data["client_name"] = row["client_name"]
    return data


_ENTRY_SELECT = """
SELECT e.*, p.name AS project_name, p.client_id AS client_id,
       c.name AS client_name
FROM entries e
JOIN projects p ON p.id = e.project_id
JOIN clients c ON c.id = p.client_id
"""


class Store:
    """Thread-safe wrapper around one SQLite database file.

    ``path`` may be ``":memory:"`` for tests. A re-entrant lock guards
    every operation so the threaded web server can share one Store.
    """

    def __init__(self, path: str = "timedesk.db"):
        if not isinstance(path, str) or not path.strip():
            raise ValidationError("database path must be a non-empty string")
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
            self._conn.executescript(_SCHEMA)
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- clients ---------------------------------------------------------
    def add_client(self, name, email, notes, created_at) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO clients (name, email, notes, created_at)"
                " VALUES (?, ?, ?, ?)",
                (name, email, notes, created_at),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_client(self, client_id: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM clients WHERE id = ?", (client_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"client {client_id} not found")
        return _client_row(row)

    def find_client_by_name(self, name: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM clients WHERE lower(name) = lower(?)", (name,)
            ).fetchone()
        return _client_row(row) if row else None

    def list_clients(self, include_archived: bool = False) -> list[dict]:
        sql = "SELECT * FROM clients"
        if not include_archived:
            sql += " WHERE archived = 0"
        sql += " ORDER BY lower(name), id"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [_client_row(r) for r in rows]

    def set_client_archived(self, client_id: int, archived: bool) -> None:
        self.get_client(client_id)
        with self._lock:
            self._conn.execute(
                "UPDATE clients SET archived = ? WHERE id = ?",
                (1 if archived else 0, client_id),
            )
            self._conn.commit()

    # -- projects --------------------------------------------------------
    def add_project(self, client_id, name, hourly_rate: Decimal,
                    rounding_minutes, created_at) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO projects"
                " (client_id, name, hourly_rate, rounding_minutes, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (client_id, name, str(hourly_rate), rounding_minutes, created_at),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_project(self, project_id: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT p.*, c.name AS client_name FROM projects p"
                " JOIN clients c ON c.id = p.client_id WHERE p.id = ?",
                (project_id,),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"project {project_id} not found")
        return _project_row(row)

    def find_project_by_name(self, client_id: int, name: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT p.*, c.name AS client_name FROM projects p"
                " JOIN clients c ON c.id = p.client_id"
                " WHERE p.client_id = ? AND lower(p.name) = lower(?)",
                (client_id, name),
            ).fetchone()
        return _project_row(row) if row else None

    def list_projects(self, client_id: Optional[int] = None,
                      include_archived: bool = False) -> list[dict]:
        sql = ("SELECT p.*, c.name AS client_name FROM projects p"
               " JOIN clients c ON c.id = p.client_id WHERE 1 = 1")
        params: list = []
        if client_id is not None:
            sql += " AND p.client_id = ?"
            params.append(client_id)
        if not include_archived:
            sql += " AND p.archived = 0"
        sql += " ORDER BY lower(c.name), lower(p.name), p.id"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_project_row(r) for r in rows]

    def update_project_rate(self, project_id: int, hourly_rate: Decimal) -> None:
        self.get_project(project_id)
        with self._lock:
            self._conn.execute(
                "UPDATE projects SET hourly_rate = ? WHERE id = ?",
                (str(hourly_rate), project_id),
            )
            self._conn.commit()

    def set_project_archived(self, project_id: int, archived: bool) -> None:
        self.get_project(project_id)
        with self._lock:
            self._conn.execute(
                "UPDATE projects SET archived = ? WHERE id = ?",
                (1 if archived else 0, project_id),
            )
            self._conn.commit()

    # -- entries ---------------------------------------------------------
    def add_entry(self, *, project_id, description, started_at, ended_at,
                  entry_date, raw_seconds, billable_seconds, hourly_rate,
                  amount, billable, billed, source, created_at) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO entries (project_id, description, started_at,"
                " ended_at, entry_date, raw_seconds, billable_seconds,"
                " hourly_rate, amount, billable, billed, source, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (project_id, description, started_at, ended_at, entry_date,
                 raw_seconds, billable_seconds, str(hourly_rate), str(amount),
                 1 if billable else 0, 1 if billed else 0, source, created_at),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_entry(self, entry_id: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                _ENTRY_SELECT + " WHERE e.id = ?", (entry_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"entry {entry_id} not found")
        return _entry_row(row)

    def list_entries(self, *, client_id=None, project_id=None,
                     date_from=None, date_to=None, month=None,
                     billed=None, limit=None) -> list[dict]:
        sql = _ENTRY_SELECT + " WHERE 1 = 1"
        params: list = []
        if client_id is not None:
            sql += " AND p.client_id = ?"
            params.append(client_id)
        if project_id is not None:
            sql += " AND e.project_id = ?"
            params.append(project_id)
        if date_from is not None:
            sql += " AND e.entry_date >= ?"
            params.append(date_from)
        if date_to is not None:
            sql += " AND e.entry_date <= ?"
            params.append(date_to)
        if month is not None:
            sql += " AND substr(e.entry_date, 1, 7) = ?"
            params.append(month)
        if billed is not None:
            sql += " AND e.billed = ?"
            params.append(1 if billed else 0)
        sql += " ORDER BY e.started_at, e.id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_entry_row(r) for r in rows]

    def delete_entry(self, entry_id: int) -> None:
        self.get_entry(entry_id)
        with self._lock:
            self._conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
            self._conn.commit()

    def mark_billed(self, *, client_id=None, month=None) -> int:
        """Mark billable, unbilled entries as billed; returns the count."""
        sql = ("UPDATE entries SET billed = 1 WHERE billable = 1 AND billed = 0"
               " AND project_id IN (SELECT id FROM projects WHERE 1 = 1")
        params: list = []
        if client_id is not None:
            sql += " AND client_id = ?"
            params.append(client_id)
        sql += ")"
        if month is not None:
            sql += " AND substr(entry_date, 1, 7) = ?"
            params.append(month)
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.rowcount

    def count_entries_on(self, entry_date: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM entries WHERE entry_date = ?",
                (entry_date,),
            ).fetchone()
        return int(row["n"])

    # -- timer (singleton) ------------------------------------------------
    def get_timer(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT t.*, p.name AS project_name, p.client_id AS client_id,"
                " c.name AS client_name FROM timer t"
                " JOIN projects p ON p.id = t.project_id"
                " JOIN clients c ON c.id = p.client_id WHERE t.id = 1"
            ).fetchone()
        if row is None:
            return None
        return {
            "project_id": row["project_id"],
            "project_name": row["project_name"],
            "client_id": row["client_id"],
            "client_name": row["client_name"],
            "description": row["description"],
            "started_at": row["started_at"],
        }

    def set_timer(self, project_id, description, started_at) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO timer (id, project_id, description, started_at)"
                " VALUES (1, ?, ?, ?)",
                (project_id, description, started_at),
            )
            self._conn.commit()

    def clear_timer(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM timer WHERE id = 1")
            self._conn.commit()

    # -- settings ---------------------------------------------------------
    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()

    def all_settings(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM settings ORDER BY key"
            ).fetchall()
        return {r["key"]: r["value"] for r in rows}
