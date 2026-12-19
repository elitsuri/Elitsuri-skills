"""Domain model and strict validation for SystemDesk Ops.

This module is the single source of truth for the schema: every table,
field, status set, required field, numeric/int field, default, range and
foreign key is declared in :data:`TABLES`.  ``store.py`` builds the SQLite
schema from the same declaration, and the engine/interface layers should
read it instead of hard-coding field lists.

Validation policy (strict, fail-closed):

* unknown tables and unknown fields are rejected;
* ``bool`` is never accepted as a number (``True`` is not ``1``);
* ``NaN`` / ``inf`` / ``-inf`` are rejected for numeric fields;
* numeric strings are rejected -- callers (e.g. CSV import) must convert
  types before validating;
* statuses and other enums must match exactly (after strip/lowercase
  normalisation);
* money (ILS) and counters must not be negative, percentages stay in
  0..100, interval/SLA hours must be > 0, ``paid`` must be 0 or 1;
* datetime fields must be ISO-8601 strings; they are normalised to UTC
  (``...Z``).  Naive values are interpreted as UTC so that comparisons
  in the engines never mix naive and aware datetimes;
* required text must be non-empty after stripping; optional empty text
  is normalised to ``None``;
* an explicit ``None`` is accepted only for truly nullable fields --
  optional foreign keys, optional text and optional datetimes.  Fields
  with a non-``None`` default, statuses/enums, numeric/int fields and
  the system fields ``id``/``created_at``/``updated_at`` reject an
  explicit ``None`` (in partial validation too); omit the field to get
  its default instead;
* magnitudes are capped (numeric <= 1e12, int <= 1_000_000_000, ids
  positive and within that bound) so absurd values raise
  :class:`ValidationError` here instead of overflowing SQLite/float
  conversion downstream.

``validate(table, data)`` (non-partial) returns a *complete* clean dict:
every field of the table is present, defaults are applied, and
``id``/``created_at``/``updated_at`` are ``None`` when not supplied
(the store fills them).  ``validate(table, data, partial=True)`` returns
only the supplied fields, cleaned, and skips required/default handling.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .errors import ValidationError

__all__ = [
    "TABLES", "validate", "parse_dt", "is_known_table",
    "MAX_NUMERIC_VALUE", "MAX_INT_VALUE",
]

_MAX_TEXT_LEN = 100_000

#: Hard magnitude caps.  Money/number fields may not exceed 1e12 and
#: int fields (ids included) may not exceed 1_000_000_000 in absolute
#: value; anything larger is a ValidationError, never an OverflowError
#: from float() conversion or SQLite parameter binding.
MAX_NUMERIC_VALUE = 1e12
MAX_INT_VALUE = 1_000_000_000

# ---------------------------------------------------------------------------
# Schema declaration
# ---------------------------------------------------------------------------
# Each entry: fields (ordered), required, statuses, enums, numeric
# (float fields), int_fields, datetime_fields, text_fields, defaults,
# ranges ({field: (min, max, min_is_exclusive)}; None = unbounded) and
# foreign_keys ({field: target_table}).

TABLES: dict[str, dict[str, Any]] = {
    "leads": {
        "fields": [
            "id", "name", "business_type", "track", "source", "status",
            "interest", "budget_ils", "last_contact_at", "followups",
            "next_followup_at", "notes", "created_at", "updated_at",
        ],
        "required": ["name"],
        "statuses": [
            "new", "contacted", "qualified", "proposal", "negotiation",
            "won", "lost", "do_not_contact",
        ],
        "enums": {
            "track": ["business", "student"],
            "status": [
                "new", "contacted", "qualified", "proposal", "negotiation",
                "won", "lost", "do_not_contact",
            ],
        },
        "numeric": ["interest", "budget_ils"],
        "int_fields": ["id", "followups"],
        "datetime_fields": [
            "last_contact_at", "next_followup_at", "created_at", "updated_at",
        ],
        "text_fields": ["name", "business_type", "source", "notes"],
        "defaults": {
            "business_type": None, "track": "business", "source": None,
            "status": "new", "interest": 0.0, "budget_ils": 0.0,
            "last_contact_at": None, "followups": 0,
            "next_followup_at": None, "notes": None,
        },
        "ranges": {
            "interest": (0, 100, False),
            "budget_ils": (0, None, False),
            "followups": (0, None, False),
        },
        "foreign_keys": {},
    },
    "clients": {
        "fields": [
            "id", "name", "track", "status", "monthly_value_ils",
            "started_at", "notes", "created_at", "updated_at",
        ],
        "required": ["name"],
        "statuses": ["active", "paused", "churned"],
        "enums": {
            "track": ["business", "student"],
            "status": ["active", "paused", "churned"],
        },
        "numeric": ["monthly_value_ils"],
        "int_fields": ["id"],
        "datetime_fields": ["started_at", "created_at", "updated_at"],
        "text_fields": ["name", "notes"],
        "defaults": {
            "track": "business", "status": "active",
            "monthly_value_ils": 0.0, "started_at": None, "notes": None,
        },
        "ranges": {"monthly_value_ils": (0, None, False)},
        "foreign_keys": {},
    },
    "projects": {
        "fields": [
            "id", "client_id", "title", "status", "value_ils", "due_at",
            "progress", "created_at", "updated_at",
        ],
        "required": ["title"],
        "statuses": [
            "discovery", "build", "review", "live", "maintenance",
            "done", "cancelled",
        ],
        "enums": {
            "status": [
                "discovery", "build", "review", "live", "maintenance",
                "done", "cancelled",
            ],
        },
        "numeric": ["value_ils", "progress"],
        "int_fields": ["id", "client_id"],
        "datetime_fields": ["due_at", "created_at", "updated_at"],
        "text_fields": ["title"],
        "defaults": {
            "client_id": None, "status": "discovery", "value_ils": 0.0,
            "due_at": None, "progress": 0.0,
        },
        "ranges": {
            "value_ils": (0, None, False),
            "progress": (0, 100, False),
        },
        "foreign_keys": {"client_id": "clients"},
    },
    "tasks": {
        "fields": [
            "id", "title", "project_id", "assignee", "status", "priority",
            "due_at", "created_at", "updated_at",
        ],
        "required": ["title"],
        "statuses": ["todo", "doing", "blocked", "done"],
        "enums": {
            "status": ["todo", "doing", "blocked", "done"],
            "priority": ["low", "normal", "high", "critical"],
        },
        "numeric": [],
        "int_fields": ["id", "project_id"],
        "datetime_fields": ["due_at", "created_at", "updated_at"],
        "text_fields": ["title", "assignee"],
        "defaults": {
            "project_id": None, "assignee": None, "status": "todo",
            "priority": "normal", "due_at": None,
        },
        "ranges": {},
        "foreign_keys": {"project_id": "projects"},
    },
    "quotes": {
        "fields": [
            "id", "client_id", "lead_id", "title", "amount_ils", "status",
            "valid_until", "probability", "created_at", "updated_at",
        ],
        "required": ["title"],
        "statuses": ["draft", "sent", "accepted", "rejected", "expired"],
        "enums": {
            "status": ["draft", "sent", "accepted", "rejected", "expired"],
        },
        "numeric": ["amount_ils", "probability"],
        "int_fields": ["id", "client_id", "lead_id"],
        "datetime_fields": ["valid_until", "created_at", "updated_at"],
        "text_fields": ["title"],
        "defaults": {
            "client_id": None, "lead_id": None, "amount_ils": 0.0,
            "status": "draft", "valid_until": None, "probability": 0.0,
        },
        "ranges": {
            "amount_ils": (0, None, False),
            "probability": (0, 100, False),
        },
        "foreign_keys": {"client_id": "clients", "lead_id": "leads"},
    },
    "payments": {
        "fields": [
            "id", "client_id", "quote_id", "amount_ils", "status",
            "due_at", "paid_at", "method", "created_at", "updated_at",
        ],
        "required": [],
        "statuses": ["pending", "paid", "overdue", "refunded", "cancelled"],
        "enums": {
            "status": ["pending", "paid", "overdue", "refunded", "cancelled"],
        },
        "numeric": ["amount_ils"],
        "int_fields": ["id", "client_id", "quote_id"],
        "datetime_fields": ["due_at", "paid_at", "created_at", "updated_at"],
        "text_fields": ["method"],
        "defaults": {
            "client_id": None, "quote_id": None, "amount_ils": 0.0,
            "status": "pending", "due_at": None, "paid_at": None,
            "method": None,
        },
        "ranges": {"amount_ils": (0, None, False)},
        "foreign_keys": {"client_id": "clients", "quote_id": "quotes"},
    },
    "automations": {
        "fields": [
            "id", "name", "client_id", "platform", "status",
            "last_run_at", "last_success_at", "expected_interval_hours",
            "sla_hours", "created_at", "updated_at",
        ],
        "required": ["name"],
        "statuses": ["active", "paused", "failed"],
        "enums": {"status": ["active", "paused", "failed"]},
        "numeric": ["expected_interval_hours", "sla_hours"],
        "int_fields": ["id", "client_id"],
        "datetime_fields": [
            "last_run_at", "last_success_at", "created_at", "updated_at",
        ],
        "text_fields": ["name", "platform"],
        "defaults": {
            "client_id": None, "platform": None, "status": "active",
            "last_run_at": None, "last_success_at": None,
            "expected_interval_hours": 24.0, "sla_hours": 24.0,
        },
        "ranges": {
            "expected_interval_hours": (0, None, True),
            "sla_hours": (0, None, True),
        },
        "foreign_keys": {"client_id": "clients"},
    },
    "automation_runs": {
        "fields": [
            "id", "automation_id", "status", "started_at", "finished_at",
            "error", "created_at", "updated_at",
        ],
        "required": ["automation_id"],
        "statuses": ["success", "failed", "running"],
        "enums": {"status": ["success", "failed", "running"]},
        "numeric": [],
        "int_fields": ["id", "automation_id"],
        "datetime_fields": [
            "started_at", "finished_at", "created_at", "updated_at",
        ],
        "text_fields": ["error"],
        "defaults": {
            "status": "running", "started_at": None, "finished_at": None,
            "error": None,
        },
        "ranges": {},
        "foreign_keys": {"automation_id": "automations"},
    },
    "content_items": {
        "fields": [
            "id", "title", "channel", "status", "scheduled_at",
            "published_at", "leads_generated", "created_at", "updated_at",
        ],
        "required": ["title"],
        "statuses": ["idea", "draft", "review", "scheduled", "published"],
        "enums": {
            "status": ["idea", "draft", "review", "scheduled", "published"],
        },
        "numeric": [],
        "int_fields": ["id", "leads_generated"],
        "datetime_fields": [
            "scheduled_at", "published_at", "created_at", "updated_at",
        ],
        "text_fields": ["title", "channel"],
        "defaults": {
            "channel": None, "status": "idea", "scheduled_at": None,
            "published_at": None, "leads_generated": 0,
        },
        "ranges": {"leads_generated": (0, None, False)},
        "foreign_keys": {},
    },
    "tutoring_sessions": {
        "fields": [
            "id", "student_alias", "subject", "status", "starts_at",
            "duration_min", "price_ils", "paid", "created_at", "updated_at",
        ],
        "required": ["student_alias", "subject", "starts_at"],
        "statuses": ["scheduled", "done", "cancelled", "no_show"],
        "enums": {"status": ["scheduled", "done", "cancelled", "no_show"]},
        "numeric": ["price_ils"],
        "int_fields": ["id", "duration_min", "paid"],
        "datetime_fields": ["starts_at", "created_at", "updated_at"],
        "text_fields": ["student_alias", "subject"],
        "defaults": {
            "status": "scheduled", "duration_min": 60, "price_ils": 0.0,
            "paid": 0,
        },
        "ranges": {
            "duration_min": (0, None, True),
            "price_ils": (0, None, False),
            "paid": (0, 1, False),
        },
        "foreign_keys": {},
    },
    "audit_log": {
        "fields": [
            "id", "table_name", "record_id", "action", "at", "details",
        ],
        # Read-only for clients; required here only so imported/restored
        # audit rows are structurally sound.
        "required": ["table_name", "action", "at"],
        "statuses": [],
        "enums": {},
        "numeric": [],
        "int_fields": ["id", "record_id"],
        "datetime_fields": ["at"],
        "text_fields": ["table_name", "action", "details"],
        "defaults": {"record_id": 0, "details": None},
        "ranges": {"record_id": (0, None, False)},
        "foreign_keys": {},
    },
}


def is_known_table(table: Any) -> bool:
    """Return True when ``table`` is a declared table name."""
    return isinstance(table, str) and table in TABLES


def _spec(table: Any) -> dict[str, Any]:
    if not is_known_table(table):
        raise ValidationError(f"unknown table: {table!r}", field="table")
    return TABLES[table]  # type: ignore[index]


# ---------------------------------------------------------------------------
# Datetime parsing
# ---------------------------------------------------------------------------

def parse_dt(value: Any) -> datetime | None:
    """Parse an ISO-8601 value into an aware UTC ``datetime``.

    Supports a trailing ``Z``, explicit offsets, date-only strings
    (midnight UTC) and ``datetime`` instances.  Naive values are treated
    as UTC.  Returns ``None`` for ``None``/empty input and for anything
    unparseable -- strictness lives in :func:`validate`, which raises
    :class:`ValidationError` for a non-empty unparseable value.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.fromisoformat(candidate)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Field-level cleaning
