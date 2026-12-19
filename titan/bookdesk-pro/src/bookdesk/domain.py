"""Domain model and validation helpers for BookDesk Pro.

Conventions used across the whole product:

- Money is integer cents, ``0..100_000_000``; floats are never money.
- Times of day are minutes since midnight, ``0..1440`` (1440 is 24:00,
  usable only as an end time). Intervals are half-open ``[start, end)``.
- Dates are ISO ``YYYY-MM-DD`` strings naming real calendar dates with
  year 2000..2100. Weekdays follow Python: Monday=0 .. Sunday=6.
- IDs are positive integers assigned by SQLite; ``None`` marks an
  object that has not been stored yet.

Every public function validates types strictly: ``bool`` is not an
``int`` and strings are never coerced to numbers. Every dataclass is
frozen and validates itself in ``__post_init__`` (raising
:class:`~bookdesk.errors.ValidationError`), normalizing text fields
(names, email, phone, notes are stripped) so invalid or unnormalized
objects cannot exist anywhere in the system.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as _date

from .errors import ValidationError

__all__ = [
    "Customer",
    "Service",
    "Resource",
    "WorkingHours",
    "Block",
    "Booking",
    "WaitlistEntry",
    "LedgerEntry",
    "Slot",
    "RESOURCE_KINDS",
    "BOOKING_STATUSES",
    "WAITLIST_STATUSES",
    "LEDGER_KINDS",
    "MAX_CENTS",
    "MAX_ID",
    "MINUTES_PER_DAY",
    "validate_date",
    "validate_minutes",
    "format_minutes",
    "parse_time",
    "weekday_of",
    "overlaps",
]

RESOURCE_KINDS = ("staff", "room", "equipment")
BOOKING_STATUSES = ("confirmed", "completed", "cancelled", "no_show")
WAITLIST_STATUSES = ("waiting", "offered", "booked", "expired", "cancelled")
LEDGER_KINDS = (
    "deposit_paid",
    "deposit_refunded",
    "no_show_fee",
    "payment",
    "refund",
)

MAX_CENTS = 100_000_000
MAX_NAME_LEN = 120
MAX_NOTES_LEN = 500
MAX_EMAIL_LEN = 254
MAX_PHONE_LEN = 32
MAX_CREATED_AT_LEN = 64
MIN_DURATION_MINUTES = 5
MAX_DURATION_MINUTES = 480
MAX_BUFFER_MINUTES = 120
MINUTES_PER_DAY = 1_440
MIN_YEAR = 2000
MAX_YEAR = 2100
#: Largest id SQLite can bind (signed 64-bit); bigger ids are invalid input.
MAX_ID = 2**63 - 1

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^(\d{2}):(\d{2})$")
_PHONE_CHARS = frozenset("0123456789+()- ")


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------

def _require_int(value: object, field: str) -> int:
    """Return ``value`` if it is a true int (``bool`` is rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {value!r}")
    return value


def _validate_id(value: object, field: str = "id", *, allow_none: bool = True):
    """Validate a record id: a positive int, or ``None`` if allowed."""
    if value is None:
        if allow_none:
            return None
        raise ValidationError(f"{field} is required")
    _require_int(value, field)
    if value <= 0 or value > MAX_ID:  # type: ignore[operator]
        raise ValidationError(
            f"{field} must be a positive integer no larger than {MAX_ID}, "
            f"got {value}"
        )
    return value


#: Bidirectional/format characters that can visually reorder or hide
#: text (Trojan-Source style spoofing): bidi embeddings/overrides
#: U+202A..U+202E, bidi isolates U+2066..U+2069, LRM/RLM, and BOM.
_FORBIDDEN_FORMAT_CHARS = frozenset(
    [chr(code) for code in range(0x202A, 0x202F)]
    + [chr(code) for code in range(0x2066, 0x206A)]
    + ["\u200e", "\u200f", "\ufeff"]
)


def _reject_control_chars(value: str, field: str, *, allow_newline: bool = False) -> None:
    """Reject control and text-spoofing format characters in stored text.

    C0 controls, DEL, and C1 controls (U+0080..U+009F) enable
    terminal/log injection when text is printed; bidi/format
    characters (see ``_FORBIDDEN_FORMAT_CHARS``) can visually reorder
    or hide text.  All are rejected on the raw value, before
    stripping, so a trailing control character cannot be silently
    stripped away. Notes/reasons may contain ``\\n`` and ``\\t``
    (report builders and the CLI escape them); names may not contain
    any control character.
    """
    for ch in value:
        code = ord(ch)
        if allow_newline and ch in ("\n", "\t"):
            continue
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


def _validate_name(value: object, field: str = "name") -> str:
    """Validate a human-readable name; return it stripped (case kept)."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    _reject_control_chars(value, field)
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > MAX_NAME_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_NAME_LEN} characters, "
            f"got {len(cleaned)}"
        )
    return cleaned


def _validate_notes(value: object, field: str = "notes") -> str:
    """Validate a notes/reason/note field; return it stripped."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    _reject_control_chars(value, field, allow_newline=True)
    cleaned = value.strip()
    if len(cleaned) > MAX_NOTES_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_NOTES_LEN} characters, "
            f"got {len(cleaned)}"
        )
    return cleaned


