"""Command-line interface for RepairDesk Pro.

Usage::

    python -m repairdesk --db PATH [--json] <command> [args]

Money arguments are decimal strings (``49.90``) and are converted to
integer cents before they reach the service layer. Dates are ISO
``YYYY-MM-DD``. Exit codes: 0 on success, 2 on a validation or domain
error (message on stderr). Standard library only.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from . import __version__
from .errors import RepairDeskError

MAX_MONEY_CENTS = 100_000_000
_MONEY_RE = re.compile(r"^(\d{1,9})(?:\.(\d{1,2}))?$")
_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

PRIORITIES = ("low", "normal", "high", "urgent")
STATUSES = (
    "received",
    "diagnosing",
    "awaiting_approval",
    "in_repair",
    "quality_check",
    "ready",
    "delivered",
    "cancelled",
)
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
EXPORT_KINDS = ("customers", "technicians", "parts", "payments")
REPORT_KINDS = ("dashboard", "arrears", "overdue", "workload", "low-stock")


# --------------------------------------------------------------------------
# Argument value parsers (raise argparse.ArgumentTypeError -> exit code 2)
# --------------------------------------------------------------------------

def parse_money(value: str) -> int:
    """Parse a non-negative decimal string into integer cents.

    Accepts ``12``, ``12.5`` and ``12.50``. Rejects signs, thousands
    separators, more than two decimal places, and amounts above the
    documented per-amount bound of 100,000,000 cents.
    """
    if not isinstance(value, str):
        raise argparse.ArgumentTypeError(f"invalid amount: {value!r}")
    match = _MONEY_RE.match(value.strip())
    if not match:
        raise argparse.ArgumentTypeError(
            "invalid amount: use a non-negative decimal "
            "with at most two decimal places, e.g. 49.90"
        )
    cents = int(match.group(1)) * 100
    if match.group(2):
        cents += int(match.group(2).ljust(2, "0"))
    if cents > MAX_MONEY_CENTS:
        raise argparse.ArgumentTypeError(
            f"amount exceeds the maximum of {format_money(MAX_MONEY_CENTS)}"
        )
    return cents


def format_money(cents: Any) -> str:
    """Format integer cents as a decimal string (``4990`` -> ``49.90``)."""
    try:
        value = int(cents)
    except (TypeError, ValueError):
        return str(cents)
    sign = "-" if value < 0 else ""
    value = abs(value)
    return f"{sign}{value // 100}.{value % 100:02d}"


def parse_date(value: str) -> str:
    """Validate an ISO ``YYYY-MM-DD`` date, returning it unchanged."""
    try:
        parsed = _dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            f"invalid date {value!r}: use YYYY-MM-DD"
        ) from None
    if parsed.isoformat() != value:
        raise argparse.ArgumentTypeError(
            f"invalid date {value!r}: use YYYY-MM-DD"
        )
    return value


def parse_period(value: str) -> str:
    """Validate a ``YYYY-MM`` reporting period."""
    if not _PERIOD_RE.match(value or ""):
        raise argparse.ArgumentTypeError(
            f"invalid period {value!r}: use YYYY-MM"
        )
    return value


MAX_ID = 9_223_372_036_854_775_807  # SQLite INTEGER (int64) maximum


def _parse_bounded_int(value: str) -> int:
    text = str(value).strip()
    digits = text.lstrip("+-").lstrip("0") or "0"
    if len(digits) > 19:
        raise argparse.ArgumentTypeError("integer is too large")
    try:
        number = int(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            f"invalid integer: {str(value)[:32]!r}"
        ) from None
    if abs(number) > MAX_ID:
        raise argparse.ArgumentTypeError("integer is too large")
    return number


def parse_positive_int(value: str) -> int:
    number = _parse_bounded_int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError(
            f"must be a positive integer: {str(value)[:32]!r}")
    return number


def parse_nonnegative_int(value: str) -> int:
    number = _parse_bounded_int(value)
    if number < 0:
        raise argparse.ArgumentTypeError(
            f"must not be negative: {str(value)[:32]!r}")
    return number


def parse_port(value: str) -> int:
    number = _parse_bounded_int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError(
            f"port must be between 1 and 65535: {str(value)[:32]!r}")
    return number


def _today() -> str:
    return _dt.date.today().isoformat()


def _current_period() -> str:
    return _dt.date.today().strftime("%Y-%m")


# --------------------------------------------------------------------------
# Rendering helpers (tolerant of dict / dataclass / row / scalar results)
# --------------------------------------------------------------------------

def normalize(value: Any) -> Any:
    """Convert service results into plain JSON-friendly structures."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return normalize(dataclasses.asdict(value))
    keys = getattr(value, "keys", None)  # sqlite3.Row and friends
    if callable(keys):
        try:
            return {str(k): normalize(value[k]) for k in keys()}
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        return {
            str(k): normalize(v)
            for k, v in vars(value).items()
            if not k.startswith("_")
        }
    return str(value)


