"""Command-line interface for FleetDesk Pro.

The CLI is a thin adapter over the store, service, CSV, report, and web
layers.  It owns argument parsing, human-readable output, and clean
error handling: user errors are reported as ``Error: ...`` on stderr
with exit code 2 and never as a Python traceback.  Success exits 0.

Conventions shared with the rest of the package:

* Money is an integer number of cents; flags are named ``--*-cents``.
* Fuel volume is an integer number of millilitres (``--volume-ml``).
* Odometer readings are integer kilometres (``--*-km``).
* Dates are ISO ``YYYY-MM-DD``; ``--today`` overrides the current date
  wherever a report depends on it, for deterministic output.

The web UI token comes from the ``FLEETDESK_TOKEN`` environment
variable.  On a loopback bind only, a missing token is generated
and printed once to stderr; a non-loopback bind without
``FLEETDESK_TOKEN`` fails closed (exit 2) instead of serving with
a generated token.  The token is never accepted as a command-line
argument, where it would leak into shell history and process
listings.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sqlite3
import sys
from datetime import date
from typing import Optional, Sequence

from .errors import FleetDeskError, ValidationError

__all__ = ["main", "build_parser"]

_INT_RE = re.compile(r"^-?\d+$")
#: Longest digit string accepted for an integer argument; checked
#: before int() so absurd inputs cannot trip Python's int-parsing
#: digit limit and leak a traceback.
_MAX_INT_DIGITS = 18
#: CSV import reads at most this many characters (plus one to detect
#: overflow) from a file or stdin, however large the input really is.
_MAX_IMPORT_CHARS = 10_000_000

_FUEL_TYPES = ("petrol", "diesel", "electric", "hybrid", "lpg", "other")
_VEHICLE_STATUSES = ("active", "maintenance", "retired")
_EXPENSE_CATEGORIES = (
    "insurance", "tax", "toll", "parking", "repair",
    "tyres", "cleaning", "fine", "other",
)
_REPORT_KINDS = ("dashboard", "due", "costs", "licences", "vehicle")
_CSV_KINDS = ("vehicles", "drivers", "fuel", "maintenance")


# ---------------------------------------------------------------------------
# Input parsing helpers
# ---------------------------------------------------------------------------

def _echo(value) -> str:
    """Truncated repr of user input for error messages."""
    text = repr(value)
    if len(text) > 80:
        text = text[:80] + "...(truncated)"
    return text


def _one_line(value) -> str:
    """Escape user text so it cannot forge extra output lines.

    Newlines/tabs in stored text (e.g. notes) are shown as literal
    ``\\n``/``\\t`` escapes; other control or bidi/format characters
    become ``\\uXXXX``.  Ordinary text is unchanged.
    """
    out = []
    for ch in str(value):
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif (
            ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
            or 0x202A <= ord(ch) <= 0x202E
            or 0x2066 <= ord(ch) <= 0x2069
            or ch in ("\u200e", "\u200f", "\ufeff")
        ):
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def _int_arg(value: str) -> int:
    """argparse type: strict decimal integer, no coercion surprises."""
    if not _INT_RE.match(value or "") or len(value.lstrip("-")) > _MAX_INT_DIGITS:
        raise argparse.ArgumentTypeError(
            f"invalid integer {_echo(value)}: expected a whole number"
        )
    return int(value)


def _today_arg(value: Optional[str]) -> str:
    """Resolve --today (validated by the domain layer) or the real date."""
    if value:
        from .domain import validate_date

        return validate_date(value)
    return date.today().isoformat()


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _fmt_cents(cents) -> str:
    from .domain import format_cents

    return format_cents(cents)


def _print_vehicle(v) -> None:
    print(
        f"#{v.id} {_one_line(v.plate)} {_one_line(v.make)} "
        f"{_one_line(v.model)} ({v.year}) {v.fuel_type} [{v.status}] "
        f"odometer {v.odometer_km} km"
    )


def _print_driver(d) -> None:
    expiry = d.licence_expiry or "-"
    state = "active" if d.active else "inactive"
    print(
        f"#{d.id} {_one_line(d.name)} licence "
        f"{_one_line(d.licence_number) or '-'} "
        f"category {_one_line(d.licence_category) or '-'} "
        f"expires {expiry} [{state}]"
    )


def _print_plan(p) -> None:
    interval = []
    if p.interval_km is not None:
        interval.append(f"every {p.interval_km} km")
    if p.interval_days is not None:
        interval.append(f"every {p.interval_days} days")
    state = "active" if p.active else "inactive"
    print(
        f"#{p.id} vehicle #{p.vehicle_id} {_one_line(p.kind)}: "
        f"{', '.join(interval) or 'no interval'} [{state}] "
        f"last done {p.last_done_date or '-'}"
        + (f" at {p.last_done_km} km" if p.last_done_km is not None else "")
    )


def _print_counts(counts: dict) -> None:
    for key in (
        "vehicles", "vehicles_active", "drivers", "drivers_active",
        "assignments_open", "plans_active",
    ):
        if key in counts:
            print(f"{key}: {counts[key]}")


# ---------------------------------------------------------------------------
# Command handlers (each returns an exit code)
# ---------------------------------------------------------------------------

def _open(args):
    from .services import FleetDeskService
    from .store import Store

    store = Store(args.db)
    return store, FleetDeskService(store)


def _cmd_init(args) -> int:
    store, _service = _open(args)
    try:
        print(f"Initialized FleetDesk database at {args.db}")
        _print_counts(store.counts())
    finally:
        store.close()
    return 0


def _cmd_demo(args) -> int:
    store, service = _open(args)
    try:
        result = service.seed_demo()
        if result.get("seeded"):
            print("Seeded fictional demo data (labelled DEMO plates).")
        else:
            print("Demo data not seeded: database already has vehicles.")
        _print_counts(result)
    finally:
        store.close()
    return 0


def _cmd_vehicle_add(args) -> int:
    store, service = _open(args)
    try:
        vehicle = service.create_vehicle(
            plate=args.plate, make=args.make, model=args.model,
            year=args.year, fuel_type=args.fuel_type,
            odometer_km=args.odometer_km, purchase_date=args.purchase_date,
            purchase_cents=args.purchase_cents, notes=args.notes,
        )
        print("Vehicle added:")
        _print_vehicle(vehicle)
    finally:
        store.close()
    return 0


def _cmd_vehicle_list(args) -> int:
    store, _service = _open(args)
    try:
        vehicles = store.list_vehicles(status=args.status)
        if not vehicles:
            print("No vehicles.")
        for vehicle in vehicles:
            _print_vehicle(vehicle)
    finally:
        store.close()
    return 0


def _cmd_vehicle_status(args) -> int:
    store, _service = _open(args)
    try:
        vehicle = store.set_vehicle_status(args.id, args.status)
        print("Vehicle updated:")
        _print_vehicle(vehicle)
    finally:
        store.close()
    return 0


def _cmd_driver_add(args) -> int:
    store, service = _open(args)
    try:
        driver = service.create_driver(
            name=args.name, licence_number=args.licence_number,
            licence_category=args.licence_category,
            licence_expiry=args.licence_expiry, email=args.email,
            phone=args.phone, notes=args.notes,
        )
        print("Driver added:")
        _print_driver(driver)
    finally:
        store.close()
    return 0


def _cmd_driver_list(args) -> int:
    store, _service = _open(args)
    try:
        drivers = store.list_drivers(active_only=args.active_only)
        if not drivers:
            print("No drivers.")
        for driver in drivers:
            _print_driver(driver)
    finally:
        store.close()
    return 0


def _cmd_assign(args) -> int:
    store, service = _open(args)
    try:
        a = service.assign(
            vehicle_id=args.vehicle_id, driver_id=args.driver_id,
            start_date=args.start_date, end_date=args.end_date,
            odometer_start_km=args.odometer_start_km, notes=args.notes,
        )
        end = a.end_date or "open"
        print(
            f"Assignment #{a.id}: vehicle #{a.vehicle_id} to driver "
            f"#{a.driver_id} from {a.start_date} ({end}), "
            f"odometer start {a.odometer_start_km} km"
        )
    finally:
        store.close()
    return 0


def _cmd_unassign(args) -> int:
    store, service = _open(args)
    try:
        a = service.unassign(args.id, args.end_date, args.odometer_end_km)
        print(
            f"Assignment #{a.id} closed: vehicle #{a.vehicle_id}, "
            f"driver #{a.driver_id}, {a.start_date} to {a.end_date}, "
            f"odometer {a.odometer_start_km} to {a.odometer_end_km} km"
        )
    finally:
        store.close()
    return 0


def _cmd_plan_add(args) -> int:
    store, service = _open(args)
    try:
        plan = service.create_plan(
            vehicle_id=args.vehicle_id, kind=args.kind,
            interval_km=args.interval_km, interval_days=args.interval_days,
            last_done_date=args.last_done_date, last_done_km=args.last_done_km,
            notes=args.notes,
        )
        print("Maintenance plan added:")
        _print_plan(plan)
    finally:
        store.close()
    return 0


def _cmd_plan_list(args) -> int:
    store, _service = _open(args)
    try:
        plans = store.list_plans(
            vehicle_id=args.vehicle_id, active_only=args.active_only
        )
        if not plans:
            print("No maintenance plans.")
        for plan in plans:
            _print_plan(plan)
    finally:
        store.close()
    return 0


def _cmd_maintenance_add(args) -> int:
    store, service = _open(args)
    try:
        record = service.record_maintenance(
            vehicle_id=args.vehicle_id, date=args.date,
            odometer_km=args.odometer_km, kind=args.kind,
            cost_cents=args.cost_cents, plan_id=args.plan_id,
            vendor=args.vendor, notes=args.notes,
        )
        print(
            f"Maintenance #{record.id}: vehicle #{record.vehicle_id} "
            f"{_one_line(record.kind)} on {record.date} at "
            f"{record.odometer_km} km, cost {_fmt_cents(record.cost_cents)}"
        )
    finally:
        store.close()
    return 0


def _cmd_fuel_add(args) -> int:
    from .domain import format_litres

    store, service = _open(args)
    try:
        log = service.record_fuel(
            vehicle_id=args.vehicle_id, date=args.date,
            odometer_km=args.odometer_km, volume_ml=args.volume_ml,
            cost_cents=args.cost_cents, driver_id=args.driver_id,
            full_tank=args.full_tank, notes=args.notes,
        )
        tank = " (full tank)" if log.full_tank else ""
        print(
            f"Fuel log #{log.id}: vehicle #{log.vehicle_id} "
            f"{format_litres(log.volume_ml)} litres on {log.date} at "
            f"{log.odometer_km} km, cost {_fmt_cents(log.cost_cents)}{tank}"
        )
    finally:
        store.close()
    return 0


def _cmd_expense_add(args) -> int:
    store, service = _open(args)
    try:
        expense = service.record_expense(
            vehicle_id=args.vehicle_id, date=args.date,
            category=args.category, amount_cents=args.amount_cents,
            vendor=args.vendor, notes=args.notes,
        )
        print(
            f"Expense #{expense.id}: vehicle #{expense.vehicle_id} "
            f"{expense.category} on {expense.date}, "
            f"amount {_fmt_cents(expense.amount_cents)}"
        )
    finally:
        store.close()
    return 0


def _cmd_due(args) -> int:
    store, service = _open(args)
    try:
        rows = service.due_report(_today_arg(args.today))
        if not rows:
            print("No active maintenance plans.")
        for row in rows:
            plate = _one_line(row.get("plate", f"#{row.get('vehicle_id', '?')}"))
            kind = _one_line(row.get("kind", ""))
            parts = [f"[{row.get('status', 'unknown')}] {plate} {kind}"]
            if row.get("due_date"):
                parts.append(f"due {row['due_date']}")
            if row.get("days_left") is not None:
                parts.append(f"{row['days_left']} days left")
            if row.get("due_km") is not None:
                parts.append(f"due at {row['due_km']} km")
            if row.get("km_left") is not None:
                parts.append(f"{row['km_left']} km left")
            print(", ".join(parts))
    finally:
        store.close()
    return 0


def _cmd_licences(args) -> int:
    store, service = _open(args)
    try:
        rows = service.licence_alerts(
            _today_arg(args.today), within_days=args.within_days
        )
        if not rows:
            print("No licence expiries within the window.")
        for row in rows:
            name = _one_line(row.get("name", f"#{row.get('driver_id', '?')}"))
            expiry = row.get("licence_expiry", "")
            days = row.get("days_left")
            suffix = ""
            if days is not None:
                suffix = (
                    f" (expired {-days} days ago)" if days < 0
                    else f" ({days} days left)"
                )
            print(f"{name}: licence expires {expiry}{suffix}")
    finally:
        store.close()
    return 0


def _cmd_dashboard(args) -> int:
    store, service = _open(args)
    try:
        data = dict(service.dashboard(_today_arg(args.today)))
        counts = data.pop("counts", None)
        if isinstance(counts, dict):
            _print_counts(counts)
        for key in (
            "vehicles", "vehicles_active", "drivers", "drivers_active",
            "assignments_open", "plans_active",
        ):
            if key in data:
                print(f"{key}: {data.pop(key)}")
        for key in (
            "overdue_plans", "due_soon_plans", "licence_alerts",
            "vehicles_in_maintenance",
        ):
            if key in data:
                print(f"{key}: {data.pop(key)}")
        # Money totals are formatted decimal amounts, so the label
        # drops the _cents suffix the raw dashboard keys carry.
        for key, label in (
            ("total_fuel_cents", "total_fuel"),
            ("total_maintenance_cents", "total_maintenance"),
            ("total_expenses_cents", "total_expenses"),
        ):
            if key in data:
                print(f"{label}: {_fmt_cents(data.pop(key))}")
        for key in sorted(data):
            print(f"{key}: {_one_line(data[key])}")
    finally:
        store.close()
    return 0


def _cmd_report(args) -> int:
    from . import reports

    store, service = _open(args)
    try:
        today = _today_arg(args.today)
        if args.kind == "dashboard":
            text = reports.dashboard_report(service, today)
        elif args.kind == "due":
            text = reports.due_report_md(service, today)
        elif args.kind == "licences":
            text = reports.licence_report(service, today)
        elif args.kind == "costs":
            text = reports.fleet_costs_report(
                service, start_date=args.start_date, end_date=args.end_date
            )
        elif args.kind == "vehicle":
            if args.vehicle_id is None:
                raise ValidationError(
                    "report vehicle requires --vehicle-id"
                )
            text = reports.vehicle_report(service, args.vehicle_id, today)
        else:  # pragma: no cover - argparse choices guard this
            raise ValidationError(f"unknown report kind {_echo(args.kind)}")
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    finally:
        store.close()
    return 0


def _csv_functions(kind: str):
    from . import io_csv

    return {
        "vehicles": (io_csv.export_vehicles_csv, io_csv.import_vehicles_csv),
        "drivers": (io_csv.export_drivers_csv, io_csv.import_drivers_csv),
        "fuel": (io_csv.export_fuel_csv, io_csv.import_fuel_csv),
        "maintenance": (
            io_csv.export_maintenance_csv, io_csv.import_maintenance_csv
        ),
    }[kind]


def _cmd_export(args) -> int:
    export_fn, _import_fn = _csv_functions(args.kind)
    store, _service = _open(args)
    try:
        text = export_fn(store)
    finally:
        store.close()
    if args.file == "-":
        sys.stdout.write(text)
    else:
        # Exports contain fleet/driver data: create owner-only
        # (0600) and tighten an existing file to match.
        fd = os.open(
            args.file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except (OSError, AttributeError):
            pass  # e.g. Windows has no fchmod; creation mode stands
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        print(f"Exported {args.kind} to {args.file}")
    return 0


def _cmd_import(args) -> int:
    _export_fn, import_fn = _csv_functions(args.kind)
    if args.file == "-":
        text = sys.stdin.read(_MAX_IMPORT_CHARS + 1)
    else:
        with open(args.file, "r", encoding="utf-8", newline="") as handle:
            text = handle.read(_MAX_IMPORT_CHARS + 1)
    if len(text) > _MAX_IMPORT_CHARS:
        raise ValidationError("import input is too large")
    store, service = _open(args)
    try:
        result = import_fn(service, text)
    finally:
        store.close()
    print(f"Imported {result.get('imported', 0)} {args.kind} row(s).")
    errors = result.get("errors", [])
    for error in errors:
        print(
            f"Row {error.get('row', '?')}: {_one_line(error.get('error', ''))}",
            file=sys.stderr,
        )
    return 2 if errors else 0


def _cmd_serve(args) -> int:
    from .web import is_loopback_host, make_server, validate_token

    if not isinstance(args.host, str) or not args.host.strip():
        raise ValidationError("serve --host must be a non-empty host")
    if isinstance(args.port, bool) or not isinstance(args.port, int) \
            or not 1 <= args.port <= 65535:
        raise ValidationError(
            f"serve --port must be between 1 and 65535, got {args.port}")
    token = os.environ.get("FLEETDESK_TOKEN") or ""
    generated = False
    if not token:
        if not is_loopback_host(args.host):
            # Fail closed: never serve a network-facing bind with a
            # generated token the operator did not choose.
            raise ValidationError(
                "FLEETDESK_TOKEN must be set when serving on a "
                f"non-loopback host ({args.host}); refusing to "
                "generate a token for a network-facing bind")
        token = secrets.token_urlsafe(24)
        generated = True
    else:
        try:
            validate_token(token)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
    store, service = _open(args)
    try:
        server = make_server(
            service, host=args.host, port=args.port, token=token
        )
        if generated:
            print(
                f"Generated access token (shown once): {token}",
                file=sys.stderr,
            )
        host, port = server.server_address[:2]
        print(
            f"FleetDesk Pro serving on http://{host}:{port} "
            "(Ctrl+C to stop)",
            file=sys.stderr,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.", file=sys.stderr)
        finally:
            server.server_close()
    finally:
        store.close()
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fleetdesk",
        description=(
            "FleetDesk Pro: fleet management for small businesses "
            "(vehicles, drivers, assignments, maintenance, fuel, "
            "expenses, reports). Money is integer cents; fuel volume "
            "is integer millilitres; dates are YYYY-MM-DD."
        ),
    )
    parser.add_argument(
        "--db", default="fleetdesk.db",
        help="SQLite database path (default: fleetdesk.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(handler=handler)
        return p

    add("init", _cmd_init, "create/open the database and show counts")
    add("demo", _cmd_demo, "seed fictional labelled demo data (once)")

    p = add("vehicle-add", _cmd_vehicle_add, "add a vehicle")
    p.add_argument("--plate", required=True)
    p.add_argument("--make", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--year", required=True, type=_int_arg)
    p.add_argument("--fuel-type", default="petrol", choices=_FUEL_TYPES)
    p.add_argument("--odometer-km", default=0, type=_int_arg)
    p.add_argument("--purchase-date", default="")
    p.add_argument("--purchase-cents", default=0, type=_int_arg)
    p.add_argument("--notes", default="")

    p = add("vehicle-list", _cmd_vehicle_list, "list vehicles")
    p.add_argument("--status", default=None, choices=_VEHICLE_STATUSES)

    p = add("vehicle-status", _cmd_vehicle_status, "set a vehicle status")
    p.add_argument("id", type=_int_arg)
    p.add_argument("status", choices=_VEHICLE_STATUSES)

    p = add("driver-add", _cmd_driver_add, "add a driver")
    p.add_argument("--name", required=True)
    p.add_argument("--licence-number", default="")
    p.add_argument("--licence-category", default="")
    p.add_argument("--licence-expiry", default="")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--notes", default="")

    p = add("driver-list", _cmd_driver_list, "list drivers")
    p.add_argument("--active-only", action="store_true")

    p = add("assign", _cmd_assign, "assign a vehicle to a driver")
    p.add_argument("--vehicle-id", required=True, type=_int_arg)
    p.add_argument("--driver-id", required=True, type=_int_arg)
    p.add_argument("--start-date", required=True)
    p.add_argument("--end-date", default="")
    p.add_argument("--odometer-start-km", default=0, type=_int_arg)
    p.add_argument("--notes", default="")

    p = add("unassign", _cmd_unassign, "close an open assignment")
    p.add_argument("id", type=_int_arg)
    p.add_argument("--end-date", required=True)
    p.add_argument("--odometer-end-km", required=True, type=_int_arg)

    p = add("plan-add", _cmd_plan_add, "add a maintenance plan")
    p.add_argument("--vehicle-id", required=True, type=_int_arg)
    p.add_argument("--kind", required=True)
    p.add_argument("--interval-km", default=None, type=_int_arg)
    p.add_argument("--interval-days", default=None, type=_int_arg)
    p.add_argument("--last-done-date", default="")
    p.add_argument("--last-done-km", default=None, type=_int_arg)
    p.add_argument("--notes", default="")

    p = add("plan-list", _cmd_plan_list, "list maintenance plans")
    p.add_argument("--vehicle-id", default=None, type=_int_arg)
    p.add_argument("--active-only", action="store_true")

    p = add("maintenance-add", _cmd_maintenance_add, "record maintenance")
    p.add_argument("--vehicle-id", required=True, type=_int_arg)
    p.add_argument("--date", required=True)
    p.add_argument("--odometer-km", required=True, type=_int_arg)
    p.add_argument("--kind", required=True)
    p.add_argument("--cost-cents", required=True, type=_int_arg)
    p.add_argument("--plan-id", default=None, type=_int_arg)
    p.add_argument("--vendor", default="")
    p.add_argument("--notes", default="")

    p = add("fuel-add", _cmd_fuel_add, "record a fuel fill")
    p.add_argument("--vehicle-id", required=True, type=_int_arg)
    p.add_argument("--date", required=True)
    p.add_argument("--odometer-km", required=True, type=_int_arg)
    p.add_argument("--volume-ml", required=True, type=_int_arg)
    p.add_argument("--cost-cents", required=True, type=_int_arg)
    p.add_argument("--driver-id", default=None, type=_int_arg)
    p.add_argument("--full-tank", action="store_true")
    p.add_argument("--notes", default="")

    p = add("expense-add", _cmd_expense_add, "record a vehicle expense")
    p.add_argument("--vehicle-id", required=True, type=_int_arg)
    p.add_argument("--date", required=True)
    p.add_argument("--category", required=True, choices=_EXPENSE_CATEGORIES)
    p.add_argument("--amount-cents", required=True, type=_int_arg)
    p.add_argument("--vendor", default="")
    p.add_argument("--notes", default="")

    p = add("due", _cmd_due, "maintenance due/overdue report")
    p.add_argument("--today", default=None)

    p = add("licences", _cmd_licences, "licence expiry alerts")
    p.add_argument("--today", default=None)
    p.add_argument("--within-days", default=60, type=_int_arg)

    p = add("dashboard", _cmd_dashboard, "fleet dashboard summary")
    p.add_argument("--today", default=None)

    p = add("report", _cmd_report, "print a Markdown report")
    p.add_argument("kind", choices=_REPORT_KINDS)
    p.add_argument("--vehicle-id", default=None, type=_int_arg)
    p.add_argument("--today", default=None)
    p.add_argument("--start-date", default="")
    p.add_argument("--end-date", default="")

    p = add("export", _cmd_export, "export CSV (file '-' = stdout)")
    p.add_argument("kind", choices=_CSV_KINDS)
    p.add_argument("file")

    p = add("import", _cmd_import, "import CSV (file '-' = stdin)")
    p.add_argument("kind", choices=_CSV_KINDS)
    p.add_argument("file")

    p = add("serve", _cmd_serve, "serve the local token-authenticated web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", default=8765, type=_int_arg)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except BrokenPipeError:  # downstream closed pipe
        return 2
    except FleetDeskError as exc:
        print(f"Error: {_one_line(exc)}", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        # e.g. a CSV import file that is not valid UTF-8.
        print("Error: input is not valid UTF-8 text", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, ValueError) as exc:
        # ValueError covers web-layer token/host/port validation and
        # any other clean input rejection: never a traceback.
        print(f"Error: {_one_line(exc)}", file=sys.stderr)
        return 2
