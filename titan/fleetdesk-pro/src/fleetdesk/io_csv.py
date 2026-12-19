"""CSV import and export for FleetDesk Pro.

Formats (UTF-8 text, comma-separated, exact header row required)::

    vehicles:    plate,make,model,year,fuel_type,status,odometer_km,
                 purchase_date,purchase_cents,notes
    drivers:     name,licence_number,licence_category,licence_expiry,
                 email,phone,active,notes
    fuel:        plate,date,odometer_km,volume_ml,cost_cents,full_tank,notes
    maintenance: plate,date,odometer_km,kind,cost_cents,vendor,notes

Safety and fidelity rules:

- Import input is bounded to 5 MB (UTF-8 bytes) and 10,000 data rows.
  A bad header, an empty file, or an over-limit file raises
  :class:`~fleetdesk.errors.ValidationError` before anything is
  imported.  Otherwise import is row by row: valid rows are imported,
  invalid rows are skipped and reported, and the result is
  ``{"imported": n, "errors": [{"row": i, "error": msg}, ...]}``
  where the header is row 1 and the first data row is row 2.
- Export guards against spreadsheet formula injection: a text cell
  that is a run of zero or more single quotes followed by one of
  ``= + - @`` tab or carriage return is prefixed with one single
  quote.  Import removes exactly one such guard quote, so values such
  as ``=cmd``, ``'=cmd`` and ``''=cmd`` all round-trip exactly.
- Integers and booleans are parsed strictly (digits with an optional
  sign; ``true``/``false``/``1``/``0``/``yes``/``no``).  Strings are
  never coerced through floats.
- Import goes through the service layer
  (``create_vehicle``/``create_driver``/``record_fuel``/
  ``record_maintenance``) so every domain rule -- plate uniqueness,
  monotonic odometer, licence/email formats -- applies exactly as it
  does for interactive entry.  Fuel and maintenance rows reference a
  vehicle by plate.  A vehicle ``status`` other than ``active`` and a
  driver ``active`` value of false are applied after creation through
  the store attached to the service, because the service creation
  wrappers do not take those fields.
- History (fuel/maintenance) import is a restore, not just append:
  exported vehicles carry their *final* odometer while history rows
  sit below it, so rows are processed in odometer order per vehicle
  and, when the vehicle has no records of that kind yet, its
  odometer is temporarily reconciled down to the first imported
  reading and restored afterwards to the higher of its pre-import
  value and the last imported reading.  That makes
  export -> fresh database -> import vehicles, drivers, fuel,
  maintenance reproduce the fuel/maintenance data, totals, and fuel
  efficiency exactly.  A vehicle that already has records of that
  kind keeps strict monotonicity: rows below its current odometer
  are row errors.
- CSV scope is vehicles, drivers, fuel, and maintenance only.
  Assignments, maintenance plans, and expenses are not exported or
  imported, and the fuel driver link / maintenance plan link are
  not carried (imported rows have no driver/plan).

Only the Python standard library is used.  No personal data is
embedded anywhere in this module.
"""

from __future__ import annotations

import csv
import inspect
import io
import re
from typing import Any, Callable

from .errors import FleetDeskError, ValidationError

__all__ = [
    "VEHICLE_HEADER",
    "DRIVER_HEADER",
    "FUEL_HEADER",
    "MAINTENANCE_HEADER",
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_ROWS",
    "MAX_CELL_CHARS",
    "export_vehicles_csv",
    "import_vehicles_csv",
    "export_drivers_csv",
    "import_drivers_csv",
    "export_fuel_csv",
    "import_fuel_csv",
    "export_maintenance_csv",
    "import_maintenance_csv",
]

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 10_000
MAX_CELL_CHARS = 1_000

VEHICLE_HEADER = [
    "plate", "make", "model", "year", "fuel_type", "status",
    "odometer_km", "purchase_date", "purchase_cents", "notes",
]
DRIVER_HEADER = [
    "name", "licence_number", "licence_category", "licence_expiry",
    "email", "phone", "active", "notes",
]
FUEL_HEADER = [
    "plate", "date", "odometer_km", "volume_ml", "cost_cents",
    "full_tank", "notes",
]
MAINTENANCE_HEADER = [
    "plate", "date", "odometer_km", "kind", "cost_cents", "vendor",
    "notes",
]