def _display(key: str, value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key.endswith("_cents") and isinstance(value, int):
        return f"{value} ({format_money(value)})"
    text = str(value)
    return text if text else "-"


def _print_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("(none)")
        return
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    cells = [[_display(col, row.get(col)) for col in columns] for row in rows]
    widths = [
        max(len(columns[i]), *(len(row[i]) for row in cells))
        for i in range(len(columns))
    ]

    def line(values: Sequence[str]) -> str:
        return "  ".join(v.ljust(widths[i]) for i, v in enumerate(values)).rstrip()

    print(line(columns))
    print(line(["-" * w for w in widths]))
    for row in cells:
        print(line(row))


def _print_value(value: Any, indent: int = 0) -> None:
    pad = "  " * indent
    value = normalize(value)
    if isinstance(value, dict):
        if not value:
            print(f"{pad}(empty)")
            return
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                print(f"{pad}{key}:")
                _print_value(item, indent + 1)
            else:
                print(f"{pad}{key}: {_display(key, item)}")
    elif isinstance(value, list):
        if not value:
            print(f"{pad}(none)")
        elif all(isinstance(item, dict) for item in value):
            if indent:
                for item in value:
                    _print_value(item, indent)
                    print(f"{pad}---")
            else:
                _print_table(value)
        else:
            for item in value:
                if isinstance(item, (dict, list)):
                    _print_value(item, indent)
                else:
                    print(f"{pad}- {item}")
    else:
        print(f"{pad}{value}")


def emit(value: Any, *, as_json: bool, label: str | None = None) -> None:
    """Print a command result as JSON or human-readable text."""
    data = normalize(value)
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
        return
    if label and isinstance(data, int) and not isinstance(data, bool):
        print(f"{label} id: {data}")
        return
    if label and data is None:
        print(label)
        return
    if label and isinstance(data, str):
        print(f"{label}: {data}" if data else label)
        return
    _print_value(data)


# --------------------------------------------------------------------------
# Store access
# --------------------------------------------------------------------------

def _open_store(db_path: str) -> Any:
    from .store import Store

    store = Store(db_path)
    init_schema = getattr(store, "init_schema", None)
    if callable(init_schema):
        init_schema()
    return store


def _close_store(store: Any) -> None:
    close = getattr(store, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _connection(store: Any) -> Any:
    for attr in ("conn", "connection", "db", "_conn", "_connection"):
        conn = getattr(store, attr, None)
        if conn is not None and hasattr(conn, "execute"):
            return conn
    return None


def _list_rows(store: Any, table: str) -> list[dict[str, Any]]:
    """List rows for an entity table.

    Prefers a ``list_<table>`` helper on the services module or the
    store when one exists; otherwise reads the table directly. Table
    names come from a fixed internal allow-list, never from user input.
    """
    if table not in {"customers", "technicians", "devices", "parts", "tickets"}:
        raise RepairDeskError(f"unknown list target: {table}")
    from . import services

    for owner in (services, store):
        fn = getattr(owner, f"list_{table}", None)
        if callable(fn):
            try:
                if owner is services:
                    rows = fn(store)
                else:
                    # Ask for archived rows too when supported; the CLI
                    # applies the --include-archived filter itself.
                    try:
                        rows = fn(include_archived=True)
                    except TypeError:
                        rows = fn()
            except TypeError:
                continue
            return [normalize(r) for r in rows]
    conn = _connection(store)
    if conn is None:
        raise RepairDeskError(
            f"cannot list {table}: store exposes no list helper or connection"
        )
    cursor = conn.execute(f"SELECT * FROM {table} ORDER BY id")  # noqa: S608
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _filter_archived(rows: list[dict[str, Any]], include: bool) -> list[dict[str, Any]]:
    if include:
        return rows
    return [r for r in rows if not r.get("archived")]


def _wants_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False) or getattr(args, "json_cmd", False))


