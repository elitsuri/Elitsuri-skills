"""ייבוא/ייצוא CSV ל-SystemDesk Ops.

``export_csv(rows)`` — רשומות (מילונים שטוחים) לטקסט CSV עם כותרת.
``import_csv(text, table)`` — טקסט CSV לרשימת מילונים עם המרת טיפוסים
לפי ``domain.TABLES`` ואימות מלא דרך ``domain.validate`` (כשזמין).
תאים ריקים נחשבים "לא הוזן" ואינם מועברים לאימות.
בייצוא, תא טקסט שמתחיל ב-``=``/``+``/``-``/``@`` מקבל קידומת ``'``
כדי למנוע formula injection בגיליון אלקטרוני. בייבוא, ערך לא-שלם
בשדה שלם (למשל ``1.9``), ``id`` לא תקין או חותמת זמן לא תקינה
נדחים בשגיאת ולידציה — הם אינם מושמטים בשקט.
אין רשת, אין קבצים, אין פרטים אישיים.
"""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import datetime
from typing import Any


def _domain():
    import importlib

    for candidate in (".domain", "systemdesk.domain", "domain"):
        try:
            if candidate.startswith("."):
                return importlib.import_module(candidate, __package__)
            return importlib.import_module(candidate)
        except Exception:
            continue
    return None


def _errors():
    import importlib

    for candidate in (".errors", "systemdesk.errors", "errors"):
        try:
            if candidate.startswith("."):
                return importlib.import_module(candidate, __package__)
            return importlib.import_module(candidate)
        except Exception:
            continue
    return None


class _FallbackValidationError(ValueError):
    pass


def _validation_error(message: str) -> Exception:
    errors = _errors()
    cls = getattr(errors, "ValidationError", None) if errors else None
    return (cls or _FallbackValidationError)(message)


# מפרט גיבוי מה-SPEC, לשימוש רק כש-domain אינו זמין (בדיקה מבודדת).
_FALLBACK = {
    "leads": ({"id","name","business_type","track","source","status","interest","budget_ils","last_contact_at","followups","next_followup_at","notes","created_at","updated_at"},
              {"interest","budget_ils"}, {"followups"},
              {"status": {"new","contacted","qualified","proposal","negotiation","won","lost","do_not_contact"},
               "track": {"business","student"}}, {"name"}),
    "clients": ({"id","name","track","status","monthly_value_ils","started_at","notes","created_at","updated_at"},
                {"monthly_value_ils"}, set(),
                {"status": {"active","paused","churned"}, "track": {"business","student"}}, {"name"}),
    "projects": ({"id","client_id","title","status","value_ils","due_at","progress","created_at","updated_at"},
                 {"value_ils","progress"}, set(),
                 {"status": {"discovery","build","review","live","maintenance","done","cancelled"}}, {"title"}),
    "tasks": ({"id","title","project_id","assignee","status","priority","due_at","created_at","updated_at"},
              set(), set(),
              {"status": {"todo","doing","blocked","done"},
               "priority": {"low","normal","high","critical"}}, {"title"}),
    "quotes": ({"id","client_id","lead_id","title","amount_ils","status","valid_until","probability","created_at","updated_at"},
               {"amount_ils","probability"}, set(),
               {"status": {"draft","sent","accepted","rejected","expired"}}, {"title"}),
    "payments": ({"id","client_id","quote_id","amount_ils","status","due_at","paid_at","method","created_at","updated_at"},
                 {"amount_ils"}, set(),
                 {"status": {"pending","paid","overdue","refunded","cancelled"}}, set()),
    "automations": ({"id","name","client_id","platform","status","last_run_at","last_success_at","expected_interval_hours","sla_hours","created_at","updated_at"},
                    {"expected_interval_hours","sla_hours"}, set(),
                    {"status": {"active","paused","failed"}}, {"name"}),
    "automation_runs": ({"id","automation_id","status","started_at","finished_at","error","created_at","updated_at"},
                        set(), set(),
                        {"status": {"success","failed","running"}}, {"automation_id"}),
    "content_items": ({"id","title","channel","status","scheduled_at","published_at","leads_generated","created_at","updated_at"},
                      set(), {"leads_generated"},
                      {"status": {"idea","draft","review","scheduled","published"}}, {"title"}),
    "tutoring_sessions": ({"id","student_alias","subject","status","starts_at","duration_min","price_ils","paid","created_at","updated_at"},
                          {"price_ils"}, {"duration_min","paid"},
                          {"status": {"scheduled","done","cancelled","no_show"}}, {"student_alias","subject","starts_at"}),
    "audit_log": ({"id","table_name","record_id","action","at","details"}, set(), {"record_id"}, {}, set()),
}


def _fallback_validate(table, row):
    fields, _numeric, _ints, enums, required = _FALLBACK[table]
    unknown = set(row) - fields
    if unknown:
        raise _validation_error(f"שדות לא מוכרים לטבלה {table}: {sorted(unknown)}")
    missing = required - set(row)
    if missing:
        raise _validation_error(f"חסרים שדות חובה לטבלה {table}: {sorted(missing)}")
    for key, allowed in enums.items():
        if key in row and row[key] not in allowed:
            raise _validation_error(f"ערך לא תקין בשדה {key}: {row[key]!r}")
    for key, value in row.items():
        if isinstance(value, (int, float)) and value < 0 and key != "id":
            raise _validation_error(f"ערך שלילי בשדה {key}")
    return row


