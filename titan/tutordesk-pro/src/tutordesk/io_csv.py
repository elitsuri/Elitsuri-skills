"""ייבוא וייצוא CSV עבור TutorDesk Pro.

עקרונות:
- שורת כותרת חובה; רק שדות מוכרים מתקבלים (שדות הכתיבה של הטבלה,
  ובייבוא גם ``id``/``created_at``/``updated_at`` לצורך סבב ייצוא→ייבוא —
  אלה אינם נכתבים מחדש, ה־id החדש מוקצה על ידי החנות).
- שגיאה בשורה אחת אינה עוצרת שורות תקינות; כל שגיאה מדווחת עם מספר
  השורה בקובץ (הכותרת היא שורה 1, שורת הנתונים הראשונה היא שורה 2).
- ``dry_run=True`` מאמת הכול (כולל קיום מפתחות זרים) בלי לכתוב דבר.
- נטרול הזרקת נוסחאות בייצוא: תא טקסט שמתחיל ב־= + - @ טאב או CR מקבל
  קידומת גרש בודד; בייבוא גרש כזה מוסר, כך שסבב ייצוא→ייבוא שומר את הערך.
- שדות מספריים מומרים ל־int; תא ריק פירושו "לא סופק" (ברירת מחדל/None
  לפי ולידציית הדומיין), לא אפס מומצא.
"""
from __future__ import annotations

import csv
import io

from .domain import FIELDS, TABLES, validate_record
from .errors import NotFoundError, ValidationError

# שדות שערכם מספר שלם בכל הטבלאות (לפי חוזה ה־SPEC).
_INT_FIELDS = frozenset(
    {
        "id",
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

# מפתחות זרים: שדה -> טבלת היעד, לבדיקת קיום ב־dry_run (בייבוא אמיתי
# החנות עצמה בודקת וזורקת ValidationError).
_FOREIGN_KEYS = {
    "student_id": "students",
    "tutor_id": "tutors",
    "package_id": "packages",
    "lesson_id": "lessons",
}

# עמודות מטא שמותר שיופיעו בקובץ מיוצא אך אינן נכתבות בייבוא.
_META_FIELDS = ("id", "created_at", "updated_at")

# תווי פתיחה שגיליון אלקטרוני עלול לפרש כנוסחה (CSV/formula injection).
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _neutralize_formula(value):
    """מקדים גרש בודד לתא טקסט שעלול להתפרש כנוסחה בגיליון אלקטרוני.

    גם ערך שכבר מתחיל בגרש+תו-נוסחה מוקדם בגרש נוסף, כדי שהסרת הגרש
    בייבוא תחזיר בדיוק את הערך המקורי.
    """
    if not isinstance(value, str) or not value:
        return value
    if value[0] in _FORMULA_PREFIXES:
        return "'" + value
    if value[0] == "'" and len(value) > 1 and value[1] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def _restore_formula(value: str) -> str:
    """מסיר את גרש הנטרול שהוסף בייצוא (רק לפני תו-נוסחה)."""
    if len(value) > 1 and value[0] == "'":
        # "'=x" (נוטרל בייצוא) וגם "''=x" (המקור כבר התחיל בגרש+תו-נוסחה)
        if value[1] in _FORMULA_PREFIXES or (
            value[1] == "'" and len(value) > 2 and value[2] in _FORMULA_PREFIXES
        ):
            return value[1:]
    return value


def _check_table(table: str) -> None:
    if table not in TABLES:
        raise ValidationError(f"טבלה לא מוכרת: {table}")


def export_csv(store, table: str) -> str:
    """מייצא את כל רשומות הטבלה למחרוזת CSV עם שורת כותרת."""
    _check_table(table)
    columns = ["id", *FIELDS[table], "created_at", "updated_at"]
    rows = store.list(table, limit=100000)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(
            [
                ""
                if row.get(col) is None
                else _neutralize_formula(row.get(col, ""))
                for col in columns
            ]
        )
    return buffer.getvalue()


def _convert_row(table: str, raw: dict) -> dict:
    """ממיר שורת CSV גולמית לנתוני כתיבה: מספרים ל־int, ריק = לא סופק."""
    data: dict = {}
    for field in FIELDS[table]:
        if field not in raw:
            continue
        value = raw[field]
        if value is None:
            continue
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                continue
        if field not in _INT_FIELDS and isinstance(value, str):
            value = _restore_formula(value)
        if field in _INT_FIELDS:
            try:
                # דוחה "1.5"/"אבג"; מקבל גם "+3"/"-3" (הוולידציה תדחה שלילי).
                value = int(value, 10) if isinstance(value, str) else int(value)
            except (TypeError, ValueError):
                raise ValidationError(
                    f"השדה {field} חייב להיות מספר שלם, התקבל: {raw[field]!r}"
                ) from None
        data[field] = value
    return data


def _check_foreign_keys(store, data: dict) -> None:
    for field, target in _FOREIGN_KEYS.items():
        ref = data.get(field)
        if ref is None:
            continue
        try:
            store.get(target, ref)
        except NotFoundError:
            raise ValidationError(
                f"השדה {field} מפנה לרשומה שאינה קיימת בטבלה {target}: {ref}"
            ) from None


def import_csv(store, table: str, text: str, dry_run: bool = False) -> dict:
    """מייבא CSV לטבלה. מחזיר ``{imported, errors:[{row, error}]}``.

    שורה תקינה מיובאת גם אם שורות אחרות נכשלו. ב־``dry_run`` לא נכתב
    דבר ו־``imported`` הוא מספר השורות שהיו מיובאות.
    """
    _check_table(table)
    if not isinstance(text, str) or not text.strip():
        return {"imported": 0, "errors": [{"row": 1, "error": "הקובץ ריק"}]}

    # BOM של Excel וכדומה לא אמור להפוך את שם העמודה הראשונה ללא מוכר.
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    header = reader.fieldnames
    if not header or all(not (name or "").strip() for name in header):
        return {"imported": 0, "errors": [{"row": 1, "error": "חסרה שורת כותרת"}]}

    header = [(name or "").strip() for name in header]
    reader.fieldnames = header
    known = set(FIELDS[table]) | set(_META_FIELDS)
    unknown = [name for name in header if name not in known]
    if unknown:
        return {
            "imported": 0,
            "errors": [
                {
                    "row": 1,
                    "error": f"עמודות לא מוכרות לטבלה {table}: {', '.join(unknown)}",
                }
            ],
        }
    if len(set(header)) != len(header):
        return {
            "imported": 0,
            "errors": [{"row": 1, "error": "עמודות כפולות בשורת הכותרת"}],
        }

    imported = 0
    errors: list[dict] = []
    for line_no, raw in enumerate(reader, start=2):
        # שורות ריקות לגמרי מדולגות בשקט (רווח בסוף קובץ אינו שגיאה).
        if raw is None or all(
            value is None or (isinstance(value, str) and not value.strip())
            for value in raw.values()
        ):
            continue
        if None in raw and raw[None]:
            errors.append(
                {"row": line_no, "error": "יותר ערכים מאשר עמודות בכותרת"}
            )
            continue
        try:
            data = _convert_row(table, raw)
            if dry_run:
                validate_record(table, data)
                _check_foreign_keys(store, data)
            else:
                store.add(table, data)
        except Exception as exc:  # שגיאת שורה לא עוצרת את שאר הייבוא
            errors.append({"row": line_no, "error": str(exc) or exc.__class__.__name__})
        else:
            imported += 1
    return {"imported": imported, "errors": errors}