def _validate_email(value: object, field: str = "email") -> str:
    """Validate an optional email address; return it stripped.

    Deliberately a light structural check (exactly one ``@`` with
    non-empty sides, no whitespace or control characters), not full
    RFC 5322 parsing: the address is stored for display/contact only.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    _reject_control_chars(value, field)
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_EMAIL_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_EMAIL_LEN} characters, "
            f"got {len(cleaned)}"
        )
    if any(ch.isspace() for ch in cleaned):
        raise ValidationError(f"{field} must not contain whitespace")
    if cleaned.count("@") != 1:
        raise ValidationError(f"{field} must contain exactly one '@'")
    local, _, domain = cleaned.partition("@")
    if not local or not domain:
        raise ValidationError(f"{field} must have text on both sides of '@'")
    return cleaned


def _validate_phone(value: object, field: str = "phone") -> str:
    """Validate an optional phone number; return it stripped."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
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
            f"{field} may contain only digits and the characters +()- and space"
        )
    if not any(ch.isdigit() for ch in cleaned):
        raise ValidationError(f"{field} must contain at least one digit")
    return cleaned


def _validate_created_at(value: object, field: str = "created_at") -> str:
    """Validate a creation timestamp string (set by the store)."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    _reject_control_chars(value, field)
    if len(value) > MAX_CREATED_AT_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_CREATED_AT_LEN} characters"
        )
    return value


def _validate_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean, got {value!r}")
    return value


def _validate_choice(value: object, field: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, got {value!r}"
        )
    return value


def _validate_cents(value: object, field: str, *, minimum: int = 0) -> int:
    _require_int(value, field)
    if value < minimum or value > MAX_CENTS:  # type: ignore[operator]
        raise ValidationError(
            f"{field} must be between {minimum} and {MAX_CENTS} cents, "
            f"got {value}"
        )
    return value  # type: ignore[return-value]


def _validate_range(
    start: int, end: int, start_field: str, end_field: str
) -> None:
    if start >= end:
        raise ValidationError(
            f"{start_field} ({start}) must be before {end_field} ({end})"
        )


# --------------------------------------------------------------------------
# Public date/time helpers
# --------------------------------------------------------------------------

def validate_date(value: object) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date; return it unchanged.

    The date must be a real calendar date (2026-02-30 is rejected)
    with year 2000..2100. No stripping or coercion is performed.
    """
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValidationError(
            f"date must be an ISO date string YYYY-MM-DD, got {value!r}"
        )
    year, month, day = (int(part) for part in value.split("-"))
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValidationError(
            f"date year must be between {MIN_YEAR} and {MAX_YEAR}, got {value!r}"
        )
    try:
        _date(year, month, day)
    except ValueError:
        raise ValidationError(f"date is not a real calendar date: {value!r}") from None
    return value


def validate_minutes(value: object, field: str = "minutes") -> int:
    """Validate minutes since midnight, ``0..1440``; return the int."""
    if not isinstance(field, str) or not field:
        field = "minutes"
    _require_int(value, field)
    if value < 0 or value > MINUTES_PER_DAY:  # type: ignore[operator]
        raise ValidationError(
            f"{field} must be between 0 and {MINUTES_PER_DAY}, got {value}"
        )
    return value  # type: ignore[return-value]


def format_minutes(minutes: object) -> str:
    """Format minutes since midnight as ``HH:MM`` (1440 -> ``24:00``)."""
    value = validate_minutes(minutes, "minutes")
    return f"{value // 60:02d}:{value % 60:02d}"


