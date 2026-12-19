"""Pure domain validation helpers for DentalDesk Pro.

Money is always handled as integer cents. Dates are ISO ``YYYY-MM-DD``
strings and datetimes are normalized to ``YYYY-MM-DDTHH:MM:SS`` strings,
which sort lexicographically in chronological order.

Every function here raises :class:`~dentaldesk.errors.ValidationError`
on invalid input and never touches the database.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from .errors import ValidationError

# Upper bound for any single money amount: 1,000,000.00 in major units.
MAX_CENTS = 100_000_000

# Upper bound for any single stock quantity / adjustment magnitude.
MAX_QUANTITY = 10_000_000

# Valid FDI two-digit tooth numbers: permanent dentition (quadrants
# 1-4, positions 1-8) plus deciduous dentition (quadrants 5-8,
# positions 1-5, i.e. 51-55, 61-65, 71-75, 81-85).
VALID_TEETH = frozenset(
    [quadrant * 10 + position
     for quadrant in (1, 2, 3, 4) for position in range(1, 9)]
    + [quadrant * 10 + position
       for quadrant in (5, 6, 7, 8) for position in range(1, 6)]
)

# Valid tooth surface codes: Mesial, Occlusal, Distal, Buccal, Lingual,
# Incisal, Vestibular, Facial.
VALID_SURFACES = frozenset("MODBLIVF")

_MONEY_RE = re.compile(r"^(\d+)(?:\.(\d{1,2}))?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?$"
)


def parse_money_to_cents(value: str) -> int:
    """Parse a decimal money string into integer cents.

    Accepts ``"12"``, ``"12.3"`` and ``"12.34"`` (surrounding whitespace
    is ignored). Rejects negatives, more than two decimal places,
    thousands separators, empty/garbage strings, non-string input and
    amounts above :data:`MAX_CENTS`.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"amount must be a string, got {type(value).__name__}"
        )
    match = _MONEY_RE.match(value.strip())
    if match is None:
        raise ValidationError(f"invalid amount: {value!r}")
    whole = match.group(1)
    # Guard against absurdly long digit strings before int conversion.
    if len(whole) > 9:
        raise ValidationError(f"amount too large: {value!r}")
    fraction = (match.group(2) or "").ljust(2, "0")
    cents = int(whole) * 100 + int(fraction)
    if cents > MAX_CENTS:
        raise ValidationError(f"amount too large: {value!r}")
    return cents


def format_cents(cents: int) -> str:
    """Format integer cents as a decimal string, e.g. ``1234 -> "12.34"``.

    Negative values (patient credit) are formatted with a leading minus,
    e.g. ``-50 -> "-0.50"``. Booleans and non-integers are rejected.
    """
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise ValidationError(
            f"cents must be an integer, got {type(cents).__name__}"
        )
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def validate_tooth(tooth: int) -> int:
    """Validate an FDI tooth number and return it unchanged.

    Valid teeth are permanent 11-18, 21-28, 31-38, 41-48 and
    deciduous 51-55, 61-65, 71-75, 81-85.
    """
    if isinstance(tooth, bool) or not isinstance(tooth, int):
        raise ValidationError(
            f"tooth must be an integer, got {type(tooth).__name__}"
        )
    if tooth not in VALID_TEETH:
        raise ValidationError(f"invalid FDI tooth number: {tooth}")
    return tooth


def validate_surfaces(surfaces: str) -> str:
    """Validate tooth surface codes and return them upper-cased.

    The value must be a (possibly empty) string using only the letters
    M, O, D, B, L, I, V and F, each at most once (duplicates are
    rejected, not silently removed). Input order is preserved.
    """
    if surfaces is None:
        return ""
    if not isinstance(surfaces, str):
        raise ValidationError(
            f"surfaces must be a string, got {type(surfaces).__name__}"
        )
    normalized = surfaces.strip().upper()
    invalid = [ch for ch in normalized if ch not in VALID_SURFACES]
    if invalid:
        raise ValidationError(
            f"invalid surface code(s): {''.join(invalid)!r} "
            "(allowed: M, O, D, B, L, I, V, F)"
        )
    if len(set(normalized)) != len(normalized):
        raise ValidationError(f"duplicate surface codes: {surfaces!r}")
    return normalized


def validate_date(value: str) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date string; return it normalized."""
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValidationError(f"invalid date (expected YYYY-MM-DD): {value!r}")
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"not a real calendar date: {value!r}") from None
    return parsed.isoformat()


def validate_datetime(value: str) -> str:
    """Validate an ISO datetime and normalize to ``YYYY-MM-DDTHH:MM:SS``.

    Accepts minute precision (``2026-01-05T09:30``) or second precision
    (``2026-01-05T09:30:15``), with ``T`` or a space as the separator.
    Timezone offsets and fractional seconds are rejected so that stored
    values always compare correctly as plain strings.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"datetime must be a string, got {type(value).__name__}"
        )
    match = _DATETIME_RE.match(value.strip())
    if match is None:
        raise ValidationError(
            f"invalid datetime (expected YYYY-MM-DDTHH:MM[:SS]): {value!r}"
        )
    day, hour, minute, second = match.groups()
    try:
        parsed = datetime(
            int(day[0:4]), int(day[5:7]), int(day[8:10]),
            int(hour), int(minute), int(second or 0),
        )
    except ValueError:
        raise ValidationError(f"not a real date/time: {value!r}") from None
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


def _coerce_datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    return datetime.fromisoformat(validate_datetime(value))


def overlaps(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    """Return True when half-open intervals [a_start, a_end) and
    [b_start, b_end) share any moment.

    Back-to-back intervals (one ends exactly when the other starts) do
    not overlap. Each interval must end after it starts.
    """
    a_lo, a_hi = _coerce_datetime(a_start), _coerce_datetime(a_end)
    b_lo, b_hi = _coerce_datetime(b_start), _coerce_datetime(b_end)
    if a_hi <= a_lo:
        raise ValidationError("first interval must end after it starts")
    if b_hi <= b_lo:
        raise ValidationError("second interval must end after it starts")
    return a_lo < b_hi and b_lo < a_hi


def clean_text(
    value: object,
    field: str,
    max_len: int,
    required: bool = False,
) -> str:
    """Normalize a text field: strip whitespace, enforce presence/length.

    ``None`` is treated as empty. Non-string values are rejected, as is
    any control character (including ESC and embedded newlines/tabs):
    every text field is single-line, which also keeps terminal output
    and CSV cells free of escape sequences.
    """
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ValidationError(
            f"{field} must be text, got {type(value).__name__}"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValidationError(
            f"{field} must not contain control characters")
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
    *,
    allow_zero: bool = False,
) -> int:
    """Validate an integer-cents amount within ``[0 or 1, MAX_CENTS]``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be integer cents, got {type(value).__name__}"
        )
    minimum = 0 if allow_zero else 1
    if value < minimum:
        raise ValidationError(
            f"{field} must be at least {minimum} cents, got {value}"
        )
    if value > MAX_CENTS:
        raise ValidationError(
            f"{field} exceeds the maximum of {MAX_CENTS} cents"
        )
    return value
