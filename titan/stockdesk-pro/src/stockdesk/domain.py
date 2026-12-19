"""לוגיקת דומיין טהורה של StockDesk Pro — בלי I/O, בלי מסד נתונים.

כללי יסוד מהמפרט: כסף תמיד מספר שלם באגורות, כמויות מספרים שלמים,
הודעות שגיאה בעברית. ``bool`` אינו מספר תקין כאן (בפייתון הוא תת־מחלקה
של ``int``, ולכן נבדק במפורש לפני כל בדיקת ``int``).
"""

from __future__ import annotations

import datetime
import re

from .errors import ValidationError

PO_STATUSES = ("draft", "sent", "partially_received", "received", "cancelled")
MOVEMENT_KINDS = ("purchase", "sale", "adjustment", "return", "damage", "count")

#: גבול עליון מוחלט לכל מספר שלם שנכנס מהמשתמש (אגורות, כמויות, מזהים).
#: בלי גבול, ערך מעל int64 של SQLite מפיל את הכתיבה ב־``OverflowError``
#: לא מטופל; 10**12 אגורות = עשרה מיליארד ₪ — הרבה מעבר לעסק קטן.
MAX_INT = 10**12

_SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_PO_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"sent", "cancelled"}),
    "sent": frozenset({"partially_received", "received", "cancelled"}),
    "partially_received": frozenset({"received", "cancelled"}),
    "received": frozenset(),
    "cancelled": frozenset(),
}


def validate_sku(s: object) -> str:
    """מאמת מק\"ט ומחזיר אותו באותיות גדולות.

    3–32 תווים מהקבוצה ``A-Z0-9-_`` (אותיות קטנות מומרות לגדולות),
    חייב להתחיל באות או ספרה. אחרת ``ValidationError``.
    """
    if not isinstance(s, str):
        raise ValidationError("מק\"ט חייב להיות טקסט")
    sku = s.strip().upper()
    if not 3 <= len(sku) <= 32:
        raise ValidationError("מק\"ט חייב להיות באורך 3 עד 32 תווים")
    if not _SKU_RE.match(sku):
        raise ValidationError(
            "מק\"ט יכול להכיל רק אותיות אנגליות, ספרות, מקף וקו תחתון, "
            "וחייב להתחיל באות או ספרה"
        )
    return sku


def require_text(value: object, field: str, max_len: int = 200) -> str:
    """מחזיר טקסט נקי מרווחים בקצוות; ריק/לא־טקסט/ארוך מדי נדחה."""
    if not isinstance(value, str):
        raise ValidationError(f"השדה '{field}' חייב להיות טקסט")
    text = value.strip()
    if not text:
        raise ValidationError(f"השדה '{field}' הוא שדה חובה ואסור שיהיה ריק")
    if len(text) > max_len:
        raise ValidationError(f"השדה '{field}' ארוך מדי (מקסימום {max_len} תווים)")
    return text


def require_int(
    value: object,
    field: str,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """מחזיר ``int`` ממש בלבד.

    ``bool``, ``float`` (גם שלם כמו 3.0) ומחרוזת מספרית נדחים —
    כמויות וכסף לא עוברים המרה שקטה. בנוסף נאכף גבול מוחלט
    ``±MAX_INT`` גם כשלא צוין גבול מפורש, כדי שערך ענק יידחה
    ב־``ValidationError`` ולא יפיל את SQLite ב־``OverflowError``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"השדה '{field}' חייב להיות מספר שלם")
    lower = -MAX_INT if min_value is None else max(min_value, -MAX_INT)
    upper = MAX_INT if max_value is None else min(max_value, MAX_INT)
    if value < lower:
        raise ValidationError(f"השדה '{field}' חייב להיות לפחות {lower}")
    if value > upper:
        raise ValidationError(f"השדה '{field}' חייב להיות לכל היותר {upper}")
    return value


def _as_int(value: object, field: str) -> int:
    """בדיקת טיפוס בלבד, בלי גבול — לערכים נגזרים (סכומים, שווי מלאי).

    סכום נגזר יכול לעבור את ``MAX_INT`` כשהוא תוצאת חישוב לגיטימית
    (כמות × עלות); הוא לא נכתב ל־SQLite כערך בודד ולכן לא מסכן
    ``OverflowError``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"השדה '{field}' חייב להיות מספר שלם")
    return value


