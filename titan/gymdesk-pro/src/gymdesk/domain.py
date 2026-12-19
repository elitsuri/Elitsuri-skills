"""Domain model and validation helpers for GymDesk Pro.

Conventions used across the whole product (integration contract v1.0.0):

- Money is integer cents (``*_cents``), bounded ``0..10**12``; plan prices,
  subscription prices, and payment amounts must additionally be ``> 0``.
  Floats never carry money, and display formatting (:func:`format_cents`)
  happens only at the edge with no assumed currency symbol.
- Dates are ISO ``YYYY-MM-DD`` strings naming real calendar dates with
  year 2000..2100.  Periods are ``YYYY-MM`` strings, month 01..12.  Times
  are ``HH:MM`` 24-hour strings (hour 00..23, minute 00..59).
- Strings are stripped; required strings must be non-empty; the maximum
  length is 200 characters (1000 for notes/descriptions).  Control
  characters and lone surrogates are rejected everywhere, so invalid text
  fails with :class:`~gymdesk.errors.ValidationError` instead of an
  encoding crash at the database, CSV, or HTTP boundary.
- IDs are positive ints assigned by the store; ``id == 0`` marks an
  unsaved object.  Booleans are never accepted as ints anywhere (strict
  ``type(x) is int`` checks), and strings are never coerced to numbers.

Every dataclass is frozen and validates itself in ``__post_init__``
(raising :class:`~gymdesk.errors.ValidationError`), normalizing its fields
so invalid or unnormalized objects cannot exist anywhere in the system.
The module-level ``validate_*`` helpers are the single implementation of
these rules and are used by every other layer (store, services, CSV, web,
CLI).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as _date
from datetime import timedelta as _timedelta
from typing import Iterable, Tuple

from .errors import ValidationError

__all__ = [
    # Dataclasses
    "Member",
    "Plan",
    "Trainer",
    "Subscription",
    "ClassSession",
    "Booking",
    "CheckIn",
    "Payment",
    # Choice sets
    "MEMBER_STATUSES",
    "PLAN_STATUSES",
    "TRAINER_STATUSES",
    "SUBSCRIPTION_STATUSES",
    "BOOKING_STATUSES",
    "CHECKIN_METHODS",
    "PAYMENT_METHODS",
    # Bounds
    "MAX_CENTS",
    "MAX_FORMAT_CENTS",
    "MAX_ID",
    "MAX_TEXT_LEN",
    "MAX_LONG_TEXT_LEN",
    "MAX_PHONE_LEN",
    "MIN_YEAR",
    "MAX_YEAR",
    # Validation helpers
    "validate_text",
    "validate_cents",
    "validate_date",
    "validate_period",
    "validate_time",
    "validate_choice",
    "validate_id",
    "validate_int_range",
    "validate_int",
    "validate_email",
    "validate_phone",
    # Money / period / date arithmetic
    "format_cents",
    "add_days",
    "add_months",
    "iter_periods",
    "period_of",
    "days_between",
    "safe_repr",
]

# ---------------------------------------------------------------------------
# Choice sets (closed vocabularies from the contract)
# ---------------------------------------------------------------------------

MEMBER_STATUSES = ("active", "archived")
PLAN_STATUSES = ("active", "archived")
TRAINER_STATUSES = ("active", "archived")
SUBSCRIPTION_STATUSES = ("active", "frozen", "expired", "cancelled")
BOOKING_STATUSES = ("booked", "waitlisted", "cancelled", "attended", "no_show")
CHECKIN_METHODS = ("manual", "card", "app", "other")
PAYMENT_METHODS = ("bank", "cash", "card", "cheque", "other")

# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------

#: Largest money amount, in cents (10**12 cents = 10**10 whole units).
MAX_CENTS = 10**12
#: Largest magnitude :func:`format_cents` will render.  Sums of valid
#: amounts may exceed ``MAX_CENTS``, but an unbounded value (for example an
#: int with thousands of digits) must fail with
#: :class:`ValidationError` instead of tripping Python's int-to-string
#: conversion limit and leaking a bare ``ValueError``.
MAX_FORMAT_CENTS = 10**18
#: Largest id SQLite can bind (signed 64-bit); bigger ids are invalid input.
MAX_ID = 2**63 - 1
#: Default maximum length for text fields.
MAX_TEXT_LEN = 200
#: Maximum length for notes and descriptions.
MAX_LONG_TEXT_LEN = 1000
#: Maximum length for a member phone number.
MAX_PHONE_LEN = 40
#: Date/period years must lie in this inclusive range.
MIN_YEAR = 2000
MAX_YEAR = 2100

MAX_DURATION_DAYS = 730
MAX_CHECKINS = 10_000
MAX_FROZEN_DAYS_TOTAL = 730
MIN_SESSION_DURATION_MIN = 5
MAX_SESSION_DURATION_MIN = 480
MAX_CAPACITY = 500

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PERIOD_RE = re.compile(r"^\d{4}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_PHONE_CHARS = frozenset("0123456789+()- ")

#: Bidirectional/format characters that can visually reorder or hide text
#: (Trojan-Source style spoofing): bidi embeddings/overrides
#: U+202A..U+202E, bidi isolates U+2066..U+2069, LRM/RLM, and BOM.
_FORBIDDEN_FORMAT_CHARS = frozenset(
    [chr(code) for code in range(0x202A, 0x202F)]
    + [chr(code) for code in range(0x2066, 0x206A)]
    + ["\u200e", "\u200f", "\ufeff"]
)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def safe_repr(value: object) -> str:
    """Bounded ``repr`` for error messages.

    A huge int (thousands of digits) makes ``repr`` itself raise
    ``ValueError`` under Python's int-string conversion limit, which would
    turn a validation error into a raw traceback.  Such values are described
    by size instead, and every other repr is truncated.  Lone surrogates in
    a repr are escaped so an error message built from this text is always
    encodable as UTF-8.
    """
    if type(value) is int:
        if value.bit_length() > 200:
            return f"<integer with {value.bit_length()} bits>"
        return repr(value)
    try:
        text = repr(value)
    except ValueError:
        return f"<{type(value).__name__} value>"
    text = "".join(
        f"\\u{ord(ch):04x}" if 0xD800 <= ord(ch) <= 0xDFFF else ch
        for ch in text
    )
    if len(text) > 80:
        text = text[:80] + "...(truncated)"
    return text


def _require_int(value: object, field: str) -> int:
    """Return ``value`` if it is a true int (``bool`` is rejected)."""
    if type(value) is not int:
        raise ValidationError(
            f"{field} must be an integer, got {safe_repr(value)}"
        )
    return value


def validate_int_range(
    value: object, field: str, lo: int, hi: int
) -> int:
    """Validate a strict int within ``lo..hi`` inclusive."""
    if type(lo) is not int or type(hi) is not int or lo > hi:
        raise ValidationError("invalid integer range bounds")
    number = _require_int(value, field)
    if number < lo or number > hi:
        raise ValidationError(
            f"{field} must be between {lo} and {hi}, "
            f"got {safe_repr(value)}"
        )
    return number


#: Alias matching the shorter name used by sibling TITAN products.
validate_int = validate_int_range


def validate_id(value: object, field: str = "id") -> int:
    """Validate a record id: a positive int no larger than ``MAX_ID``.

    Booleans, floats, numeric strings, zero, and negatives are all rejected.
    (Dataclasses treat ``id == 0`` as "unsaved" and only call this helper
    for non-zero ids; foreign keys and lookup ids must always pass here.)
    """
    number = _require_int(value, field)
    if number <= 0 or number > MAX_ID:
        raise ValidationError(
            f"{field} must be a positive integer no larger than "
            f"{MAX_ID}, got {safe_repr(value)}"
        )
    return number


def _validate_own_id(value: object) -> int:
    """Validate a dataclass's own id: 0 (unsaved) or a positive id."""
    number = _require_int(value, "id")
    if number == 0:
        return 0
    return validate_id(number, "id")