def parse_time(value: object) -> int:
    """Parse a strict ``HH:MM`` time into minutes since midnight.

    Exactly two digits, a colon, two digits; ``00:00``..``24:00``.
    ``24:00`` (1440) is accepted here as a value; callers that need a
    start time must additionally reject 1440 via their range check
    (a start must be before its end, and ends cap at 1440).
    """
    if not isinstance(value, str):
        raise ValidationError(f"time must be a string HH:MM, got {value!r}")
    match = _TIME_RE.match(value)
    if not match:
        raise ValidationError(f"time must be in strict HH:MM format, got {value!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute > 59 or hour > 24 or (hour == 24 and minute != 0):
        raise ValidationError(
            f"time must be between 00:00 and 24:00, got {value!r}"
        )
    return hour * 60 + minute


def weekday_of(value: object) -> int:
    """Return the weekday of an ISO date string, Monday=0 .. Sunday=6."""
    text = validate_date(value)
    year, month, day = (int(part) for part in text.split("-"))
    return _date(year, month, day).weekday()


def overlaps(a_start: object, a_end: object, b_start: object, b_end: object) -> bool:
    """Return True when half-open intervals ``[a_start, a_end)`` and
    ``[b_start, b_end)`` share at least one minute.

    Touching intervals (one ends exactly when the other starts) do not
    overlap, and an empty interval overlaps nothing.
    """
    a_lo = validate_minutes(a_start, "a_start")
    a_hi = validate_minutes(a_end, "a_end")
    b_lo = validate_minutes(b_start, "b_start")
    b_hi = validate_minutes(b_end, "b_end")
    if a_lo > a_hi:
        raise ValidationError(f"a_start ({a_lo}) must not exceed a_end ({a_hi})")
    if b_lo > b_hi:
        raise ValidationError(f"b_start ({b_lo}) must not exceed b_end ({b_hi})")
    if a_lo == a_hi or b_lo == b_hi:
        return False
    return a_lo < b_hi and b_lo < a_hi


# --------------------------------------------------------------------------
# Domain objects
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Customer:
    """A person who books appointments."""

    id: int | None
    name: str
    email: str = ""
    phone: str = ""
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "name", _validate_name(self.name))
        object.__setattr__(self, "email", _validate_email(self.email))
        object.__setattr__(self, "phone", _validate_phone(self.phone))
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class Service:
    """A bookable service with a duration, price, buffer, and deposit."""

    id: int | None
    name: str
    duration_minutes: int
    price_cents: int
    buffer_minutes: int = 0
    deposit_cents: int = 0
    active: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "name", _validate_name(self.name))
        _require_int(self.duration_minutes, "duration_minutes")
        if not MIN_DURATION_MINUTES <= self.duration_minutes <= MAX_DURATION_MINUTES:
            raise ValidationError(
                f"duration_minutes must be between {MIN_DURATION_MINUTES} and "
                f"{MAX_DURATION_MINUTES}, got {self.duration_minutes}"
            )
        object.__setattr__(
            self, "price_cents", _validate_cents(self.price_cents, "price_cents")
        )
        _require_int(self.buffer_minutes, "buffer_minutes")
        if not 0 <= self.buffer_minutes <= MAX_BUFFER_MINUTES:
            raise ValidationError(
                f"buffer_minutes must be between 0 and {MAX_BUFFER_MINUTES}, "
                f"got {self.buffer_minutes}"
            )
        object.__setattr__(
            self,
            "deposit_cents",
            _validate_cents(self.deposit_cents, "deposit_cents"),
        )
        if self.deposit_cents > self.price_cents:
            raise ValidationError(
                f"deposit_cents ({self.deposit_cents}) must not exceed "
                f"price_cents ({self.price_cents})"
            )
        object.__setattr__(self, "active", _validate_bool(self.active, "active"))


@dataclass(frozen=True)
class Resource:
    """Something bookable: a staff member, a room, or equipment."""

    id: int | None
    name: str
    kind: str = "staff"
    active: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "name", _validate_name(self.name))
        object.__setattr__(
            self, "kind", _validate_choice(self.kind, "kind", RESOURCE_KINDS)
        )
        object.__setattr__(self, "active", _validate_bool(self.active, "active"))


@dataclass(frozen=True)
class WorkingHours:
    """Weekly working hours for one resource on one weekday."""

    id: int | None
    resource_id: int
    weekday: int
    start_minute: int
    end_minute: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self,
            "resource_id",
            _validate_id(self.resource_id, "resource_id", allow_none=False),
        )
        _require_int(self.weekday, "weekday")
        if not 0 <= self.weekday <= 6:
            raise ValidationError(
                f"weekday must be between 0 (Monday) and 6 (Sunday), "
                f"got {self.weekday}"
            )
        object.__setattr__(
            self, "start_minute", validate_minutes(self.start_minute, "start_minute")
        )
        object.__setattr__(
            self, "end_minute", validate_minutes(self.end_minute, "end_minute")
        )
        _validate_range(self.start_minute, self.end_minute, "start_minute", "end_minute")


