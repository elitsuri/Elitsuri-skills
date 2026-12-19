"""שכבת האחסון של TutorDesk Pro — SQLite מקומי בלבד (stdlib).

כל הכתיבות מתבצעות בטרנזקציה אחת עם רישום ב-audit_log (שמות שדות בלבד,
בלי ערכים). ולידציה נעשית דרך domain.validate_record; הפניה (FK) לישות
שאינה קיימת מוחזרת כ-ValidationError ולא כשגיאת SQLite גולמית.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

from .domain import FIELDS, REQUIRED, TABLES, now_iso, parse_dt, validate_record
from .errors import ConflictError, NotFoundError, ValidationError

# שדות מספריים; כל השאר TEXT (תאריכים נשמרים כמחרוזות ISO-8601).
_INTEGER_FIELDS = frozenset(
    {
        "student_id",
        "tutor_id",
        "package_id",
        "lesson_id",
        "hourly_rate_agorot",
        "total_sessions",
        "used_sessions",
        "price_agorot",
        "duration_minutes",
        "amount_agorot",
        "score",
    }
)

# מפתחות זרים: טבלה -> {שדה: טבלת יעד}
_FOREIGN_KEYS: dict[str, dict[str, str]] = {
    "students": {},
    "tutors": {},
    "packages": {"student_id": "students"},
    "lessons": {
        "student_id": "students",
        "tutor_id": "tutors",
        "package_id": "packages",
    },
    "payments": {"student_id": "students", "package_id": "packages"},
    "progress_notes": {"student_id": "students", "lesson_id": "lessons"},
}

# שדות תאריך לאינדוקס (מעבר ל-FK ול-status).
_DATE_FIELDS: dict[str, tuple[str, ...]] = {
    "students": (),
    "tutors": (),
    "packages": ("valid_from", "valid_until"),
    "lessons": ("starts_at",),
    "payments": ("due_date", "paid_at"),
    "progress_notes": ("created_for",),
}

_META_FIELDS = ("id", "created_at", "updated_at")


class Store:
    """מאגר SQLite מקומי לכל טבלאות TutorDesk."""

    def __init__(self, path) -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        self._closed = False
        if self._path != ":memory:":
            parent = Path(self._path).expanduser().parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False + נעילה פנימית: בטוח לשימוש משרת HTTP מרובה-חוטים.
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if self._path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        self.init_schema()

    # ------------------------------------------------------------------ סכמה
    def init_schema(self) -> None:
        """יוצר טבלאות, אינדקסים וטבלת ביקורת אם אינם קיימים (אידמפוטנטי)."""
        with self._lock, self._conn:
            for table in TABLES:
                columns = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
                for field in FIELDS[table]:
                    sql_type = "INTEGER" if field in _INTEGER_FIELDS else "TEXT"
                    columns.append(f'"{field}" {sql_type}')
                columns.append("created_at TEXT NOT NULL")
                columns.append("updated_at TEXT NOT NULL")
                for field, target in _FOREIGN_KEYS[table].items():
                    columns.append(f'FOREIGN KEY ("{field}") REFERENCES "{target}"(id)')
                self._conn.execute(
                    f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(columns)})'
                )
                indexed = list(_FOREIGN_KEYS[table])
                if "status" in FIELDS[table]:
                    indexed.append("status")
                indexed.extend(_DATE_FIELDS.get(table, ()))
                for field in indexed:
                    self._conn.execute(
                        f'CREATE INDEX IF NOT EXISTS "idx_{table}_{field}" '
                        f'ON "{table}" ("{field}")'
                    )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    table_name TEXT NOT NULL,
                    record_id INTEGER,
                    action TEXT NOT NULL,
                    fields TEXT NOT NULL,
                    at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_log_table_record "
                "ON audit_log (table_name, record_id)"
            )
            self._conn.execute("PRAGMA user_version = 1")

    # -------------------------------------------------------------- עזרי פנים
    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("המאגר סגור")

    @staticmethod
    def _check_table(table) -> str:
        if table not in TABLES:
            raise ValidationError(f"טבלה לא מוכרת: {table!r}")
        return table

    @staticmethod
    def _check_id(record_id) -> int:
        if isinstance(record_id, bool):
            raise ValidationError(f"מזהה לא תקין: {record_id!r}")
        if isinstance(record_id, str) and record_id.strip().isdigit():
            record_id = int(record_id.strip())
        if not isinstance(record_id, int) or record_id <= 0:
            raise ValidationError(f"מזהה לא תקין: {record_id!r}")
        return record_id

    def _fetch(self, table: str, record_id: int) -> dict | None:
        row = self._conn.execute(
            f'SELECT * FROM "{table}" WHERE id = ?', (record_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def _check_foreign_keys(self, table: str, data: dict) -> None:
        for field, target in _FOREIGN_KEYS[table].items():
            value = data.get(field)
            if value is None:
                continue
            found = self._conn.execute(
                f'SELECT 1 FROM "{target}" WHERE id = ?', (value,)
            ).fetchone()
            if found is None:
                raise ValidationError(
                    f"השדה {field} מפנה לרשומה שאינה קיימת בטבלה {target}: {value!r}"
                )

    def _audit(self, table: str, record_id, action: str, fields) -> None:
        # רק שמות שדות — לעולם לא ערכים, כדי לא לדלוף פרטים ליומן.
        self._conn.execute(
            "INSERT INTO audit_log (table_name, record_id, action, fields, at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                table,
                record_id,
                action,
                json.dumps(list(fields), ensure_ascii=False),
                now_iso(),
            ),
        )

    @staticmethod
    def _now_after(previous: str | None) -> str:
        """חותמת זמן נוכחית, מונוטונית ביחס לקודמת (updated_at תמיד מתקדם)."""
        current = now_iso()
        if not previous:
            return current
        try:
            if parse_dt(current) > parse_dt(previous):
                return current
            bumped = parse_dt(previous) + timedelta(seconds=1)
        except Exception:
            return current
        return bumped.isoformat().replace("+00:00", "Z")

    def _insert_row(self, table: str, data: dict, *, record_id=None,
                    created_at=None, updated_at=None) -> int:
        fields = [f for f in FIELDS[table] if f in data]
        now = now_iso()
        columns = list(fields) + ["created_at", "updated_at"]
        values = [data[f] for f in fields] + [created_at or now, updated_at or now]
        if record_id is not None:
            columns.insert(0, "id")
            values.insert(0, record_id)
        placeholders = ", ".join("?" for _ in columns)
        column_sql = ", ".join(f'"{c}"' for c in columns)
        cursor = self._conn.execute(
            f'INSERT INTO "{table}" ({column_sql}) VALUES ({placeholders})', values
        )
        return int(cursor.lastrowid)

    # ------------------------------------------------------------------- CRUD
    def add(self, table, data) -> dict:
        table = self._check_table(table)
        if not isinstance(data, dict):
            raise ValidationError("הנתונים חייבים להיות מילון")
        validated = validate_record(table, dict(data), partial=False)
        validated = {k: v for k, v in validated.items() if k in FIELDS[table]}
        with self._lock:
            self._ensure_open()
            try:
                with self._conn:
                    self._check_foreign_keys(table, validated)
                    record_id = self._insert_row(table, validated)
                    self._audit(table, record_id, "add", validated.keys())
                    result = self._fetch(table, record_id)
            except sqlite3.IntegrityError as exc:
                raise ValidationError(f"הוספה נכשלה: {exc}") from exc
        return result

    def get(self, table, record_id) -> dict:
        table = self._check_table(table)
        record_id = self._check_id(record_id)
        with self._lock:
            self._ensure_open()
            result = self._fetch(table, record_id)
        if result is None:
            raise NotFoundError(f"לא נמצאה רשומה {record_id} בטבלה {table}")
        return result

    def list(self, table, filters=None, limit=1000) -> list[dict]:
        table = self._check_table(table)
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValidationError(f"limit לא תקין: {limit!r}")
        clauses: list[str] = []
        params: list = []
        if filters:
            if not isinstance(filters, dict):
                raise ValidationError("filters חייב להיות מילון")
            known = set(FIELDS[table]) | set(_META_FIELDS)
            for field, value in filters.items():
                if field not in known:
                    raise ValidationError(f"שדה סינון לא מוכר בטבלה {table}: {field!r}")
                if value is None:
                    clauses.append(f'"{field}" IS NULL')
                elif isinstance(value, (str, int, float, bool)):
                    clauses.append(f'"{field}" = ?')
                    params.append(value)
                else:
                    raise ValidationError(
                        f"ערך סינון לא נתמך לשדה {field}: {type(value).__name__}"
                    )
        sql = f'SELECT * FROM "{table}"'
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def update(self, table, record_id, data) -> dict:
        table = self._check_table(table)
        record_id = self._check_id(record_id)
        if not isinstance(data, dict):
            raise ValidationError("הנתונים חייבים להיות מילון")
        validated = validate_record(table, dict(data), partial=True)
        validated = {k: v for k, v in validated.items() if k in FIELDS[table]}
        if not validated:
            raise ValidationError("אין שדות לעדכון")
        for field, value in validated.items():
            if value is None and (field in REQUIRED.get(table, ()) or field == "status"):
                raise ValidationError(f"השדה {field} הוא חובה ואינו יכול להיות ריק")
        with self._lock:
            self._ensure_open()
            try:
                with self._conn:
                    existing = self._fetch(table, record_id)
                    if existing is None:
                        raise NotFoundError(
                            f"לא נמצאה רשומה {record_id} בטבלה {table}"
                        )
                    # ולידציית חוצה-שדות על הרשומה הממוזגת (למשל used<=total,
                    # valid_until>=valid_from) גם כשמעדכנים שדה אחד בלבד.
                    merged = {
                        f: existing[f]
                        for f in FIELDS[table]
                        if existing.get(f) is not None
                    }
                    merged.update({k: v for k, v in validated.items() if v is not None})
                    validate_record(table, merged, partial=False)
                    self._check_foreign_keys(table, validated)
                    assignments = ", ".join(f'"{f}" = ?' for f in validated)
                    params = list(validated.values())
                    params.append(self._now_after(existing.get("updated_at")))
                    params.append(record_id)
                    self._conn.execute(
                        f'UPDATE "{table}" SET {assignments}, updated_at = ? WHERE id = ?',
                        params,
                    )
                    self._audit(table, record_id, "update", validated.keys())
                    result = self._fetch(table, record_id)
            except sqlite3.IntegrityError as exc:
                raise ValidationError(f"עדכון נכשל: {exc}") from exc
        return result

    def delete(self, table, record_id) -> None:
        table = self._check_table(table)
        record_id = self._check_id(record_id)
        with self._lock:
            self._ensure_open()
            try:
                with self._conn:
                    if self._fetch(table, record_id) is None:
                        raise NotFoundError(
                            f"לא נמצאה רשומה {record_id} בטבלה {table}"
                        )
                    self._conn.execute(
                        f'DELETE FROM "{table}" WHERE id = ?', (record_id,)
                    )
                    self._audit(table, record_id, "delete", [])
            except sqlite3.IntegrityError as exc:
                raise ConflictError(
                    f"אי אפשר למחוק רשומה {record_id} מטבלה {table}: "
                    "רשומות אחרות מפנות אליה"
                ) from exc

    # ------------------------------------------------------- ספירה/ייבוא/ייצוא
    def counts(self) -> dict[str, int]:
        with self._lock:
            self._ensure_open()
            return {
                table: int(
                    self._conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                )
                for table in TABLES
            }

    def export_all(self) -> dict[str, list[dict]]:
        with self._lock:
            self._ensure_open()
            return {
                table: [
                    dict(row)
                    for row in self._conn.execute(
                        f'SELECT * FROM "{table}" ORDER BY id ASC'
                    ).fetchall()
                ]
                for table in TABLES
            }

    def import_all(self, data, replace=False) -> dict[str, int]:
        """מייבא מילון {טבלה: [רשומות]} בטרנזקציה אחת; שומר ids אם ניתנו."""
        if not isinstance(data, dict):
            raise ValidationError("נתוני הייבוא חייבים להיות מילון של טבלאות")
        for table in data:
            self._check_table(table)
        imported: dict[str, int] = {table: 0 for table in TABLES}
        with self._lock:
            self._ensure_open()
            try:
                with self._conn:
                    if replace:
                        # מחיקה בסדר הפוך ל-FK כדי לא להפר שלמות הפניות.
                        for table in reversed(TABLES):
                            cursor = self._conn.execute(f'DELETE FROM "{table}"')
                            if cursor.rowcount:
                                self._audit(table, None, "replace_clear", [])
                    # TABLES מסודר כך שטבלאות יעד של FK מיובאות לפני המפנות אליהן.
                    for table in TABLES:
                        rows = data.get(table) or []
                        if not isinstance(rows, list):
                            raise ValidationError(
                                f"הרשומות בטבלה {table} חייבות להיות רשימה"
                            )
                        for row in rows:
                            if not isinstance(row, dict):
                                raise ValidationError(
                                    f"רשומה בטבלה {table} חייבת להיות מילון"
                                )
                            row = dict(row)
                            record_id = row.pop("id", None)
                            if record_id is not None:
                                record_id = self._check_id(record_id)
                            created_at = row.pop("created_at", None)
                            updated_at = row.pop("updated_at", None)
                            for stamp in (created_at, updated_at):
                                if stamp is not None and not isinstance(stamp, str):
                                    raise ValidationError(
                                        "חותמות זמן בייבוא חייבות להיות מחרוזות ISO"
                                    )
                            validated = validate_record(table, row, partial=False)
                            validated = {
                                k: v
                                for k, v in validated.items()
                                if k in FIELDS[table]
                            }
                            self._check_foreign_keys(table, validated)
                            new_id = self._insert_row(
                                table,
                                validated,
                                record_id=record_id,
                                created_at=created_at,
                                updated_at=updated_at or created_at,
                            )
                            self._audit(table, new_id, "import", validated.keys())
                            imported[table] += 1
            except sqlite3.IntegrityError as exc:
                # הטרנזקציה כבר בוטלה במלואה — לא נכתב דבר חלקי.
                raise ValidationError(f"ייבוא נכשל ובוטל: {exc}") from exc
        return imported

    def backup(self, dest) -> str:
        """גיבוי עקבי ליעד דרך sqlite backup API; מחזיר את נתיב היעד."""
        dest_path = Path(dest).expanduser()
        if self._path != ":memory:":
            try:
                if dest_path.resolve() == Path(self._path).expanduser().resolve():
                    raise ValidationError("יעד הגיבוי זהה לקובץ המאגר עצמו")
            except OSError:
                pass
        if str(dest_path.parent):
            dest_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._ensure_open()
            if dest_path.exists():
                dest_path.unlink()  # לא להשאיר שאריות מגיבוי קודם גדול יותר
            dest_conn = sqlite3.connect(str(dest_path))
            try:
                self._conn.backup(dest_conn)
            finally:
                dest_conn.close()
        return str(dest_path)

    # ------------------------------------------------------------------ סגירה
    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def __enter__(self) -> "Store":
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