def validate_agorot(
    value: object, field: str = "amount_agorot", allow_zero: bool = True
) -> int:
    """מאמת סכום באגורות: שלם, לא שלילי; אפס רק אם ``allow_zero``."""
    amount = require_int(value, field)
    if amount < 0:
        raise ValidationError(f"השדה '{field}' לא יכול להיות שלילי (אגורות)")
    if amount == 0 and not allow_zero:
        raise ValidationError(f"השדה '{field}' חייב להיות גדול מאפס (אגורות)")
    return amount


def format_ils(agorot: int) -> str:
    """מפרמט אגורות לשקלים: ``123456 -> "1,234.56 ₪"``, שלילי עם מינוס."""
    amount = _as_int(agorot, "agorot")  # סכום נגזר — בלי גבול MAX_INT
    sign = "-" if amount < 0 else ""
    shekels, rest = divmod(abs(amount), 100)
    return f"{sign}{shekels:,}.{rest:02d} ₪"


def validate_date(s: object, field: str = "date") -> str:
    """מאמת תאריך בפורמט ``YYYY-MM-DD`` שהוא גם תאריך אמיתי בלוח."""
    if not isinstance(s, str):
        raise ValidationError(f"השדה '{field}' חייב להיות תאריך בפורמט YYYY-MM-DD")
    text = s.strip()
    if not _DATE_RE.match(text):
        raise ValidationError(f"השדה '{field}' חייב להיות תאריך בפורמט YYYY-MM-DD")
    try:
        parsed = datetime.date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"השדה '{field}' אינו תאריך תקף: {text}") from None
    if parsed.isoformat() != text:  # הגנה נוספת מפני פורמטים חלופיים
        raise ValidationError(f"השדה '{field}' חייב להיות תאריך בפורמט YYYY-MM-DD")
    return text


def validate_email(s: object) -> str:
    """דוא\"ל ריק מותר ומוחזר ``""``; אחרת חייב ``@`` ונקודה אחריו, בלי רווחים."""
    if s is None:
        return ""
    if not isinstance(s, str):
        raise ValidationError("כתובת דוא\"ל חייבת להיות טקסט")
    email = s.strip()
    if not email:
        return ""
    if any(ch.isspace() for ch in email) or len(email) > 254:
        raise ValidationError("כתובת דוא\"ל לא תקינה")
    local, sep, domain = email.partition("@")
    if not sep or not local or "@" in domain:
        raise ValidationError("כתובת דוא\"ל לא תקינה: חסר @ או חלק מקומי")
    labels = domain.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        raise ValidationError("כתובת דוא\"ל לא תקינה: חסרה נקודה בדומיין")
    return email


def po_transition_allowed(old: str, new: str) -> bool:
    """האם מעבר סטטוס הזמנת רכש מותר לפי המפרט.

    draft->sent/cancelled; sent->partially_received/received/cancelled;
    partially_received->received/cancelled; received/cancelled סופיים.
    סטטוס לא מוכר או מעבר לאותו סטטוס מחזירים ``False``.
    """
    return new in _PO_TRANSITIONS.get(old, frozenset())


def reorder_quantity(on_hand: int, reorder_point: int, reorder_qty: int) -> int:
    """כמות הזמנה מומלצת: 0 מעל נקודת ההזמנה, אחרת לפחות עד מעליה."""
    on_hand = _as_int(on_hand, "on_hand")
    reorder_point = _as_int(reorder_point, "reorder_point")
    reorder_qty = _as_int(reorder_qty, "reorder_qty")
    if reorder_point < 0 or reorder_qty < 0:
        raise ValidationError("נקודת הזמנה וכמות הזמנה אינן יכולות להיות שליליות")
    if on_hand > reorder_point:
        return 0
    return max(reorder_qty, reorder_point - on_hand + 1)


def margin_pct(cost_agorot: int, price_agorot: int) -> float | None:
    """אחוז רווח על העלות; ``None`` כשאין עלות חיובית לחלק בה."""
    cost = _as_int(cost_agorot, "cost_agorot")
    price = _as_int(price_agorot, "price_agorot")
    if cost <= 0:
        return None
    return (price - cost) / cost * 100.0
