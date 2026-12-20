"""CSV import/export for MusicDesk Pro.

Exports are plain UTF-8 CSV with a header row. Imports validate row
by row: valid rows are imported, invalid rows come back as
``{"row": n, "error": "..."}`` (row 2 is the first data row) and
never abort the whole file. Money columns are integer cents.

Imports are duplicate-safe: re-importing the same file skips rows
that are already present (matched by exported ``id`` when it still
exists, otherwise by a natural key with multiset counting, so two
identical legitimate rows in one file both import the first time
and both skip on re-import). Skipped rows are reported in
``skipped`` / ``skipped_rows``, never silently duplicated.

Exports neutralise spreadsheet formula injection: text cells
starting with ``=``, ``+``, ``-``, ``@``, tab or CR are prefixed
with a single quote; the importer strips that prefix back off.
"""
from __future__ import annotations

import csv
import io

from .domain import require_text
from .errors import MusicError, ValidationError

EXPORT_KINDS = ("students", "teachers", "rooms", "plans",
                "enrollments", "lessons", "payments", "invoices",
                "products", "rentals", "practice")
IMPORT_KINDS = ("students", "teachers", "lessons", "payments",
                "products", "practice")

_COLUMNS = {
    "students": ["id", "name", "guardian_name", "guardian_phone",
                 "guardian_email", "phone", "email", "instrument",
                 "level", "status", "birthdate", "started_on", "notes"],
    "teachers": ["id", "name", "phone", "email", "instruments",
                 "hourly_rate_cents", "active", "bio", "notes"],
    "rooms": ["id", "name", "capacity", "has_piano", "has_drums",
              "features", "active", "notes"],
    "plans": ["id", "name", "kind", "instrument", "lessons_included",
              "lesson_minutes", "price_cents", "validity_days",
              "active", "description"],
    "enrollments": ["id", "student_id", "student_name", "plan_id",
                    "plan_name", "starts_on", "expires_on",
                    "credits_total", "credits_remaining", "price_cents",
                    "paid_cents", "balance_cents", "due_on", "status"],
    "lessons": ["id", "teacher_id", "teacher_name", "room_id",
                "room_name", "instrument", "kind", "title", "starts_at",
                "ends_at", "duration_minutes", "capacity", "status",
                "student_ids", "enrollment_ids", "makeup_credit_ids",
                "practice_assignment", "notes"],
    "payments": ["id", "invoice_id", "enrollment_id", "student_id",
                 "student_name", "kind", "method", "amount_cents",
                 "paid_on", "notes"],
    "invoices": ["id", "student_id", "student_name", "enrollment_id",
                 "kind", "status", "issued_on", "due_on",
                 "total_cents", "paid_cents", "balance_cents",
                 "description"],
    "products": ["id", "name", "sku", "category", "price_cents",
                 "cost_cents", "stock_qty", "low_stock_qty", "active",
                 "notes"],
    "rentals": ["id", "instrument_id", "instrument_name", "student_id",
                "student_name", "rented_on", "due_on", "returned_on",
                "deposit_cents", "rent_cents", "late_fee_cents",
                "damage_fee_cents", "deposit_refund_cents", "status"],
    "practice": ["id", "student_id", "student_name", "practiced_on",
                 "instrument", "minutes", "notes"],
}