# Domain bounds mirrored from SPEC.md so obviously bad cells are
# reported as row errors with a precise message before the service
# layer re-validates everything.
_MAX_CENTS = 100_000_000
_MAX_ODOMETER_KM = 10_000_000
_MAX_VOLUME_ML = 1_000_000

_INT_RE = re.compile(r"^[+-]?\d+$")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_MAX_ECHO_CHARS = 200

_FUEL_TYPES = {"petrol", "diesel", "electric", "hybrid", "lpg", "other"}
_VEHICLE_STATUSES = {"active", "maintenance", "retired"}


def _echo(value: str) -> str:
    """Truncated repr of user input for error messages (max ~200 chars)."""
    text = repr(value)
    if len(text) > _MAX_ECHO_CHARS:
        text = text[:_MAX_ECHO_CHARS] + "...(truncated)"
    return text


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
    if not _INT_RE.match(text) or len(text.lstrip("+-")) > 10:
        raise ValidationError(f"{field} must be an integer, got {_echo(value)}")
    number = int(text)
    if not minimum <= number <= maximum:
        raise ValidationError(
            f"{field} must be between {minimum} and {maximum}, got {number}"
        )
    return number


def _parse_text(
    value: str,
    field: str,
    maximum: int,
    *,
    required: bool = True,
    strip: bool = True,
) -> str:
    """Unguard and length-check a text cell.

    The domain layer performs the authoritative character validation;
    here the field length limit is checked so an over-long value is
    reported as a row error with a precise message.  Notes keep their
    exact spacing (``strip=False``) so they round-trip byte for byte.
    """
    text = _unguard(value)
    if strip:
        text = text.strip()
    if required and not text.strip():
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


def _parse_bool(value: str, field: str, *, default: bool) -> bool:
    text = value.strip().lower()
    if not text:
        return default
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ValidationError(f"{field} must be true or false, got {_echo(value)}")


def _check_cells(row: list[str]) -> None:
    for cell in row:
        if len(cell) > MAX_CELL_CHARS:
            raise ValidationError(
                f"cell exceeds {MAX_CELL_CHARS} characters ({len(cell)})"
            )
        if "\x00" in cell:
            raise ValidationError("cell must not contain NUL characters")


# ---------------------------------------------------------------------------
# Reading / writing
# ---------------------------------------------------------------------------

def _read_rows(
    text: str, header: list[str], kind: str
) -> list[tuple[int, list[str] | str]]:
    """Validate bounds and header; return ``(row_number, cells)`` pairs.

    A row with the wrong number of columns is returned with an error
    string in place of its cells so the caller can report it per row
    instead of rejecting the whole file.  The header must match
    exactly (surrounding whitespace per cell is tolerated).  The CSV
    reader is consumed as a stream and the scan aborts as soon as a
    (MAX_IMPORT_ROWS + 1)th data row is seen.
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
    found = [cell.strip() for cell in header_row]
    if found != header:
        echoed = ",".join(found)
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
            errors.append({"row": row_number, "error": row})
            continue
        try:
            _check_cells(row)
            handle(row)
        except FleetDeskError as exc:
            errors.append({"row": row_number, "error": str(exc)})
        else:
            imported += 1
    return {"imported": imported, "errors": errors}


# ---------------------------------------------------------------------------
# Service access helpers
# ---------------------------------------------------------------------------

def _store_of(service: Any) -> Any:
    """Return the store attached to a service, if it exposes one."""
    return getattr(service, "store", None)


def _call_adaptive(func: Callable[..., Any], fields: dict[str, Any]) -> Any:
    """Call ``func`` with the subset of ``fields`` its signature accepts.

    The SPEC fixes the service wrapper names but leaves their exact
    parameter lists as ellipses; adapting to the inspected signature
    keeps this module correct whether or not a wrapper accepts an
    optional field such as ``status``.  A wrapper accepting
    ``**kwargs`` receives everything.
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):  # pragma: no cover - exotic callables
        return func(**fields)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return func(**fields)
    accepted = {name: value for name, value in fields.items() if name in params}
    return func(**accepted)


