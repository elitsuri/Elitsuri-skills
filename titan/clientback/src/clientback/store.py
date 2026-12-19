"""SQLite persistence for ClientBack (single local file)."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Optional

from .domain import Client, MessageLog, Visit
from .errors import NotFoundError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    birthday TEXT
);
CREATE TABLE IF NOT EXISTS visits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    treatment TEXT NOT NULL,
    amount_cents INTEGER NOT NULL DEFAULT 0 CHECK (amount_cents >= 0)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('winback','birthday')),
    sent_day TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_visits_client ON visits(client_id, day);
CREATE INDEX IF NOT EXISTS idx_messages_client ON messages(client_id, kind, sent_day);
"""


def _client(row) -> Client:
    return Client(id=row[0], name=row[1], phone=row[2],
                  birthday=date.fromisoformat(row[3]) if row[3] else None)


def _visit(row) -> Visit:
    return Visit(id=row[0], client_id=row[1], day=date.fromisoformat(row[2]),
                 treatment=row[3], amount_cents=row[4])


def _message(row) -> MessageLog:
    return MessageLog(id=row[0], client_id=row[1], kind=row[2],
                      sent_day=date.fromisoformat(row[3]), text=row[4])


class Store:
    def __init__(self, path: str | Path = "clientback.db"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the local web UI serves from handler
        # threads; it serializes access with its own lock.
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(_SCHEMA)

    # ------------------------------------------------------------- clients
    def add_client(self, name: str, phone: str = "",
                   birthday: Optional[date] = None,
                   client_id: Optional[int] = None) -> Client:
        with self._conn:
            if client_id is None:
                cur = self._conn.execute(
                    "INSERT INTO clients(name, phone, birthday) VALUES (?,?,?)",
                    (name, phone, birthday.isoformat() if birthday else None))
                client_id = cur.lastrowid
            else:
                self._conn.execute(
                    "INSERT INTO clients(id, name, phone, birthday) VALUES (?,?,?,?)",
                    (client_id, name, phone, birthday.isoformat() if birthday else None))
        return Client(client_id, name, phone, birthday)

    def get_client(self, client_id: int) -> Client:
        row = self._conn.execute(
            "SELECT id, name, phone, birthday FROM clients WHERE id=?",
            (client_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"client {client_id} not found")
        return _client(row)

    def find_client(self, client_id: int) -> Optional[Client]:
        try:
            return self.get_client(client_id)
        except NotFoundError:
            return None

    def list_clients(self, search: str = "") -> list[Client]:
        if search:
            like = f"%{search}%"
            rows = self._conn.execute(
                "SELECT id, name, phone, birthday FROM clients "
                "WHERE name LIKE ? OR phone LIKE ? ORDER BY name, id",
                (like, like)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, name, phone, birthday FROM clients ORDER BY name, id"
            ).fetchall()
        return [_client(r) for r in rows]

    def update_client(self, client: Client) -> Client:
        self.get_client(client.id)
        with self._conn:
            self._conn.execute(
                "UPDATE clients SET name=?, phone=?, birthday=? WHERE id=?",
                (client.name, client.phone,
                 client.birthday.isoformat() if client.birthday else None,
                 client.id))
        return client

    def delete_client(self, client_id: int) -> None:
        self.get_client(client_id)
        with self._conn:
            self._conn.execute("DELETE FROM clients WHERE id=?", (client_id,))

    def count_clients(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]

    # ------------------------------------------------------------- visits
    def add_visit(self, client_id: int, day: date, treatment: str,
                  amount_cents: int, visit_id: Optional[int] = None) -> Visit:
        self.get_client(client_id)
        with self._conn:
            if visit_id is None:
                cur = self._conn.execute(
                    "INSERT INTO visits(client_id, day, treatment, amount_cents) "
                    "VALUES (?,?,?,?)",
                    (client_id, day.isoformat(), treatment, amount_cents))
                visit_id = cur.lastrowid
            else:
                self._conn.execute(
                    "INSERT INTO visits(id, client_id, day, treatment, amount_cents) "
                    "VALUES (?,?,?,?,?)",
                    (visit_id, client_id, day.isoformat(), treatment, amount_cents))
        return Visit(visit_id, client_id, day, treatment, amount_cents)

    def get_visit(self, visit_id: int) -> Visit:
        row = self._conn.execute(
            "SELECT id, client_id, day, treatment, amount_cents FROM visits WHERE id=?",
            (visit_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"visit {visit_id} not found")
        return _visit(row)

    def list_visits(self, client_id: Optional[int] = None) -> list[Visit]:
        if client_id is None:
            rows = self._conn.execute(
                "SELECT id, client_id, day, treatment, amount_cents FROM visits "
                "ORDER BY day, id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, client_id, day, treatment, amount_cents FROM visits "
                "WHERE client_id=? ORDER BY day, id", (client_id,)).fetchall()
        return [_visit(r) for r in rows]

    def visits_by_client(self) -> dict[int, list[Visit]]:
        out: dict[int, list[Visit]] = {}
        for v in self.list_visits():
            out.setdefault(v.client_id, []).append(v)
        return out

    def delete_visit(self, visit_id: int) -> None:
        self.get_visit(visit_id)
        with self._conn:
            self._conn.execute("DELETE FROM visits WHERE id=?", (visit_id,))

    def count_visits(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM visits").fetchone()[0]

    # ------------------------------------------------------------- messages
    def add_message(self, client_id: int, kind: str, sent_day: date,
                    text: str = "", message_id: Optional[int] = None) -> MessageLog:
        self.get_client(client_id)
        with self._conn:
            if message_id is None:
                cur = self._conn.execute(
                    "INSERT INTO messages(client_id, kind, sent_day, text) VALUES (?,?,?,?)",
                    (client_id, kind, sent_day.isoformat(), text))
                message_id = cur.lastrowid
            else:
                self._conn.execute(
                    "INSERT INTO messages(id, client_id, kind, sent_day, text) "
                    "VALUES (?,?,?,?,?)",
                    (message_id, client_id, kind, sent_day.isoformat(), text))
        return MessageLog(message_id, client_id, kind, sent_day, text)

    def list_messages(self, client_id: Optional[int] = None) -> list[MessageLog]:
        if client_id is None:
            rows = self._conn.execute(
                "SELECT id, client_id, kind, sent_day, text FROM messages "
                "ORDER BY sent_day, id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, client_id, kind, sent_day, text FROM messages "
                "WHERE client_id=? ORDER BY sent_day, id", (client_id,)).fetchall()
        return [_message(r) for r in rows]

    def messages_by_client(self) -> dict[int, list[MessageLog]]:
        out: dict[int, list[MessageLog]] = {}
        for m in self.list_messages():
            out.setdefault(m.client_id, []).append(m)
        return out

    def count_messages(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

    def is_empty(self) -> bool:
        return self.count_clients() == 0
