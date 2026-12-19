"""Domain model and validation helpers for ShiftDesk Pro.

Conventions used across the whole product:
- Money is integer cents.
- Times of day are minutes since midnight, 0..1440 (1440 means 24:00).
- Dates are ISO ``YYYY-MM-DD`` strings.
- Weekdays follow Python: Monday=0 .. Sunday=6.
- Shifts never cross midnight: ``end_min`` must exceed ``start_min``.

Every dataclass validates itself on construction and raises
:class:`~shiftdesk.errors.ValidationError` on bad input, so invalid
objects cannot exist anywhere in the system.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from .errors import ValidationError

__all__ = [
    "Employee",
    "Availability",
    "TimeOff",
    "ShiftTemplate",
    "Shift",
    "Assignment",
    "SwapRequest",
    "TIME_OFF_STATUSES",
    "SHIFT_STATUSES",
    "ASSIGNMENT_STATUSES",
    "SWAP_STATUSES",
    "validate_name",
    "validate_weekday",
    "validate_status",
    "parse_date",
    "validate_time_range",
    "overlaps",
    "shift_minutes",
    "week_start_of",
    "fmt_minutes",
    "fmt_money",
    "MAX_ID",
    "validate_role",
]

TIME_OFF_STATUSES = ("pending", "approved", "rejected")
SHIFT_STATUSES = ("open", "published", "cancelled")
ASSIGNMENT_STATUSES = ("assigned", "confirmed", "declined")
SWAP_STATUSES = ("pending", "approved", "rejected", "cancelled")

MAX_NAME_LEN = 120
MAX_SKILL_LEN = 40
MAX_SKILLS = 20
MAX_REASON_LEN = 500
MAX_HOURLY_RATE_CENTS = 1_000_000
MAX_WEEKLY_MINUTES = 10_080  # minutes in a week
MAX_HEADCOUNT = 100
MINUTES_PER_DAY = 1_440
#: Largest id SQLite can bind (signed 64-bit); bigger ids are invalid input.
MAX_ID = 2**63 - 1

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------

def _require_int(value: object, field: str) -> int:
    """Return ``value`` if it is a true int (bool is rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer, got {value!r}")
    return value


def _validate_id(value: object, field: str = "id", *, allow_none: bool = True) -> int | None:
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
    return value  # type: ignore[return-value]


def _reject_control_chars(value: str, field: str) -> None:
    """Reject C0 control characters (incl. ESC, newline, tab) and DEL.

    Checked on the raw value, before stripping, so a trailing tab or
    newline cannot be silently stripped away: control characters in
    stored text enable terminal/log injection when names are printed.
    """
    for ch in value:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise ValidationError(
                f"{field} must not contain control characters"
            )


def validate_name(value: object, field: str = "name") -> str:
    """Validate a human-readable name; return it stripped (case kept)."""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    _reject_control_chars(value, field)
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > MAX_NAME_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_NAME_LEN} characters, got {len(cleaned)}"
        )
    return cleaned


def validate_role(value: object, field: str = "role") -> str:
    """Validate a role; return it stripped and case-folded.

    Roles are matching keys, not display names, so every entry point
    (CLI, web, CSV, API) normalizes them identically: ``" Cashier "``,
    ``"CASHIER"`` and ``"cashier"`` are the same role.
    """
    return validate_name(value, field).casefold()


def validate_weekday(value: object, field: str = "weekday") -> int:
    """Validate a weekday integer, Monday=0 .. Sunday=6."""
    _require_int(value, field)
    if not 0 <= value <= 6:  # type: ignore[operator]
        raise ValidationError(f"{field} must be between 0 and 6, got {value}")
    return value  # type: ignore[return-value]


def validate_status(value: object, allowed: tuple[str, ...], field: str = "status") -> str:
    """Validate that ``value`` is one of ``allowed``; return it unchanged."""
    if value not in allowed:
        raise ValidationError(
            f"{field} must be one of {', '.join(allowed)}, got {value!r}"
        )
    return value  # type: ignore[return-value]