def _vehicle_id_for_plate(service: Any, plate: str) -> int:
    """Resolve a plate to a vehicle id through the service's store."""
    store = _store_of(service)
    getter = getattr(store, "get_vehicle_by_plate", None)
    if getter is None:
        raise ValidationError(
            "cannot resolve vehicle plate: service has no store"
        )
    vehicle = getter(plate)
    return vehicle.id


def _plate_map(store: Any) -> dict[int, str]:
    return {v.id: v.plate for v in store.list_vehicles()}


# ---------------------------------------------------------------------------
# Vehicles
# ---------------------------------------------------------------------------

def export_vehicles_csv(store: Any) -> str:
    """Export all vehicles as CSV text, ordered by id."""
    rows = []
    for v in sorted(store.list_vehicles(), key=lambda v: v.id or 0):
        rows.append([
            _guard(v.plate),
            _guard(v.make),
            _guard(v.model),
            str(v.year),
            _guard(v.fuel_type),
            _guard(v.status),
            str(v.odometer_km),
            _guard(v.purchase_date or ""),
            str(v.purchase_cents),
            _guard(v.notes or ""),
        ])
    return _write_csv(VEHICLE_HEADER, rows)


def import_vehicles_csv(service: Any, text: str) -> dict[str, Any]:
    """Import vehicles through ``service.create_vehicle``, row by row."""

    def handle(row: list[str]) -> None:
        (plate, make, model, year, fuel_type, status, odometer_km,
         purchase_date, purchase_cents, notes) = row
        fields = {
            "plate": _parse_text(plate, "plate", 20),
            "make": _parse_text(make, "make", 120),
            "model": _parse_text(model, "model", 120),
            "year": _parse_int(year, "year", 1950, 2100),
            "fuel_type": _parse_choice(
                fuel_type, "fuel_type", _FUEL_TYPES, default="petrol"
            ),
            "status": _parse_choice(
                status, "status", _VEHICLE_STATUSES, default="active"
            ),
            "odometer_km": _parse_int(
                odometer_km, "odometer_km", 0, _MAX_ODOMETER_KM, default=0
            ),
            "purchase_date": _parse_text(
                purchase_date, "purchase_date", 10, required=False
            ),
            "purchase_cents": _parse_int(
                purchase_cents, "purchase_cents", 0, _MAX_CENTS, default=0
            ),
            "notes": _parse_text(notes, "notes", 500, required=False,
                                 strip=False),
        }
        wanted_status = fields["status"]
        create = getattr(service, "create_vehicle", None)
        if create is None:  # pragma: no cover - defensive fallback
            store = _store_of(service)
            if store is None:
                raise ValidationError("service cannot create vehicles")
            create = store.add_vehicle
        vehicle = _call_adaptive(create, fields)
        # If the wrapper did not accept/apply the status, apply it now
        # so an exported retired/maintenance vehicle round-trips.
        if wanted_status != "active" and getattr(vehicle, "status", None) != wanted_status:
            store = _store_of(service)
            setter = getattr(store, "set_vehicle_status", None)
            if setter is None:
                raise ValidationError(
                    "cannot apply vehicle status: service has no store"
                )
            setter(vehicle.id, wanted_status)

    return _import_rows(text, VEHICLE_HEADER, "vehicles", handle)


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------

def export_drivers_csv(store: Any) -> str:
    """Export all drivers (active and inactive) as CSV text, by id."""
    rows = []
    for d in sorted(store.list_drivers(), key=lambda d: d.id or 0):
        rows.append([
            _guard(d.name),
            _guard(d.licence_number or ""),
            _guard(d.licence_category or ""),
            _guard(d.licence_expiry or ""),
            _guard(d.email or ""),
            _guard(d.phone or ""),
            "true" if d.active else "false",
            _guard(d.notes or ""),
        ])
    return _write_csv(DRIVER_HEADER, rows)