# ---------------------------------------------------------------------------

def _check_range(table: str, field: str, spec: dict[str, Any], value: float) -> None:
    bounds = spec["ranges"].get(field)
    if bounds is None:
        return
    low, high, low_exclusive = bounds
    if low is not None:
        if low_exclusive and not value > low:
            raise ValidationError(
                f"{table}.{field} must be > {low}, got {value!r}", field=field
            )
        if not low_exclusive and value < low:
            raise ValidationError(
                f"{table}.{field} must be >= {low}, got {value!r}", field=field
            )
    if high is not None and value > high:
        raise ValidationError(
            f"{table}.{field} must be <= {high}, got {value!r}", field=field
        )


def _is_nullable(spec: dict[str, Any], field: str) -> bool:
    """True only for fields that may genuinely hold SQL NULL.

    Optional foreign keys, optional text and optional datetimes are
    nullable.  Everything else is not: required fields, the system
    fields ``id``/``created_at``/``updated_at`` (NOT NULL / assigned by
    the store), statuses and other enums, numeric fields, and int
    counters/flags -- all of which carry a non-``None`` default that an
    explicit ``None`` must not silently override into a NULL row.
    """
    if field in spec["required"]:
        return False
    if field in ("id", "created_at", "updated_at"):
        return False
    if field in spec["enums"] or field in spec["numeric"]:
        return False
    if field in spec["foreign_keys"]:
        return True
    if field in spec["text_fields"]:
        return True
    if field in spec["datetime_fields"]:
        return True
    return False