def parse_date(value: object, field: str = "date") -> date:
    """Parse a strict ISO ``YYYY-MM-DD`` string into a ``datetime.date``.

    A ``date`` instance is returned unchanged for caller convenience.
    """
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise ValidationError(f"{field} must be an ISO date YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValidationError(f"{field} is not a real calendar date: {value!r}") from None


def validate_time_range(start_min: object, end_min: object) -> tuple[int, int]:
    """Validate a same-day time range in minutes since midnight.

    Both bounds must lie in 0..1440 and ``end_min`` must be strictly
    greater than ``start_min`` (overnight shifts are not supported).
    Returns the validated ``(start_min, end_min)`` pair.
    """
    _require_int(start_min, "start_min")
    _require_int(end_min, "end_min")
    if not 0 <= start_min <= MINUTES_PER_DAY:  # type: ignore[operator]
        raise ValidationError(f"start_min must be between 0 and 1440, got {start_min}")
    if not 0 <= end_min <= MINUTES_PER_DAY:  # type: ignore[operator]
        raise ValidationError(f"end_min must be between 0 and 1440, got {end_min}")
    if end_min <= start_min:  # type: ignore[operator]
        raise ValidationError(
            f"end_min ({end_min}) must be greater than start_min ({start_min}); "
            "overnight shifts are not supported"
        )
    return start_min, end_min  # type: ignore[return-value]


def _validate_skill(value: object, field: str = "skill") -> str:
    """Validate a skill; return it stripped and case-folded.

    Skills are matching keys (like roles), so case is normalized at the
    domain boundary for every entry point.  ``;`` is rejected because it
    is the CSV list separator and would break round-tripping.
    """
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string, got {value!r}")
    _reject_control_chars(value, field)
    if ";" in value:
        raise ValidationError(f"{field} must not contain ';'")
    cleaned = value.strip().casefold()
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > MAX_SKILL_LEN:
        raise ValidationError(
            f"{field} must be at most {MAX_SKILL_LEN} characters, got {len(cleaned)}"
        )
    return cleaned


def _validate_skills(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, (tuple, list)):
        raise ValidationError(f"skills must be a tuple or list of strings, got {value!r}")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        skill = _validate_skill(item)
        if skill not in seen:
            seen.add(skill)
            cleaned.append(skill)
    if len(cleaned) > MAX_SKILLS:
        raise ValidationError(f"at most {MAX_SKILLS} skills allowed, got {len(cleaned)}")
    return tuple(cleaned)


def _validate_required_skill(value: object) -> str | None:
    if value is None:
        return None
    return _validate_skill(value, "required_skill")


def _validate_headcount(value: object) -> int:
    _require_int(value, "headcount")
    if not 1 <= value <= MAX_HEADCOUNT:  # type: ignore[operator]
        raise ValidationError(f"headcount must be between 1 and {MAX_HEADCOUNT}, got {value}")
    return value  # type: ignore[return-value]


# --------------------------------------------------------------------------
# Time / money helpers
# --------------------------------------------------------------------------

def overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """True if half-open ranges [a_start, a_end) and [b_start, b_end) overlap.

    Ranges that merely touch (one ends exactly when the other starts)
    do not overlap, so back-to-back shifts are allowed.
    """
    return a_start < b_end and b_start < a_end


def shift_minutes(shift: "Shift") -> int:
    """Duration of a shift (or shift-like object) in minutes."""
    return shift.end_min - shift.start_min


def week_start_of(date_str: str | date) -> str:
    """Return the Monday of the week containing ``date_str`` as YYYY-MM-DD."""
    parsed = parse_date(date_str)
    monday = parsed - timedelta(days=parsed.weekday())
    return monday.isoformat()


def fmt_minutes(minutes: int) -> str:
    """Format minutes since midnight as ``HH:MM`` (1440 -> ``24:00``)."""
    _require_int(minutes, "minutes")
    if not 0 <= minutes <= MINUTES_PER_DAY:
        raise ValidationError(f"minutes must be between 0 and 1440, got {minutes}")
    hours, mins = divmod(minutes, 60)
    return f"{hours:02d}:{mins:02d}"


def fmt_money(cents: int) -> str:
    """Format integer cents as a dollar string, e.g. 123456 -> ``$1,234.56``."""
    _require_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    dollars, remainder = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{remainder:02d}"


# --------------------------------------------------------------------------
# Domain objects
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Employee:
    """A staff member who can be assigned to shifts."""

    id: int | None
    name: str
    role: str
    skills: tuple[str, ...] = ()
    hourly_rate_cents: int = 0
    max_weekly_minutes: int = 2_400
    active: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "name", validate_name(self.name, "name"))
        object.__setattr__(self, "role", validate_role(self.role))
        object.__setattr__(self, "skills", _validate_skills(self.skills))
        _require_int(self.hourly_rate_cents, "hourly_rate_cents")
        if not 0 <= self.hourly_rate_cents <= MAX_HOURLY_RATE_CENTS:
            raise ValidationError(
                f"hourly_rate_cents must be between 0 and {MAX_HOURLY_RATE_CENTS}, "
                f"got {self.hourly_rate_cents}"
            )
        _require_int(self.max_weekly_minutes, "max_weekly_minutes")
        if not 0 <= self.max_weekly_minutes <= MAX_WEEKLY_MINUTES:
            raise ValidationError(
                f"max_weekly_minutes must be between 0 and {MAX_WEEKLY_MINUTES}, "
                f"got {self.max_weekly_minutes}"
            )
        if not isinstance(self.active, bool):
            raise ValidationError(f"active must be a boolean, got {self.active!r}")