def _rows_for(service, kind):
    if kind == "students":
        return service.list_students()
    if kind == "teachers":
        return service.list_teachers()
    if kind == "rooms":
        return service.list_rooms()
    if kind == "plans":
        return service.list_plans()
    if kind == "enrollments":
        return service.list_enrollments()
    if kind == "lessons":
        rows = service.list_lessons()
        for row in rows:
            places = [s for s in row["students"]
                      if s["attendance"] != "cancelled"]
            row["student_ids"] = ";".join(
                str(s["student_id"]) for s in places)
            row["enrollment_ids"] = ";".join(
                str(s["enrollment_id"] or "") for s in places)
            row["makeup_credit_ids"] = ";".join(
                str(s["makeup_credit_id"] or "") for s in places)
        return rows
    if kind == "payments":
        return service.list_payments()
    if kind == "invoices":
        return service.list_invoices()
    if kind == "products":
        return service.list_products()
    if kind == "rentals":
        return service.list_rentals()
    if kind == "practice":
        return service.list_practice()
    raise ValidationError(
        f"Unknown export kind {kind!r}. Known: {', '.join(EXPORT_KINDS)}")


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _escape_cell(value):
    """Neutralise spreadsheet formula injection in text cells.
    Numbers are written as numbers and need no escaping."""
    if isinstance(value, str) and value[:1] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def export_csv(service, kind):
    kind = require_text(kind, "kind", 40).lower()
    if kind not in EXPORT_KINDS:
        raise ValidationError(
            f"Unknown export kind {kind!r}. "
            f"Known: {', '.join(EXPORT_KINDS)}")
    columns = _COLUMNS[kind]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns,
                            extrasaction="ignore")
    writer.writeheader()
    for row in _rows_for(service, kind):
        writer.writerow({c: _escape_cell(
            "" if row.get(c) is None else row.get(c))
            for c in columns})
    return buffer.getvalue()


def _int_field(row, field, default=None):
    raw = (row.get(field) or "").strip()
    if raw == "":
        if default is None:
            raise ValidationError(f"{field} is required.")
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"{field} must be an integer: {raw!r}")


def _bool_field(row, field, default=False):
    raw = (row.get(field) or "").strip().lower()
    if raw == "":
        return default
    if raw in ("1", "true", "yes", "y"):
        return True
    if raw in ("0", "false", "no", "n"):
        return False
    raise ValidationError(f"{field} must be true/false: {raw!r}")


def _text(row, field, default=""):
    value = row.get(field)
    if value is None:
        return default
    text = str(value).strip()
    # Undo the exporter's formula-injection prefix.
    if len(text) > 1 and text[0] == "'" and \
            text[1] in _FORMULA_PREFIXES:
        text = text[1:]
    return text


class _DuplicateSkip(Exception):
    """Row already present; counted as skipped, not an error."""


def _id_exists(service, table, row):
    raw = _text(row, "id")
    if not raw:
        return False
    try:
        row_id = int(raw)
    except ValueError:
        raise ValidationError(f"id must be an integer: {raw!r}")
    return service.store.query_one(
        f"SELECT id FROM {table} WHERE id = ?", (row_id,)) is not None


def _is_duplicate(seen, key, existing_count):
    """Multiset duplicate check: the first ``existing_count``
    occurrences of a natural key in this file are duplicates of
    rows already in the database; further occurrences are new."""
    entry = seen.setdefault(key, [existing_count(), 0])
    entry[1] += 1
    return entry[1] <= entry[0]


def _count(service, sql, params):
    return service.store.query_one(sql, params)["n"]


def _import_student(service, row, seen):
    if _id_exists(service, "students", row):
        raise _DuplicateSkip("student id already exists")
    name = _text(row, "name")
    instrument = _text(row, "instrument", "piano") or "piano"
    guardian_phone = _text(row, "guardian_phone")
    if guardian_phone:
        key = ("student", name.lower(), guardian_phone,
               instrument.lower())
        duplicate = _is_duplicate(seen, key, lambda: _count(
            service,
            "SELECT COUNT(*) AS n FROM students WHERE "
            "lower(name) = lower(?) AND guardian_phone = ? AND "
            "instrument = ?", (name, guardian_phone,
                               instrument.lower())))
    else:
        key = ("student", name.lower(), instrument.lower(),
               _text(row, "guardian_name").lower(),
               _text(row, "phone"), _text(row, "email").lower(),
               _text(row, "birthdate"))
        duplicate = _is_duplicate(seen, key, lambda: _count(
            service,
            "SELECT COUNT(*) AS n FROM students WHERE "
            "lower(name) = lower(?) AND instrument = ? AND "
            "lower(guardian_name) = lower(?) AND phone = ? AND "
            "lower(email) = lower(?) AND "
            "COALESCE(birthdate, '') = ?",
            (name, instrument.lower(), _text(row, "guardian_name"),
             _text(row, "phone"), _text(row, "email"),
             _text(row, "birthdate"))))
    if duplicate:
        raise _DuplicateSkip("student already exists")
    return service.add_student(
        name, instrument=instrument,
        level=_text(row, "level", "beginner") or "beginner",
        status=_text(row, "status", "active") or "active",
        guardian_name=_text(row, "guardian_name"),
        guardian_phone=guardian_phone,
        guardian_email=_text(row, "guardian_email"),
        phone=_text(row, "phone"), email=_text(row, "email"),
        birthdate=_text(row, "birthdate") or None,
        started_on=_text(row, "started_on") or None,
        notes=_text(row, "notes"))["id"]


