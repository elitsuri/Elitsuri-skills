"""Command-line interface for GarageDesk Pro.

Usage: ``python -m garagedesk [--db PATH] <subcommand> [options]``.

The global ``--db`` option comes before the subcommand and defaults to
``garagedesk.db`` in the current directory.  Domain errors are printed
as ``Error: ...`` to stderr and exit with status 1; ``--help`` works for
the top-level parser and for every subcommand.  Money is always shown
through :func:`garagedesk.domain.format_money`.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

from . import reports, services
from .domain import format_money
from .errors import GarageError
from .io_csv import export_all, export_csv, import_csv
from .store import Store

__all__ = ["main", "build_parser"]


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _is_money_key(key: str) -> bool:
    return key.endswith("_cents")


def _format_value(key: str, value) -> str:
    """Render one field value for terminal output."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if _is_money_key(key) and isinstance(value, int):
        return format_money(value)
    if key == "qty_milli" and isinstance(value, int):
        whole, frac = divmod(value, 1000)
        if frac == 0:
            return str(whole)
        return f"{whole}.{frac:03d}".rstrip("0")
    return str(value)


def _label(key: str) -> str:
    """Display label for a field: money/qty values are formatted, so
    the raw-unit suffix would mislead (``total_cents: 118.00``)."""
    if _is_money_key(key):
        return key[: -len("_cents")]
    if key == "qty_milli":
        return "qty"
    if key.endswith("_qty_milli"):
        return key[: -len("_milli")]
    return key


def _visible_items(record: dict):
    """Yield (key, value) pairs, hiding ``*_display`` duplicates of cents."""
    for key, value in record.items():
        if key.endswith("_display") and f"{key[:-8]}_cents" in record:
            continue
        yield key, value


def _print_any(obj, indent: int = 0) -> None:
    """Pretty-print nested dicts/lists/scalars (reports, dashboard)."""
    pad = "  " * indent
    if isinstance(obj, dict):
        if not obj:
            print(f"{pad}(empty)")
            return
        for key, value in _visible_items(obj):
            if isinstance(value, (dict, list)):
                print(f"{pad}{_label(key)}:")
                _print_any(value, indent + 1)
            else:
                print(f"{pad}{_label(key)}: {_format_value(key, value)}")
    elif isinstance(obj, list):
        if not obj:
            print(f"{pad}(none)")
        elif all(isinstance(row, dict) for row in obj):
            _print_table(obj, indent=indent)
        else:
            for item in obj:
                if isinstance(item, (dict, list)):
                    _print_any(item, indent + 1)
                else:
                    print(f"{pad}- {item}")
    else:
        print(f"{pad}{obj}")


