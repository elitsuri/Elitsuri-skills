"""Pure domain logic of StockDesk Pro — no I/O, no database.

Basic rules from the spec: money is always an integer in agorot, quantities are integers,
error messages in Hebrew. ``bool`` is not a valid number here (in Python it is a subclass
of ``int``, and is therefore checked explicitly before any ``int`` check).
"""

from __future__ import annotations

import datetime
import re

from .errors import ValidationError

PO_STATUSES = ("draft", "sent", "partially_received", "received", "cancelled")
MOVEMENT_KINDS = ("purchase", "sale", "adjustment", "return", "damage", "count")

# : Absolute upper bound for any integer entered by the user (agorot, quantities, IDs).
# : Unbounded, a value exceeding SQLite's int64 triggers a write failure with ``OverflowError``
# : Unhandled; 10**12 agorot = 10 billion NIS — well beyond a small business.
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
    """Validates SKU and returns it uppercase.

    3–32 characters from the set ``A-Z0-9-_`` (lowercase letters are converted to uppercase),
    must start with a letter or digit. Otherwise ``ValidationError``.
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
    """Returns text trimmed of edge whitespace; empty/non-text/too-long is rejected."""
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
    """Returns strictly an ``int`` instance only.

    ``bool``, ``float`` (even whole numbers like 3.0), and numeric strings are rejected —
    quantities and money do not undergo silent coercion. In addition, an absolute limit
    of ``±MAX_INT`` is enforced even when no explicit limit is specified, so that huge values are rejected
    with a ``ValidationError`` rather than crashing SQLite with an ``OverflowError``.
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
    """Type check only, no bounds — for derived values (sums, inventory value).

    A derived sum can exceed ``MAX_INT`` when it is a legitimate calculation result
    (quantity × cost); it is not written to SQLite as a single value and thus does not risk an
    ``OverflowError``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"השדה '{field}' חייב להיות מספר שלם")
    return value


def validate_agorot(
    value: object, field: str = "amount_agorot", allow_zero: bool = True
) -> int:
    """Validates an amount in agorot: integer, non-negative; zero only if ``allow_zero``."""
    amount = require_int(value, field)
    if amount < 0:
        raise ValidationError(f"השדה '{field}' לא יכול להיות שלילי (אגורות)")
    if amount == 0 and not allow_zero:
        raise ValidationError(f"השדה '{field}' חייב להיות גדול מאפס (אגורות)")
    return amount


def format_ils(agorot: int) -> str:
    """Formats agorot into shekels: ``123456 -> "1,234.56 ₪"``, negative prefixed with a minus."""
    amount = _as_int(agorot, "agorot")  # Derived sum — no MAX_INT limit
    sign = "-" if amount < 0 else ""
    shekels, rest = divmod(abs(amount), 100)
    return f"{sign}{shekels:,}.{rest:02d} ₪"


def validate_date(s: object, field: str = "date") -> str:
    """Validates a date in the ``YYYY-MM-DD`` format that is also a real calendar date."""
    if not isinstance(s, str):
        raise ValidationError(f"השדה '{field}' חייב להיות תאריך בפורמט YYYY-MM-DD")
    text = s.strip()
    if not _DATE_RE.match(text):
        raise ValidationError(f"השדה '{field}' חייב להיות תאריך בפורמט YYYY-MM-DD")
    try:
        parsed = datetime.date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"השדה '{field}' אינו תאריך תקף: {text}") from None
    if parsed.isoformat() != text:  # Additional protection against alternative formats
        raise ValidationError(f"השדה '{field}' חייב להיות תאריך בפורמט YYYY-MM-DD")
    return text


def validate_email(s: object) -> str:
    """Empty email is allowed and returns ``""``; otherwise requires an ``@`` and a dot after it, with no spaces."""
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
    """Whether a purchase order status transition is allowed according to the specification.

    draft->sent/cancelled; sent->partially_received/received/cancelled;
    partially_received->received/cancelled; received/cancelled are terminal.
    Unknown status or transitioning to the same status returns ``False``.
    """
    return new in _PO_TRANSITIONS.get(old, frozenset())


def reorder_quantity(on_hand: int, reorder_point: int, reorder_qty: int) -> int:
    """Recommended order quantity: 0 above the reorder point, otherwise at least enough to bring it above it."""
    on_hand = _as_int(on_hand, "on_hand")
    reorder_point = _as_int(reorder_point, "reorder_point")
    reorder_qty = _as_int(reorder_qty, "reorder_qty")
    if reorder_point < 0 or reorder_qty < 0:
        raise ValidationError("נקודת הזמנה וכמות הזמנה אינן יכולות להיות שליליות")
    if on_hand > reorder_point:
        return 0
    return max(reorder_qty, reorder_point - on_hand + 1)


def margin_pct(cost_agorot: int, price_agorot: int) -> float | None:
    """Markup percentage over cost; ``None`` when there is no positive cost to divide by."""
    cost = _as_int(cost_agorot, "cost_agorot")
    price = _as_int(price_agorot, "price_agorot")
    if cost <= 0:
        return None
    return (price - cost) / cost * 100.0
