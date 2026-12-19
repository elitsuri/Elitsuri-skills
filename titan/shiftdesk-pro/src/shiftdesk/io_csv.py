"""CSV import/export for ShiftDesk Pro employees and shift templates.

Formats (UTF-8, comma-separated, header row required)::

    employees:  id,name,role,skills,hourly_rate_cents,max_weekly_minutes,active
    templates:  id,name,role,weekday,start_min,end_min,headcount,required_skill

The ``id`` column is written on export for reference and accepted (but
ignored -- new ids are assigned) on import; import also accepts the
same header without ``id``.  Any other header is rejected outright.
``skills`` is a ``;``-separated list, ``active`` is ``true``/``false``,
``weekday`` is Monday=0 .. Sunday=6, and times are minutes since
midnight.

Safety rules:

- At most 5000 data rows per import; every cell is length-capped.
- Integers are parsed strictly (optional sign, digits only, bounded
  range) -- no floats, no ``bool``-like values, no huge numbers.
- Export guards against spreadsheet formula injection: a text cell
  starting with ``=``, ``+``, ``-``, ``@``, tab or carriage return is
  prefixed with a single quote.  A value that already starts with one
  or more quotes followed by a formula character gets one more quote,
  so import removing exactly one guard quote round-trips every value
  exactly (``=cmd``, ``'=cmd``, ``''=cmd``, ...).
- Import is row-by-row: valid rows are imported (each in its own
  transaction), invalid rows are reported as ``{"row": n, "error":
  "..."}`` with 1-based line numbers (the header is row 1).  Importing
  the same file twice creates duplicates; ids are never reused.

Only the Python standard library is used.
"""

from __future__ import annotations

import csv
import io
import re

from .domain import Employee, ShiftTemplate
from .errors import ValidationError

__all__ = [
    "export_employees",
    "import_employees",
    "export_templates",
    "import_templates",
    "EMPLOYEE_HEADER",
    "TEMPLATE_HEADER",
    "MAX_IMPORT_ROWS",
]

MAX_IMPORT_ROWS = 5_000
_MAX_CELL_LEN = 500
_MAX_NAME_LEN = 120  # matches domain.MAX_NAME_LEN
_MAX_SKILL_LEN = 40  # matches domain.MAX_SKILL_LEN
_MAX_SKILLS = 20

EMPLOYEE_HEADER = [
    "id",
    "name",
    "role",
    "skills",
    "hourly_rate_cents",
    "max_weekly_minutes",
    "active",
]
TEMPLATE_HEADER = [
    "id",
    "name",
    "role",
    "weekday",
    "start_min",
    "end_min",
    "headcount",
    "required_skill",
]