def _reject_surrogates(value: str, field: str) -> None:
    """Reject lone surrogates (Unicode category Cs) in text.

    A lone surrogate is not a real character: it cannot be encoded as
    UTF-8, so letting one through turns a validation problem into a
    ``UnicodeEncodeError`` at the database, CSV, or HTTP boundary.
    Rejecting it here keeps every failure a :class:`ValidationError`.
    """
    for ch in value:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise ValidationError(
                f"{field} must not contain lone surrogate characters"
            )


def _reject_control_chars(
    value: str, field: str, *, allow_newline: bool = False
) -> None:
    """Reject control and text-spoofing format characters in stored text.

    C0 controls, DEL, and C1 controls (U+0080..U+009F) enable terminal/log
    injection when text is printed; bidi/format characters (see
    ``_FORBIDDEN_FORMAT_CHARS``) can visually reorder or hide text.  All are
    rejected on the raw value, before stripping, so a trailing control
    character cannot be silently stripped away.  Long-form fields
    (notes/descriptions) may contain ``\\n`` and ``\\t`` -- report builders
    and the CLI escape them on output -- but single-line fields may not
    contain any control character at all.
    """
    for ch in value:
        code = ord(ch)
        if allow_newline and ch in ("\n", "\t"):
            continue
        if 0xD800 <= code <= 0xDFFF:
            raise ValidationError(
                f"{field} must not contain lone surrogate characters"
            )
        if (
            code < 0x20
            or code == 0x7F
            or 0x80 <= code <= 0x9F
            or ch in _FORBIDDEN_FORMAT_CHARS
        ):
            raise ValidationError(
                f"{field} must not contain control or "
                "bidirectional/format characters"
            )


