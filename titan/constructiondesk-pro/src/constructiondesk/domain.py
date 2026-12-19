"""Pure domain validation helpers for ConstructionDesk Pro.

Money is always handled as integer cents and material quantities as
integer milli-units (thousandths of a unit), so no floating point
ever touches a stored value. Dates are ISO ``YYYY-MM-DD`` strings,
which sort lexicographically in chronological order.

Every function here raises :class:`~constructiondesk.errors.ValidationError`
on invalid input and never touches the database.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .errors import ValidationError

# Upper bound for any single money amount, in cents (10^12 cents is
# ten billion major currency units - far beyond a small contractor).
MAX_CENTS = 10**12

# Upper bound for any single quantity, in milli-units (10^9 units).
MAX_QTY_MILLI = 10**12

MIN_YEAR = 2000
MAX_YEAR = 2100

_MONEY_RE = re.compile(r"^(-?)(\d+)(?:\.(\d{1,2}))?$")
_QTY_RE = re.compile(r"^(\d+)(?:\.(\d{1,3}))?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_money_to_cents(value: object) -> int:
    """Parse a decimal money string into integer cents.

    Accepts ``"12"``, ``"12.3"``, ``"12.34"`` and signed values such
    as ``"-12.34"`` (change orders can be negative); surrounding
    whitespace is ignored. Rejects more than two decimal places,
    thousands separators, empty/garbage strings, non-string input
    (including floats and booleans) and magnitudes above
    :data:`MAX_CENTS`.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"amount must be a string, got {type(value).__name__}"
        )
    match = _MONEY_RE.match(value.strip())
    if match is None:
        raise ValidationError(f"invalid amount: {value!r}")
    sign, whole, fraction_text = match.groups()
    # Guard against absurdly long digit strings before int conversion.
    if len(whole) > 13:
        raise ValidationError(f"amount too large: {value!r}")
    fraction = (fraction_text or "").ljust(2, "0")
    cents = int(whole) * 100 + int(fraction)
    if cents > MAX_CENTS:
        raise ValidationError(f"amount too large: {value!r}")
    return -cents if sign else cents


def format_cents(cents: int) -> str:
    """Format integer cents as a decimal string, e.g. ``1234 -> "12.34"``.

    Negative values are formatted with a leading minus, e.g.
    ``-50 -> "-0.50"``. Booleans and non-integers are rejected.
    """
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError(
            f"cents must be an integer, got {type(cents).__name__}"
        )
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def parse_qty_to_milli(
    value: object, field: str = "quantity", *, allow_zero: bool = False
) -> int:
    """Parse a quantity into integer milli-units.

    Accepts strings such as ``"12"``, ``"12.5"`` and ``"12.125"``
    (at most three decimal places), whole-unit integers and
    :class:`~decimal.Decimal` values with at most three decimal
    places. Rejects floats, booleans, negatives, more than three
    decimal places and magnitudes above :data:`MAX_QTY_MILLI`.
    Zero is rejected unless ``allow_zero`` is set.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise ValidationError(
            f"{field} must be a decimal string, got {type(value).__name__}"
        )
    if isinstance(value, int):
        if value < 0 or value > MAX_QTY_MILLI // 1000:
            raise ValidationError(f"{field} is out of range: {value}")
        milli = value * 1000
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValidationError(f"invalid {field}: {value!r}")
        try:
            scaled = value * 1000
        except InvalidOperation:
            raise ValidationError(f"invalid {field}: {value!r}") from None
        if scaled != scaled.to_integral_value():
            raise ValidationError(
                f"{field} allows at most three decimal places: {value!r}"
            )
        milli = int(scaled)
        if milli < 0 or milli > MAX_QTY_MILLI:
            raise ValidationError(f"{field} is out of range: {value!r}")
    elif isinstance(value, str):
        match = _QTY_RE.match(value.strip())
        if match is None:
            raise ValidationError(f"invalid {field}: {value!r}")
        whole, fraction_text = match.groups()
        if len(whole) > 12:
            raise ValidationError(f"{field} too large: {value!r}")
        fraction = (fraction_text or "").ljust(3, "0")
        milli = int(whole) * 1000 + int(fraction)
        if milli > MAX_QTY_MILLI:
            raise ValidationError(f"{field} too large: {value!r}")
    else:
        raise ValidationError(
            f"{field} must be a decimal string, got {type(value).__name__}"
        )
    if milli == 0 and not allow_zero:
        raise ValidationError(f"{field} must be greater than zero")
    return milli


def format_milli(milli: int) -> str:
    """Format integer milli-units, trimming trailing zeros.

    ``12500 -> "12.5"``, ``12000 -> "12"``, ``1 -> "0.001"``.
    Booleans and non-integers are rejected.
    """
    if isinstance(milli, bool) or not isinstance(milli, int):
        raise ValidationError(
            f"milli-units must be an integer, got {type(milli).__name__}"
        )
    sign = "-" if milli < 0 else ""
    whole, fraction = divmod(abs(milli), 1000)
    if fraction == 0:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{fraction:03d}".rstrip("0")


# Friendly alias for callers that think in quantities, not milli-units.
format_qty = format_milli


def validate_date(value: object) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date; return it normalized.

    Strings and :class:`datetime.date` objects are accepted. The
    year must be between 2000 and 2100 inclusive.
    """
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, str) and _DATE_RE.match(value.strip()):
        try:
            parsed = date.fromisoformat(value.strip())
        except ValueError:
            raise ValidationError(
                f"not a real calendar date: {value!r}"
            ) from None
    else:
        raise ValidationError(
            f"invalid date (expected YYYY-MM-DD): {value!r}"
        )
    if not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise ValidationError(
            f"date year must be between {MIN_YEAR} and {MAX_YEAR}: "
            f"{parsed.isoformat()}"
        )
    return parsed.isoformat()