# --------------------------------------------------------------------------
# Command handlers. Each takes (args, store) and returns an exit code.
# --------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace, store: Any) -> int:
    emit({"database": args.db, "status": "initialized"},
         as_json=_wants_json(args))
    return 0


def cmd_demo(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.seed_demo(store)
    if result is None:
        emit("demo data seeded", as_json=_wants_json(args))
    else:
        emit(result, as_json=_wants_json(args), label="demo")
    return 0


def cmd_dashboard(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    emit(reports.dashboard(store, args.as_of or _today()),
         as_json=_wants_json(args))
    return 0


def cmd_customer_add(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.add_customer(
        store, name=args.name, email=args.email or "", phone=args.phone or ""
    )
    emit(result, as_json=_wants_json(args), label="customer")
    return 0


def cmd_customer_list(args: argparse.Namespace, store: Any) -> int:
    rows = _filter_archived(_list_rows(store, "customers"), args.include_archived)
    emit(rows, as_json=_wants_json(args))
    return 0


def cmd_customer_archive(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.archive_customer(store, args.id)
    emit(result if result is not None else f"customer {args.id} archived",
         as_json=_wants_json(args))
    return 0


def cmd_technician_add(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.add_technician(
        store,
        name=args.name,
        specialty=args.specialty or "",
        max_open_tickets=args.max_open_tickets,
    )
    emit(result, as_json=_wants_json(args), label="technician")
    return 0


def cmd_technician_list(args: argparse.Namespace, store: Any) -> int:
    rows = _filter_archived(_list_rows(store, "technicians"), args.include_archived)
    emit(rows, as_json=_wants_json(args))
    return 0


def cmd_technician_archive(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.archive_technician(store, args.id)
    emit(result if result is not None else f"technician {args.id} archived",
         as_json=_wants_json(args))
    return 0


def cmd_device_add(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.add_device(
        store,
        customer_id=args.customer_id,
        kind=args.kind,
        brand=args.brand,
        model=args.model,
        serial=args.serial or "",
    )
    emit(result, as_json=_wants_json(args), label="device")
    return 0


def cmd_device_list(args: argparse.Namespace, store: Any) -> int:
    rows = _filter_archived(_list_rows(store, "devices"), args.include_archived)
    if args.customer_id is not None:
        rows = [r for r in rows if r.get("customer_id") == args.customer_id]
    emit(rows, as_json=_wants_json(args))
    return 0


def cmd_device_archive(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.archive_device(store, args.id)
    emit(result if result is not None else f"device {args.id} archived",
         as_json=_wants_json(args))
    return 0


def cmd_part_add(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.add_part(
        store,
        sku=args.sku,
        name=args.name,
        unit_price_cents=args.price,
        stock_qty=args.stock,
        reorder_level=args.reorder_level,
    )
    emit(result, as_json=_wants_json(args), label="part")
    return 0


def cmd_part_list(args: argparse.Namespace, store: Any) -> int:
    rows = _filter_archived(_list_rows(store, "parts"), args.include_archived)
    emit(rows, as_json=_wants_json(args))
    return 0


def cmd_part_archive(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.archive_part(store, args.id)
    emit(result if result is not None else f"part {args.id} archived",
         as_json=_wants_json(args))
    return 0


def cmd_part_restock(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.restock_part(store, args.id, args.qty)
    emit(result if result is not None else f"part {args.id} restocked by {args.qty}",
         as_json=_wants_json(args))
    return 0


def cmd_part_low_stock(args: argparse.Namespace, store: Any) -> int:
    from . import services

    emit(services.low_stock(store), as_json=_wants_json(args))
    return 0


def cmd_ticket_open(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.open_ticket(
        store,
        device_id=args.device_id,
        issue=args.issue,
        priority=args.priority,
        received_on=args.received_on or _today(),
        due_on=args.due_on,
        technician_id=args.technician_id,
        warranty_days=args.warranty_days,
    )
    emit(result, as_json=_wants_json(args), label="ticket")
    return 0


def cmd_ticket_list(args: argparse.Namespace, store: Any) -> int:
    rows = _list_rows(store, "tickets")
    if args.status:
        rows = [r for r in rows if r.get("status") == args.status]
    if args.technician_id is not None:
        rows = [r for r in rows if r.get("technician_id") == args.technician_id]
    if args.device_id is not None:
        rows = [r for r in rows if r.get("device_id") == args.device_id]
    emit(rows, as_json=_wants_json(args))
    return 0


def cmd_ticket_show(args: argparse.Namespace, store: Any) -> int:
    from . import services

    emit(services.ticket_detail(store, args.id), as_json=_wants_json(args))
    return 0


def cmd_ticket_assign(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.assign_ticket(store, args.id, args.technician_id)
    emit(result if result is not None
         else f"ticket {args.id} assigned to technician {args.technician_id}",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_status(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.change_status(
        store, args.id, args.new_status, args.on or _today()
    )
    emit(result if result is not None
         else f"ticket {args.id} status: {args.new_status}",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_estimate(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.set_estimate(store, args.id, args.amount)
    emit(result if result is not None
         else f"ticket {args.id} estimate: {format_money(args.amount)}",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_estimate_approve(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.approve_estimate(store, args.id)
    emit(result if result is not None else f"ticket {args.id} estimate approved",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_labor(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.set_labor(store, args.id, args.amount)
    emit(result if result is not None
         else f"ticket {args.id} labor: {format_money(args.amount)}",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_part_add(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.add_part_to_ticket(store, args.id, args.part_id, args.qty)
    emit(result if result is not None
         else f"ticket {args.id}: added part {args.part_id} x{args.qty}",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_part_remove(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.remove_part_from_ticket(store, args.id, args.part_id)
    emit(result if result is not None
         else f"ticket {args.id}: removed part {args.part_id}",
         as_json=_wants_json(args))
    return 0


def cmd_ticket_pay(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.record_payment(
        store,
        ticket_id=args.id,
        amount_cents=args.amount,
        paid_on=args.paid_on or _today(),
        method=args.method,
        note=args.note or "",
    )
    emit(result, as_json=_wants_json(args), label="payment")
    return 0


def cmd_ticket_warranty_claim(args: argparse.Namespace, store: Any) -> int:
    from . import services

    result = services.warranty_claim(
        store, args.id, args.claim_on or _today(), args.issue or ""
    )
    emit(result, as_json=_wants_json(args), label="warranty ticket")
    return 0


def cmd_overdue(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    emit(reports.overdue(store, args.as_of or _today()),
         as_json=_wants_json(args))
    return 0


def cmd_arrears(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    emit(reports.arrears(store), as_json=_wants_json(args))
    return 0


def cmd_workload(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    emit(reports.workload(store, args.as_of or _today()),
         as_json=_wants_json(args))
    return 0


def cmd_revenue(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    emit(reports.revenue(store, args.period or _current_period()),
         as_json=_wants_json(args))
    return 0


def cmd_turnaround(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    emit(reports.turnaround(store, args.period or _current_period()),
         as_json=_wants_json(args))
    return 0


def _refuse_out_is_db(args: argparse.Namespace) -> None:
    """Refuse --out paths that resolve to the database file itself."""
    if not getattr(args, "out", None):
        return
    out = Path(args.out).expanduser().resolve()
    db = Path(args.db).expanduser().resolve()
    sidecars = {
        db,
        Path(str(db) + "-wal"),
        Path(str(db) + "-shm"),
        Path(str(db) + "-journal"),
    }
    if out in sidecars:
        raise RepairDeskError(
            "refusing to write output over the database file")


def cmd_report(args: argparse.Namespace, store: Any) -> int:
    from . import reports

    as_of = args.as_of or _today()
    try:
        text = reports.render_markdown(store, args.kind, as_of)
    except RepairDeskError:
        # Accept both "low-stock" (CLI spelling) and "low_stock".
        alternate = args.kind.replace("-", "_")
        if alternate == args.kind:
            raise
        text = reports.render_markdown(store, alternate, as_of)
    if not isinstance(text, str):
        text = str(text)
    if args.out:
        _refuse_out_is_db(args)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"report written to {args.out}")
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def cmd_export(args: argparse.Namespace, store: Any) -> int:
    from . import io_csv

    text = io_csv.export_csv(store, args.kind)
    if isinstance(text, bytes):
        text = text.decode("utf-8")
    elif not isinstance(text, str):
        text = str(text)
    if args.out:
        _refuse_out_is_db(args)
        Path(args.out).write_text(text, encoding="utf-8", newline="")
        print(f"exported {args.kind} to {args.out}")
    else:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def cmd_import(args: argparse.Namespace, store: Any) -> int:
    from . import io_csv

    # Bounded read: at most the byte limit + 1, never the whole file
    # however large it is. io_csv enforces the character limit.
    byte_limit = 4 * io_csv.MAX_IMPORT_CHARS
    try:
        with Path(args.file).open("rb") as handle:
            raw = handle.read(byte_limit + 1)
    except OSError as exc:
        raise RepairDeskError(f"cannot read import file {args.file}: {exc}") from exc
    if len(raw) > byte_limit:
        raise RepairDeskError(
            f"import file {args.file} is too large "
            f"(over {io_csv.MAX_IMPORT_CHARS} characters)")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RepairDeskError(f"import file {args.file} is not valid UTF-8") from exc
    result = io_csv.import_csv(store, args.kind, text)
    emit(result if result is not None else f"imported {args.kind} from {args.file}",
         as_json=_wants_json(args))
    return 0


def cmd_serve(args: argparse.Namespace, store: Any) -> int:
    # Imported lazily so every other command works without the web module.
    from . import web

    token = args.token or os.environ.get("REPAIRDESK_TOKEN") or None
    web.resolve_token(args.host, token)  # clean error before any output
    print(
        f"RepairDesk Pro web UI on http://{args.host}:{args.port} "
        f"(database: {args.db})",
        file=sys.stderr,
    )
    web.serve(args.db, args.host, args.port, token)
    return 0


# --------------------------------------------------------------------------
# Argument parser
# --------------------------------------------------------------------------

def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", dest="json_cmd", action="store_true",
        help="print JSON instead of human-readable text",
    )


def _add_as_of(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--as-of", type=parse_date, default=None, metavar="YYYY-MM-DD",
        help="reference date (default: today)",
    )


def _add_include_archived(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--include-archived", action="store_true",
        help="include archived records",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repairdesk",
        description=(
            "RepairDesk Pro: local repair-shop management. "
            "Money arguments are decimals like 49.90; dates are YYYY-MM-DD."
        ),
    )
    parser.add_argument(
        "--db", default="repairdesk.db", metavar="PATH",
        help="SQLite database file (default: repairdesk.db)",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="print JSON instead of human-readable text",
    )
    parser.add_argument(
        "--version", action="version", version=f"repairdesk {__version__}"
    )
    sub = parser.add_subparsers(dest="command", metavar="command")

    def add(name: str, handler: Callable, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.set_defaults(handler=handler)
        return p

    add("init", cmd_init, "create the database schema if needed")

    p = add("demo", cmd_demo, "seed fictional DEMO data (refused if customers exist)")
    _add_json(p)

    p = add("dashboard", cmd_dashboard, "show headline counts and totals")
    _add_as_of(p)
    _add_json(p)

    p = add("customer-add", cmd_customer_add, "add a customer")
    p.add_argument("name")
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    _add_json(p)

    p = add("customer-list", cmd_customer_list, "list customers")
    _add_include_archived(p)
    _add_json(p)

    p = add("customer-archive", cmd_customer_archive, "archive a customer")
    p.add_argument("id", type=parse_positive_int)

    p = add("technician-add", cmd_technician_add, "add a technician")
    p.add_argument("name")
    p.add_argument("--specialty", default="")
    p.add_argument("--max-open-tickets", type=parse_positive_int, default=20)
    _add_json(p)

    p = add("technician-list", cmd_technician_list, "list technicians")
    _add_include_archived(p)
    _add_json(p)

    p = add("technician-archive", cmd_technician_archive, "archive a technician")
    p.add_argument("id", type=parse_positive_int)

    p = add("device-add", cmd_device_add, "add a device for a customer")
    p.add_argument("customer_id", type=parse_positive_int)
    p.add_argument("--kind", required=True, help="e.g. phone, laptop, tablet")
    p.add_argument("--brand", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--serial", default="")
    _add_json(p)

    p = add("device-list", cmd_device_list, "list devices")
    p.add_argument("--customer-id", type=parse_positive_int, default=None)
    _add_include_archived(p)
    _add_json(p)

    p = add("device-archive", cmd_device_archive, "archive a device")
    p.add_argument("id", type=parse_positive_int)

    p = add("part-add", cmd_part_add, "add a spare part")
    p.add_argument("sku")
    p.add_argument("name")
    p.add_argument("price", type=parse_money, metavar="PRICE",
                   help="unit price as a decimal, e.g. 49.90")
    p.add_argument("--stock", type=parse_nonnegative_int, default=0)
    p.add_argument("--reorder-level", type=parse_nonnegative_int, default=0)
    _add_json(p)

    p = add("part-list", cmd_part_list, "list spare parts")
    _add_include_archived(p)
    _add_json(p)

    p = add("part-archive", cmd_part_archive, "archive a spare part")
    p.add_argument("id", type=parse_positive_int)

    p = add("part-restock", cmd_part_restock, "add stock to a part")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("qty", type=parse_positive_int)

    p = add("part-low-stock", cmd_part_low_stock,
            "list parts at or below their reorder level")
    _add_json(p)

    p = add("ticket-open", cmd_ticket_open, "open a repair ticket for a device")
    p.add_argument("device_id", type=parse_positive_int)
    p.add_argument("issue", help="reported fault, in quotes")
    p.add_argument("--priority", choices=PRIORITIES, default="normal")
    p.add_argument("--received-on", type=parse_date, default=None,
                   metavar="YYYY-MM-DD", help="default: today")
    p.add_argument("--due-on", type=parse_date, default=None,
                   metavar="YYYY-MM-DD",
                   help="default: by priority (urgent +1d, high +3d, "
                        "normal +7d, low +14d)")
    p.add_argument("--technician-id", type=parse_positive_int, default=None)
    p.add_argument("--warranty-days", type=parse_nonnegative_int, default=90)
    _add_json(p)

    p = add("ticket-list", cmd_ticket_list, "list tickets")
    p.add_argument("--status", choices=STATUSES, default=None)
    p.add_argument("--technician-id", type=parse_positive_int, default=None)
    p.add_argument("--device-id", type=parse_positive_int, default=None)
    _add_json(p)

    p = add("ticket-show", cmd_ticket_show,
            "show a ticket with parts, payments, events and balance")
    p.add_argument("id", type=parse_positive_int)
    _add_json(p)

    p = add("ticket-assign", cmd_ticket_assign, "assign a ticket to a technician")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("technician_id", type=parse_positive_int)

    p = add("ticket-status", cmd_ticket_status, "move a ticket to a new status")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("new_status", choices=STATUSES)
    p.add_argument("--on", type=parse_date, default=None, metavar="YYYY-MM-DD",
                   help="effective date, e.g. delivery date (default: today)")

    p = add("ticket-estimate", cmd_ticket_estimate,
            "set the estimate (resets any earlier approval)")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("amount", type=parse_money, metavar="AMOUNT")

    p = add("ticket-estimate-approve", cmd_ticket_estimate_approve,
            "record customer approval of the estimate")
    p.add_argument("id", type=parse_positive_int)

    p = add("ticket-labor", cmd_ticket_labor, "set the labor charge")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("amount", type=parse_money, metavar="AMOUNT")

    p = add("ticket-part-add", cmd_ticket_part_add,
            "fit a part to a ticket (decrements stock)")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("part_id", type=parse_positive_int)
    p.add_argument("qty", type=parse_positive_int)

    p = add("ticket-part-remove", cmd_ticket_part_remove,
            "remove a part line from a ticket (returns stock)")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("part_id", type=parse_positive_int)

    p = add("ticket-pay", cmd_ticket_pay, "record a payment on a ticket")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("amount", type=parse_money, metavar="AMOUNT")
    p.add_argument("--paid-on", type=parse_date, default=None,
                   metavar="YYYY-MM-DD", help="default: today")
    p.add_argument("--method", choices=PAYMENT_METHODS, default="cash")
    p.add_argument("--note", default="")
    _add_json(p)

    p = add("ticket-warranty-claim", cmd_ticket_warranty_claim,
            "open a warranty claim from a delivered ticket")
    p.add_argument("id", type=parse_positive_int)
    p.add_argument("--claim-on", type=parse_date, default=None,
                   metavar="YYYY-MM-DD", help="default: today")
    p.add_argument("--issue", default="",
                   help="fault description for the claim ticket")
    _add_json(p)

    p = add("overdue", cmd_overdue, "list overdue open tickets, most overdue first")
    _add_as_of(p)
    _add_json(p)

    p = add("arrears", cmd_arrears, "list tickets with an unpaid balance")
    _add_json(p)

    p = add("workload", cmd_workload, "open tickets per technician vs capacity")
    _add_as_of(p)
    _add_json(p)

    p = add("revenue", cmd_revenue, "payments received in a month")
    p.add_argument("period", type=parse_period, nargs="?", default=None,
                   metavar="YYYY-MM", help="default: current month")
    _add_json(p)

    p = add("turnaround", cmd_turnaround,
            "average days from received to delivered in a month")
    p.add_argument("period", type=parse_period, nargs="?", default=None,
                   metavar="YYYY-MM", help="default: current month")
    _add_json(p)

    p = add("report", cmd_report, "print a Markdown report")
    p.add_argument("kind", choices=REPORT_KINDS)
    _add_as_of(p)
    p.add_argument("--out", default=None, metavar="FILE",
                   help="write to a file instead of stdout")

    p = add("export", cmd_export, "export records as CSV")
    p.add_argument("kind", choices=EXPORT_KINDS)
    p.add_argument("--out", default=None, metavar="FILE",
                   help="write to a file instead of stdout")

    p = add("import", cmd_import, "import records from a CSV file")
    p.add_argument("kind", choices=EXPORT_KINDS)
    p.add_argument("file", help="path to the CSV file")
    _add_json(p)

    p = add("serve", cmd_serve, "run the local web UI")
    p.add_argument("--host", default="127.0.0.1",
                   help="bind address (default: 127.0.0.1)")
    p.add_argument("--port", type=parse_port, default=8765,
                   help="bind port (default: 8765)")
    p.add_argument("--token", default=None,
                   help="access token (default: $REPAIRDESK_TOKEN)")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI. Returns 0 on success and 2 on a domain error."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help(sys.stderr)
        return 2
    store = None
    try:
        store = _open_store(args.db)
        return int(handler(args, store) or 0)
    except RepairDeskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:  # validation surfaced as ValueError
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, OverflowError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    finally:
        if store is not None:
            _close_store(store)


def main_entry() -> None:
    """Console-script entry point (``repairdesk``)."""
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