def validate_text(
    value: object,
    field: str,
    max_len: int = MAX_TEXT_LEN,
    required: bool = True,
) -> str:
    """Validate a text field and return it stripped.

    The value must be a string (numbers are never coerced), free of
    control/format characters, non-empty after stripping when ``required``,
    and at most ``max_len`` characters after stripping.  Long-form fields
    (``max_len >= 1000``: notes, descriptions) may contain newlines and
    tabs; shorter fields are single-line.
    """
    if type(max_len) is not int or max_len <= 0:
        raise ValidationError("max_len must be a positive integer")
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a string, got {safe_repr(value)}"
        )
    _reject_control_chars(
        value, field, allow_newline=max_len >= MAX_LONG_TEXT_LEN
    )
    cleaned = value.strip()
    if required and not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > max_len:
        raise ValidationError(
            f"{field} must be at most {max_len} characters, "
            f"got {len(cleaned)}"
        )
    return cleaned


def validate_cents(
    value: object, field: str, allow_zero: bool = True
) -> int:
    """Validate a money amount in integer cents.

    Bounds are ``0..MAX_CENTS`` (``1..MAX_CENTS`` when ``allow_zero`` is
    false, for amounts that must be strictly positive).  Booleans, floats
    (even integral ones), and numeric strings are rejected: floats never
    carry money.
    """
    minimum = 0 if allow_zero else 1
    number = _require_int(value, field)
    if number < minimum or number > MAX_CENTS:
        if allow_zero:
            raise ValidationError(
                f"{field} must be between 0 and {MAX_CENTS} cents, "
                f"got {safe_repr(value)}"
            )
        raise ValidationError(
            f"{field} must be greater than 0 and at most "
            f"{MAX_CENTS} cents, got {safe_repr(value)}"
        )
    return number


def validate_date(value: object, field: str) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date; return it normalized.

    The value must be a string in exact zero-padded ISO form naming a real
    calendar date (so ``2026-02-30`` and ``2026-13-01`` fail) with year in
    2000..2100.  Surrounding whitespace is stripped.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a date string (YYYY-MM-DD), "
            f"got {safe_repr(value)}"
        )
    _reject_surrogates(value, field)
    cleaned = value.strip()
    if not _DATE_RE.match(cleaned):
        raise ValidationError(
            f"{field} must be a date in YYYY-MM-DD form, "
            f"got {safe_repr(value)}"
        )
    year = int(cleaned[0:4])
    month = int(cleaned[5:7])
    day = int(cleaned[8:10])
    if year < MIN_YEAR or year > MAX_YEAR:
        raise ValidationError(
            f"{field} year must be between {MIN_YEAR} and {MAX_YEAR}, "
            f"got {safe_repr(value)}"
        )
    try:
        parsed = _date(year, month, day)
    except ValueError:
        raise ValidationError(
            f"{field} is not a real calendar date: {safe_repr(value)}"
        ) from None
    return parsed.isoformat()