def import_drivers_csv(service: Any, text: str) -> dict[str, Any]:
    """Import drivers through ``service.create_driver``, row by row."""

    def handle(row: list[str]) -> None:
        (name, licence_number, licence_category, licence_expiry,
         email, phone, active, notes) = row
        fields = {
            "name": _parse_text(name, "name", 120),
            "licence_number": _parse_text(
                licence_number, "licence_number", 32, required=False
            ),
            "licence_category": _parse_text(
                licence_category, "licence_category", 10, required=False
            ),
            "licence_expiry": _parse_text(
                licence_expiry, "licence_expiry", 10, required=False
            ),
            "email": _parse_text(email, "email", 254, required=False),
            "phone": _parse_text(phone, "phone", 32, required=False),
            "active": _parse_bool(active, "active", default=True),
            "notes": _parse_text(notes, "notes", 500, required=False,
                                 strip=False),
        }
        wanted_active = fields["active"]
        create = getattr(service, "create_driver", None)
        if create is None:  # pragma: no cover - defensive fallback
            store = _store_of(service)
            if store is None:
                raise ValidationError("service cannot create drivers")
            create = store.add_driver
        driver = _call_adaptive(create, fields)
        if not wanted_active and getattr(driver, "active", True):
            store = _store_of(service)
            setter = getattr(store, "set_driver_active", None)
            if setter is None:
                raise ValidationError(
                    "cannot deactivate driver: service has no store"
                )
            setter(driver.id, False)

    return _import_rows(text, DRIVER_HEADER, "drivers", handle)


# ---------------------------------------------------------------------------
# History (fuel / maintenance) import with odometer reconciliation
# ---------------------------------------------------------------------------

def _import_history(
    service: Any,
    text: str,
    header: list[str],
    kind: str,
    parse: Callable[[list[str]], dict[str, Any]],
    record: Callable[..., Any],
    existing_list_name: str,
) -> dict[str, Any]:
    """Import history rows in odometer order per vehicle.

    Exported vehicles carry their final odometer, so restoring
    history into a fresh database would otherwise reject every row
    below it.  When a vehicle has no records of this kind yet, its
    odometer is temporarily reconciled down to the lowest imported
    reading (store-level, import-only), rows are applied in
    odometer order through the service layer, and the odometer is
    then restored to the higher of its pre-import value and the
    last imported reading -- even if some rows fail.  A vehicle
    that already has records of this kind is not reconciled, so
    rows below its current odometer remain row errors (strict
    monotonicity for live appends).  Parse failures are row errors
    and never participate in reconciliation.
    """
    entries: list[tuple[int, dict[str, Any]]] = []
    errors: list[dict[str, Any]] = []
    for row_number, row in _read_rows(text, header, kind):
        if isinstance(row, str):
            errors.append({"row": row_number, "error": row})
            continue
        try:
            _check_cells(row)
            entries.append((row_number, parse(row)))
        except FleetDeskError as exc:
            errors.append({"row": row_number, "error": str(exc)})

    store = _store_of(service)
    # Pre-import odometer per vehicle, for reconciliation/restore.
    original: dict[int, int] = {}
    if store is not None:
        by_vehicle: dict[int, list[int]] = {}
        for _row_number, fields in entries:
            by_vehicle.setdefault(fields["vehicle_id"], []).append(
                fields["odometer_km"])
        list_existing = getattr(store, existing_list_name, None)
        reconcile = getattr(
            store, "reconcile_odometer_for_import", None)
        for vehicle_id, readings in by_vehicle.items():
            try:
                vehicle = store.get_vehicle(vehicle_id)
            except FleetDeskError:
                continue  # row errors will surface on record
            original[vehicle_id] = vehicle.odometer_km
            has_existing = True
            if list_existing is not None:
                try:
                    has_existing = bool(
                        list_existing(vehicle_id=vehicle_id))
                except TypeError:
                    has_existing = bool(list_existing(vehicle_id))
            lowest = min(readings)
            if (not has_existing and reconcile is not None
                    and lowest < vehicle.odometer_km):
                reconcile(vehicle_id, lowest)

    entries.sort(key=lambda item: (
        item[1]["vehicle_id"], item[1]["odometer_km"], item[0]))
    imported = 0
    try:
        for row_number, fields in entries:
            try:
                _call_adaptive(record, fields)
            except FleetDeskError as exc:
                errors.append({"row": row_number, "error": str(exc)})
            else:
                imported += 1
    finally:
        if store is not None:
            for vehicle_id, pre_import_km in original.items():
                try:
                    current = store.get_vehicle(vehicle_id).odometer_km
                    if current < pre_import_km:
                        store.advance_odometer(vehicle_id, pre_import_km)
                except FleetDeskError:
                    pass  # never mask the import result
    errors.sort(key=lambda error: error["row"])
    return {"imported": imported, "errors": errors}


