"""Domain model and validation helpers for FleetDesk Pro.

Conventions used across the whole product:

- Money is integer cents, ``0..100_000_000`` (expense/record amounts
  ``1..100_000_000``); floats are never money.
- Odometer readings are integer kilometres, ``0..10_000_000``. Fuel
  volume is integer millilitres, ``1..1_000_000``. Vehicle year is
  ``1950..2100``.
- Dates are ISO ``YYYY-MM-DD`` strings naming real calendar dates with
  year 2000..2100. An empty string marks an unset optional date.
- IDs are positive integers assigned by SQLite; ``None`` marks an
  object that has not been stored yet.
- Licence plates are stored upper-case and stripped, so uniqueness is
  case-insensitive by construction.

Every public function validates types strictly: ``bool`` is not an
``int`` and strings are never coerced to numbers. Every dataclass is
frozen and validates itself in ``__post_init__`` (raising
:class:`~fleetdesk.errors.ValidationError`), normalizing text fields
so invalid or unnormalized objects cannot exist anywhere in the system.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as _date
from datetime import timedelta

from .errors import ValidationError

__all__ = [
    "Vehicle",
    "Driver",
    "Assignment",
    "MaintenancePlan",
    "MaintenanceRecord",
    "FuelLog",
    "Expense",
    "FUEL_TYPES",
    "VEHICLE_STATUSES",
    "EXPENSE_CATEGORIES",
    "MAX_CENTS",
    "MAX_ODOMETER_KM",
    "MAX_VOLUME_ML",
    "MAX_ID",
    "validate_date",
    "add_days",
    "days_between",
    "normalize_plate",
    "format_cents",
    "format_litres",
]

FUEL_TYPES = ("petrol", "diesel", "electric", "hybrid", "lpg", "other")
VEHICLE_STATUSES = ("active", "maintenance", "retired")
EXPENSE_CATEGORIES = (
    "insurance",
    "tax",
    "toll",
    "parking",
    "repair",
    "tyres",
    "cleaning",
    "fine",
    "other",
)

MAX_CENTS = 100_000_000
MAX_ODOMETER_KM = 10_000_000
MAX_VOLUME_ML = 1_000_000
MIN_YEAR = 1950
MAX_YEAR = 2100
MIN_DATE_YEAR = 2000
MAX_DATE_YEAR = 2100
MAX_NAME_LEN = 120
MAX_NOTES_LEN = 500
MAX_EMAIL_LEN = 254
MAX_PHONE_LEN = 32
MAX_KIND_LEN = 60
MAX_VENDOR_LEN = 120
MAX_LICENCE_NUMBER_LEN = 32
MAX_LICENCE_CATEGORY_LEN = 10
MAX_CREATED_AT_LEN = 64
MAX_INTERVAL_KM = 1_000_000
MAX_INTERVAL_DAYS = 3650
#: Largest id SQLite can bind (signed 64-bit); bigger ids are invalid input.
MAX_ID = 2**63 - 1

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PLATE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")
_LICENCE_NUMBER_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
)
_PHONE_CHARS = frozenset("0123456789+()- ")


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------

def safe_repr(value: object) -> str:
    """Bounded ``repr`` for error messages.

    A huge int (thousands of digits) makes ``repr`` itself raise
    ``ValueError`` under Python's int-string conversion limit, which
    would turn a validation error into a raw traceback.  Such values
    are described by size instead, and every other repr is truncated.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        if value.bit_length() > 200:
            return f"<integer with {value.bit_length()} bits>"
        return repr(value)
    try:
        text = repr(value)
    except ValueError:
        return f"<{type(value).__name__} value>"
    if len(text) > 80:
        text = text[:80] + "...(truncated)"
    return text