def has_control_chars(text: str) -> bool:
    """True for C0/C1 controls, DEL, or bidi override/isolate/mark
    characters that can visually reorder stored text."""
    return any(
        ord(ch) < 32 or 127 <= ord(ch) <= 159
        or ord(ch) in (0x061C, 0x200E, 0x200F, 0xFEFF)
        or 0x202A <= ord(ch) <= 0x202E
        or 0x2066 <= ord(ch) <= 0x2069
        for ch in text)


def clean_text(
    value: object,
    field: str,
    required: bool = True,
    max_len: int = 200,
) -> str:
    """Normalize a text field: strip whitespace, enforce presence/length.

    ``None`` is treated as empty. Non-string values are rejected, as
    is any control character (including ESC and embedded
    newlines/tabs): every text field is single-line, which also keeps
    terminal output and CSV cells free of escape sequences.

    For compatibility, an integer passed positionally as ``required``
    is treated as ``max_len`` with ``required=False``.
    """
    if isinstance(required, int) and not isinstance(required, bool):
        max_len = required
        required = False
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ValidationError(
            f"{field} must be text, got {type(value).__name__}"
        )
    if has_control_chars(text):
        raise ValidationError(f"{field} must not contain control characters")
    if required and not text:
        raise ValidationError(f"{field} is required")
    if len(text) > max_len:
        raise ValidationError(
            f"{field} is too long ({len(text)} characters, max {max_len})"
        )
    return text


def validate_id(value: object, field: str = "id") -> int:
    """Validate a positive integer record id (booleans rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be an integer id, got {type(value).__name__}"
        )
    if value < 1 or value > 2**63 - 1:
        raise ValidationError(f"{field} must be a positive id, got {value}")
    return value


def validate_cents(
    value: object,
    field: str = "amount_cents",
    allow_zero: bool = False,
    allow_negative: bool = False,
) -> int:
    """Validate an integer-cents amount.

    Magnitude is capped at :data:`MAX_CENTS`. Zero is rejected
    unless ``allow_zero``; negative values are rejected unless
    ``allow_negative`` (used for signed change orders, where zero is
    still rejected unless ``allow_zero`` is also set).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be integer cents, got {type(value).__name__}"
        )
    if abs(value) > MAX_CENTS:
        raise ValidationError(
            f"{field} exceeds the maximum of {MAX_CENTS} cents"
        )
    if value == 0 and not allow_zero:
        raise ValidationError(f"{field} must not be zero")
    if value < 0 and not allow_negative:
        raise ValidationError(f"{field} must not be negative, got {value}")
    return value


def validate_percent(value: object) -> int:
    """Validate an integer percentage in ``0..100`` (booleans rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"percent must be an integer, got {type(value).__name__}"
        )
    if not 0 <= value <= 100:
        raise ValidationError(f"percent must be between 0 and 100, got {value}")
    return value
