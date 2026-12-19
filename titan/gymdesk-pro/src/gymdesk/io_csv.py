"""CSV import and export for GymDesk Pro.

Entities and exact headers (UTF-8 text, comma-separated)::

    members:  id,name,email,phone,status,joined_on
    plans:    id,name,duration_days,price_cents,max_checkins,status
    trainers: id,name,specialty,status
    payments: id,subscription_id,amount_cents,paid_on,method,reference

Safety and fidelity rules:

- Import input is bounded to 5 MiB (UTF-8 bytes) and 10,000 data
  rows.  A bad header, an empty file, an unknown entity, or an
  over-limit file raises :class:`~gymdesk.errors.ValidationError`
  before anything is imported.  The header must match exactly (a
  single leading UTF-8 BOM from spreadsheet programs is tolerated).
  Otherwise import is row by row: valid rows are imported, invalid
  rows are skipped and reported, and the result is
  ``{"imported": n, "errors": [{"row": i, "message": msg}, ...]}``
  where the header is row 1 and the first data row is row 2.
- Export guards against spreadsheet formula injection: a text cell
  that is a run of zero or more single quotes followed by one of
  ``= + - @`` tab or carriage return is prefixed with one single
  quote.  Import removes exactly one such guard quote, so values
  such as ``=cmd``, ``'=cmd`` and ``''=cmd`` all round-trip exactly.
- Integers are parsed strictly (optional sign plus digits only;
  no floats, no underscores, no booleans) and range-checked here;
  the domain/service layer then re-validates everything.
- The ``id`` column is ignored on import for every entity (new ids
  are assigned); when present and non-empty it must still be a
  non-negative integer, so a corrupted export is reported rather
  than silently accepted.  ``payments.subscription_id`` refers to
  existing database ids.
- Import goes through the service layer (``create_member``,
  ``create_plan``, ``create_trainer``, ``record_payment``) so every
  domain rule applies exactly as it does for interactive entry;
  payment rules (subscription exists and is not cancelled) therefore
  apply on import too.  Status is validated before creation and a
  non-default status (``archived``) is applied after creation
  through the store attached to the service when the creation
  wrapper does not accept it, so exported rows round-trip; creation
  plus status application run in one store transaction, so a row
  never lands half-applied (and a retry after a failure cannot
  duplicate it).
- Duplicate plan names are row errors (unique constraint).
- Re-importing a payments file does not silently double the money:
  a row that exactly duplicates an existing payment (same
  subscription, amount, paid date, method, and reference) is
  reported as a row error and skipped.  Members and trainers have
  no such guard, so re-importing those files creates new rows;
  import each file once.  A genuinely identical second payment can
  still be entered interactively, or imported with a distinct
  reference.
- Text containing lone surrogates (which cannot be encoded as
  UTF-8) is a per-row error, never a crash part-way through.
- Choice cells are case-insensitive on import and exported in
  canonical lower case.  Empty ``status`` means ``active``; empty
  payment ``method`` defaults to ``card`` and empty plan
  ``max_checkins`` to ``0`` (unlimited), matching the service/store
  defaults.  Other empty required cells are row errors.

Only the Python standard library is used.  No personal data is
embedded anywhere in this module.
"""

from __future__ import annotations

import contextlib
import csv
import inspect
import io
import re
from typing import Any, Callable

from .errors import GymDeskError, ValidationError

__all__ = [
    "ENTITIES",
    "HEADERS",
    "MEMBER_HEADER",
    "PLAN_HEADER",
    "TRAINER_HEADER",
    "PAYMENT_HEADER",
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_ROWS",
    "MAX_CELL_CHARS",
    "export_csv",
    "import_csv",
    "export_members_csv",
    "import_members_csv",
    "export_plans_csv",
    "import_plans_csv",
    "export_trainers_csv",
    "import_trainers_csv",
    "export_payments_csv",
    "import_payments_csv",
]

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 10_000
# Generous per-cell bound: the longest legitimate field is 1000
# characters, plus one formula-guard quote.  Field limits below are
# the authoritative checks; this only stops pathological cells.
MAX_CELL_CHARS = 2_000