def validate_period(value: object, field: str = "period") -> str:
    """Validate a ``YYYY-MM`` period; return it normalized.

    Month must be 01..12 and year 2000..2100, matching the date rules so a
    period derived from any valid date is itself valid.  Surrounding
    whitespace is stripped.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a period string (YYYY-MM), "
            f"got {safe_repr(value)}"
        )
    _reject_surrogates(value, field)
    cleaned = value.strip()
    if not _PERIOD_RE.match(cleaned):
        raise ValidationError(
            f"{field} must be a period in YYYY-MM form, "
            f"got {safe_repr(value)}"
        )
    year = int(cleaned[0:4])
    month = int(cleaned[5:7])
    if year < MIN_YEAR or year > MAX_YEAR:
        raise ValidationError(
            f"{field} year must be between {MIN_YEAR} and {MAX_YEAR}, "
            f"got {safe_repr(value)}"
        )
    if month < 1 or month > 12:
        raise ValidationError(
            f"{field} month must be between 01 and 12, "
            f"got {safe_repr(value)}"
        )
    return f"{year:04d}-{month:02d}"


def validate_time(value: object, field: str) -> str:
    """Validate an ``HH:MM`` 24-hour time; return it normalized.

    The value must be a string in exact zero-padded form with hour 00..23
    and minute 00..59 (so ``24:00``, ``9:30``, and ``12:60`` all fail).
    Surrounding whitespace is stripped.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a time string (HH:MM), "
            f"got {safe_repr(value)}"
        )
    _reject_surrogates(value, field)
    cleaned = value.strip()
    if not _TIME_RE.match(cleaned):
        raise ValidationError(
            f"{field} must be a time in HH:MM form, "
            f"got {safe_repr(value)}"
        )
    hour = int(cleaned[0:2])
    minute = int(cleaned[3:5])
    if hour > 23 or minute > 59:
        raise ValidationError(
            f"{field} must be a valid 24-hour time (00:00-23:59), "
            f"got {safe_repr(value)}"
        )
    return f"{hour:02d}:{minute:02d}"


def validate_choice(
    value: object, field: str, choices: Iterable[str]
) -> str:
    """Validate that ``value`` is exactly one of ``choices``.

    Matching is case-sensitive (the vocabularies are lower-case);
    surrounding whitespace is stripped before matching.
    """
    allowed: Tuple[str, ...] = tuple(choices)
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be one of {', '.join(allowed)}, "
            f"got {safe_repr(value)}"
        )
    _reject_surrogates(value, field)
    cleaned = value.strip()
    if cleaned not in allowed:
        raise ValidationError(
            f"{field} must be one of {', '.join(allowed)}, "
            f"got {safe_repr(value)}"
        )
    return cleaned