def _require_int(value: object, field: str) -> int:
    """Return ``value`` if it is a true int (``bool`` is rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be an integer, got {safe_repr(value)}"
        )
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
            f"got {safe_repr(value)}"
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
    stripped away. Notes may contain ``\\n`` and ``\\t`` (report
    builders and the CLI escape them); names may not contain any
    control character.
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


def _validate_text(
    value: object,
    field: str,
    *,
    max_len: int,
    required: bool = True,
) -> str:
    """Validate a single-line text field; return it stripped."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
    _reject_control_chars(value, field)
    cleaned = value.strip()
    if required and not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > max_len:
        raise ValidationError(
            f"{field} must be at most {max_len} characters, got {len(cleaned)}"
        )
    return cleaned


def _validate_name(value: object, field: str = "name") -> str:
    """Validate a human-readable name (1..120 chars); return it stripped."""
    return _validate_text(value, field, max_len=MAX_NAME_LEN)


def _validate_notes(value: object, field: str = "notes") -> str:
    """Validate a notes field (at most 500 chars); return it stripped."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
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
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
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
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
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
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
    _reject_control_chars(value, field)
    if len(value) > MAX_CREATED_AT_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_CREATED_AT_LEN} characters"
        )
    return value


def _validate_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be a boolean, got {safe_repr(value)}")
    return value


def _validate_choice(value: object, field: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValidationError(
            f"{field} must be one of {', '.join(choices)}, got {safe_repr(value)}"
        )
    return value


def _validate_int_range(
    value: object, field: str, minimum: int, maximum: int, unit: str = ""
) -> int:
    _require_int(value, field)
    if value < minimum or value > maximum:  # type: ignore[operator]
        suffix = f" {unit}" if unit else ""
        raise ValidationError(
            f"{field} must be between {minimum} and {maximum}{suffix}, "
            f"got {safe_repr(value)}"
        )
    return value  # type: ignore[return-value]


def _validate_cents(value: object, field: str, *, minimum: int = 0) -> int:
    return _validate_int_range(value, field, minimum, MAX_CENTS, "cents")


def _validate_odometer(value: object, field: str) -> int:
    return _validate_int_range(value, field, 0, MAX_ODOMETER_KM, "km")


def _validate_optional_date(value: object, field: str) -> str:
    """Validate an optional date field: ``""`` or a real ISO date."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {safe_repr(value)}")
    if value == "":
        return ""
    try:
        return validate_date(value)
    except ValidationError:
        raise ValidationError(
            f"{field} must be empty or an ISO date YYYY-MM-DD, got {safe_repr(value)}"
        ) from None


# --------------------------------------------------------------------------
# Public helpers
# --------------------------------------------------------------------------