MEMBER_HEADER = ["id", "name", "email", "phone", "status", "joined_on"]
PLAN_HEADER = [
    "id", "name", "duration_days", "price_cents", "max_checkins",
    "status",
]
TRAINER_HEADER = ["id", "name", "specialty", "status"]
PAYMENT_HEADER = [
    "id", "subscription_id", "amount_cents", "paid_on", "method",
    "reference",
]

HEADERS: dict[str, list[str]] = {
    "members": MEMBER_HEADER,
    "plans": PLAN_HEADER,
    "trainers": TRAINER_HEADER,
    "payments": PAYMENT_HEADER,
}
ENTITIES = tuple(HEADERS)

# Domain bounds mirrored from SPEC.md so obviously bad cells are
# reported as row errors with a precise message before the service
# layer re-validates everything.
_MAX_CENTS = 10 ** 12
_MAX_ID = 2 ** 63 - 1  # SQLite INTEGER range

_INT_RE = re.compile(r"^[+-]?\d+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_MAX_ECHO_CHARS = 200

_ACTIVE_STATUSES = {"active", "archived"}
_PAYMENT_METHODS = {"bank", "cash", "card", "cheque", "other"}


def _sanitize(text: str) -> str:
    """Replace lone surrogates so echoed input stays UTF-8 encodable."""
    return "".join(
        "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in text
    )


def safe_repr(value: str) -> str:
    """repr() that escapes lone surrogates instead of echoing them."""
    return repr(_sanitize(value))


def _echo(value: str) -> str:
    """Truncated repr of user input for error messages (max ~200 chars).

    ``safe_repr`` escapes lone surrogates, so the message itself is
    always encodable as UTF-8.
    """
    text = safe_repr(value)
    if len(text) > _MAX_ECHO_CHARS:
        text = text[:_MAX_ECHO_CHARS] + "...(truncated)"
    return text


def _header_for(entity: Any) -> list[str]:
    if not isinstance(entity, str) or entity not in HEADERS:
        raise ValidationError(
            f"entity must be one of {', '.join(ENTITIES)}, "
            f"got {_echo(entity) if isinstance(entity, str) else type(entity).__name__}"
        )
    return HEADERS[entity]


# ---------------------------------------------------------------------------
# Cell helpers
# ---------------------------------------------------------------------------

def _guard(cell: str) -> str:
    """Neutralise spreadsheet formula injection in an exported text cell.

    One quote is added when the cell is a run of zero or more quotes
    followed by a formula character; :func:`_unguard` removes exactly
    one quote in that situation, so the pair round-trips any value
    exactly, including values that already start with quotes.
    """
    if cell.lstrip("'").startswith(_FORMULA_PREFIXES):
        return "'" + cell
    return cell


def _unguard(cell: str) -> str:
    """Undo :func:`_guard` so a round trip preserves the original value."""
    if cell.startswith("'") and cell[1:].lstrip("'").startswith(
        _FORMULA_PREFIXES
    ):
        return cell[1:]
    return cell


def _parse_int(
    value: str,
    field: str,
    minimum: int,
    maximum: int,
    *,
    default: int | None = None,
) -> int:
    """Parse a bounded integer strictly; reject floats and huge values."""
    text = value.strip()
    if not text and default is not None:
        return default
    if not _INT_RE.match(text) or len(text.lstrip("+-")) > 19:
        raise ValidationError(f"{field} must be an integer, got {_echo(value)}")
    number = int(text)
    if not minimum <= number <= maximum:
        raise ValidationError(
            f"{field} must be between {minimum} and {maximum}, got {number}"
        )
    return number


def _parse_ignored_id(value: str) -> None:
    """Validate the ignored ``id`` cell: empty or a non-negative int."""
    if value.strip():
        _parse_int(value, "id", 0, _MAX_ID)


def _parse_text(
    value: str,
    field: str,
    maximum: int,
    *,
    required: bool = True,
) -> str:
    """Unguard, strip, and length-check a text cell.

    The domain layer performs the authoritative character validation
    (and strips again); here the field length limit is checked so an
    over-long value is reported as a row error with a precise
    message.
    """
    text = _unguard(value).strip()
    if required and not text:
        raise ValidationError(f"{field} must not be empty")
    if len(text) > maximum:
        raise ValidationError(
            f"{field} must be at most {maximum} characters, got {len(text)}"
        )
    if "\x00" in text:
        raise ValidationError(f"{field} must not contain NUL characters")
    return text


def _parse_choice(
    value: str, field: str, allowed: set[str], *, default: str
) -> str:
    text = _unguard(value).strip().lower()
    if not text:
        return default
    if text not in allowed:
        raise ValidationError(
            f"{field} must be one of {', '.join(sorted(allowed))}, "
            f"got {_echo(value)}"
        )
    return text


def _check_cells(row: list[str]) -> None:
    for cell in row:
        if len(cell) > MAX_CELL_CHARS:
            raise ValidationError(
                f"cell exceeds {MAX_CELL_CHARS} characters ({len(cell)})"
            )
        if "\x00" in cell:
            raise ValidationError("cell must not contain NUL characters")
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in cell):
            raise ValidationError(
                "cell must not contain lone surrogate characters"
            )