@dataclass(frozen=True)
class Block:
    """A date-specific unavailability (break, time off, maintenance)."""

    id: int | None
    resource_id: int
    date: str
    start_minute: int
    end_minute: int
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self,
            "resource_id",
            _validate_id(self.resource_id, "resource_id", allow_none=False),
        )
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self, "start_minute", validate_minutes(self.start_minute, "start_minute")
        )
        object.__setattr__(
            self, "end_minute", validate_minutes(self.end_minute, "end_minute")
        )
        _validate_range(self.start_minute, self.end_minute, "start_minute", "end_minute")
        object.__setattr__(self, "reason", _validate_notes(self.reason, "reason"))


@dataclass(frozen=True)
class Booking:
    """One appointment. Price and deposit are snapshots from the service
    at booking time, so later service edits never rewrite history."""

    id: int | None
    customer_id: int
    service_id: int
    resource_id: int
    date: str
    start_minute: int
    end_minute: int
    status: str = "confirmed"
    price_cents: int = 0
    deposit_cents: int = 0
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        for field in ("customer_id", "service_id", "resource_id"):
            object.__setattr__(
                self, field, _validate_id(getattr(self, field), field, allow_none=False)
            )
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self, "start_minute", validate_minutes(self.start_minute, "start_minute")
        )
        object.__setattr__(
            self, "end_minute", validate_minutes(self.end_minute, "end_minute")
        )
        _validate_range(self.start_minute, self.end_minute, "start_minute", "end_minute")
        object.__setattr__(
            self, "status", _validate_choice(self.status, "status", BOOKING_STATUSES)
        )
        object.__setattr__(
            self, "price_cents", _validate_cents(self.price_cents, "price_cents")
        )
        object.__setattr__(
            self,
            "deposit_cents",
            _validate_cents(self.deposit_cents, "deposit_cents"),
        )
        if self.deposit_cents > self.price_cents:
            raise ValidationError(
                f"deposit_cents ({self.deposit_cents}) must not exceed "
                f"price_cents ({self.price_cents})"
            )
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))

    def occupied_end(self, buffer_minutes: int) -> int:
        """End of the time this booking blocks, including the cleanup
        buffer after it, capped at midnight (1440)."""
        _require_int(buffer_minutes, "buffer_minutes")
        if not 0 <= buffer_minutes <= MAX_BUFFER_MINUTES:
            raise ValidationError(
                f"buffer_minutes must be between 0 and {MAX_BUFFER_MINUTES}, "
                f"got {buffer_minutes}"
            )
        return min(self.end_minute + buffer_minutes, MINUTES_PER_DAY)


@dataclass(frozen=True)
class WaitlistEntry:
    """A customer waiting for a slot. ``resource_id=None`` means any
    resource that can provide the service."""

    id: int | None
    customer_id: int
    service_id: int
    resource_id: int | None
    date: str
    earliest_minute: int
    latest_minute: int
    status: str = "waiting"
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self,
            "customer_id",
            _validate_id(self.customer_id, "customer_id", allow_none=False),
        )
        object.__setattr__(
            self,
            "service_id",
            _validate_id(self.service_id, "service_id", allow_none=False),
        )
        object.__setattr__(
            self, "resource_id", _validate_id(self.resource_id, "resource_id")
        )
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self,
            "earliest_minute",
            validate_minutes(self.earliest_minute, "earliest_minute"),
        )
        object.__setattr__(
            self,
            "latest_minute",
            validate_minutes(self.latest_minute, "latest_minute"),
        )
        _validate_range(
            self.earliest_minute, self.latest_minute, "earliest_minute", "latest_minute"
        )
        object.__setattr__(
            self, "status", _validate_choice(self.status, "status", WAITLIST_STATUSES)
        )
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class LedgerEntry:
    """One money movement for a customer, in integer cents.
    ``booking_id=None`` for movements not tied to a booking."""

    id: int | None
    customer_id: int
    booking_id: int | None
    kind: str
    amount_cents: int
    note: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self,
            "customer_id",
            _validate_id(self.customer_id, "customer_id", allow_none=False),
        )
        object.__setattr__(
            self, "booking_id", _validate_id(self.booking_id, "booking_id")
        )
        object.__setattr__(
            self, "kind", _validate_choice(self.kind, "kind", LEDGER_KINDS)
        )
        object.__setattr__(
            self,
            "amount_cents",
            _validate_cents(self.amount_cents, "amount_cents", minimum=1),
        )
        object.__setattr__(self, "note", _validate_notes(self.note, "note"))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class Slot:
    """A feasible booking start for one resource on one date."""

    resource_id: int
    date: str
    start_minute: int
    end_minute: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "resource_id",
            _validate_id(self.resource_id, "resource_id", allow_none=False),
        )
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self, "start_minute", validate_minutes(self.start_minute, "start_minute")
        )
        object.__setattr__(
            self, "end_minute", validate_minutes(self.end_minute, "end_minute")
        )
        _validate_range(self.start_minute, self.end_minute, "start_minute", "end_minute")