def _clean_field(table: str, field: str, value: Any, spec: dict[str, Any]) -> Any:
    required = field in spec["required"]

    if value is None:
        if required:
            raise ValidationError(f"{table}.{field} is required", field=field)
        if not _is_nullable(spec, field):
            raise ValidationError(
                f"{table}.{field} must not be null; "
                "omit the field to use its default",
                field=field,
            )
        return None

    # Enums (status / track / priority).
    if field in spec["enums"]:
        if not isinstance(value, str):
            raise ValidationError(
                f"{table}.{field} must be a string, got {type(value).__name__}",
                field=field,
            )
        cleaned = value.strip().lower()
        if cleaned not in spec["enums"][field]:
            allowed = ", ".join(spec["enums"][field])
            raise ValidationError(
                f"{table}.{field} must be one of: {allowed}; got {value!r}",
                field=field,
            )
        return cleaned

    # Integer fields (bool is explicitly not an int here).
    if field in spec["int_fields"]:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationError(
                f"{table}.{field} must be an integer, got {value!r}",
                field=field,
            )
        if value > MAX_INT_VALUE or value < -MAX_INT_VALUE:
            raise ValidationError(
                f"{table}.{field} must be within "
                f"+/-{MAX_INT_VALUE}, got {value!r}",
                field=field,
            )
        if field == "id" or field in spec["foreign_keys"]:
            if value <= 0:
                raise ValidationError(
                    f"{table}.{field} must be a positive integer, got {value!r}",
                    field=field,
                )
        _check_range(table, field, spec, value)
        return value

    # Float fields (money, percentages, hours).
    if field in spec["numeric"]:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError(
                f"{table}.{field} must be a number, got {value!r}", field=field
            )
        # Bound-check ints before float(): float(10**400) would raise
        # OverflowError instead of the promised ValidationError.
        if isinstance(value, int) and (
            value > MAX_NUMERIC_VALUE or value < -MAX_NUMERIC_VALUE
        ):
            raise ValidationError(
                f"{table}.{field} must be within "
                f"+/-{MAX_NUMERIC_VALUE:.0f}, got {value!r}",
                field=field,
            )
        number = float(value)
        if not math.isfinite(number):
            raise ValidationError(
                f"{table}.{field} must be finite, got {value!r}", field=field
            )
        if number > MAX_NUMERIC_VALUE or number < -MAX_NUMERIC_VALUE:
            raise ValidationError(
                f"{table}.{field} must be within "
                f"+/-{MAX_NUMERIC_VALUE:.0f}, got {value!r}",
                field=field,
            )
        _check_range(table, field, spec, number)
        return number

    # Datetime fields.
    if field in spec["datetime_fields"]:
        if not isinstance(value, str):
            raise ValidationError(
                f"{table}.{field} must be an ISO-8601 string, got {value!r}",
                field=field,
            )
        if not value.strip():
            if required:
                raise ValidationError(f"{table}.{field} is required", field=field)
            return None
        parsed = parse_dt(value)
        if parsed is None:
            raise ValidationError(
                f"{table}.{field} is not a valid ISO-8601 datetime: {value!r}",
                field=field,
            )
        return _format_dt(parsed)

    # Plain text fields.
    if not isinstance(value, str):
        raise ValidationError(
            f"{table}.{field} must be a string, got {type(value).__name__}",
            field=field,
        )
    if "\x00" in value:
        raise ValidationError(
            f"{table}.{field} must not contain NUL bytes", field=field
        )
    if len(value) > _MAX_TEXT_LEN:
        raise ValidationError(
            f"{table}.{field} is too long (max {_MAX_TEXT_LEN} characters)",
            field=field,
        )
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise ValidationError(f"{table}.{field} is required", field=field)
        return None
    return cleaned