# ---------------------------------------------------------------------------
# Reading / writing
# ---------------------------------------------------------------------------

def _read_rows(
    text: str, header: list[str], kind: str
) -> list[tuple[int, list[str] | str]]:
    # csv's own field-size limit (128 KiB by default) is far above
    # MAX_CELL_CHARS; raise it only for this read (restored after)
    # so our bound, not the csv module's, reports an oversized cell
    # as a row error instead of rejecting the whole file.
    old_limit = csv.field_size_limit()
    csv.field_size_limit(max(old_limit, MAX_IMPORT_BYTES))
    try:
        return _read_rows_inner(text, header, kind)
    finally:
        csv.field_size_limit(old_limit)


def _read_rows_inner(
    text: str, header: list[str], kind: str
) -> list[tuple[int, list[str] | str]]:
    """Validate bounds and header; return ``(row_number, cells)`` pairs.

    A row with the wrong number of columns is returned with an error
    string in place of its cells so the caller can report it per row
    instead of rejecting the whole file.  The header must match
    exactly.  The CSV reader is consumed as a stream and the scan
    aborts as soon as a (MAX_IMPORT_ROWS + 1)th data row is seen, so
    an over-limit file imports nothing.
    """
    if not isinstance(text, str):
        raise ValidationError(
            f"{kind} CSV input must be text, got {type(text).__name__}"
        )
    if len(text.encode("utf-8", "surrogatepass")) > MAX_IMPORT_BYTES:
        raise ValidationError(
            f"{kind} CSV input is too large (over {MAX_IMPORT_BYTES} bytes)"
        )
    # Tolerate a single leading UTF-8 BOM from spreadsheet programs.
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header_row = next(reader, None)
    except csv.Error as exc:
        raise ValidationError(
            f"{kind} CSV is malformed: {str(exc)[:_MAX_ECHO_CHARS]}"
        ) from exc
    if header_row is None:
        raise ValidationError(f"{kind} CSV is empty; expected a header row")
    if header_row != header:
        echoed = _sanitize(",".join(header_row))
        if len(echoed) > _MAX_ECHO_CHARS:
            echoed = echoed[:_MAX_ECHO_CHARS] + "...(truncated)"
        raise ValidationError(
            f"{kind} CSV header must be {','.join(header)}, got {echoed}"
        )
    data: list[tuple[int, list[str] | str]] = []
    count = 0
    try:
        for row_number, row in enumerate(reader, start=2):
            if not row or not any(cell.strip() for cell in row):
                continue  # blank lines do not count as data rows
            count += 1
            if count > MAX_IMPORT_ROWS:
                raise ValidationError(
                    f"{kind} CSV has more than {MAX_IMPORT_ROWS} data "
                    f"rows; at most {MAX_IMPORT_ROWS} may be imported "
                    "at once"
                )
            if len(row) != len(header):
                data.append(
                    (row_number,
                     f"expected {len(header)} columns, got {len(row)}")
                )
            else:
                data.append((row_number, row))
    except csv.Error as exc:
        raise ValidationError(
            f"{kind} CSV is malformed: {str(exc)[:_MAX_ECHO_CHARS]}"
        ) from exc
    return data