def _print_table(rows, columns=None, indent: int = 0) -> None:
    """Print a list of dicts as an aligned text table."""
    pad = "  " * indent
    if not rows:
        print(f"{pad}(none)")
        return
    if columns is None:
        columns = []
        for row in rows:
            for key, _ in _visible_items(row):
                if key not in columns and not isinstance(row[key], (dict, list)):
                    columns.append(key)
    else:
        columns = [c for c in columns if any(c in row for row in rows)]
        if not columns:
            columns = [k for k, _ in _visible_items(rows[0])]
    headers = [_label(c) for c in columns]
    cells = [[_format_value(c, row.get(c)) for c in columns] for row in rows]
    widths = [max(len(headers[i]), *(len(r[i]) for r in cells))
              for i in range(len(columns))]
    print(pad + "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip())
    print(pad + "  ".join("-" * widths[i] for i in range(len(columns))))
    for row_cells in cells:
        print(pad + "  ".join(row_cells[i].ljust(widths[i])
                               for i in range(len(columns))).rstrip())


def _print_record(title: str, record) -> None:
    if title:
        print(title)
    _print_any(record)


def _created(label: str, record) -> None:
    record_id = record.get("id") if isinstance(record, dict) else None
    title = f"{label} {record_id} created." if record_id is not None else f"{label} created."
    _print_record(title, record)


# ---------------------------------------------------------------------------
# Argument helpers
# ---------------------------------------------------------------------------

def _today() -> str:
    return date.today().isoformat()


def _opt_kwargs(args, mapping: dict) -> dict:
    """Collect optional kwargs only when the user actually supplied them.

    ``mapping`` maps argparse attribute -> service keyword.  Passing only
    supplied values keeps CLI defaults aligned with service defaults.
    """
    kwargs = {}
    for attr, keyword in mapping.items():
        value = getattr(args, attr, None)
        if value is not None:
            kwargs[keyword] = value
    return kwargs


# ---------------------------------------------------------------------------
# Command handlers (each receives (store, args) and returns an exit code)
# ---------------------------------------------------------------------------

def _cmd_init(store, args) -> int:
    print(f"Initialized database at {args.db}")
    settings = services.get_settings(store)
    for key in sorted(settings):
        print(f"{key} = {settings[key]}")
    return 0


def _cmd_demo(store, args) -> int:
    result = services.load_demo(store)
    print("Demo data loaded.")
    if result is not None:
        _print_any(result)
    return 0


def _cmd_settings(store, args) -> int:
    settings = services.get_settings(store)
    for key in sorted(settings):
        print(f"{key} = {settings[key]}")
    return 0


def _cmd_set_setting(store, args) -> int:
    result = services.update_setting(store, args.key, args.value)
    if isinstance(result, dict) and result:
        _print_any(result)
    else:
        print(f"{args.key} = {services.get_settings(store).get(args.key, args.value)}")
    return 0


def _cmd_add_customer(store, args) -> int:
    customer = services.create_customer(
        store, args.name, kind=args.kind, email=args.email, phone=args.phone,
        address=args.address, tax_id=args.tax_id, notes=args.notes)
    _created("Customer", customer)
    return 0


def _cmd_customers(store, args) -> int:
    rows = services.list_customers(
        store, active_only=args.active_only, **_opt_kwargs(args, {"kind": "kind"}))
    _print_table(rows, ["id", "full_name", "kind", "email", "phone", "active"])
    return 0


def _cmd_add_vehicle(store, args) -> int:
    vehicle = services.create_vehicle(
        store, args.customer_id, args.plate, make=args.make, model=args.model,
        year=args.year, vin=args.vin, fuel=args.fuel,
        odometer_km=args.odometer_km, notes=args.notes)
    _created("Vehicle", vehicle)
    return 0


def _cmd_vehicles(store, args) -> int:
    rows = services.list_vehicles(
        store, active_only=args.active_only,
        **_opt_kwargs(args, {"customer_id": "customer_id"}))
    _print_table(rows, ["id", "plate", "make", "model", "year", "customer_id",
                        "odometer_km", "active"])
    return 0


def _cmd_add_mechanic(store, args) -> int:
    mechanic = services.create_mechanic(
        store, args.name, role=args.role, email=args.email, phone=args.phone,
        **_opt_kwargs(args, {"hourly_rate": "hourly_rate"}))
    _created("Mechanic", mechanic)
    return 0


def _cmd_mechanics(store, args) -> int:
    rows = services.list_mechanics(store, active_only=args.active_only)
    _print_table(rows, ["id", "full_name", "role", "email", "phone",
                        "hourly_rate_cents", "active"])
    return 0


def _cmd_add_bay(store, args) -> int:
    bay = services.create_bay(store, args.name, kind=args.kind)
    _created("Bay", bay)
    return 0


def _cmd_bays(store, args) -> int:
    rows = services.list_bays(store, active_only=args.active_only)
    _print_table(rows, ["id", "name", "kind", "active"])
    return 0


def _cmd_add_part(store, args) -> int:
    part = services.create_part(
        store, args.sku, args.name, category=args.category,
        unit_cost=args.unit_cost, unit_price=args.unit_price,
        stock_qty=args.stock_qty, supplier=args.supplier,
        **_opt_kwargs(args, {"reorder_level": "reorder_level"}))
    _created("Part", part)
    return 0


def _cmd_parts(store, args) -> int:
    rows = services.list_parts(store, active_only=args.active_only,
                               low_stock_only=args.low_stock_only)
    _print_table(rows, ["id", "sku", "name", "category", "stock_qty",
                        "reorder_level", "unit_cost_cents", "unit_price_cents",
                        "supplier", "active"])
    return 0


def _cmd_adjust_stock(store, args) -> int:
    result = services.adjust_stock(
        store, args.part_id, args.delta_qty, args.reason, notes=args.notes,
        **_opt_kwargs(args, {"moved_on": "moved_on"}))
    _print_record("Stock adjusted.", result)
    return 0


def _cmd_add_appointment(store, args) -> int:
    appointment = services.create_appointment(
        store, args.vehicle_id, args.starts_at, args.ends_at,
        service_kind=args.service_kind, description=args.description,
        notes=args.notes,
        **_opt_kwargs(args, {"mechanic_id": "mechanic_id", "bay_id": "bay_id"}))
    _created("Appointment", appointment)
    return 0


def _cmd_appointments(store, args) -> int:
    rows = services.list_appointments(store, **_opt_kwargs(args, {
        "on_date": "on_date", "status": "status", "mechanic_id": "mechanic_id",
        "bay_id": "bay_id", "vehicle_id": "vehicle_id"}))
    _print_table(rows, ["id", "vehicle_id", "mechanic_id", "bay_id", "starts_at",
                        "ends_at", "service_kind", "status", "description"])
    return 0


def _cmd_appointment_status(store, args) -> int:
    appointment = services.set_appointment_status(
        store, args.appointment_id, args.status)
    _print_record(f"Appointment {args.appointment_id} updated.", appointment)
    return 0


def _cmd_add_work_order(store, args) -> int:
    work_order = services.create_work_order(
        store, args.vehicle_id, complaint=args.complaint, notes=args.notes,
        **_opt_kwargs(args, {
            "mechanic_id": "mechanic_id", "bay_id": "bay_id",
            "appointment_id": "appointment_id",
            "odometer_in_km": "odometer_in_km", "promised_on": "promised_on",
            "opened_on": "opened_on"}))
    _created("Work order", work_order)
    return 0


def _cmd_work_orders(store, args) -> int:
    rows = services.list_work_orders(store, **_opt_kwargs(args, {
        "status": "status", "vehicle_id": "vehicle_id",
        "mechanic_id": "mechanic_id"}))
    _print_table(rows, ["id", "vehicle_id", "status", "complaint", "mechanic_id",
                        "bay_id", "opened_on", "promised_on"])
    return 0


def _cmd_work_order(store, args) -> int:
    _print_any(services.get_work_order(store, args.work_order_id))
    return 0


def _cmd_wo_status(store, args) -> int:
    if args.status == "delivered":
        # Delivery has side effects (odometer, warranties); use the
        # dedicated service entry point.
        work_order = services.deliver_work_order(
            store, args.work_order_id,
            **_opt_kwargs(args, {"odometer_out_km": "odometer_out_km",
                                 "on_date": "on_date"}))
    else:
        work_order = services.set_work_order_status(
            store, args.work_order_id, args.status,
            **_opt_kwargs(args, {"on_date": "on_date"}))
    _print_record(f"Work order {args.work_order_id} updated.", work_order)
    return 0


def _cmd_assign(store, args) -> int:
    work_order = services.assign_work_order(
        store, args.work_order_id,
        **_opt_kwargs(args, {"mechanic_id": "mechanic_id", "bay_id": "bay_id"}))
    _print_record(f"Work order {args.work_order_id} assigned.", work_order)
    return 0


def _line_kwargs(args) -> dict:
    return _opt_kwargs(args, {"unit_price": "unit_price", "part_id": "part_id",
                              "mechanic_id": "mechanic_id"})


def _cmd_add_line(store, args) -> int:
    line = services.add_work_order_line(
        store, args.work_order_id, args.kind, args.description, qty=args.qty,
        warranty_eligible=not args.no_warranty, **_line_kwargs(args))
    _created("Line", line)
    return 0


def _cmd_remove_line(store, args) -> int:
    result = services.remove_work_order_line(store, args.line_id)
    print(f"Line {args.line_id} removed.")
    if isinstance(result, dict) and result:
        _print_any(result)
    return 0


def _cmd_lines(store, args) -> int:
    rows = services.list_work_order_lines(store, args.work_order_id)
    _print_table(rows, ["id", "kind", "description", "qty_milli",
                        "unit_price_cents", "line_total_cents", "part_id",
                        "mechanic_id", "warranty_eligible"])
    return 0


def _cmd_add_estimate(store, args) -> int:
    estimate = services.create_estimate(
        store, args.work_order_id, discount_bps=args.discount_bps,
        notes=args.notes, **_opt_kwargs(args, {"valid_until": "valid_until"}))
    _created("Estimate", estimate)
    return 0


def _cmd_estimate_line(store, args) -> int:
    line = services.add_estimate_line(
        store, args.estimate_id, args.kind, args.description, qty=args.qty,
        warranty_eligible=not args.no_warranty, **_line_kwargs(args))
    _created("Estimate line", line)
    return 0


def _cmd_estimates(store, args) -> int:
    rows = services.list_estimates(store, **_opt_kwargs(args, {
        "work_order_id": "work_order_id", "status": "status"}))
    _print_table(rows, ["id", "work_order_id", "status", "valid_until",
                        "discount_bps", "total_cents"])
    return 0


def _cmd_estimate(store, args) -> int:
    _print_any(services.get_estimate(store, args.estimate_id))
    return 0


def _cmd_estimate_status(store, args) -> int:
    estimate = services.set_estimate_status(
        store, args.estimate_id, args.status,
        **_opt_kwargs(args, {"on_date": "on_date"}))
    _print_record(f"Estimate {args.estimate_id} updated.", estimate)
    return 0


def _cmd_approve_estimate(store, args) -> int:
    estimate = services.approve_estimate(
        store, args.estimate_id, **_opt_kwargs(args, {"on_date": "on_date"}))
    _print_record(f"Estimate {args.estimate_id} approved.", estimate)
    return 0


def _cmd_bill(store, args) -> int:
    charge = services.bill_work_order(
        store, args.work_order_id, args.due_date,
        **_opt_kwargs(args, {"discount_bps": "discount_bps",
                             "on_date": "on_date"}))
    _created("Charge", charge)
    return 0


def _cmd_add_charge(store, args) -> int:
    charge = services.create_charge(
        store, args.customer_id, args.kind, args.description, args.amount,
        args.due_date, taxable=not args.no_tax)
    _created("Charge", charge)
    return 0


def _cmd_charges(store, args) -> int:
    rows = services.list_charges(store, **_opt_kwargs(args, {
        "customer_id": "customer_id", "status": "status"}))
    _print_table(rows, ["id", "customer_id", "work_order_id", "kind",
                        "description", "total_cents", "paid_cents",
                        "balance_cents", "due_date", "status"])
    return 0


def _cmd_charge(store, args) -> int:
    _print_any(services.get_charge(store, args.charge_id))
    return 0


def _cmd_pay(store, args) -> int:
    payment = services.record_payment(
        store, args.charge_id, args.payment_date or _today(), args.amount,
        method=args.method, reference=args.reference)
    _created("Payment", payment)
    charge = services.get_charge(store, args.charge_id)
    if isinstance(charge, dict) and "balance_cents" in charge:
        print(f"Charge {args.charge_id} balance: "
              f"{format_money(charge['balance_cents'])} "
              f"({charge.get('status', '')})")
    return 0


def _cmd_void_payment(store, args) -> int:
    result = services.void_payment(store, args.payment_id)
    print(f"Payment {args.payment_id} voided.")
    if isinstance(result, dict) and result:
        _print_any(result)
    return 0


def _cmd_void_charge(store, args) -> int:
    result = services.void_charge(store, args.charge_id)
    print(f"Charge {args.charge_id} voided.")
    if isinstance(result, dict) and result:
        _print_any(result)
    return 0


def _cmd_payments(store, args) -> int:
    rows = services.list_payments(
        store, **_opt_kwargs(args, {"charge_id": "charge_id"}))
    _print_table(rows, ["id", "charge_id", "payment_date", "amount_cents",
                        "method", "reference", "voided"])
    return 0


def _cmd_warranties(store, args) -> int:
    rows = services.list_warranties(store, **_opt_kwargs(args, {
        "vehicle_id": "vehicle_id", "status": "status"}))
    _print_table(rows, ["id", "vehicle_id", "work_order_id", "description",
                        "starts_on", "expires_on", "odometer_limit_km", "status"])
    return 0


def _cmd_claim_warranty(store, args) -> int:
    warranty = services.claim_warranty(
        store, args.warranty_id, args.claim_notes,
        **_opt_kwargs(args, {"on_date": "on_date",
                             "odometer_km": "odometer_km"}))
    _print_record(f"Warranty {args.warranty_id} claimed.", warranty)
    return 0


def _cmd_expire_warranties(store, args) -> int:
    result = services.expire_warranties(store, args.on_date or _today())
    if isinstance(result, dict):
        _print_any(result)
    else:
        print(f"Expired warranties: {result}")
    return 0


def _cmd_record_service(store, args) -> int:
    record = services.record_service(
        store, args.vehicle_id, args.service_kind,
        args.performed_on or _today(), notes=args.notes,
        **_opt_kwargs(args, {
            "odometer_km": "odometer_km", "next_due_on": "next_due_on",
            "next_due_km": "next_due_km", "work_order_id": "work_order_id"}))
    _created("Service record", record)
    return 0


def _cmd_service_records(store, args) -> int:
    rows = services.list_service_records(
        store, **_opt_kwargs(args, {"vehicle_id": "vehicle_id"}))
    _print_table(rows, ["id", "vehicle_id", "service_kind", "performed_on",
                        "odometer_km", "next_due_on", "next_due_km", "notes"])
    return 0


def _cmd_service_due(store, args) -> int:
    rows = services.service_due(
        store, args.on_date or _today(),
        **_opt_kwargs(args, {"within_days": "within_days"}))
    _print_any(rows)
    return 0


def _cmd_dashboard(store, args) -> int:
    _print_any(reports.dashboard(
        store, **_opt_kwargs(args, {"on_date": "on_date"})))
    return 0


def _cmd_reports(store, args) -> int:
    kind = args.report
    if kind == "pipeline":
        result = reports.work_order_pipeline(store)
    elif kind == "workload":
        result = reports.mechanic_workload(
            store, **_opt_kwargs(args, {"on_date": "on_date"}))
    elif kind in ("bays", "revenue"):
        end = args.end_date or _today()
        start = args.start_date or (
            date.fromisoformat(end) - timedelta(days=29)).isoformat()
        func = reports.bay_utilization if kind == "bays" else reports.revenue_report
        result = func(store, start, end)
    elif kind == "arrears":
        result = reports.arrears_report(
            store, **_opt_kwargs(args, {"on_date": "on_date"}))
    elif kind == "parts":
        result = reports.parts_report(store)
    elif kind == "statement":
        if args.customer_id is None:
            raise GarageError("reports statement requires --customer-id")
        result = reports.customer_statement(store, args.customer_id)
    elif kind == "vehicle-history":
        if args.vehicle_id is None:
            raise GarageError("reports vehicle-history requires --vehicle-id")
        result = reports.vehicle_history(store, args.vehicle_id)
    elif kind == "warranty":
        result = reports.warranty_report(
            store, **_opt_kwargs(args, {"on_date": "on_date"}))
    else:  # pragma: no cover - argparse choices guard this
        raise GarageError(f"unknown report: {kind}")
    _print_any(result)
    return 0


def _cmd_export_csv(store, args) -> int:
    if args.table == "all":
        if not args.output:
            raise GarageError("export-csv all requires --output DIRECTORY")
        out_dir = Path(args.output)
        out_dir.mkdir(parents=True, exist_ok=True)
        for table, text in export_all(store).items():
            (out_dir / f"{table}.csv").write_text(text, encoding="utf-8")
            print(f"Wrote {out_dir / (table + '.csv')}")
        return 0
    text = export_csv(store, args.table)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}")
    else:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def _cmd_import_csv(store, args) -> int:
    try:
        if args.input:
            text = Path(args.input).read_bytes().decode("utf-8-sig")
        elif hasattr(sys.stdin, "buffer"):
            text = sys.stdin.buffer.read().decode("utf-8-sig")
        else:
            text = sys.stdin.read()
    except UnicodeDecodeError:
        raise GarageError("CSV input must be UTF-8 text") from None
    count = import_csv(store, args.table, text)
    print(f"Imported {count} row(s) into {args.table}.")
    return 0


