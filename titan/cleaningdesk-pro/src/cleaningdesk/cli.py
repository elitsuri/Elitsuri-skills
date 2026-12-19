"""Command-line interface for CleaningDesk Pro.

The global ``--db`` option comes before the subcommand (it is also
accepted after it for convenience; giving two different values is an
error).  Option abbreviations are not accepted: flags must be spelled
in full.  All business rules live in :mod:`cleaningdesk.services`;
this module only parses arguments, formats results as human-readable
tables (stripping ANSI/control characters from stored text so a
crafted name cannot spoof the terminal), and maps domain, database
and OS errors to ``error: ...`` on stderr with exit code 1.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from datetime import date, timedelta, timezone, datetime
from pathlib import Path

from . import io_csv, reports, services
from .domain import format_money
from .errors import CleaningDeskError, ValidationError
from .store import TABLES, Store

__all__ = ["build_parser", "main"]


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def _today() -> date:
    """Today in UTC, matching the services layer's date defaults."""
    return datetime.now(timezone.utc).date()


# ANSI escape sequences (CSI, OSC, and two-character escapes) plus
# C0/C1 control characters and bidi override marks.  Stored text is
# operator data, but a crafted client name must not be able to clear
# the terminal, forge output lines, or visually reorder text.
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"          # CSI ... final byte
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL or ST
    r"|\x1b[@-Z\\-_]"                    # two-character escapes
)
_CONTROL_RE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    "\u202a-\u202e\u2066-\u2069]"
)


def _clean_display(text) -> str:
    """Strip ANSI/control characters from text about to be printed."""
    cleaned = _ANSI_RE.sub("", str(text))
    cleaned = cleaned.replace("\r\n", " ").replace("\n", " ")
    cleaned = cleaned.replace("\r", " ").replace("\t", " ")
    return _CONTROL_RE.sub("", cleaned)