def _write_csv(header: list[str], rows: list[list[str]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


def _import_rows(
    text: str,
    header: list[str],
    kind: str,
    handle: Callable[[list[str]], None],
) -> dict[str, Any]:
    """Shared row-by-row import loop with collected row-level errors."""
    imported = 0
    errors: list[dict[str, Any]] = []
    for row_number, row in _read_rows(text, header, kind):
        if isinstance(row, str):
            errors.append({"row": row_number, "message": row})
            continue
        try:
            _check_cells(row)
            handle(row)
        except GymDeskError as exc:
            errors.append(
                {"row": row_number, "message": _sanitize(str(exc))}
            )
        except UnicodeError:
            # Defence in depth: surrogate text is rejected per cell
            # above and in domain validation, but an encoding error
            # must still be a row error, never a mid-file crash.
            errors.append({
                "row": row_number,
                "message": "row contains text that is not valid "
                           "Unicode (lone surrogate)",
            })
        else:
            imported += 1
    return {"imported": imported, "errors": errors}


# ---------------------------------------------------------------------------
# Service access helpers
# ---------------------------------------------------------------------------

def _store_of(service: Any) -> Any:
    """Return the store attached to a service, if it exposes one."""
    return getattr(service, "store", None)


def _atomic(service: Any):
    """Store transaction spanning create + status application.

    Without it, a failure while applying a non-default status would
    leave the created row behind, and retrying the import would
    duplicate it.  Falls back to no wrapping for store-like objects
    without ``transaction()``.
    """
    store = _store_of(service)
    transaction = getattr(store, "transaction", None)
    if callable(transaction):
        return transaction()
    return contextlib.nullcontext()


def _call_adaptive(func: Callable[..., Any], fields: dict[str, Any]) -> Any:
    """Call ``func`` with the subset of ``fields`` its signature accepts.

    The SPEC fixes the service wrapper names but leaves some exact
    parameter lists as ellipses; adapting to the inspected signature
    keeps this module correct whether or not a wrapper accepts an
    optional field.  A wrapper accepting ``**kwargs`` receives
    everything.  Callers handle any dropped field that carries a
    non-default value (such as ``status``) explicitly, so nothing is
    silently lost.
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):  # pragma: no cover - exotic callables
        return func(**fields)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return func(**fields)
    accepted = {name: value for name, value in fields.items() if name in params}
    return func(**accepted)


def _create_via(
    service: Any,
    service_method: str,
    store_method: str,
    fields: dict[str, Any],
) -> Any:
    """Create through the service wrapper, falling back to the store."""
    create = getattr(service, service_method, None)
    if create is None:  # pragma: no cover - defensive fallback
        store = _store_of(service)
        if store is None:
            raise ValidationError(f"service cannot create via {service_method}")
        create = getattr(store, store_method)
    return _call_adaptive(create, fields)


def _apply_status(
    service: Any,
    created: Any,
    wanted_status: str,
    setter_name: str,
    getter_name: str,
) -> Any:
    """Apply a non-default status the creation wrapper did not take."""
    if getattr(created, "status", None) == wanted_status:
        return created
    store = _store_of(service)
    setter = getattr(store, setter_name, None)
    if setter is None:
        raise ValidationError(
            f"cannot apply status {wanted_status!r}: service has no store"
        )
    updated = setter(created.id, wanted_status)
    if updated is not None:
        return updated
    getter = getattr(store, getter_name, None)
    return getter(created.id) if getter is not None else created


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _sorted_by_id(rows: Any) -> list[Any]:
    return sorted(rows, key=lambda row: row.id or 0)


def _export_members(store: Any) -> str:
    rows = []
    for m in _sorted_by_id(store.list_members()):
        rows.append([
            str(m.id),
            _guard(m.name),
            _guard(m.email or ""),
            _guard(m.phone or ""),
            _guard(m.status),
            _guard(m.joined_on),
        ])
    return _write_csv(MEMBER_HEADER, rows)


def _export_plans(store: Any) -> str:
    rows = []
    for plan in _sorted_by_id(store.list_plans()):
        rows.append([
            str(plan.id),
            _guard(plan.name),
            str(plan.duration_days),
            str(plan.price_cents),
            str(plan.max_checkins),
            _guard(plan.status),
        ])
    return _write_csv(PLAN_HEADER, rows)


def _export_trainers(store: Any) -> str:
    rows = []
    for trainer in _sorted_by_id(store.list_trainers()):
        rows.append([
            str(trainer.id),
            _guard(trainer.name),
            _guard(trainer.specialty or ""),
            _guard(trainer.status),
        ])
    return _write_csv(TRAINER_HEADER, rows)


def _export_payments(store: Any) -> str:
    rows = []
    for payment in _sorted_by_id(store.list_payments()):
        rows.append([
            str(payment.id),
            str(payment.subscription_id),
            str(payment.amount_cents),
            _guard(payment.paid_on),
            _guard(payment.method),
            _guard(payment.reference or ""),
        ])
    return _write_csv(PAYMENT_HEADER, rows)


_EXPORTERS: dict[str, Callable[[Any], str]] = {
    "members": _export_members,
    "plans": _export_plans,
    "trainers": _export_trainers,
    "payments": _export_payments,
}


def export_csv(store: Any, entity: str) -> str:
    """Export one entity (all rows, ordered by id) as CSV text.

    ``entity`` is one of ``members``, ``plans``, ``trainers``,
    ``payments``; anything else raises :class:`ValidationError`.
    Text cells are guarded against spreadsheet formula injection.
    """
    _header_for(entity)
    if store is None:
        raise ValidationError("store is required for CSV export")
    return _EXPORTERS[entity](store)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def _import_members(service: Any, text: str) -> dict[str, Any]:
    def handle(row: list[str]) -> None:
        row_id, name, email, phone, status, joined_on = row
        _parse_ignored_id(row_id)
        fields = {
            "name": _parse_text(name, "name", 200),
            "email": _parse_text(email, "email", 200, required=False),
            "phone": _parse_text(phone, "phone", 40, required=False),
            "status": _parse_choice(
                status, "status", _ACTIVE_STATUSES, default="active"
            ),
            "joined_on": _parse_text(joined_on, "joined_on", 10),
        }
        wanted_status = fields.pop("status")
        with _atomic(service):
            created = _create_via(
                service, "create_member", "add_member", fields)
            if wanted_status != "active":
                _apply_status(service, created, wanted_status,
                              "set_member_status", "get_member")

    return _import_rows(text, MEMBER_HEADER, "members", handle)


def _import_plans(service: Any, text: str) -> dict[str, Any]:
    def handle(row: list[str]) -> None:
        row_id, name, duration_days, price_cents, max_checkins, status = row
        _parse_ignored_id(row_id)
        fields = {
            "name": _parse_text(name, "name", 200),
            "duration_days": _parse_int(
                duration_days, "duration_days", 1, 730
            ),
            "price_cents": _parse_int(
                price_cents, "price_cents", 1, _MAX_CENTS
            ),
            "max_checkins": _parse_int(
                max_checkins, "max_checkins", 0, 10000, default=0
            ),
            "status": _parse_choice(
                status, "status", _ACTIVE_STATUSES, default="active"
            ),
        }
        wanted_status = fields.pop("status")
        with _atomic(service):
            created = _create_via(
                service, "create_plan", "add_plan", fields)
            if wanted_status != "active":
                _apply_status(service, created, wanted_status,
                              "set_plan_status", "get_plan")

    return _import_rows(text, PLAN_HEADER, "plans", handle)


def _import_trainers(service: Any, text: str) -> dict[str, Any]:
    def handle(row: list[str]) -> None:
        row_id, name, specialty, status = row
        _parse_ignored_id(row_id)
        fields = {
            "name": _parse_text(name, "name", 200),
            "specialty": _parse_text(
                specialty, "specialty", 200, required=False
            ),
            "status": _parse_choice(
                status, "status", _ACTIVE_STATUSES, default="active"
            ),
        }
        wanted_status = fields.pop("status")
        with _atomic(service):
            created = _create_via(
                service, "create_trainer", "add_trainer", fields)
            if wanted_status != "active":
                _apply_status(service, created, wanted_status,
                              "set_trainer_status", "get_trainer")

    return _import_rows(text, TRAINER_HEADER, "trainers", handle)


def _reject_duplicate_payment(
    service: Any, fields: dict[str, Any]
) -> None:
    """Row error when an identical payment already exists.

    Identity is the full money fact: same subscription, amount,
    paid date, method, and reference.  Anything that cannot be
    normalized here (for example a malformed paid date) is left for
    ``record_payment`` to report precisely; the comparison below
    simply will not match a stored row in that case.
    """
    store = _store_of(service)
    list_payments = getattr(store, "list_payments", None)
    if not callable(list_payments):
        return
    wanted = (
        fields["subscription_id"],
        fields["amount_cents"],
        fields["paid_on"],
        fields["method"],
        fields["reference"],
    )
    for existing in list_payments(
            subscription_id=fields["subscription_id"]):
        if (
            existing.subscription_id,
            existing.amount_cents,
            existing.paid_on,
            existing.method,
            existing.reference,
        ) == wanted:
            raise ValidationError(
                "duplicate payment: an identical payment (same "
                "subscription, amount, paid_on, method, and "
                "reference) already exists as payment "
                f"{existing.id}; row skipped so re-importing "
                "cannot double the money"
            )


def _import_payments(service: Any, text: str) -> dict[str, Any]:
    def handle(row: list[str]) -> None:
        row_id, subscription_id, amount_cents, paid_on, method, reference = row
        _parse_ignored_id(row_id)
        fields = {
            "subscription_id": _parse_int(
                subscription_id, "subscription_id", 1, _MAX_ID
            ),
            "amount_cents": _parse_int(
                amount_cents, "amount_cents", 1, _MAX_CENTS
            ),
            "paid_on": _parse_text(paid_on, "paid_on", 10),
            "method": _parse_choice(
                method, "method", _PAYMENT_METHODS, default="card"
            ),
            "reference": _parse_text(
                reference, "reference", 200, required=False
            ),
        }
        record = getattr(service, "record_payment", None)
        if record is None:  # pragma: no cover - defensive fallback
            store = _store_of(service)
            if store is None:
                raise ValidationError("service cannot record payments")
            record = store.add_payment
        # Duplicate check and insert are one transaction, so
        # re-importing the same file (or a file containing the same
        # row twice) reports exact duplicates as row errors instead
        # of silently doubling the money.
        with _atomic(service):
            _reject_duplicate_payment(service, fields)
            _call_adaptive(record, fields)

    return _import_rows(text, PAYMENT_HEADER, "payments", handle)


_IMPORTERS: dict[str, Callable[[Any, str], dict[str, Any]]] = {
    "members": _import_members,
    "plans": _import_plans,
    "trainers": _import_trainers,
    "payments": _import_payments,
}


def import_csv(service: Any, entity: str, text: str) -> dict[str, Any]:
    """Import one entity from CSV text through the service layer.

    Returns ``{"imported": n, "errors": [{"row": i, "message": msg}]}``.
    A bad header, unknown entity, or over-limit input raises
    :class:`ValidationError` before anything is imported.
    """
    _header_for(entity)
    if service is None:
        raise ValidationError("service is required for CSV import")
    return _IMPORTERS[entity](service, text)


# ---------------------------------------------------------------------------
# Per-entity convenience wrappers
# ---------------------------------------------------------------------------

def export_members_csv(store: Any) -> str:
    """Export all members as CSV text, ordered by id."""
    return export_csv(store, "members")


def import_members_csv(service: Any, text: str) -> dict[str, Any]:
    """Import members through ``service.create_member``, row by row."""
    return import_csv(service, "members", text)


def export_plans_csv(store: Any) -> str:
    """Export all plans as CSV text, ordered by id."""
    return export_csv(store, "plans")


def import_plans_csv(service: Any, text: str) -> dict[str, Any]:
    """Import plans through ``service.create_plan``, row by row.

    Duplicate plan names are row errors (unique constraint).
    """
    return import_csv(service, "plans", text)


def export_trainers_csv(store: Any) -> str:
    """Export all trainers as CSV text, ordered by id."""
    return export_csv(store, "trainers")


def import_trainers_csv(service: Any, text: str) -> dict[str, Any]:
    """Import trainers through ``service.create_trainer``, row by row."""
    return import_csv(service, "trainers", text)


def export_payments_csv(store: Any) -> str:
    """Export all payments as CSV text, ordered by id."""
    return export_csv(store, "payments")


def import_payments_csv(service: Any, text: str) -> dict[str, Any]:
    """Import payments through ``service.record_payment``, row by row.

    ``subscription_id`` refers to an existing database subscription
    id, and the record-payment rules (subscription exists and is
    not cancelled) apply exactly as for interactive entry.  A row
    exactly duplicating an existing payment is a row error, so
    re-importing the same file does not double the money.
    """
    return import_csv(service, "payments", text)