# ---------------------------------------------------------------------------
# Fuel logs
# ---------------------------------------------------------------------------

def export_fuel_csv(store: Any) -> str:
    """Export all fuel logs as CSV text, ordered by id, plate-keyed."""
    plates = _plate_map(store)
    rows = []
    for f in sorted(store.list_fuel(), key=lambda f: f.id or 0):
        rows.append([
            _guard(plates.get(f.vehicle_id, "")),
            _guard(f.date),
            str(f.odometer_km),
            str(f.volume_ml),
            str(f.cost_cents),
            "true" if f.full_tank else "false",
            _guard(f.notes or ""),
        ])
    return _write_csv(FUEL_HEADER, rows)


def import_fuel_csv(service: Any, text: str) -> dict[str, Any]:
    """Import fuel logs through ``service.record_fuel``.

    Rows are applied in odometer order per vehicle with the
    restore reconciliation described in :func:`_import_history`,
    so an exported history re-imports into a fresh database (after
    the vehicles) exactly, while appending to a vehicle that
    already has fuel logs keeps strict monotonicity.
    """

    def parse(row: list[str]) -> dict[str, Any]:
        plate, date, odometer_km, volume_ml, cost_cents, full_tank, notes = row
        return {
            "vehicle_id": _vehicle_id_for_plate(
                service, _parse_text(plate, "plate", 20)
            ),
            "date": _parse_text(date, "date", 10),
            "odometer_km": _parse_int(
                odometer_km, "odometer_km", 0, _MAX_ODOMETER_KM
            ),
            "volume_ml": _parse_int(volume_ml, "volume_ml", 1, _MAX_VOLUME_ML),
            "cost_cents": _parse_int(cost_cents, "cost_cents", 1, _MAX_CENTS),
            "full_tank": _parse_bool(full_tank, "full_tank", default=False),
            "notes": _parse_text(notes, "notes", 500, required=False,
                                 strip=False),
        }

    return _import_history(
        service, text, FUEL_HEADER, "fuel", parse,
        service.record_fuel, "list_fuel",
    )


# ---------------------------------------------------------------------------
# Maintenance records
# ---------------------------------------------------------------------------

def export_maintenance_csv(store: Any) -> str:
    """Export all maintenance records as CSV text, by id, plate-keyed."""
    plates = _plate_map(store)
    rows = []
    for m in sorted(store.list_maintenance(), key=lambda m: m.id or 0):
        rows.append([
            _guard(plates.get(m.vehicle_id, "")),
            _guard(m.date),
            str(m.odometer_km),
            _guard(m.kind),
            str(m.cost_cents),
            _guard(m.vendor or ""),
            _guard(m.notes or ""),
        ])
    return _write_csv(MAINTENANCE_HEADER, rows)


def import_maintenance_csv(service: Any, text: str) -> dict[str, Any]:
    """Import maintenance records through ``service.record_maintenance``.

    Same odometer-order restore reconciliation as fuel import (see
    :func:`_import_history`): importing maintenance after fuel into
    a fresh database works even though maintenance readings sit
    below the vehicle's final odometer, because reconciliation is
    per record kind.
    """

    def parse(row: list[str]) -> dict[str, Any]:
        plate, date, odometer_km, kind, cost_cents, vendor, notes = row
        return {
            "vehicle_id": _vehicle_id_for_plate(
                service, _parse_text(plate, "plate", 20)
            ),
            "date": _parse_text(date, "date", 10),
            "odometer_km": _parse_int(
                odometer_km, "odometer_km", 0, _MAX_ODOMETER_KM
            ),
            "kind": _parse_text(kind, "kind", 120),
            "cost_cents": _parse_int(cost_cents, "cost_cents", 0, _MAX_CENTS),
            "vendor": _parse_text(vendor, "vendor", 120, required=False),
            "notes": _parse_text(notes, "notes", 500, required=False,
                                 strip=False),
        }

    return _import_history(
        service, text, MAINTENANCE_HEADER, "maintenance", parse,
        service.record_maintenance, "list_maintenance",
    )