def validate_email(value: object, field: str = "email") -> str:
    """Validate an optional email address; return it stripped.

    Empty is allowed.  Otherwise a conservative structural check applies:
    at most 200 characters, no whitespace or control characters, exactly
    one ``@``, non-empty local and domain parts, and a dot inside the
    domain that is neither leading, trailing, nor doubled.  This is
    deliberately not full RFC 5322 parsing -- the address is stored for
    display/contact only.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a string, got {safe_repr(value)}"
        )
    _reject_control_chars(value, field)
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_TEXT_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_TEXT_LEN} characters, "
            f"got {len(cleaned)}"
        )
    if any(ch.isspace() for ch in cleaned):
        raise ValidationError(f"{field} must not contain whitespace")
    if cleaned.count("@") != 1:
        raise ValidationError(f"{field} must contain exactly one '@'")
    local, _, domain = cleaned.partition("@")
    if not local or not domain:
        raise ValidationError(
            f"{field} must have text on both sides of '@'"
        )
    if (
        "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
    ):
        raise ValidationError(
            f"{field} must look like name@example.com, "
            f"got {safe_repr(value)}"
        )
    return cleaned


def validate_phone(value: object, field: str = "phone") -> str:
    """Validate an optional phone number; return it stripped.

    Empty is allowed.  Otherwise at most 40 characters drawn only from
    ``[0-9+()\\- ]``, containing at least one digit.
    """
    if not isinstance(value, str):
        raise ValidationError(
            f"{field} must be a string, got {safe_repr(value)}"
        )
    _reject_control_chars(value, field)
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_PHONE_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_PHONE_LEN} characters, "
            f"got {len(cleaned)}"
        )
    if any(ch not in _PHONE_CHARS for ch in cleaned):
        raise ValidationError(
            f"{field} may only contain digits and the characters "
            f"+ ( ) - and space, got {safe_repr(value)}"
        )
    if not any(ch.isdigit() for ch in cleaned):
        raise ValidationError(
            f"{field} must contain at least one digit, "
            f"got {safe_repr(value)}"
        )
    return cleaned


# ---------------------------------------------------------------------------
# Money formatting and period/date arithmetic
# ---------------------------------------------------------------------------


def format_cents(cents: int) -> str:
    """Format integer cents as a plain decimal string, e.g. ``"1234.56"``.

    No currency symbol is assumed.  Negative amounts are supported
    (balances) and zero renders as ``"0.00"``.  Sums of valid amounts may
    exceed ``MAX_CENTS``, so the bound here is the far larger
    ``MAX_FORMAT_CENTS``; anything beyond it raises
    :class:`ValidationError` (checked before any formatting, so a huge int
    cannot leak ``ValueError`` from int-to-string limits).  Booleans and
    non-ints are rejected.
    """
    number = _require_int(cents, "cents")
    if number > MAX_FORMAT_CENTS or number < -MAX_FORMAT_CENTS:
        raise ValidationError(
            f"cents magnitude must be at most {MAX_FORMAT_CENTS}, "
            f"got {safe_repr(cents)}"
        )
    sign = "-" if number < 0 else ""
    whole, fraction = divmod(abs(number), 100)
    return f"{sign}{whole}.{fraction:02d}"


def add_days(date_str: str, n: int) -> str:
    """Return ``date_str`` shifted by ``n`` days (``n`` may be negative).

    ``add_days("2026-01-31", 1) == "2026-02-01"``.  The shift must be a
    strict int (bool rejected) and the result must stay within the
    supported year range 2000..2100.
    """
    cleaned = validate_date(date_str, "date")
    shift = _require_int(n, "n")
    # Bound the shift so absurd values fail cleanly instead of overflowing
    # the calendar arithmetic (100 years of days is far beyond any plan).
    if shift < -36_600 or shift > 36_600:
        raise ValidationError(
            f"n must be between -36600 and 36600, got {safe_repr(n)}"
        )
    result = _date.fromisoformat(cleaned) + _timedelta(days=shift)
    if result.year < MIN_YEAR or result.year > MAX_YEAR:
        raise ValidationError(
            f"date result year must be between {MIN_YEAR} and {MAX_YEAR}"
        )
    return result.isoformat()


def _period_to_index(period: str) -> int:
    """Months since year 0 for a validated period (for arithmetic)."""
    return int(period[0:4]) * 12 + (int(period[5:7]) - 1)


def _index_to_period(index: int, field: str = "period") -> str:
    year, month_zero = divmod(index, 12)
    if year < MIN_YEAR or year > MAX_YEAR:
        raise ValidationError(
            f"{field} result year must be between {MIN_YEAR} and "
            f"{MAX_YEAR}"
        )
    return f"{year:04d}-{month_zero + 1:02d}"


def add_months(period: str, n: int) -> str:
    """Return ``period`` shifted by ``n`` months (``n`` may be negative).

    ``add_months("2026-11", 3) == "2027-02"``.  The shift must be a strict
    int (bool rejected) and the result must stay within the supported year
    range 2000..2100.
    """
    cleaned = validate_period(period, "period")
    shift = _require_int(n, "n")
    # Bound the shift so absurd values fail cleanly instead of producing
    # out-of-range years through huge arithmetic.
    if shift < -120_000 or shift > 120_000:
        raise ValidationError(
            f"n must be between -120000 and 120000, got {safe_repr(n)}"
        )
    return _index_to_period(_period_to_index(cleaned) + shift)


def iter_periods(start_period: str, end_period: str) -> list:
    """List every period from ``start_period`` to ``end_period`` inclusive.

    Returns an empty list when the start is after the end (an empty range
    is not an error; callers that require a non-empty range check for it
    themselves).
    """
    start = validate_period(start_period, "start_period")
    end = validate_period(end_period, "end_period")
    first = _period_to_index(start)
    last = _period_to_index(end)
    return [_index_to_period(i) for i in range(first, last + 1)]


def period_of(date_str: str) -> str:
    """Return the ``YYYY-MM`` period containing a ``YYYY-MM-DD`` date."""
    return validate_date(date_str, "date")[:7]


def days_between(a: str, b: str) -> int:
    """Signed day count from date ``a`` to date ``b`` (``b - a``).

    Positive when ``b`` is after ``a``, zero for equal dates, negative when
    ``b`` is before ``a``.
    """
    start = _date.fromisoformat(validate_date(a, "start date"))
    end = _date.fromisoformat(validate_date(b, "end date"))
    return (end - start).days


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    """A gym member.  Email and phone are optional."""

    id: int
    name: str
    email: str  # may be empty
    phone: str  # may be empty, max 40 chars
    status: str  # one of MEMBER_STATUSES
    joined_on: str  # YYYY-MM-DD

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(self, "name", validate_text(self.name, "name"))
        object.__setattr__(self, "email", validate_email(self.email))
        object.__setattr__(self, "phone", validate_phone(self.phone))
        object.__setattr__(
            self,
            "status",
            validate_choice(self.status, "status", MEMBER_STATUSES),
        )
        object.__setattr__(
            self, "joined_on", validate_date(self.joined_on, "joined_on")
        )


@dataclass(frozen=True)
class Plan:
    """A membership plan.  ``max_checkins == 0`` means unlimited."""

    id: int
    name: str
    duration_days: int  # 1..730
    price_cents: int  # > 0
    max_checkins: int  # 0..10000, 0 = unlimited
    status: str  # one of PLAN_STATUSES

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(self, "name", validate_text(self.name, "name"))
        object.__setattr__(
            self,
            "duration_days",
            validate_int_range(
                self.duration_days, "duration_days", 1, MAX_DURATION_DAYS
            ),
        )
        object.__setattr__(
            self,
            "price_cents",
            validate_cents(self.price_cents, "price_cents", allow_zero=False),
        )
        object.__setattr__(
            self,
            "max_checkins",
            validate_int_range(
                self.max_checkins, "max_checkins", 0, MAX_CHECKINS
            ),
        )
        object.__setattr__(
            self,
            "status",
            validate_choice(self.status, "status", PLAN_STATUSES),
        )


@dataclass(frozen=True)
class Trainer:
    """A trainer who leads class sessions.  Specialty may be empty."""

    id: int
    name: str
    specialty: str  # may be empty
    status: str  # one of TRAINER_STATUSES

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(self, "name", validate_text(self.name, "name"))
        object.__setattr__(
            self,
            "specialty",
            validate_text(self.specialty, "specialty", required=False),
        )
        object.__setattr__(
            self,
            "status",
            validate_choice(self.status, "status", TRAINER_STATUSES),
        )


@dataclass(frozen=True)
class Subscription:
    """A member's subscription to a plan over an inclusive date range.

    ``price_cents`` is a snapshot of the plan price at creation time, so
    later plan edits never rewrite history.  ``frozen_days_total`` counts
    the days this subscription has spent frozen (each freeze extends
    ``end_on`` by the same number of days).
    """

    id: int
    member_id: int
    plan_id: int
    start_on: str  # YYYY-MM-DD
    end_on: str  # YYYY-MM-DD, >= start_on
    price_cents: int  # > 0, snapshot of the plan price
    status: str  # one of SUBSCRIPTION_STATUSES
    frozen_days_total: int  # 0..730

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(
            self, "member_id", validate_id(self.member_id, "member_id")
        )
        object.__setattr__(
            self, "plan_id", validate_id(self.plan_id, "plan_id")
        )
        object.__setattr__(
            self, "start_on", validate_date(self.start_on, "start_on")
        )
        object.__setattr__(
            self, "end_on", validate_date(self.end_on, "end_on")
        )
        if self.end_on < self.start_on:
            raise ValidationError(
                f"end_on must not be before start_on "
                f"({self.start_on}..{self.end_on})"
            )
        object.__setattr__(
            self,
            "price_cents",
            validate_cents(self.price_cents, "price_cents", allow_zero=False),
        )
        object.__setattr__(
            self,
            "status",
            validate_choice(self.status, "status", SUBSCRIPTION_STATUSES),
        )
        object.__setattr__(
            self,
            "frozen_days_total",
            validate_int_range(
                self.frozen_days_total,
                "frozen_days_total",
                0,
                MAX_FROZEN_DAYS_TOTAL,
            ),
        )


@dataclass(frozen=True)
class ClassSession:
    """One scheduled class led by a trainer.  Room may be empty."""

    id: int
    trainer_id: int
    title: str
    session_on: str  # YYYY-MM-DD
    start_time: str  # HH:MM 24-hour
    duration_min: int  # 5..480
    capacity: int  # 1..500
    room: str  # may be empty

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(
            self, "trainer_id", validate_id(self.trainer_id, "trainer_id")
        )
        object.__setattr__(
            self, "title", validate_text(self.title, "title")
        )
        object.__setattr__(
            self,
            "session_on",
            validate_date(self.session_on, "session_on"),
        )
        object.__setattr__(
            self,
            "start_time",
            validate_time(self.start_time, "start_time"),
        )
        object.__setattr__(
            self,
            "duration_min",
            validate_int_range(
                self.duration_min,
                "duration_min",
                MIN_SESSION_DURATION_MIN,
                MAX_SESSION_DURATION_MIN,
            ),
        )
        object.__setattr__(
            self,
            "capacity",
            validate_int_range(self.capacity, "capacity", 1, MAX_CAPACITY),
        )
        object.__setattr__(
            self,
            "room",
            validate_text(self.room, "room", required=False),
        )


@dataclass(frozen=True)
class Booking:
    """A member's booking (or waitlist place) for one class session."""

    id: int
    session_id: int
    member_id: int
    status: str  # one of BOOKING_STATUSES
    booked_on: str  # YYYY-MM-DD

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(
            self, "session_id", validate_id(self.session_id, "session_id")
        )
        object.__setattr__(
            self, "member_id", validate_id(self.member_id, "member_id")
        )
        object.__setattr__(
            self,
            "status",
            validate_choice(self.status, "status", BOOKING_STATUSES),
        )
        object.__setattr__(
            self, "booked_on", validate_date(self.booked_on, "booked_on")
        )