def _import_teacher(service, row, seen):
    if _id_exists(service, "teachers", row):
        raise _DuplicateSkip("teacher id already exists")
    name = _text(row, "name")
    phone, email = _text(row, "phone"), _text(row, "email")
    if phone or email:
        key = ("teacher", name.lower(), phone, email.lower())
        duplicate = _is_duplicate(seen, key, lambda: _count(
            service,
            "SELECT COUNT(*) AS n FROM teachers WHERE "
            "lower(name) = lower(?) AND ((? <> '' AND phone = ?) "
            "OR (? <> '' AND lower(email) = lower(?)))",
            (name, phone, phone, email, email)))
    else:
        key = ("teacher", name.lower(),
               _text(row, "instruments").lower(),
               _int_field(row, "hourly_rate_cents", 0))
        duplicate = _is_duplicate(seen, key, lambda: _count(
            service,
            "SELECT COUNT(*) AS n FROM teachers WHERE "
            "lower(name) = lower(?) AND lower(instruments) = "
            "lower(?) AND hourly_rate_cents = ?",
            (name, _text(row, "instruments"),
             _int_field(row, "hourly_rate_cents", 0))))
    if duplicate:
        raise _DuplicateSkip("teacher already exists")
    return service.add_teacher(
        name, instruments=_text(row, "instruments"),
        hourly_rate_cents=_int_field(row, "hourly_rate_cents", 0),
        phone=phone, email=email,
        bio=_text(row, "bio"), notes=_text(row, "notes"),
        active=_bool_field(row, "active", True))["id"]


def _aligned_ids(row, field, count):
    """Parse a ';'-aligned id list, keeping empty positions."""
    raw = _text(row, field)
    if not raw:
        return {}
    parts = [part.strip() for part in raw.replace(",", ";").split(";")]
    if len(parts) != count:
        raise ValidationError(
            f"{field} must line up with student_ids.")
    result = {}
    for index, part in enumerate(parts):
        if part:
            try:
                result[index] = int(part)
            except ValueError:
                raise ValidationError(
                    f"{field} must be ids separated by ';': {part!r}")
    return result