# ---------------------------------------------------------------------------
# Public validation entry point
# ---------------------------------------------------------------------------

def validate(table: str, data: Any, partial: bool = False) -> dict[str, Any]:
    """Validate ``data`` for ``table`` and return a clean dict.

    Non-partial: required fields must be present, defaults are applied,
    and the result contains every field of the table (``id`` and the
    timestamps are ``None`` unless supplied).  Partial: only supplied
    fields are returned, cleaned; required/default rules are skipped.

    Raises :class:`ValidationError` for an unknown table, non-dict data,
    unknown fields, wrong types, ``bool``/``NaN``/``inf`` numbers,
    invalid statuses/enums, out-of-range values, bad datetimes, an
    explicit ``None`` for a non-nullable field, and magnitudes above
    the caps in :data:`MAX_NUMERIC_VALUE` / :data:`MAX_INT_VALUE`.
    """
    spec = _spec(table)
    if not isinstance(data, dict):
        raise ValidationError(
            f"{table} data must be an object, got {type(data).__name__}",
            field="data",
        )

    known = set(spec["fields"])
    for key in data:
        if not isinstance(key, str) or key not in known:
            raise ValidationError(
                f"unknown field for {table}: {key!r}", field=str(key)
            )

    cleaned = {
        field: _clean_field(table, field, value, spec)
        for field, value in data.items()
    }

    if partial:
        return cleaned

    for field in spec["required"]:
        if cleaned.get(field) is None:
            raise ValidationError(f"{table}.{field} is required", field=field)

    result: dict[str, Any] = {}
    for field in spec["fields"]:
        if field in cleaned:
            result[field] = cleaned[field]
        elif field in spec["defaults"]:
            result[field] = spec["defaults"][field]
        else:
            result[field] = None
    return result