def validate_date(value: object) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date; return it unchanged.

    The date must be a real calendar date (2026-02-30 is rejected)
    with year 2000..2100. No stripping or coercion is performed.
    """
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValidationError(
            f"date must be an ISO date string YYYY-MM-DD, got {safe_repr(value)}"
        )
    year, month, day = (int(part) for part in value.split("-"))
    if not MIN_DATE_YEAR <= year <= MAX_DATE_YEAR:
        raise ValidationError(
            f"date year must be between {MIN_DATE_YEAR} and {MAX_DATE_YEAR}, "
            f"got {safe_repr(value)}"
        )
    try:
        _date(year, month, day)
    except ValueError:
        raise ValidationError(f"date is not a real calendar date: {safe_repr(value)}") from None
    return value


def _parse_date(value: object) -> _date:
    text = validate_date(value)
    year, month, day = (int(part) for part in text.split("-"))
    return _date(year, month, day)


def add_days(date: object, n: object) -> str:
    """Return the ISO date ``n`` days after ``date`` (``n`` may be negative).

    The result must stay within the supported year range 2000..2100.
    """
    start = _parse_date(date)
    _require_int(n, "n")
    if abs(n) > 100_000:  # type: ignore[arg-type]
        raise ValidationError(f"n must be between -100000 and 100000, got {safe_repr(n)}")
    result = start + timedelta(days=n)  # type: ignore[arg-type]
    if not MIN_DATE_YEAR <= result.year <= MAX_DATE_YEAR:
        raise ValidationError(
            f"resulting date year must be between {MIN_DATE_YEAR} and "
            f"{MAX_DATE_YEAR}, got {result.isoformat()}"
        )
    return result.isoformat()


def days_between(a: object, b: object) -> int:
    """Return ``b - a`` in days (negative when ``b`` is before ``a``)."""
    return (_parse_date(b) - _parse_date(a)).days


def normalize_plate(value: object) -> str:
    """Validate a licence plate; return it stripped and upper-case.

    Plates are 2..20 characters of ASCII letters, digits, and ``-``
    (after upper-casing), with at least one letter or digit. Storing
    only the normalized form makes uniqueness case-insensitive.
    """
    if not isinstance(value, str):
        raise ValidationError(f"plate must be a string, got {safe_repr(value)}")
    _reject_control_chars(value, "plate")
    cleaned = value.strip().upper()
    if not 2 <= len(cleaned) <= 20:
        raise ValidationError(
            f"plate must be between 2 and 20 characters, got {safe_repr(value)}"
        )
    if any(ch not in _PLATE_CHARS for ch in cleaned):
        raise ValidationError(
            "plate may contain only letters, digits, and '-'"
        )
    if not any(ch.isalnum() for ch in cleaned):
        raise ValidationError("plate must contain at least one letter or digit")
    return cleaned


def format_cents(cents: object) -> str:
    """Format integer cents as a plain decimal string, no symbol.

    ``1234 -> "12.34"``, ``5 -> "0.05"``, ``0 -> "0.00"``. Totals may
    exceed the per-record cap, so any plausible non-negative total is
    accepted; absurd magnitudes (which could not be a real total and
    would trip Python's int-string digit limit) are rejected.
    """
    _require_int(cents, "cents")
    if cents < 0:  # type: ignore[operator]
        raise ValidationError(f"cents must not be negative, got {safe_repr(cents)}")
    if cents.bit_length() > 256:  # type: ignore[union-attr]
        raise ValidationError(
            f"cents is too large to format, got {safe_repr(cents)}"
        )
    whole, fraction = divmod(cents, 100)  # type: ignore[arg-type]
    return f"{whole}.{fraction:02d}"


def format_litres(ml: object) -> str:
    """Format integer millilitres as litres with up to 3 decimals.

    Trailing zeros are trimmed but at least one decimal remains:
    ``1500 -> "1.5"``, ``1234 -> "1.234"``, ``1000 -> "1.0"``.
    Totals may exceed the per-fill cap, so any plausible non-negative
    total is accepted; absurd magnitudes are rejected (see
    :func:`format_cents`).
    """
    _require_int(ml, "ml")
    if ml < 0:  # type: ignore[operator]
        raise ValidationError(f"ml must not be negative, got {safe_repr(ml)}")
    if ml.bit_length() > 256:  # type: ignore[union-attr]
        raise ValidationError(f"ml is too large to format, got {safe_repr(ml)}")
    whole, fraction = divmod(ml, 1000)  # type: ignore[arg-type]
    decimals = f"{fraction:03d}".rstrip("0") or "0"
    return f"{whole}.{decimals}"


# --------------------------------------------------------------------------
# Domain objects
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Vehicle:
    """A fleet vehicle."""

    id: int | None
    plate: str
    make: str
    model: str
    year: int
    fuel_type: str = "petrol"
    status: str = "active"
    odometer_km: int = 0
    purchase_date: str = ""
    purchase_cents: int = 0
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "plate", normalize_plate(self.plate))
        object.__setattr__(self, "make", _validate_name(self.make, "make"))
        object.__setattr__(self, "model", _validate_name(self.model, "model"))
        object.__setattr__(
            self, "year", _validate_int_range(self.year, "year", MIN_YEAR, MAX_YEAR)
        )
        object.__setattr__(
            self, "fuel_type", _validate_choice(self.fuel_type, "fuel_type", FUEL_TYPES)
        )
        object.__setattr__(
            self, "status", _validate_choice(self.status, "status", VEHICLE_STATUSES)
        )
        object.__setattr__(
            self, "odometer_km", _validate_odometer(self.odometer_km, "odometer_km")
        )
        object.__setattr__(
            self,
            "purchase_date",
            _validate_optional_date(self.purchase_date, "purchase_date"),
        )
        object.__setattr__(
            self, "purchase_cents", _validate_cents(self.purchase_cents, "purchase_cents")
        )
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class Driver:
    """A driver, with licence-expiry tracking."""

    id: int | None
    name: str
    licence_number: str = ""
    licence_category: str = ""
    licence_expiry: str = ""
    email: str = ""
    phone: str = ""
    active: bool = True
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "name", _validate_name(self.name))
        licence_number = _validate_text(
            self.licence_number,
            "licence_number",
            max_len=MAX_LICENCE_NUMBER_LEN,
            required=False,
        )
        if any(ch not in _LICENCE_NUMBER_CHARS for ch in licence_number):
            raise ValidationError(
                "licence_number may contain only letters, digits, and '-'"
            )
        object.__setattr__(self, "licence_number", licence_number)
        object.__setattr__(
            self,
            "licence_category",
            _validate_text(
                self.licence_category,
                "licence_category",
                max_len=MAX_LICENCE_CATEGORY_LEN,
                required=False,
            ),
        )
        object.__setattr__(
            self,
            "licence_expiry",
            _validate_optional_date(self.licence_expiry, "licence_expiry"),
        )
        object.__setattr__(self, "email", _validate_email(self.email))
        object.__setattr__(self, "phone", _validate_phone(self.phone))
        object.__setattr__(self, "active", _validate_bool(self.active, "active"))
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class Assignment:
    """A vehicle/driver assignment; empty ``end_date`` means open-ended."""

    id: int | None
    vehicle_id: int
    driver_id: int
    start_date: str
    end_date: str = ""
    odometer_start_km: int = 0
    odometer_end_km: int | None = None
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "vehicle_id", _validate_id(self.vehicle_id, "vehicle_id", allow_none=False)
        )
        object.__setattr__(
            self, "driver_id", _validate_id(self.driver_id, "driver_id", allow_none=False)
        )
        object.__setattr__(self, "start_date", validate_date(self.start_date))
        object.__setattr__(
            self, "end_date", _validate_optional_date(self.end_date, "end_date")
        )
        if self.end_date and self.end_date < self.start_date:
            raise ValidationError(
                f"end_date ({self.end_date}) must not be before "
                f"start_date ({self.start_date})"
            )
        object.__setattr__(
            self,
            "odometer_start_km",
            _validate_odometer(self.odometer_start_km, "odometer_start_km"),
        )
        if self.odometer_end_km is not None:
            object.__setattr__(
                self,
                "odometer_end_km",
                _validate_odometer(self.odometer_end_km, "odometer_end_km"),
            )
            if self.odometer_end_km < self.odometer_start_km:
                raise ValidationError(
                    f"odometer_end_km ({self.odometer_end_km}) must not be "
                    f"below odometer_start_km ({self.odometer_start_km})"
                )
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class MaintenancePlan:
    """A recurring maintenance plan, distance- and/or time-based."""

    id: int | None
    vehicle_id: int
    kind: str
    interval_km: int | None = None
    interval_days: int | None = None
    last_done_date: str = ""
    last_done_km: int | None = None
    active: bool = True
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "vehicle_id", _validate_id(self.vehicle_id, "vehicle_id", allow_none=False)
        )
        object.__setattr__(
            self, "kind", _validate_text(self.kind, "kind", max_len=MAX_KIND_LEN)
        )
        if self.interval_km is None and self.interval_days is None:
            raise ValidationError(
                "at least one of interval_km and interval_days must be set"
            )
        if self.interval_km is not None:
            object.__setattr__(
                self,
                "interval_km",
                _validate_int_range(
                    self.interval_km, "interval_km", 1, MAX_INTERVAL_KM, "km"
                ),
            )
        if self.interval_days is not None:
            object.__setattr__(
                self,
                "interval_days",
                _validate_int_range(
                    self.interval_days, "interval_days", 1, MAX_INTERVAL_DAYS, "days"
                ),
            )
        object.__setattr__(
            self,
            "last_done_date",
            _validate_optional_date(self.last_done_date, "last_done_date"),
        )
        if self.last_done_km is not None:
            object.__setattr__(
                self,
                "last_done_km",
                _validate_odometer(self.last_done_km, "last_done_km"),
            )
        object.__setattr__(self, "active", _validate_bool(self.active, "active"))
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class MaintenanceRecord:
    """One performed maintenance job; ``plan_id`` may be ``None``."""

    id: int | None
    vehicle_id: int
    plan_id: int | None
    date: str
    odometer_km: int
    kind: str
    cost_cents: int
    vendor: str = ""
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "vehicle_id", _validate_id(self.vehicle_id, "vehicle_id", allow_none=False)
        )
        object.__setattr__(self, "plan_id", _validate_id(self.plan_id, "plan_id"))
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self, "odometer_km", _validate_odometer(self.odometer_km, "odometer_km")
        )
        object.__setattr__(
            self, "kind", _validate_text(self.kind, "kind", max_len=MAX_KIND_LEN)
        )
        object.__setattr__(
            self, "cost_cents", _validate_cents(self.cost_cents, "cost_cents")
        )
        object.__setattr__(
            self,
            "vendor",
            _validate_text(self.vendor, "vendor", max_len=MAX_VENDOR_LEN, required=False),
        )
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class FuelLog:
    """One fuel fill; ``driver_id`` may be ``None``."""

    id: int | None
    vehicle_id: int
    driver_id: int | None
    date: str
    odometer_km: int
    volume_ml: int
    cost_cents: int
    full_tank: bool = False
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "vehicle_id", _validate_id(self.vehicle_id, "vehicle_id", allow_none=False)
        )
        object.__setattr__(self, "driver_id", _validate_id(self.driver_id, "driver_id"))
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self, "odometer_km", _validate_odometer(self.odometer_km, "odometer_km")
        )
        object.__setattr__(
            self,
            "volume_ml",
            _validate_int_range(self.volume_ml, "volume_ml", 1, MAX_VOLUME_ML, "ml"),
        )
        object.__setattr__(
            self,
            "cost_cents",
            _validate_cents(self.cost_cents, "cost_cents", minimum=1),
        )
        object.__setattr__(
            self, "full_tank", _validate_bool(self.full_tank, "full_tank")
        )
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))


@dataclass(frozen=True)
class Expense:
    """A generic vehicle expense (insurance, tolls, tyres, ...)."""

    id: int | None
    vehicle_id: int
    date: str
    category: str
    amount_cents: int
    vendor: str = ""
    notes: str = ""
    created_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "vehicle_id", _validate_id(self.vehicle_id, "vehicle_id", allow_none=False)
        )
        object.__setattr__(self, "date", validate_date(self.date))
        object.__setattr__(
            self,
            "category",
            _validate_choice(self.category, "category", EXPENSE_CATEGORIES),
        )
        object.__setattr__(
            self,
            "amount_cents",
            _validate_cents(self.amount_cents, "amount_cents", minimum=1),
        )
        object.__setattr__(
            self,
            "vendor",
            _validate_text(self.vendor, "vendor", max_len=MAX_VENDOR_LEN, required=False),
        )
        object.__setattr__(self, "notes", _validate_notes(self.notes))
        object.__setattr__(self, "created_at", _validate_created_at(self.created_at))