def _import_lesson(service, row, seen):
    if _id_exists(service, "lessons", row):
        raise _DuplicateSkip("lesson id already exists")
    status = _text(row, "status").lower()
    if status and status != "scheduled":
        # Never resurrect a cancelled/completed lesson as a new
        # booking consuming fresh credits.
        raise _DuplicateSkip(
            f"lesson status is {status}; only scheduled lessons "
            "import")
    student_ids = []
    for part in _text(row, "student_ids").replace(",", ";").split(";"):
        part = part.strip()
        if part:
            try:
                student_ids.append(int(part))
            except ValueError:
                raise ValidationError(
                    f"student_ids must be ids separated by ';': "
                    f"{part!r}")
    enrollment_by_index = _aligned_ids(row, "enrollment_ids",
                                       len(student_ids))
    makeup_by_index = _aligned_ids(row, "makeup_credit_ids",
                                   len(student_ids))
    enrollments = {student_ids[i]: v
                   for i, v in enrollment_by_index.items()}
    makeups = {student_ids[i]: v for i, v in makeup_by_index.items()}
    teacher_id = _int_field(row, "teacher_id")
    starts_at = _text(row, "starts_at")
    ends_at = _text(row, "ends_at") or None
    # Exported rows carry both ends_at and duration_minutes; prefer
    # ends_at and drop the duration instead of rejecting the row.
    duration = None
    if not ends_at and _text(row, "duration_minutes"):
        duration = _int_field(row, "duration_minutes")

    def existing_count():
        candidates = service.store.query(
            "SELECT id FROM lessons WHERE teacher_id = ? AND "
            "starts_at LIKE ?", (teacher_id, starts_at[:16] + "%"))
        count = 0
        for candidate in candidates:
            places = {r["student_id"] for r in service.store.query(
                "SELECT student_id FROM lesson_students WHERE "
                "lesson_id = ? AND attendance <> 'cancelled'",
                (candidate["id"],))}
            if places == set(student_ids):
                count += 1
        return count

    key = ("lesson", teacher_id, starts_at, ends_at or duration,
           tuple(sorted(student_ids)))
    if _is_duplicate(seen, key, existing_count):
        raise _DuplicateSkip("lesson already exists")
    capacity_raw = _text(row, "capacity")
    return service.create_lesson(
        teacher_id, starts_at, ends_at=ends_at,
        duration_minutes=duration,
        student_ids=student_ids, enrollments=enrollments,
        makeup_credit_ids=makeups,
        room_id=_int_field(row, "room_id", 0) or None,
        instrument=_text(row, "instrument") or None,
        kind=_text(row, "kind", "private") or "private",
        capacity=int(capacity_raw) if capacity_raw else None,
        title=_text(row, "title"), notes=_text(row, "notes"),
        practice_assignment=_text(row, "practice_assignment"),
        allow_outside_hours=_bool_field(
            row, "allow_outside_hours", False))["id"]


def _import_payment(service, row, seen):
    if _id_exists(service, "payments", row):
        raise _DuplicateSkip("payment id already exists")
    kind = _text(row, "kind", "payment").lower() or "payment"
    if kind in ("deposit_received", "deposit_refund",
                "deposit_applied"):
        raise _DuplicateSkip(
            f"{kind} is a rental-deposit liability movement and "
            "is recreated by the rental flow, not imported")
    amount = _int_field(row, "amount_cents")
    invoice_id = _int_field(row, "invoice_id", 0) or None
    enrollment_id = _int_field(row, "enrollment_id", 0) or None
    method = _text(row, "method", "cash") or "cash"
    paid_on = _text(row, "paid_on") or None
    notes = _text(row, "notes")
    key = ("payment", kind, invoice_id, enrollment_id, amount,
           method, paid_on, notes)
    duplicate = _is_duplicate(seen, key, lambda: _count(
        service,
        "SELECT COUNT(*) AS n FROM payments WHERE kind = ? AND "
        "(? IS NULL OR invoice_id = ?) AND "
        "(? IS NULL OR enrollment_id = ?) AND "
        "amount_cents = ? AND method = ? AND "
        "(? IS NULL OR paid_on = ?) AND notes = ?",
        (kind, invoice_id, invoice_id, enrollment_id,
         enrollment_id, amount, method, paid_on, paid_on, notes)))
    if duplicate:
        raise _DuplicateSkip("payment already exists")
    if kind == "refund":
        if amount >= 0:
            raise ValidationError(
                "A refund row must have a negative amount_cents.")
        if not invoice_id:
            raise ValidationError(
                "A refund row needs an invoice_id.")
        return service.record_refund(
            invoice_id, -amount, method=method, paid_on=paid_on,
            notes=notes)["id"]
    if kind != "payment":
        raise ValidationError(f"Unknown payment kind {kind!r}.")
    return service.record_payment(
        amount, invoice_id=invoice_id, enrollment_id=enrollment_id,
        method=method, paid_on=paid_on, notes=notes)["id"]