_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _neutralize_formula(value: Any) -> Any:
    """מנטרל formula injection: טקסט שמתחיל ב-=,+,-,@ מקבל קידומת '.

    נבדק גם אחרי רווחים/טאבים מובילים, שגיליונות עלולים להתעלם מהם.
    מספרים (int/float) אינם טקסט ולכן אינם משתנים.
    """
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def export_csv(rows: list[dict]) -> str:
    """מייצא רשומות לטקסט CSV. רשימה ריקה מחזירה מחרוזת ריקה."""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    if not rows:
        return ""
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(str(key))
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n")
    writer.writerow({key: _neutralize_formula(key) for key in fieldnames})
    for row in rows:
        out: dict[str, Any] = {}
        for key in fieldnames:
            value = row.get(key)
            if value is None:
                out[key] = ""
            elif isinstance(value, bool):
                out[key] = int(value)
            elif isinstance(value, (dict, list, tuple)):
                out[key] = json.dumps(value, ensure_ascii=False)
            else:
                out[key] = _neutralize_formula(value)
        writer.writerow(out)
    return buffer.getvalue()


def _table_spec(table: str) -> dict:
    domain = _domain()
    tables = getattr(domain, "TABLES", None) if domain else None
    if table not in _FALLBACK and not (isinstance(tables, dict) and table in tables):
        raise _validation_error(f"טבלה לא מוכרת: {table}")
    spec = {}
    if isinstance(tables, dict) and isinstance(tables.get(table), dict):
        spec = dict(tables[table])
    if table in _FALLBACK:
        fields, numeric, int_fields, _enums, _required = _FALLBACK[table]
        spec.setdefault("fields", fields)
        spec["numeric"] = set(spec.get("numeric") or ()) | numeric
        spec["int_fields"] = set(spec.get("int_fields") or ()) | int_fields
    return spec


def _field_names(spec: dict) -> set[str] | None:
    fields = spec.get("fields")
    if isinstance(fields, dict):
        return set(fields)
    if isinstance(fields, (list, tuple, set)):
        return {str(f) for f in fields}
    return None


def _convert(key: str, raw: str, spec: dict) -> Any:
    numeric = set(spec.get("numeric") or ())
    int_fields = set(spec.get("int_fields") or ())
    # שדות מזהה/קישור ומונים ידועים הם שלמים גם אם המפרט לא ציין זאת.
    if key == "id" or key.endswith("_id") or key in int_fields:
        try:
            if "." in raw or "e" in raw.lower():
                number = float(raw)
                # 1.9 אינו שלם ונדחה; 2.0 הוא שלם ומתקבל כ-2.
                if not math.isfinite(number) or not number.is_integer():
                    raise ValueError(raw)
                return int(number)
            return int(raw)
        except (ValueError, OverflowError):
            raise _validation_error(f"ערך לא שלם בשדה {key}: {raw!r}") from None
    if key in numeric:
        try:
            number = float(raw)
        except ValueError:
            raise _validation_error(f"ערך לא מספרי בשדה {key}: {raw!r}") from None
        if not math.isfinite(number):
            raise _validation_error(f"ערך לא מספרי בשדה {key}: {raw!r}")
        return number
    return raw


def _check_ids_and_timestamps(table: str, row: dict, spec: dict) -> None:
    """דוחה id/חותמות זמן לא תקינים במפורש, גם בלי domain.validate.

    שדות מערכת (``id``/``created_at``/``updated_at``) שמגיעים מייצוא
    נבדקים כמו כל שדה אחר; ערך פגום הוא שגיאה, לא סיבה להשמיט אותו.
    """
    datetime_fields = set(spec.get("datetime_fields") or ())
    for key, value in row.items():
        if key == "id" or (key.endswith("_id") and key != "record_id"):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise _validation_error(
                    f"מזהה לא תקין בשדה {key} בטבלה {table}: {value!r}"
                )
        if key in datetime_fields or key == "at" or key.endswith("_at") or key == "valid_until":
            text = str(value).strip()
            candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            try:
                datetime.fromisoformat(candidate)
            except ValueError:
                raise _validation_error(
                    f"חותמת זמן לא תקינה בשדה {key} בטבלה {table}: {value!r}"
                ) from None


def import_csv(text: str, table: str) -> list[dict]:
    """מייבא טקסט CSV לטבלה נתונה, עם המרת טיפוסים ואימות.

    זורק ``errors.ValidationError`` על טבלה לא מוכרת, שדה לא מוכר,
    ערך מספרי פגום או רשומה שלא עוברת ``domain.validate``.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    spec = _table_spec(table)
    known_fields = _field_names(spec)

    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return []
    headers = [h.strip() if isinstance(h, str) else h for h in reader.fieldnames]
    if known_fields is not None:
        unknown = [h for h in headers if h and h not in known_fields]
        if unknown:
            raise _validation_error(
                f"שדות לא מוכרים לטבלה {table}: {', '.join(map(str, unknown))}"
            )

    domain = _domain()
    validate = getattr(domain, "validate", None) if domain else None

    result: list[dict] = []
    for line_no, raw_row in enumerate(reader, start=2):
        if raw_row is None:
            continue
        row: dict[str, Any] = {}
        for header, value in raw_row.items():
            if header is None:
                # עמודות עודפות בלי כותרת — שגיאת מבנה.
                if value:
                    raise _validation_error(f"שורה {line_no}: יותר עמודות מהכותרת")
                continue
            key = header.strip()
            if not key or value is None:
                continue
            cell = value.strip() if isinstance(value, str) else value
            if cell == "":
                continue
            row[key] = _convert(key, str(cell), spec)
        if not row:
            continue
        _check_ids_and_timestamps(table, row, spec)
        if validate is None:
            row = _fallback_validate(table, row)
        else:
            # אין ניסיון חוזר בלי id/created_at/updated_at: אם הם לא
            # תקינים הרשומה נדחית, ולא מיובאת בשקט בלעדיהם.
            row = validate(table, row)
        result.append(row)
    return result


__all__ = ["export_csv", "import_csv"]
