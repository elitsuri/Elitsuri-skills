"""SQLite-backed store for SystemDesk Ops (stdlib only).

Guarantees:

* schema is generated from :data:`systemdesk.domain.TABLES` -- one
  declaration drives validation, columns, CHECK constraints, foreign
  keys and indexes;
* WAL journal, ``foreign_keys=ON``, ``busy_timeout``; every value goes
  through bound parameters (identifiers come only from the static
  domain declaration, never from caller input);
* every write (add/update/delete/import/backup) appends to
  ``audit_log``; ``audit_log`` itself is read-only for clients --
  direct add/update/delete on it raise :class:`ValidationError`, and
  audit details carry field names only, never record values, so a
  deleted/updated record's contents do not live on in the log;
* optional foreign keys use ``ON DELETE SET NULL`` (history survives),
  the required ``automation_runs.automation_id`` uses ``CASCADE``;
* import is atomic: either the whole payload lands or nothing does.
  ``audit_log`` rows in an import payload are never imported (the log
  cannot be forged or wiped through import): ``replace=True`` resets
  it to the single system import entry, a merge preserves the
  existing log and appends that entry;
* ``all_data`` reads every table inside one read transaction, so the
  result is a single consistent snapshot;
* a single connection guarded by a re-entrant lock, so one ``Store``
  may be shared across threads (e.g. the web server).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .domain import MAX_INT_VALUE, TABLES, validate
from .errors import NotFoundError, ValidationError

__all__ = ["Store"]

_EXPORT_VERSION = 1
_SYSTEM_TABLE = "__system__"


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _column_type(spec: dict[str, Any], field: str) -> str:
    if field in spec["int_fields"]:
        return "INTEGER"
    if field in spec["numeric"]:
        return "REAL"
    return "TEXT"


class Store:
    """Local business-operations store backed by a single SQLite file.

    ``path`` may be a filesystem path or ``":memory:"``.  Parent
    directories are created when needed.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        self._closed = False
        if self._path != ":memory:":
            parent = Path(self._path).expanduser().parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
            self._path = str(Path(self._path).expanduser())
        self._conn = sqlite3.connect(
            self._path, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._create_schema()
        except BaseException:
            self._conn.close()
            self._closed = True
            raise

    # -- lifecycle ------------------------------------------------------

    def close(self) -> None:
        """Close the database.  Safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    def __enter__(self) -> "Store":
        self._ensure_open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("store is closed")

    # -- schema ---------------------------------------------------------

    def _create_schema(self) -> None:
        statements: list[str] = []
        for table, spec in TABLES.items():
            columns: list[str] = []
            for field in spec["fields"]:
                if field == "id":
                    columns.append('"id" INTEGER PRIMARY KEY AUTOINCREMENT')
                    continue
                col = f'"{field}" {_column_type(spec, field)}'
                if field in spec["required"] or field in (
                    "created_at", "updated_at",
                ):
                    col += " NOT NULL"
                if field in spec["enums"]:
                    allowed = ", ".join(
                        "'" + v.replace("'", "''") + "'"
                        for v in spec["enums"][field]
                    )
                    col += f' CHECK ("{field}" IN ({allowed}))'
                bounds = spec["ranges"].get(field)
                if bounds is not None:
                    low, high, low_exclusive = bounds
                    if low is not None:
                        op = ">" if low_exclusive else ">="
                        col += f' CHECK ("{field}" IS NULL OR "{field}" {op} {low})'
                    if high is not None:
                        col += f' CHECK ("{field}" IS NULL OR "{field}" <= {high})'
                target = spec["foreign_keys"].get(field)
                if target is not None:
                    on_delete = (
                        "CASCADE" if field in spec["required"] else "SET NULL"
                    )
                    col += f' REFERENCES "{target}"("id") ON DELETE {on_delete}'
                columns.append(col)
            statements.append(
                f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(columns)})'
            )
            # Indexes: status/enum lookups, foreign keys, due dates, audit.
            indexed = [
                f for f in spec["fields"]
                if f in spec["enums"]
                or f in spec["foreign_keys"]
                or f in ("due_at", "next_followup_at", "starts_at",
                         "scheduled_at", "table_name", "record_id")
            ]
            for field in indexed:
                statements.append(
                    f'CREATE INDEX IF NOT EXISTS "idx_{table}_{field}" '
                    f'ON "{table}" ("{field}")'
                )
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                for statement in statements:
                    self._conn.execute(statement)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    # -- helpers --------------------------------------------------------

    @staticmethod
    def _spec(table: Any) -> dict[str, Any]:
        if not isinstance(table, str) or table not in TABLES:
            raise ValidationError(f"unknown table: {table!r}", field="table")
        return TABLES[table]

    @staticmethod
    def _check_writable(table: str) -> None:
        if table == "audit_log":
            raise ValidationError(
                "audit_log is read-only", field="table"
            )

    @staticmethod
    def _check_id(table: str, record_id: Any) -> int:
        if isinstance(record_id, bool) or not isinstance(record_id, int):
            raise ValidationError(
                f"{table} id must be an integer, got {record_id!r}",
                field="id",
            )
        if record_id <= 0 or record_id > MAX_INT_VALUE:
            raise ValidationError(
                f"{table} id must be between 1 and {MAX_INT_VALUE}, "
                f"got {record_id!r}",
                field="id",
            )
        return record_id

    def _row(self, table: str, record_id: int) -> dict[str, Any] | None:
        cur = self._conn.execute(
            f'SELECT * FROM "{table}" WHERE "id" = ?', (record_id,)
        )
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def _audit(
        self,
        table_name: str,
        record_id: int,
        action: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            'INSERT INTO "audit_log" '
            '("table_name", "record_id", "action", "at", "details") '
            "VALUES (?, ?, ?, ?, ?)",
            (
                table_name,
                record_id,
                action,
                _now_iso(),
                json.dumps(details or {}, ensure_ascii=False, sort_keys=True),
            ),
        )

    def _insert_row(self, table: str, clean: dict[str, Any]) -> int:
        fields = [f for f in TABLES[table]["fields"] if clean.get(f) is not None]
        placeholders = ", ".join("?" for _ in fields)
        columns = ", ".join(f'"{f}"' for f in fields)
        try:
            cur = self._conn.execute(
                f'INSERT INTO "{table}" ({columns}) VALUES ({placeholders})',
                [clean[f] for f in fields],
            )
        except (sqlite3.IntegrityError, OverflowError) as exc:
            raise ValidationError(
                f"cannot insert into {table}: {exc}", field="id"
            ) from exc
        return int(cur.lastrowid)

    def _transact(self, work):
        """Run ``work()`` in one transaction; roll back on any failure."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            result = work()
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
        return result

    # -- CRUD -----------------------------------------------------------

    def add(self, table: str, data: dict[str, Any]) -> dict[str, Any]:
        """Validate and insert a record; return the stored row.

        An explicit ``id``/``created_at``/``updated_at`` may be supplied
        (used by import); otherwise they are assigned here.
        """
        self._ensure_open()
        self._spec(table)
        self._check_writable(table)
        clean = validate(table, data)
        now = _now_iso()
        clean["created_at"] = clean.get("created_at") or now
        clean["updated_at"] = clean.get("updated_at") or clean["created_at"]
        with self._lock:
            def work() -> dict[str, Any]:
                record_id = self._insert_row(table, clean)
                self._audit(
                    table, record_id, "add",
                    {"fields": sorted(k for k, v in clean.items()
                                       if v is not None)},
                )
                row = self._row(table, record_id)
                assert row is not None
                return row

            return self._transact(work)

    def get(self, table: str, record_id: int) -> dict[str, Any]:
        """Return one row by id; raise :class:`NotFoundError` if absent."""
        self._ensure_open()
        self._spec(table)
        record_id = self._check_id(table, record_id)
        with self._lock:
            row = self._row(table, record_id)
        if row is None:
            raise NotFoundError(
                f"{table} record {record_id} not found",
                table=table, record_id=record_id,
            )
        return row

    def list(
        self,
        table: str,
        filters: dict[str, Any] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return rows ordered by id, optionally filtered.

        ``filters`` maps field -> exact value (``None`` matches SQL
        NULL).  Filter keys/values are validated like record data.
        """
        self._ensure_open()
        self._spec(table)
        if limit is not None:
            if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit < 0
                or limit > MAX_INT_VALUE
            ):
                raise ValidationError(
                    f"limit must be an integer between 0 and "
                    f"{MAX_INT_VALUE}, got {limit!r}",
                    field="limit",
                )
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or offset > MAX_INT_VALUE
        ):
            raise ValidationError(
                f"offset must be an integer between 0 and "
                f"{MAX_INT_VALUE}, got {offset!r}",
                field="offset",
            )
        clauses: list[str] = []
        params: list[Any] = []
        if filters is not None:
            if not isinstance(filters, dict):
                raise ValidationError("filters must be an object",
                                      field="filters")
            clean_filters = validate(table, filters, partial=True)
            for field, value in clean_filters.items():
                if value is None:
                    clauses.append(f'"{field}" IS NULL')
                else:
                    clauses.append(f'"{field}" = ?')
                    params.append(value)
        sql = f'SELECT * FROM "{table}"'
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += ' ORDER BY "id" ASC'
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def update(
        self, table: str, record_id: int, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Partially update a record; return the stored row.

        ``id``/``created_at`` cannot change (supplying the current value
        is a no-op); ``updated_at`` is always refreshed by the store.
        """
        self._ensure_open()
        self._spec(table)
        self._check_writable(table)
        record_id = self._check_id(table, record_id)
        if not isinstance(data, dict):
            raise ValidationError(
                f"{table} data must be an object, got {type(data).__name__}",
                field="data",
            )
        clean = validate(table, data, partial=True)
        with self._lock:
            def work() -> dict[str, Any]:
                existing = self._row(table, record_id)
                if existing is None:
                    raise NotFoundError(
                        f"{table} record {record_id} not found",
                        table=table, record_id=record_id,
                    )
                changes = dict(clean)
                if "id" in changes:
                    if changes.pop("id") != record_id:
                        raise ValidationError(
                            f"{table}.id cannot be changed", field="id"
                        )
                if "created_at" in changes:
                    if changes.pop("created_at") != existing["created_at"]:
                        raise ValidationError(
                            f"{table}.created_at cannot be changed",
                            field="created_at",
                        )
                changes.pop("updated_at", None)
                # Re-validate the merged row so required fields can
                # never be cleared through a partial update.
                merged = {**existing, **changes}
                validate(table, merged)
                if not changes:
                    raise ValidationError(
                        "nothing to update", field="data"
                    )
                changes["updated_at"] = _now_iso()
                assignments = ", ".join(f'"{f}" = ?' for f in changes)
                try:
                    self._conn.execute(
                        f'UPDATE "{table}" SET {assignments} WHERE "id" = ?',
                        [*changes.values(), record_id],
                    )
                except (sqlite3.IntegrityError, OverflowError) as exc:
                    raise ValidationError(
                        f"cannot update {table} {record_id}: {exc}",
                        field="id",
                    ) from exc
                # Field names only -- never old/new record values.
                self._audit(
                    table, record_id, "update",
                    {"changed": sorted(
                        f for f in changes if f != "updated_at"
                    )},
                )
                row = self._row(table, record_id)
                assert row is not None
                return row

            return self._transact(work)

    def delete(self, table: str, record_id: int) -> bool:
        """Delete a record; return True when a row was removed."""
        self._ensure_open()
        self._spec(table)
        self._check_writable(table)
        record_id = self._check_id(table, record_id)
        with self._lock:
            def work() -> bool:
                existing = self._row(table, record_id)
                if existing is None:
                    return False
                self._conn.execute(
                    f'DELETE FROM "{table}" WHERE "id" = ?', (record_id,)
                )
                # Field names only -- no snapshot of the deleted
                # record's values may survive in the audit log.
                self._audit(
                    table, record_id, "delete",
                    {"fields": sorted(existing)},
                )
                return True

            return self._transact(work)

    def count(self, table: str) -> int:
        """Return the number of rows in ``table``."""
        self._ensure_open()
        self._spec(table)
        with self._lock:
            row = self._conn.execute(
                f'SELECT COUNT(*) AS n FROM "{table}"'
            ).fetchone()
        return int(row["n"])

    # -- bulk / portability ---------------------------------------------

    def all_data(self) -> dict[str, list[dict[str, Any]]]:
        """Return every table (including ``audit_log``) as row lists.

        All tables are read inside a single read transaction, so the
        result is one consistent snapshot even if another connection
        writes while the export is running.
        """
        self._ensure_open()
        with self._lock:
            if self._conn.in_transaction:
                # Already inside a transaction: its snapshot is the
                # consistent one; do not nest BEGIN/COMMIT.
                return self._all_data_rows()
            self._conn.execute("BEGIN")
            try:
                result = self._all_data_rows()
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")
            return result

    def _all_data_rows(self) -> dict[str, list[dict[str, Any]]]:
        return {
            table: [
                dict(row)
                for row in self._conn.execute(
                    f'SELECT * FROM "{table}" ORDER BY "id" ASC'
                ).fetchall()
            ]
            for table in TABLES
        }

    def export_json(self) -> str:
        """Export all data as a versioned JSON string."""
        payload = {
            "version": _EXPORT_VERSION,
            "exported_at": _now_iso(),
            "data": self.all_data(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)

    def import_json(self, text: str, replace: bool = False) -> dict[str, int]:
        """Import a JSON payload atomically; return per-table counts.

        Accepts the :meth:`export_json` envelope or a plain
        ``{table: [rows]}`` object.  With ``replace=True`` existing
        rows are wiped first (data ids are preserved).  Without it,
        rows are merged: a data row whose ``id`` already exists
        aborts the whole import.

        ``audit_log`` rows in the payload are never imported -- the
        log must not be forgeable or erasable through import.  They
        are still structurally validated, then discarded, and counted
        as 0.  With ``replace=True`` the audit log is reset to the
        single ``__system__`` import entry; with a merge the existing
        log is preserved and that entry is appended.
        """
        self._ensure_open()
        if isinstance(replace, bool) is False:
            raise ValidationError("replace must be a boolean", field="replace")
        if not isinstance(text, str):
            raise ValidationError("import payload must be a string",
                                  field="data")
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise ValidationError(f"invalid JSON: {exc}", field="data") from exc
        if isinstance(payload, dict) and "data" in payload:
            version = payload.get("version", _EXPORT_VERSION)
            if version != _EXPORT_VERSION:
                raise ValidationError(
                    f"unsupported export version: {version!r}", field="version"
                )
            payload = payload["data"]
        if not isinstance(payload, dict):
            raise ValidationError(
                "import payload must be an object of table -> rows",
                field="data",
            )
        for table in payload:
            self._spec(table)

        # Validate everything before touching the database.
        prepared: dict[str, list[dict[str, Any]]] = {}
        for table, rows in payload.items():
            if not isinstance(rows, list):
                raise ValidationError(
                    f"{table} rows must be a list", field=table
                )
            if table == "audit_log":
                # Structurally validate, then discard: payload audit
                # rows are never imported, so the log can neither be
                # forged nor wiped through import.  Counted as 0.
                for row in rows:
                    validate(table, row)
                prepared[table] = []
                continue
            clean_rows: list[dict[str, Any]] = []
            seen_ids: set[int] = set()
            for row in rows:
                clean = validate(table, row)
                now = _now_iso()
                clean["created_at"] = clean.get("created_at") or now
                clean["updated_at"] = (
                    clean.get("updated_at") or clean["created_at"]
                )
                if clean.get("id") is not None:
                    if clean["id"] in seen_ids:
                        raise ValidationError(
                            f"duplicate id {clean['id']} in {table} payload",
                            field="id",
                        )
                    seen_ids.add(clean["id"])
                clean_rows.append(clean)
            prepared[table] = clean_rows

        counts = {table: len(rows) for table, rows in prepared.items()}
        with self._lock:
            def work() -> dict[str, int]:
                if replace:
                    for table in reversed(list(TABLES)):
                        self._conn.execute(f'DELETE FROM "{table}"')
                    # The audit log restarts from scratch: its only
                    # row after a replace import is the system entry
                    # appended below (id 1 again, not a continuation).
                    self._conn.execute(
                        "DELETE FROM sqlite_sequence "
                        "WHERE name = 'audit_log'"
                    )
                # Insert in declaration order so foreign keys resolve:
                # leads/clients before quotes/projects, etc.
                # (prepared["audit_log"] is always empty -- see above;
                # a merge therefore preserves the existing log.)
                for table in TABLES:
                    for clean in prepared.get(table, []):
                        self._insert_row(table, dict(clean))
                self._audit(
                    _SYSTEM_TABLE, 0, "import",
                    {"replace": replace, "counts": counts},
                )
                return counts

            return self._transact(work)

    def backup(self, dest: str | Path) -> str:
        """Write a consistent SQLite backup to ``dest``; return its path."""
        self._ensure_open()
        dest_path = Path(dest).expanduser()
        if self._path != ":memory:" and (
            dest_path.resolve() == Path(self._path).resolve()
        ):
            raise ValidationError(
                "backup destination must differ from the database path",
                field="dest",
            )
        if str(dest_path.parent):
            dest_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            target = sqlite3.connect(str(dest_path))
            try:
                self._conn.backup(target)
            finally:
                target.close()
            # Record only the file name -- never a full local path.
            def work() -> None:
                self._audit(
                    _SYSTEM_TABLE, 0, "backup", {"file": dest_path.name}
                )

            self._transact(work)
        return str(dest_path)