def _import_product(service, row, seen):
    if _id_exists(service, "products", row):
        raise _DuplicateSkip("product id already exists")
    sku = _text(row, "sku")
    if sku:
        key = ("product-sku", sku)
        duplicate = _is_duplicate(seen, key, lambda: _count(
            service,
            "SELECT COUNT(*) AS n FROM products WHERE sku = ?",
            (sku,)))
    else:
        key = ("product", _text(row, "name").lower(),
               _text(row, "category", "accessory").lower(),
               _int_field(row, "price_cents", 0),
               _int_field(row, "cost_cents", 0))
        duplicate = _is_duplicate(seen, key, lambda: _count(
            service,
            "SELECT COUNT(*) AS n FROM products WHERE "
            "lower(name) = lower(?) AND lower(category) = lower(?) "
            "AND price_cents = ? AND cost_cents = ?",
            (_text(row, "name"),
             _text(row, "category", "accessory") or "accessory",
             _int_field(row, "price_cents", 0),
             _int_field(row, "cost_cents", 0))))
    if duplicate:
        raise _DuplicateSkip("product already exists")
    return service.add_product(
        _text(row, "name"),
        price_cents=_int_field(row, "price_cents", 0),
        sku=sku,
        category=_text(row, "category", "accessory") or "accessory",
        cost_cents=_int_field(row, "cost_cents", 0),
        stock_qty=_int_field(row, "stock_qty", 0),
        low_stock_qty=_int_field(row, "low_stock_qty", 0),
        notes=_text(row, "notes"),
        active=_bool_field(row, "active", True))["id"]


def _import_practice(service, row, seen):
    if _id_exists(service, "practice_logs", row):
        raise _DuplicateSkip("practice log id already exists")
    student_id = _int_field(row, "student_id")
    practiced_on = _text(row, "practiced_on") or None
    instrument = _text(row, "instrument") or None
    key = ("practice", student_id, practiced_on,
           (instrument or "").lower())
    duplicate = _is_duplicate(seen, key, lambda: _count(
        service,
        "SELECT COUNT(*) AS n FROM practice_logs WHERE "
        "student_id = ? AND (? IS NULL OR practiced_on = ?) AND "
        "(? IS NULL OR instrument = ?)",
        (student_id, practiced_on, practiced_on,
         instrument.lower() if instrument else None,
         instrument.lower() if instrument else None)))
    if duplicate:
        raise _DuplicateSkip("practice log already exists")
    return service.log_practice(
        student_id, _int_field(row, "minutes"),
        practiced_on=practiced_on, instrument=instrument,
        notes=_text(row, "notes"))["id"]


_IMPORTERS = {
    "students": _import_student,
    "teachers": _import_teacher,
    "lessons": _import_lesson,
    "payments": _import_payment,
    "products": _import_product,
    "practice": _import_practice,
}


def import_csv(service, kind, text):
    """Import CSV text. Returns {"imported": n, "ids": [...],
    "skipped": n, "skipped_rows": [{"row": n, "reason": str}],
    "errors": [{"row": n, "error": str}]}."""
    kind = require_text(kind, "kind", 40).lower()
    if kind not in IMPORT_KINDS:
        raise ValidationError(
            f"Unknown import kind {kind!r}. "
            f"Known: {', '.join(IMPORT_KINDS)}")
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValidationError("CSV has no header row.")
    imported, errors, skipped_rows = [], [], []
    seen = {}
    for index, row in enumerate(reader):
        row_number = index + 2
        if row is None or all(
                not str(v or "").strip() for v in row.values()):
            continue
        try:
            imported.append(_IMPORTERS[kind](service, row, seen))
        except _DuplicateSkip as exc:
            skipped_rows.append({"row": row_number,
                                 "reason": str(exc)})
        except MusicError as exc:
            errors.append({"row": row_number, "error": str(exc)})
        except (ValueError, TypeError) as exc:
            errors.append({"row": row_number, "error": str(exc)})
    return {"kind": kind, "imported": len(imported), "ids": imported,
            "skipped": len(skipped_rows),
            "skipped_rows": skipped_rows, "errors": errors}