@dataclass(frozen=True)
class CheckIn:
    """One member check-in on one day (unique per member per day)."""

    id: int
    member_id: int
    checked_on: str  # YYYY-MM-DD
    method: str  # one of CHECKIN_METHODS

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(
            self, "member_id", validate_id(self.member_id, "member_id")
        )
        object.__setattr__(
            self,
            "checked_on",
            validate_date(self.checked_on, "checked_on"),
        )
        object.__setattr__(
            self,
            "method",
            validate_choice(self.method, "method", CHECKIN_METHODS),
        )


@dataclass(frozen=True)
class Payment:
    """A payment recorded against a subscription."""

    id: int
    subscription_id: int
    amount_cents: int  # > 0
    paid_on: str  # YYYY-MM-DD
    method: str  # one of PAYMENT_METHODS
    reference: str  # may be empty, max 200

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate and normalize all fields; raise ValidationError."""
        object.__setattr__(self, "id", _validate_own_id(self.id))
        object.__setattr__(
            self,
            "subscription_id",
            validate_id(self.subscription_id, "subscription_id"),
        )
        object.__setattr__(
            self,
            "amount_cents",
            validate_cents(
                self.amount_cents, "amount_cents", allow_zero=False
            ),
        )
        object.__setattr__(
            self, "paid_on", validate_date(self.paid_on, "paid_on")
        )
        object.__setattr__(
            self,
            "method",
            validate_choice(self.method, "method", PAYMENT_METHODS),
        )
        object.__setattr__(
            self,
            "reference",
            validate_text(self.reference, "reference", required=False),
        )