def _cmd_serve(store, args) -> int:
    # Imported lazily so plain CLI use never pays for (or breaks on) web code.
    from .web import serve

    store.close()  # the web layer opens its own connections per request
    try:
        serve(args.db, host=args.host, port=args.port, token=args.token)
    except KeyboardInterrupt:
        print("\nServer stopped.")
    return 0


# ---------------------------------------------------------------------------
# Parser construction
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="garagedesk",
        description="GarageDesk Pro - local-first management for small "
                    "auto workshops.")
    parser.add_argument("--db", default="garagedesk.db", metavar="PATH",
                        help="SQLite database path (default: garagedesk.db); "
                             "must come before the subcommand")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    def add(name, handler, help_text):
        cmd = sub.add_parser(name, help=help_text, description=help_text)
        cmd.set_defaults(handler=handler)
        return cmd

    add("init", _cmd_init, "Create the database and show seeded settings")
    add("demo", _cmd_demo, "Load fictional demo data (empty database only)")
    add("settings", _cmd_settings, "Show all settings")
    cmd = add("set-setting", _cmd_set_setting, "Update one setting")
    cmd.add_argument("key", help="setting key, e.g. tax_rate_bps")
    cmd.add_argument("value", help="new value")

    cmd = add("add-customer", _cmd_add_customer, "Add a customer")
    cmd.add_argument("--name", "--full-name", dest="name", required=True,
                     help="full name")
    cmd.add_argument("--kind", default="private",
                     help="private, business, or fleet (default: private)")
    cmd.add_argument("--email", default="")
    cmd.add_argument("--phone", default="")
    cmd.add_argument("--address", default="")
    cmd.add_argument("--tax-id", default="")
    cmd.add_argument("--notes", default="")

    cmd = add("customers", _cmd_customers, "List customers")
    cmd.add_argument("--kind", help="only this kind")
    cmd.add_argument("--active-only", action="store_true")

    cmd = add("add-vehicle", _cmd_add_vehicle, "Add a vehicle")
    cmd.add_argument("--customer-id", type=int, required=True)
    cmd.add_argument("--plate", required=True, help="license plate")
    cmd.add_argument("--make", default="")
    cmd.add_argument("--model", default="")
    cmd.add_argument("--year", type=int)
    cmd.add_argument("--vin", default="")
    cmd.add_argument("--fuel", default="")
    cmd.add_argument("--odometer-km", type=int, default=0)
    cmd.add_argument("--notes", default="")

    cmd = add("vehicles", _cmd_vehicles, "List vehicles")
    cmd.add_argument("--customer-id", type=int)
    cmd.add_argument("--active-only", action="store_true")

    cmd = add("add-mechanic", _cmd_add_mechanic, "Add a mechanic")
    cmd.add_argument("--name", "--full-name", dest="name", required=True)
    cmd.add_argument("--role", default="mechanic",
                     help="mechanic, senior, electrician, diagnostician, "
                          "or apprentice")
    cmd.add_argument("--email", default="")
    cmd.add_argument("--phone", default="")
    cmd.add_argument("--hourly-rate",
                     help="hourly rate in major units, e.g. 250.00 "
                          "(default: settings labor rate)")

    cmd = add("mechanics", _cmd_mechanics, "List mechanics")
    cmd.add_argument("--active-only", action="store_true")

    cmd = add("add-bay", _cmd_add_bay, "Add a workshop bay")
    cmd.add_argument("--name", required=True)
    cmd.add_argument("--kind", default="lift",
                     help="lift, pit, flat, alignment, or diagnostics")

    cmd = add("bays", _cmd_bays, "List bays")
    cmd.add_argument("--active-only", action="store_true")

    cmd = add("add-part", _cmd_add_part, "Add a part to inventory")
    cmd.add_argument("--sku", required=True)
    cmd.add_argument("--name", required=True)
    cmd.add_argument("--category", default="")
    cmd.add_argument("--unit-cost", default="0", help="major units, e.g. 40.00")
    cmd.add_argument("--unit-price", default="0", help="major units, e.g. 65.00")
    cmd.add_argument("--stock-qty", type=int, default=0)
    cmd.add_argument("--reorder-level", type=int)
    cmd.add_argument("--supplier", default="")

    cmd = add("parts", _cmd_parts, "List parts")
    cmd.add_argument("--active-only", action="store_true")
    cmd.add_argument("--low-stock-only", "--low-stock", dest="low_stock_only",
                     action="store_true", help="only parts at/below reorder level")

    cmd = add("adjust-stock", _cmd_adjust_stock, "Adjust part stock by a delta")
    cmd.add_argument("part_id", type=int)
    cmd.add_argument("delta_qty", type=int, help="signed quantity change")
    cmd.add_argument("--reason", required=True, help="reason for the movement")
    cmd.add_argument("--moved-on", "--date", dest="moved_on",
                     help="YYYY-MM-DD (default: today)")
    cmd.add_argument("--notes", default="")

    cmd = add("add-appointment", _cmd_add_appointment, "Book an appointment")
    cmd.add_argument("--vehicle-id", type=int, required=True)
    cmd.add_argument("--starts-at", required=True,
                     help="'YYYY-MM-DD HH:MM'")
    cmd.add_argument("--ends-at", required=True, help="'YYYY-MM-DD HH:MM'")
    cmd.add_argument("--mechanic-id", type=int)
    cmd.add_argument("--bay-id", type=int)
    cmd.add_argument("--service-kind", default="other",
                     help="oil, brakes, tires, battery, inspection, timing, "
                          "coolant, or other")
    cmd.add_argument("--description", default="")
    cmd.add_argument("--notes", default="")

    cmd = add("appointments", _cmd_appointments, "List appointments")
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")
    cmd.add_argument("--status")
    cmd.add_argument("--mechanic-id", type=int)
    cmd.add_argument("--bay-id", type=int)
    cmd.add_argument("--vehicle-id", type=int)

    cmd = add("appointment-status", _cmd_appointment_status,
              "Change an appointment status")
    cmd.add_argument("appointment_id", type=int)
    cmd.add_argument("status", help="booked, checked_in, cancelled, no_show, "
                                    "or completed")

    cmd = add("add-work-order", _cmd_add_work_order, "Open a work order")
    cmd.add_argument("--vehicle-id", type=int, required=True)
    cmd.add_argument("--complaint", default="")
    cmd.add_argument("--mechanic-id", type=int)
    cmd.add_argument("--bay-id", type=int)
    cmd.add_argument("--appointment-id", type=int)
    cmd.add_argument("--odometer-in-km", type=int)
    cmd.add_argument("--promised-on", help="YYYY-MM-DD")
    cmd.add_argument("--opened-on", help="YYYY-MM-DD (default: today)")
    cmd.add_argument("--notes", default="")

    cmd = add("work-orders", _cmd_work_orders, "List work orders")
    cmd.add_argument("--status")
    cmd.add_argument("--vehicle-id", type=int)
    cmd.add_argument("--mechanic-id", type=int)

    cmd = add("work-order", _cmd_work_order, "Show one work order with lines")
    cmd.add_argument("work_order_id", type=int)

    cmd = add("wo-status", _cmd_wo_status, "Change a work order status")
    cmd.add_argument("work_order_id", type=int)
    cmd.add_argument("status",
                     help="open, diagnosing, awaiting_approval, approved, "
                          "in_progress, quality_check, ready, delivered, "
                          "or cancelled")
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")
    cmd.add_argument("--odometer-out-km", type=int,
                     help="odometer at delivery (with status delivered)")

    cmd = add("assign", _cmd_assign, "Assign mechanic and/or bay to a work order")
    cmd.add_argument("work_order_id", type=int)
    cmd.add_argument("--mechanic-id", type=int)
    cmd.add_argument("--bay-id", type=int)

    def line_args(cmd, with_warranty: bool):
        cmd.add_argument("--kind", required=True,
                         help="labor, part, service, or other")
        cmd.add_argument("--description", required=True)
        cmd.add_argument("--qty", default="1",
                         help="quantity, up to 3 decimals (default: 1)")
        cmd.add_argument("--unit-price",
                         help="major units; defaults depend on kind/part/mechanic")
        cmd.add_argument("--part-id", type=int)
        cmd.add_argument("--mechanic-id", type=int)
        if with_warranty:
            cmd.add_argument("--no-warranty", action="store_true",
                             help="line is not covered by the work-order warranty")

    cmd = add("add-line", _cmd_add_line, "Add a line to a work order")
    cmd.add_argument("work_order_id", type=int)
    line_args(cmd, with_warranty=True)

    cmd = add("remove-line", _cmd_remove_line,
              "Remove a work order line (restores part stock)")
    cmd.add_argument("line_id", type=int)

    cmd = add("lines", _cmd_lines, "List lines of a work order")
    cmd.add_argument("work_order_id", type=int)

    cmd = add("add-estimate", _cmd_add_estimate, "Create an estimate")
    cmd.add_argument("work_order_id", type=int)
    cmd.add_argument("--valid-until", help="YYYY-MM-DD")
    cmd.add_argument("--discount-bps", type=int, default=0,
                     help="discount in basis points (100 = 1%%)")
    cmd.add_argument("--notes", default="")

    cmd = add("estimate-line", _cmd_estimate_line, "Add a line to an estimate")
    cmd.add_argument("estimate_id", type=int)
    line_args(cmd, with_warranty=True)

    cmd = add("estimates", _cmd_estimates, "List estimates")
    cmd.add_argument("--work-order-id", type=int)
    cmd.add_argument("--status")

    cmd = add("estimate", _cmd_estimate, "Show one estimate with totals")
    cmd.add_argument("estimate_id", type=int)

    cmd = add("estimate-status", _cmd_estimate_status,
              "Change an estimate status")
    cmd.add_argument("estimate_id", type=int)
    cmd.add_argument("status", help="draft, sent, approved, rejected, or expired")
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")

    cmd = add("approve-estimate", _cmd_approve_estimate,
              "Approve an estimate and copy its lines to the work order")
    cmd.add_argument("estimate_id", type=int)
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")

    cmd = add("bill", _cmd_bill, "Bill a ready/delivered work order")
    cmd.add_argument("work_order_id", type=int)
    cmd.add_argument("--due-date", required=True, help="YYYY-MM-DD")
    cmd.add_argument("--discount-bps", type=int,
                     help="discount in basis points (100 = 1%%); default: "
                          "the approved estimate's discount")
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")

    cmd = add("add-charge", _cmd_add_charge, "Create a manual charge")
    cmd.add_argument("--customer-id", type=int, required=True)
    cmd.add_argument("--kind", required=True,
                     help="service or other (work_order charges come "
                          "from the bill command)")
    cmd.add_argument("--description", required=True)
    cmd.add_argument("--amount", required=True, help="major units, e.g. 120.50")
    cmd.add_argument("--due-date", required=True, help="YYYY-MM-DD")
    cmd.add_argument("--no-tax", action="store_true",
                     help="do not add tax on top of the amount")

    cmd = add("charges", _cmd_charges, "List charges")
    cmd.add_argument("--customer-id", type=int)
    cmd.add_argument("--status", help="unpaid, partial, paid, or void")

    cmd = add("charge", _cmd_charge, "Show one charge with balance")
    cmd.add_argument("charge_id", type=int)

    cmd = add("pay", _cmd_pay, "Record a payment against a charge")
    cmd.add_argument("charge_id", type=int)
    cmd.add_argument("--amount", required=True, help="major units, e.g. 120.50")
    cmd.add_argument("--payment-date", "--date", dest="payment_date",
                     help="YYYY-MM-DD (default: today)")
    cmd.add_argument("--method", default="cash",
                     help="cash, card, transfer, check, or other")
    cmd.add_argument("--reference", default="")

    cmd = add("void-payment", _cmd_void_payment, "Void a payment")
    cmd.add_argument("payment_id", type=int)

    cmd = add("void-charge", _cmd_void_charge, "Void a charge")
    cmd.add_argument("charge_id", type=int)

    cmd = add("payments", _cmd_payments, "List payments")
    cmd.add_argument("--charge-id", type=int)

    cmd = add("warranties", _cmd_warranties, "List warranties")
    cmd.add_argument("--vehicle-id", type=int)
    cmd.add_argument("--status", help="active, claimed, expired, or void")

    cmd = add("claim-warranty", _cmd_claim_warranty, "Claim a warranty")
    cmd.add_argument("warranty_id", type=int)
    cmd.add_argument("--claim-notes", "--notes", dest="claim_notes",
                     default="Claimed", help="what was claimed")
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")
    cmd.add_argument("--odometer-km", type=int)

    cmd = add("expire-warranties", _cmd_expire_warranties,
              "Expire warranties past their expiry date")
    cmd.add_argument("--on-date", "--date", dest="on_date",
                     help="YYYY-MM-DD (default: today)")

    cmd = add("record-service", _cmd_record_service, "Record a performed service")
    cmd.add_argument("--vehicle-id", type=int, required=True)
    cmd.add_argument("--service-kind", required=True,
                     help="oil, brakes, tires, battery, inspection, timing, "
                          "coolant, or other")
    cmd.add_argument("--performed-on", "--date", dest="performed_on",
                     help="YYYY-MM-DD (default: today)")
    cmd.add_argument("--odometer-km", type=int)
    cmd.add_argument("--next-due-on", help="YYYY-MM-DD")
    cmd.add_argument("--next-due-km", type=int)
    cmd.add_argument("--work-order-id", type=int)
    cmd.add_argument("--notes", default="")

    cmd = add("service-records", _cmd_service_records, "List service records")
    cmd.add_argument("--vehicle-id", type=int)

    cmd = add("service-due", _cmd_service_due, "List services due soon/overdue")
    cmd.add_argument("--on-date", "--date", dest="on_date",
                     help="YYYY-MM-DD (default: today)")
    cmd.add_argument("--within-days", type=int,
                     help="look-ahead window (default: settings value)")

    cmd = add("dashboard", _cmd_dashboard, "Show the workshop dashboard")
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")

    cmd = add("reports", _cmd_reports, "Run a report")
    cmd.add_argument("report", choices=[
        "pipeline", "workload", "bays", "revenue", "arrears", "parts",
        "statement", "vehicle-history", "warranty"])
    cmd.add_argument("--on-date", "--date", dest="on_date", help="YYYY-MM-DD")
    cmd.add_argument("--start-date", "--start", dest="start_date",
                     help="YYYY-MM-DD (bays/revenue; default: 29 days before end)")
    cmd.add_argument("--end-date", "--end", dest="end_date",
                     help="YYYY-MM-DD (bays/revenue; default: today)")
    cmd.add_argument("--customer-id", type=int, help="for statement")
    cmd.add_argument("--vehicle-id", type=int, help="for vehicle-history")

    cmd = add("export-csv", _cmd_export_csv,
              "Export a table as CSV (or 'all' into a directory)")
    cmd.add_argument("table", help="table name, or 'all'")
    cmd.add_argument("--output", "-o", help="output file (directory for 'all'); "
                                            "default: stdout")

    cmd = add("import-csv", _cmd_import_csv, "Import a table from CSV")
    cmd.add_argument("table", help="table name")
    cmd.add_argument("--input", "-i", help="input file (default: stdin)")

    cmd = add("serve", _cmd_serve, "Serve the local web interface")
    cmd.add_argument("--host", default="127.0.0.1")
    cmd.add_argument("--port", type=int, default=8765)
    cmd.add_argument("--token",
                     help="access token (default: GARAGEDESK_TOKEN env or "
                          "generated and printed)")

    return parser


def main(argv=None) -> int:
    """CLI entry point; returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    store = None
    try:
        store = Store(args.db)
        return args.handler(store, args)
    except GarageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except OverflowError:
        print("Error: numeric value is too large", file=sys.stderr)
        return 1
    except sqlite3.OperationalError as exc:
        print(f"Error: database error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:
                pass


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