_INT_RE = re.compile(r"^[+-]?\d+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


# ---------------------------------------------------------------------------
# Cell helpers
# ---------------------------------------------------------------------------

def _guard(cell: str) -> str:
    """Neutralise spreadsheet formula injection in an exported text cell.

    Adds one quote when the cell is a run of zero or more quotes
    followed by a formula character; :func:`_unguard` removes exactly
    one, so the pair round-trips any value exactly.
    """
    stripped = cell.lstrip("'")
    if stripped.startswith(_FORMULA_PREFIXES):
        return "'" + cell
    return cell


def _unguard(cell: str) -> str:
    """Undo :func:`_guard` so round trips preserve the original value."""
    if cell.startswith("'") and cell[1:].lstrip("'").startswith(
            _FORMULA_PREFIXES):
        return cell[1:]
    return cell


def _parse_int(value: str, field: str, minimum: int, maximum: int) -> int:
    """Parse a bounded integer strictly; reject floats and huge values."""
    text = value.strip()
    if not _INT_RE.match(text) or len(text.lstrip("+-")) > 10:
        raise ValidationError(f"{field} must be an integer, got {value!r}")
    number = int(text)
    if not minimum <= number <= maximum:
        raise ValidationError(
            f"{field} must be between {minimum} and {maximum}, got {number}"
        )
    return number


def _parse_text(value: str, field: str, maximum: int, *,
                required: bool = True, unguard: bool = True) -> str:
    text = (_unguard(value) if unguard else value).strip()
    if required and not text:
        raise ValidationError(f"{field} must not be empty")
    if len(text) > maximum:
        raise ValidationError(
            f"{field} must be at most {maximum} characters, got {len(text)}"
        )
    if "\x00" in text:
        raise ValidationError(f"{field} must not contain NUL characters")
    return text


def _parse_bool(value: str, field: str) -> bool:
    text = value.strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ValidationError(f"{field} must be true or false, got {value!r}")


def _read_rows(
    text: str, header: list[str], kind: str
) -> list[tuple[int, list[str] | str]]:
    """Validate the header and return ``(line_number, cells)`` data rows."""
    if not isinstance(text, str):
        raise ValidationError(f"{kind} CSV input must be text, got {type(text).__name__}")
    if len(text) > 5_000_000:
        raise ValidationError(f"{kind} CSV input is too large (over 5 MB)")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ValidationError(f"{kind} CSV is malformed: {exc}") from exc
    if not rows:
        raise ValidationError(f"{kind} CSV is empty; expected a header row")
    found = [cell.strip() for cell in rows[0]]
    without_id = header[1:]
    if found == header:
        has_id = True
    elif found == without_id:
        has_id = False
    else:
        raise ValidationError(
            f"{kind} CSV header must be {','.join(header)} "
            f"(id column optional), got {','.join(found)}"
        )
    data = [
        (line_number, row)
        for line_number, row in enumerate(rows[1:], start=2)
        if row and any(cell.strip() for cell in row)
    ]
    if len(data) > MAX_IMPORT_ROWS:
        raise ValidationError(
            f"{kind} CSV has {len(data)} data rows; at most "
            f"{MAX_IMPORT_ROWS} may be imported at once"
        )
    width = len(header) if has_id else len(without_id)
    checked: list[tuple[int, list[str] | str]] = []
    for line_number, row in data:
        if len(row) != width:
            # Keep the row as an error message so the caller reports it
            # per-row instead of rejecting the whole file.
            checked.append(
                (line_number, f"expected {width} columns, got {len(row)}")
            )
            continue
        checked.append((line_number, row if has_id else [""] + row))
    return checked


def _check_row(row: list[str], width: int) -> None:
    if len(row) != width:
        raise ValidationError(f"expected {width} columns, got {len(row)}")
    for cell in row:
        if len(cell) > _MAX_CELL_LEN:
            raise ValidationError(
                f"cell exceeds {_MAX_CELL_LEN} characters ({len(cell)})"
            )
        if "\x00" in cell:
            raise ValidationError("cell must not contain NUL characters")


def _write_csv(header: list[str], rows: list[list[str]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Employees
# ---------------------------------------------------------------------------

def export_employees(store) -> str:
    """Export all employees (active and inactive) as CSV text."""
    rows = []
    for employee in sorted(store.list_employees(), key=lambda e: e.id or 0):
        rows.append(
            [
                str(employee.id),
                _guard(employee.name),
                _guard(employee.role),
                _guard(";".join(employee.skills)),
                str(employee.hourly_rate_cents),
                str(employee.max_weekly_minutes),
                "true" if employee.active else "false",
            ]
        )
    return _write_csv(EMPLOYEE_HEADER, rows)


def _employee_from_row(row: list[str]) -> Employee:
    _check_row(row, len(EMPLOYEE_HEADER))
    _id, name, role, skills, rate, cap, active = row
    if _id.strip():
        _parse_int(_id, "id", 1, 2_147_483_647)  # validated, then ignored
    # The skills cell was guarded as a whole on export, so unguard it
    # once here; individual skills must not be unguarded again (a skill
    # literally starting with "'=" would lose its quote).
    skill_list = [
        _parse_text(part, "skill", _MAX_SKILL_LEN, unguard=False)
        for part in _unguard(skills).split(";")
        if part.strip()
    ]
    if len(skill_list) > _MAX_SKILLS:
        raise ValidationError(f"at most {_MAX_SKILLS} skills allowed")
    return Employee(
        id=None,
        name=_parse_text(name, "name", _MAX_NAME_LEN),
        role=_parse_text(role, "role", _MAX_NAME_LEN),
        skills=tuple(skill_list),
        hourly_rate_cents=_parse_int(rate, "hourly_rate_cents", 0, 1_000_000),
        max_weekly_minutes=_parse_int(cap, "max_weekly_minutes", 0, 10_080),
        active=_parse_bool(active, "active"),
    )


def import_employees(store, text: str) -> dict:
    """Import employees from CSV text, row by row.

    Returns ``{"imported": int, "ids": [...], "errors":
    [{"row": line_number, "error": message}, ...]}``.  A bad header or
    an over-long file raises :class:`ValidationError` before anything
    is imported; individual bad rows are skipped and reported.
    """
    imported_ids: list[int] = []
    errors: list[dict] = []
    for line_number, row in _read_rows(text, EMPLOYEE_HEADER, "employees"):
        if isinstance(row, str):
            errors.append({"row": line_number, "error": row})
            continue
        try:
            employee = _employee_from_row(row)
            with store.transaction():
                created = store.add_employee(employee)
            imported_ids.append(created.id)
        except ValidationError as exc:
            errors.append({"row": line_number, "error": str(exc)})
    return {"imported": len(imported_ids), "ids": imported_ids, "errors": errors}


# ---------------------------------------------------------------------------
# Shift templates
# ---------------------------------------------------------------------------

def export_templates(store) -> str:
    """Export all shift templates as CSV text."""
    rows = []
    for template in sorted(store.list_templates(), key=lambda t: t.id or 0):
        rows.append(
            [
                str(template.id),
                _guard(template.name),
                _guard(template.role),
                str(template.weekday),
                str(template.start_min),
                str(template.end_min),
                str(template.headcount),
                _guard(template.required_skill or ""),
            ]
        )
    return _write_csv(TEMPLATE_HEADER, rows)


def _template_from_row(row: list[str]) -> ShiftTemplate:
    _check_row(row, len(TEMPLATE_HEADER))
    _id, name, role, weekday, start_min, end_min, headcount, skill = row
    if _id.strip():
        _parse_int(_id, "id", 1, 2_147_483_647)  # validated, then ignored
    required_skill = _parse_text(
        skill, "required_skill", _MAX_SKILL_LEN, required=False
    )
    return ShiftTemplate(
        id=None,
        name=_parse_text(name, "name", _MAX_NAME_LEN),
        role=_parse_text(role, "role", _MAX_NAME_LEN),
        weekday=_parse_int(weekday, "weekday", 0, 6),
        start_min=_parse_int(start_min, "start_min", 0, 1_440),
        end_min=_parse_int(end_min, "end_min", 0, 1_440),
        headcount=_parse_int(headcount, "headcount", 1, 100),
        required_skill=required_skill or None,
    )


def import_templates(store, text: str) -> dict:
    """Import shift templates from CSV text, row by row.

    Same result shape and error policy as :func:`import_employees`.
    """
    imported_ids: list[int] = []
    errors: list[dict] = []
    for line_number, row in _read_rows(text, TEMPLATE_HEADER, "templates"):
        if isinstance(row, str):
            errors.append({"row": line_number, "error": row})
            continue
        try:
            template = _template_from_row(row)
            with store.transaction():
                created = store.add_template(template)
            imported_ids.append(created.id)
        except ValidationError as exc:
            errors.append({"row": line_number, "error": str(exc)})
    return {"imported": len(imported_ids), "ids": imported_ids, "errors": errors}