@dataclass(frozen=True)
class Availability:
    """One weekly availability window for an employee."""

    employee_id: int
    weekday: int
    start_min: int
    end_min: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "employee_id", _validate_id(self.employee_id, "employee_id", allow_none=False)
        )
        object.__setattr__(self, "weekday", validate_weekday(self.weekday))
        start, end = validate_time_range(self.start_min, self.end_min)
        object.__setattr__(self, "start_min", start)
        object.__setattr__(self, "end_min", end)


@dataclass(frozen=True)
class TimeOff:
    """A time-off request covering an inclusive date range."""

    id: int | None
    employee_id: int
    start_date: str
    end_date: str
    reason: str = ""
    status: str = "pending"

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "employee_id", _validate_id(self.employee_id, "employee_id", allow_none=False)
        )
        start = parse_date(self.start_date, "start_date")
        end = parse_date(self.end_date, "end_date")
        if end < start:
            raise ValidationError(
                f"end_date ({self.end_date}) must not be before start_date ({self.start_date})"
            )
        object.__setattr__(self, "start_date", start.isoformat())
        object.__setattr__(self, "end_date", end.isoformat())
        if not isinstance(self.reason, str):
            raise ValidationError(f"reason must be a string, got {self.reason!r}")
        _reject_control_chars(self.reason, "reason")
        reason = self.reason.strip()
        if len(reason) > MAX_REASON_LEN:
            raise ValidationError(
                f"reason must be at most {MAX_REASON_LEN} characters, got {len(reason)}"
            )
        object.__setattr__(self, "reason", reason)
        object.__setattr__(
            self, "status", validate_status(self.status, TIME_OFF_STATUSES)
        )


@dataclass(frozen=True)
class ShiftTemplate:
    """A recurring weekly shift pattern used to generate concrete shifts."""

    id: int | None
    name: str
    role: str
    weekday: int
    start_min: int
    end_min: int
    headcount: int = 1
    required_skill: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "name", validate_name(self.name, "name"))
        object.__setattr__(self, "role", validate_role(self.role))
        object.__setattr__(self, "weekday", validate_weekday(self.weekday))
        start, end = validate_time_range(self.start_min, self.end_min)
        object.__setattr__(self, "start_min", start)
        object.__setattr__(self, "end_min", end)
        object.__setattr__(self, "headcount", _validate_headcount(self.headcount))
        object.__setattr__(
            self, "required_skill", _validate_required_skill(self.required_skill)
        )


@dataclass(frozen=True)
class Shift:
    """A concrete shift on a specific date."""

    id: int | None
    date: str
    template_id: int | None
    role: str
    start_min: int
    end_min: int
    headcount: int = 1
    required_skill: str | None = None
    status: str = "open"

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(self, "date", parse_date(self.date).isoformat())
        object.__setattr__(self, "template_id", _validate_id(self.template_id, "template_id"))
        object.__setattr__(self, "role", validate_role(self.role))
        start, end = validate_time_range(self.start_min, self.end_min)
        object.__setattr__(self, "start_min", start)
        object.__setattr__(self, "end_min", end)
        object.__setattr__(self, "headcount", _validate_headcount(self.headcount))
        object.__setattr__(
            self, "required_skill", _validate_required_skill(self.required_skill)
        )
        object.__setattr__(self, "status", validate_status(self.status, SHIFT_STATUSES))


@dataclass(frozen=True)
class Assignment:
    """An employee assigned to a shift."""

    id: int | None
    shift_id: int
    employee_id: int
    status: str = "assigned"

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self, "shift_id", _validate_id(self.shift_id, "shift_id", allow_none=False)
        )
        object.__setattr__(
            self, "employee_id", _validate_id(self.employee_id, "employee_id", allow_none=False)
        )
        object.__setattr__(
            self, "status", validate_status(self.status, ASSIGNMENT_STATUSES)
        )


@dataclass(frozen=True)
class SwapRequest:
    """A request to hand an assignment to another employee.

    ``to_employee_id`` may be None for an open swap anyone can claim.
    """

    id: int | None
    assignment_id: int
    from_employee_id: int
    to_employee_id: int | None = None
    status: str = "pending"

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _validate_id(self.id))
        object.__setattr__(
            self,
            "assignment_id",
            _validate_id(self.assignment_id, "assignment_id", allow_none=False),
        )
        object.__setattr__(
            self,
            "from_employee_id",
            _validate_id(self.from_employee_id, "from_employee_id", allow_none=False),
        )
        object.__setattr__(
            self, "to_employee_id", _validate_id(self.to_employee_id, "to_employee_id")
        )
        if self.to_employee_id is not None and self.to_employee_id == self.from_employee_id:
            raise ValidationError("to_employee_id must differ from from_employee_id")
        object.__setattr__(self, "status", validate_status(self.status, SWAP_STATUSES))