def _fmt_value(key, value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key in ("active", "done") and value in (0, 1):
        return "yes" if value else "no"
    if key is not None and key.endswith("_cents") and isinstance(value, int):
        return format_money(value)
    if isinstance(value, float):
        # Rates are fractions (0..1); other floats get two decimals.
        if key is not None and "rate" in key and 0.0 <= value <= 1.0:
            return f"{value * 100:.1f}%"
        return f"{value:.2f}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "-"
        return ", ".join(_clean_display(item) for item in value)
    text = _clean_display(value)
    return text if text else "-"


def _scalar_columns(rows, preferred=None):
    """Ordered column names for a list of row dicts (scalar values only)."""
    seen = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            if isinstance(value, (dict, list)):
                continue
            if key not in seen:
                seen.append(key)
    if not preferred:
        return seen
    # Preferred lists are the readable view; timestamps and other
    # bookkeeping columns stay available via the *-show commands.
    return [key for key in preferred if key in seen]


def _print_table(rows, preferred=None) -> None:
    rows = list(rows or [])
    if not rows:
        print("(none)")
        return
    if not all(isinstance(row, dict) for row in rows):
        for row in rows:
            print(_fmt_value(None, row))
        return
    columns = _scalar_columns(rows, preferred)
    if not columns:
        print("(none)")
        return
    cells = [
        [_truncate(_fmt_value(column, row.get(column))) for column in columns]
        for row in rows
    ]
    widths = [
        max(len(column), *(len(row[index]) for row in cells))
        for index, column in enumerate(columns)
    ]
    print("  ".join(column.ljust(widths[i]) for i, column in enumerate(columns)))
    print("  ".join("-" * widths[i] for i in range(len(columns))))
    for row in cells:
        print("  ".join(row[i].ljust(widths[i]) for i in range(len(columns))))


def _truncate(text: str, limit: int = 60) -> str:
    text = text.replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _print_record(record, indent: str = "") -> None:
    """Print a dict as ``key: value`` lines, recursing into nests."""
    if record is None:
        print(f"{indent}(none)")
        return
    if not isinstance(record, dict):
        print(f"{indent}{_fmt_value(None, record)}")
        return
    for key, value in record.items():
        if isinstance(value, dict):
            print(f"{indent}{key}:")
            _print_record(value, indent + "  ")
        elif isinstance(value, list) and value and all(
            isinstance(item, dict) for item in value
        ):
            print(f"{indent}{key}:")
            # Indent the nested table by prefixing each printed line.
            import io
            from contextlib import redirect_stdout

            buffer = io.StringIO()
            with redirect_stdout(buffer):
                _print_table(value)
            for line in buffer.getvalue().splitlines():
                print(f"{indent}  {line}")
        elif isinstance(value, list):
            print(f"{indent}{key}: {_fmt_value(key, value)}")
        else:
            print(f"{indent}{key}: {_fmt_value(key, value)}")


def _print_created(label: str, record) -> None:
    if isinstance(record, dict) and record.get("id") is not None:
        print(f"{label} {record['id']} created")
    else:
        print(f"{label} created")
    _print_record(record)


def _print_updated(label: str, record) -> None:
    if isinstance(record, dict) and record.get("id") is not None:
        status = record.get("status")
        suffix = f": {status}" if status else ""
        print(f"{label} {record['id']}{suffix}")
    else:
        print(f"{label} updated")
    if record is not None:
        _print_record(record)


# Preferred column orders keep wide row dicts readable; extra scalar
# columns from the services layer are appended after these.
_CLIENT_COLS = ["id", "name", "email", "phone", "address", "active"]
_SITE_COLS = ["id", "client_id", "name", "address", "area_sqm", "active"]
_CLEANER_COLS = [
    "id", "name", "phone", "email", "hourly_rate_cents",
    "max_daily_minutes", "active",
]
_PLAN_COLS = [
    "id", "site_id", "name", "frequency_days", "start_date", "end_date",
    "start_time", "duration_minutes", "price_cents", "active",
]
_JOB_COLS = [
    "id", "scheduled_date", "start_time", "duration_minutes", "site_id",
    "site_name", "client_name", "cleaner_id", "cleaner_name", "status",
    "price_cents",
]
_SUPPLY_COLS = [
    "id", "name", "unit", "stock_qty", "reorder_level",
    "unit_cost_cents", "active",
]
_ISSUE_COLS = ["id", "site_id", "job_id", "severity", "status", "description"]
_CHARGE_COLS = [
    "id", "client_id", "job_id", "description", "net_cents",
    "discount_cents", "total_cents", "paid_cents", "outstanding_cents",
    "status", "issued_date", "due_date",
]


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def _add_id_argument(parser, name="id", help_text="record id"):
    """Positional id, also accepted as ``--<name>`` for flexibility."""
    parser.add_argument(name, nargs="?", type=int, help=help_text)
    parser.add_argument(
        f"--{name.replace('_', '-')}",
        dest=f"{name}_option",
        type=int,
        default=None,
        help=f"same as the positional {name}",
    )


def _resolve_id(args, name="id") -> int:
    positional = getattr(args, name, None)
    option = getattr(args, f"{name}_option", None)
    if positional is not None and option is not None and positional != option:
        raise ValidationError(f"conflicting {name} values")
    value = positional if positional is not None else option
    if value is None:
        raise ValidationError(f"{name} is required")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cleaningdesk",
        description="CleaningDesk Pro - local management for cleaning companies.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (default: $CLEANINGDESK_DB or cleaningdesk.db)",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def add(name, help_text):
        child = sub.add_parser(name, help=help_text, description=help_text,
                               allow_abbrev=False)
        # Also accept --db after the subcommand, under its own dest so
        # main() can reject two different values instead of silently
        # letting the second win.
        child.add_argument("--db", dest="db_after",
                           default=argparse.SUPPRESS,
                           help="SQLite database path")
        return child

    add("init", "create/initialise the database")
    add("demo", "seed fictional demo data")

    p = add("client-add", "add a client")
    p.add_argument("--name", required=True)
    p.add_argument("--email", default="")
    p.add_argument("--phone", default="")
    p.add_argument("--address", default="")
    p.add_argument("--notes", default="")

    p = add("client-list", "list clients")
    p.add_argument("--search", default="")
    p.add_argument("--active-only", action="store_true")

    p = add("site-add", "add a site for a client")
    p.add_argument("--client-id", type=int, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--address", default="")
    p.add_argument("--area-sqm", type=int, default=0)
    p.add_argument("--access-notes", default="")

    p = add("site-list", "list sites")
    p.add_argument("--client-id", type=int, default=None)
    p.add_argument("--active-only", action="store_true")

    p = add("cleaner-add", "add a cleaner")
    p.add_argument("--name", required=True)
    p.add_argument("--phone", default="")
    p.add_argument("--email", default="")
    p.add_argument("--hourly-rate", default="0",
                   help="hourly rate in currency units, e.g. 45.50")
    p.add_argument("--max-daily-minutes", type=int, default=600)

    p = add("cleaner-list", "list cleaners")
    p.add_argument("--active-only", action="store_true")

    p = add("plan-add", "add a recurring cleaning plan")
    p.add_argument("--site-id", type=int, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--frequency-days", type=int, required=True)
    p.add_argument("--start-date", required=True, help="YYYY-MM-DD")
    p.add_argument("--end-date", default=None, help="YYYY-MM-DD")
    p.add_argument("--start-time", required=True, help="HH:MM")
    p.add_argument("--duration-minutes", type=int, required=True)
    p.add_argument("--price", required=True,
                   help="price per visit in currency units, e.g. 180.00")
    p.add_argument("--checklist", action="append", default=None,
                   metavar="LABELS",
                   help="checklist label(s), comma-separated (repeatable)")

    p = add("plan-list", "list plans")
    p.add_argument("--site-id", type=int, default=None)
    p.add_argument("--active-only", action="store_true")

    p = add("generate", "generate jobs from a plan for a date range")
    p.add_argument("--plan-id", type=int, required=True)
    p.add_argument("--from-date", "--from", dest="from_date", required=True,
                   help="YYYY-MM-DD")
    p.add_argument("--to-date", "--to", dest="to_date", required=True,
                   help="YYYY-MM-DD")

    p = add("job-add", "add a one-off job")
    p.add_argument("--site-id", type=int, required=True)
    p.add_argument("--date", "--scheduled-date", dest="scheduled_date",
                   required=True, help="YYYY-MM-DD")
    p.add_argument("--start-time", required=True, help="HH:MM")
    p.add_argument("--duration-minutes", type=int, required=True)
    p.add_argument("--price", required=True)
    p.add_argument("--cleaner-id", type=int, default=None)
    p.add_argument("--notes", default="")
    p.add_argument("--checklist", action="append", default=None,
                   metavar="LABELS",
                   help="checklist label(s), comma-separated (repeatable)")

    p = add("job-list", "list jobs")
    p.add_argument("--date-from", "--from", dest="date_from", default=None)
    p.add_argument("--date-to", "--to", dest="date_to", default=None)
    p.add_argument("--cleaner-id", type=int, default=None)
    p.add_argument("--site-id", type=int, default=None)
    p.add_argument("--status", default=None)

    p = add("job-show", "show one job with its checklist")
    _add_id_argument(p, "job_id", "job id")

    p = add("job-assign", "assign (or unassign) a cleaner to a job")
    _add_id_argument(p, "job_id", "job id")
    p.add_argument("--cleaner-id", type=int, default=None)
    p.add_argument("--unassign", action="store_true",
                   help="remove the current cleaner")

    for name, help_text in (
        ("job-start", "mark a job in progress"),
        ("job-cancel", "cancel a job"),
        ("job-no-access", "mark a job as no-access"),
    ):
        p = add(name, help_text)
        _add_id_argument(p, "job_id", "job id")

    p = add("job-complete", "complete a job")
    _add_id_argument(p, "job_id", "job id")
    p.add_argument("--force", action="store_true",
                   help="complete even with undone checklist items")

    p = add("checklist-done", "mark a checklist item done (or --undone)")
    _add_id_argument(p, "item_id", "checklist item id")
    p.add_argument("--undone", action="store_true")

    p = add("supply-add", "add a supply item")
    p.add_argument("--name", required=True)
    p.add_argument("--unit", default="pcs")
    p.add_argument("--stock-qty", type=int, default=0)
    p.add_argument("--reorder-level", type=int, default=0)
    p.add_argument("--unit-cost", default="0")

    p = add("supply-list", "list supplies")
    p.add_argument("--active-only", action="store_true")

    p = add("supply-adjust", "adjust stock by a signed delta")
    _add_id_argument(p, "supply_id", "supply id")
    p.add_argument("--delta", type=int, required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--job-id", type=int, default=None)

    p = add("supply-consume", "consume supplies on a job")
    p.add_argument("--job-id", type=int, required=True)
    p.add_argument("--supply-id", type=int, required=True)
    p.add_argument("--qty", type=int, required=True)

    add("low-stock", "list supplies at or below reorder level")

    p = add("inspect-add", "record an inspection for a completed job")
    p.add_argument("--job-id", type=int, required=True)
    p.add_argument("--inspector", required=True)
    p.add_argument("--score", type=int, required=True, help="0..100")
    p.add_argument("--notes", default="")

    p = add("issue-add", "report an issue at a site")
    p.add_argument("--site-id", type=int, required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--severity", default="medium",
                   choices=["low", "medium", "high"])
    p.add_argument("--job-id", type=int, default=None)

    p = add("issue-list", "list issues")
    p.add_argument("--status", default=None)
    p.add_argument("--site-id", type=int, default=None)

    p = add("issue-resolve", "resolve an issue")
    _add_id_argument(p, "issue_id", "issue id")

    p = add("bill-job", "create a charge from a completed job's price")
    _add_id_argument(p, "job_id", "job id")
    p.add_argument("--issued-date", default=None)

    p = add("charge-add", "create a charge manually")
    p.add_argument("--client-id", type=int, required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--net", required=True, help="net amount, e.g. 100.00")
    p.add_argument("--discount", default="0")
    p.add_argument("--tax-rate-bp", type=int, default=None,
                   help="tax rate in basis points (default: setting)")
    p.add_argument("--issued-date", default=None)
    p.add_argument("--due-date", default=None)
    p.add_argument("--job-id", type=int, default=None)

    p = add("charge-list", "list charges")
    p.add_argument("--client-id", type=int, default=None)
    p.add_argument("--status", default=None)

    p = add("charge-show", "show one charge with payments")
    _add_id_argument(p, "charge_id", "charge id")

    p = add("charge-void", "void a charge with no payments")
    _add_id_argument(p, "charge_id", "charge id")

    p = add("pay", "record a payment against a charge")
    _add_id_argument(p, "charge_id", "charge id")
    p.add_argument("--amount", required=True, help="e.g. 118.00")
    p.add_argument("--method", default="transfer",
                   choices=["cash", "card", "transfer", "check", "other"])
    p.add_argument("--paid-date", default=None)
    p.add_argument("--reference", default="")

    p = add("dashboard", "show the dashboard summary")
    p.add_argument("--today", default=None, help="YYYY-MM-DD")

    p = add("schedule", "show the schedule for a date range")
    p.add_argument("--date-from", "--from", dest="date_from", default=None)
    p.add_argument("--date-to", "--to", dest="date_to", default=None)

    p = add("workload", "cleaner workload for a date range")
    p.add_argument("--date-from", "--from", dest="date_from", default=None)
    p.add_argument("--date-to", "--to", dest="date_to", default=None)

    p = add("revenue", "billed vs collected by month")
    p.add_argument("--months", type=int, default=12)

    p = add("arrears", "outstanding charges by age bucket")
    p.add_argument("--today", default=None, help="YYYY-MM-DD")

    p = add("profitability", "site profitability for a date range")
    p.add_argument("--date-from", "--from", dest="date_from", default=None)
    p.add_argument("--date-to", "--to", dest="date_to", default=None)

    p = add("quality", "inspection quality report for a date range")
    p.add_argument("--date-from", "--from", dest="date_from", default=None)
    p.add_argument("--date-to", "--to", dest="date_to", default=None)

    p = add("statement", "client statement")
    _add_id_argument(p, "client_id", "client id")

    p = add("export", "export one table as CSV, or --all tables to --dir")
    p.add_argument("table", nargs="?", help="table name")
    p.add_argument("--table", dest="table_option", default=None,
                   help="table name (same as the positional table)")
    p.add_argument("--all", dest="export_all", action="store_true")
    p.add_argument("--dir", dest="directory", default=None,
                   help="output directory for --all")
    p.add_argument("--output", "--out", "-o", dest="output", default=None,
                   help="output file for a single table (default: stdout)")
    p.add_argument("--force", action="store_true",
                   help="overwrite existing output file(s)")

    p = add("import",
            "import a CSV file into a table, or --all tables from --dir")
    p.add_argument("table", nargs="?", help="table name")
    p.add_argument("file", nargs="?", help="CSV file path, or - for stdin")
    p.add_argument("--table", dest="table_option", default=None,
                   help="table name (same as the positional table)")
    p.add_argument("--in", "--input", dest="input_file", default=None,
                   help="CSV file path, or - for stdin"
                        " (same as the positional file)")
    p.add_argument("--all", dest="import_all", action="store_true",
                   help="restore a whole snapshot (empty database only)")
    p.add_argument("--dir", dest="directory", default=None,
                   help="snapshot directory for --all")

    p = add("serve", "start the local web dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--token", default=None,
                   help="access token (default: $CLEANINGDESK_TOKEN or generated)")

    return parser


# ---------------------------------------------------------------------------
# Command dispatch
# ---------------------------------------------------------------------------

def _split_checklist(values):
    """Split repeatable --checklist values on commas into labels.

    ``--checklist "A,B" --checklist C`` yields ``["A", "B", "C"]``;
    whitespace around labels is trimmed and empty pieces dropped.
    Returns None when no labels were given at all.
    """
    labels = []
    for value in values or []:
        for piece in str(value).split(","):
            piece = piece.strip()
            if piece:
                labels.append(piece)
    return labels or None


def _date_range(args, default_from: date, default_to: date):
    return (
        args.date_from or default_from.isoformat(),
        args.date_to or default_to.isoformat(),
    )


def _run(store, args) -> int:
    command = args.command
    today = _today()

    if command == "init":
        print(f"initialized database: {args.db}")
    elif command == "demo":
        counts = services.seed_demo(store)
        print("demo data seeded")
        _print_record(counts)
    elif command == "client-add":
        _print_created("client", services.add_client(
            store, args.name, email=args.email, phone=args.phone,
            address=args.address, notes=args.notes))
    elif command == "client-list":
        _print_table(
            services.list_clients(store, active_only=args.active_only,
                                  search=args.search),
            _CLIENT_COLS)
    elif command == "site-add":
        _print_created("site", services.add_site(
            store, args.client_id, args.name, address=args.address,
            area_sqm=args.area_sqm, access_notes=args.access_notes))
    elif command == "site-list":
        _print_table(
            services.list_sites(store, client_id=args.client_id,
                                active_only=args.active_only),
            _SITE_COLS)
    elif command == "cleaner-add":
        _print_created("cleaner", services.add_cleaner(
            store, args.name, phone=args.phone, email=args.email,
            hourly_rate=args.hourly_rate,
            max_daily_minutes=args.max_daily_minutes))
    elif command == "cleaner-list":
        _print_table(services.list_cleaners(store, active_only=args.active_only),
                     _CLEANER_COLS)
    elif command == "plan-add":
        _print_created("plan", services.add_plan(
            store, args.site_id, args.name, args.frequency_days,
            args.start_date, args.start_time, args.duration_minutes,
            args.price, checklist=_split_checklist(args.checklist),
            end_date=args.end_date))
    elif command == "plan-list":
        _print_table(
            services.list_plans(store, site_id=args.site_id,
                                active_only=args.active_only),
            _PLAN_COLS)
    elif command == "generate":
        result = services.generate_jobs(
            store, args.plan_id, args.from_date, args.to_date)
        print(f"created: {result.get('created', 0)}")
        print(f"skipped_existing: {result.get('skipped_existing', 0)}")
        job_ids = result.get("job_ids") or []
        print("job_ids: " + (", ".join(str(i) for i in job_ids) or "-"))
    elif command == "job-add":
        _print_created("job", services.add_job(
            store, args.site_id, args.scheduled_date, args.start_time,
            args.duration_minutes, args.price, cleaner_id=args.cleaner_id,
            notes=args.notes,
            checklist=_split_checklist(args.checklist)))
    elif command == "job-list":
        _print_table(
            services.list_jobs(store, date_from=args.date_from,
                               date_to=args.date_to,
                               cleaner_id=args.cleaner_id,
                               site_id=args.site_id, status=args.status),
            _JOB_COLS)
    elif command == "job-show":
        _print_record(services.get_job(store, _resolve_id(args, "job_id")))
    elif command == "job-assign":
        if args.unassign and args.cleaner_id is not None:
            raise ValidationError("--unassign conflicts with --cleaner-id")
        if not args.unassign and args.cleaner_id is None:
            raise ValidationError("--cleaner-id is required (or use --unassign)")
        _print_updated("job", services.assign_cleaner(
            store, _resolve_id(args, "job_id"),
            None if args.unassign else args.cleaner_id))
    elif command == "job-start":
        _print_updated("job", services.start_job(
            store, _resolve_id(args, "job_id")))
    elif command == "job-complete":
        _print_updated("job", services.complete_job(
            store, _resolve_id(args, "job_id"), force=args.force))
    elif command == "job-cancel":
        _print_updated("job", services.cancel_job(
            store, _resolve_id(args, "job_id")))
    elif command == "job-no-access":
        _print_updated("job", services.mark_no_access(
            store, _resolve_id(args, "job_id")))
    elif command == "checklist-done":
        item_id = _resolve_id(args, "item_id")
        result = services.set_checklist_item(store, item_id,
                                             done=not args.undone)
        state = "undone" if args.undone else "done"
        print(f"checklist item {item_id} {state}")
        if result is not None:
            _print_record(result)
    elif command == "supply-add":
        _print_created("supply", services.add_supply(
            store, args.name, unit=args.unit, stock_qty=args.stock_qty,
            reorder_level=args.reorder_level, unit_cost=args.unit_cost))
    elif command == "supply-list":
        _print_table(services.list_supplies(store, active_only=args.active_only),
                     _SUPPLY_COLS)
    elif command == "supply-adjust":
        result = services.adjust_stock(
            store, _resolve_id(args, "supply_id"), args.delta, args.reason,
            job_id=args.job_id)
        print("stock adjusted")
        if result is not None:
            _print_record(result)
    elif command == "supply-consume":
        result = services.consume_supply(
            store, args.job_id, args.supply_id, args.qty)
        print("supply consumed")
        if result is not None:
            _print_record(result)
    elif command == "low-stock":
        _print_table(services.low_stock(store), _SUPPLY_COLS)
    elif command == "inspect-add":
        _print_created("inspection", services.add_inspection(
            store, args.job_id, args.inspector, args.score, notes=args.notes))
    elif command == "issue-add":
        _print_created("issue", services.add_issue(
            store, args.site_id, args.description, severity=args.severity,
            job_id=args.job_id))
    elif command == "issue-list":
        _print_table(
            services.list_issues(store, status=args.status,
                                 site_id=args.site_id),
            _ISSUE_COLS)
    elif command == "issue-resolve":
        _print_updated("issue", services.resolve_issue(
            store, _resolve_id(args, "issue_id")))
    elif command == "bill-job":
        _print_created("charge", services.bill_job(
            store, _resolve_id(args, "job_id"), issued_date=args.issued_date))
    elif command == "charge-add":
        _print_created("charge", services.create_charge(
            store, args.client_id, args.description, args.net,
            discount=args.discount, tax_rate_bp=args.tax_rate_bp,
            issued_date=args.issued_date, due_date=args.due_date,
            job_id=args.job_id))
    elif command == "charge-list":
        _print_table(
            services.list_charges(store, client_id=args.client_id,
                                  status=args.status),
            _CHARGE_COLS)
    elif command == "charge-show":
        _print_record(services.get_charge(store, _resolve_id(args, "charge_id")))
    elif command == "charge-void":
        _print_updated("charge", services.void_charge(
            store, _resolve_id(args, "charge_id")))
    elif command == "pay":
        result = services.record_payment(
            store, _resolve_id(args, "charge_id"), args.amount,
            method=args.method, paid_date=args.paid_date,
            reference=args.reference)
        print("payment recorded")
        if result is not None:
            _print_record(result)
    elif command == "dashboard":
        print("dashboard")
        _print_record(reports.dashboard(store, today=args.today))
    elif command == "schedule":
        date_from, date_to = _date_range(args, today, today + timedelta(days=13))
        print(f"schedule {date_from} to {date_to}")
        _print_table(reports.schedule(store, date_from, date_to), _JOB_COLS)
    elif command == "workload":
        date_from, date_to = _date_range(args, today - timedelta(days=29), today)
        print(f"workload {date_from} to {date_to}")
        _print_table(reports.cleaner_workload(store, date_from, date_to))
    elif command == "revenue":
        print("revenue by month")
        _print_table(reports.revenue_by_month(store, months=args.months))
    elif command == "arrears":
        print("arrears")
        _print_record(reports.arrears(store, today=args.today))
    elif command == "profitability":
        date_from, date_to = _date_range(args, today - timedelta(days=29), today)
        print(f"site profitability {date_from} to {date_to}")
        _print_table(reports.site_profitability(store, date_from, date_to))
    elif command == "quality":
        date_from, date_to = _date_range(args, today - timedelta(days=29), today)
        print(f"quality {date_from} to {date_to}")
        _print_record(reports.quality(store, date_from, date_to))
    elif command == "statement":
        print("client statement")
        _print_record(reports.client_statement(
            store, _resolve_id(args, "client_id")))
    elif command == "export":
        return _export(store, args)
    elif command == "import":
        return _import(store, args)
    else:  # pragma: no cover - argparse restricts the choices
        raise ValidationError(f"unknown command: {command}")
    return 0


def _resolve_pair(positional, option, what):
    """Resolve a positional-or-option argument, rejecting conflicts."""
    if positional is not None and option is not None \
            and positional != option:
        raise ValidationError(f"conflicting {what} values")
    return positional if positional is not None else option


def _export(store, args) -> int:
    table = _resolve_pair(args.table, args.table_option, "table")
    if args.export_all:
        if table:
            raise ValidationError("give either a table or --all, not both")
        if args.output:
            raise ValidationError("--out cannot be combined with --all")
        if not args.directory:
            raise ValidationError("--all requires --dir")
        directory = Path(args.directory)
        existing = [directory / f"{name}.csv" for name in TABLES
                    if (directory / f"{name}.csv").exists()]
        if existing and not args.force:
            raise ValidationError(
                "refusing to overwrite existing file(s): "
                + ", ".join(str(path) for path in existing)
                + " (use --force to overwrite)"
            )
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in io_csv.export_all(store).items():
            path = directory / f"{name}.csv"
            path.write_text(text, encoding="utf-8", newline="")
            print(f"exported {name} -> {path}")
        return 0
    if args.directory:
        raise ValidationError("--dir requires --all")
    if not table:
        raise ValidationError("export requires a table name or --all --dir")
    text = io_csv.export_csv(store, table)
    if args.output:
        target = Path(args.output)
        if target.exists() and not args.force:
            raise ValidationError(
                f"refusing to overwrite existing file: {target}"
                " (use --force to overwrite)"
            )
        target.write_text(text, encoding="utf-8", newline="")
        print(f"exported {table} -> {args.output}")
    else:
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def _import(store, args) -> int:
    table = _resolve_pair(args.table, args.table_option, "table")
    file = _resolve_pair(args.file, args.input_file, "file")
    if args.import_all:
        if table or file:
            raise ValidationError(
                "give either a table/file or --all --dir, not both")
        if not args.directory:
            raise ValidationError("--all requires --dir")
        directory = Path(args.directory)
        data = {}
        missing = []
        for name in TABLES:
            path = directory / f"{name}.csv"
            if path.is_file():
                data[name] = path.read_text(encoding="utf-8")
            else:
                missing.append(str(path))
        if missing:
            raise ValidationError(
                "snapshot directory is missing file(s): "
                + ", ".join(missing))
        # Raises StateError (clean error, nothing written) when the
        # target database is not empty.
        counts = io_csv.import_snapshot(store, data)
        for name in TABLES:
            print(f"imported {counts[name]} rows into {name}")
        print(f"snapshot restored from {directory}")
        return 0
    if args.directory:
        raise ValidationError("--dir requires --all")
    if not table or not file:
        raise ValidationError(
            "import requires a table and a file"
            " (or --all --dir for a snapshot)")
    if file == "-":
        text = sys.stdin.read()
    else:
        text = Path(file).read_text(encoding="utf-8")
    count = io_csv.import_csv(store, table, text)
    print(f"imported {count} rows into {table}")
    return 0


def main(argv=None) -> int:
    """CLI entry point.  Returns 0 on success, 1 on a handled error.

    Argument-parsing errors keep argparse's standard exit code 2
    (raised as ``SystemExit``).
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help(sys.stderr)
        return 2
    db_after = getattr(args, "db_after", None)
    if args.db is not None and db_after is not None \
            and args.db != db_after:
        print("error: conflicting --db values before and after"
              " the subcommand", file=sys.stderr)
        return 1
    args.db = (db_after or args.db
               or os.environ.get("CLEANINGDESK_DB") or "cleaningdesk.db")
    try:
        if args.command == "serve":
            from .web import serve

            try:
                return serve(args.db, host=args.host, port=args.port,
                             token=args.token)
            except KeyboardInterrupt:
                return 0
        store = Store(args.db)
        try:
            return _run(store, args)
        finally:
            store.close()
    except CleaningDeskError as exc:
        print(f"error: {_clean_display(exc)}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1
    except (OSError, ValueError, OverflowError, sqlite3.Error) as exc:
        # Locked/foreign/corrupt databases, absurd magnitudes and
        # filesystem problems are user-facing errors, never tracebacks.
        print(f"error: {_clean_display(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
