"""Command-line interface for DentalDesk Pro.

Usage: ``dentaldesk [--db PATH] [--json] <command> [options]``

The database defaults to ``$DENTALDESK_DB`` or ``dentaldesk.db`` in the
current directory.  ``--db`` and ``--json`` are accepted both before and
after the subcommand.  Money options (``--amount``, ``--price``,
``--cost``, ``--unit-cost``) take decimal strings like ``49.90`` and are
parsed to integer cents; each also has a ``-cents`` integer twin.

Exit codes: 0 on success, 2 on any expected failure, reported as
``error: ...`` on stderr.  With ``--json``, list/report/detail commands
print one JSON document instead of human-readable lines.
"""

import argparse
import calendar
import json
import os
import sqlite3
import sys
from datetime import date

from dentaldesk import io_csv, reports
from dentaldesk.domain import parse_money_to_cents
from dentaldesk.errors import DentalDeskError, ValidationError
from dentaldesk.services import DentalService
from dentaldesk.store import Store

__all__ = ["build_parser", "main", "main_entry"]

DEFAULT_DB = "dentaldesk.db"
ENV_DB = "DENTALDESK_DB"


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that reports usage errors as ``error: ...``."""

    def error(self, message):
        self.exit(2, f"error: {message}\n")


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _plain(value):
    """Convert service results (dicts/Rows/lists) to plain JSON-able data."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    keys = getattr(value, "keys", None)
    if callable(keys):
        return {str(k): _plain(value[k]) for k in keys()}
    if hasattr(value, "__dict__"):
        return {str(k): _plain(v) for k, v in vars(value).items()}
    return str(value)


def _sanitize(text):
    """Replace control characters so stored text cannot inject
    terminal escape sequences into CLI output."""
    return "".join(
        ch if 32 <= ord(ch) != 127 else "?" for ch in str(text))


def _format_value(key, value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return _sanitize(value)


def _emit(args, data, label=None):
    """Print ``data`` as JSON (--json) or human-readable lines."""
    data = _plain(data)
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2,
                         sort_keys=True))
        return
    if isinstance(data, list):
        if not data:
            print("(no records)")
            return
        for row in data:
            if isinstance(row, dict):
                print(" ".join(
                    f"{k}={_format_value(k, v)}" for k, v in row.items()
                    if not isinstance(v, (dict, list))))
            else:
                print(_sanitize(row))
        return
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, list):
                print(f"{key}:")
                if not value:
                    print("  (none)")
                for row in value:
                    if isinstance(row, dict):
                        print("  " + " ".join(
                            f"{k}={_format_value(k, v)}"
                            for k, v in row.items()
                            if not isinstance(v, (dict, list))))
                    else:
                        print(f"  {_sanitize(row)}")
            elif isinstance(value, dict):
                print(f"{key}: " + " ".join(
                    f"{k}={_format_value(k, v)}" for k, v in value.items()))
            else:
                print(f"{key}={_format_value(key, value)}")
        return
    print(f"{label}={_sanitize(data)}" if label else _sanitize(data))


def _emit_id(args, key, value):
    if getattr(args, "json", False):
        print(json.dumps({key: value}, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{key}={value}")


def _today():
    return date.today().isoformat()


def _money(args, decimal_attr, cents_attr, required=True, default=None):
    """Resolve a money option given as decimal string or integer cents."""
    cents = getattr(args, cents_attr, None)
    decimal = getattr(args, decimal_attr, None)
    if cents is not None and decimal is not None:
        raise ValidationError(
            f"give only one of --{decimal_attr.replace('_', '-')} and "
            f"--{cents_attr.replace('_', '-')}.")
    if cents is not None:
        if cents < 0:
            raise ValidationError("amount must not be negative.")
        return cents
    if decimal is not None:
        return parse_money_to_cents(decimal)
    if required:
        raise ValidationError(
            f"--{decimal_attr.replace('_', '-')} is required.")
    return default


def _resolve_id(args, label="id"):
    positional = getattr(args, "id", None)
    option = getattr(args, "id_option", None)
    if positional is not None and option is not None \
            and positional != option:
        raise ValidationError(f"conflicting {label} values.")
    value = positional if positional is not None else option
    if value is None:
        raise ValidationError(f"{label} is required.")
    return value


def _resolve_status(args):
    positional = getattr(args, "status", None)
    option = getattr(args, "status_option", None)
    if positional and option and positional != option:
        raise ValidationError("conflicting status values.")
    value = positional or option
    if not value:
        raise ValidationError("status is required.")
    return value


# ---------------------------------------------------------------------------
# Parser construction
# ---------------------------------------------------------------------------

def _sub(subparsers, name, help_text):
    parser = subparsers.add_parser(
        name, help=help_text, description=help_text)
    # Accept the globals after the subcommand too.  SUPPRESS keeps the
    # subparser from overwriting a value given before the subcommand.
    parser.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH",
                        help="database file path")
    parser.add_argument("--json", action="store_true",
                        default=argparse.SUPPRESS,
                        help="machine-readable JSON output")
    return parser


def _id_args(parser, label="record"):
    parser.add_argument("id", nargs="?", type=int, default=None,
                        help=f"{label} id")
    parser.add_argument("--id", dest="id_option", type=int, default=None,
                        help=f"{label} id")


def _status_args(parser, help_text="new status"):
    parser.add_argument("status", nargs="?", default=None, help=help_text)
    parser.add_argument("--status", dest="status_option", default=None,
                        help=help_text)


def _money_args(parser, name, help_text, required=False):
    parser.add_argument(f"--{name}", default=None, metavar="AMOUNT",
                        required=False,
                        help=help_text + (" (required)" if required else ""))
    parser.add_argument(f"--{name}-cents", type=int, default=None,
                        metavar="CENTS",
                        help=f"{help_text}, as integer cents")


def _patient_arg(parser, required=True):
    parser.add_argument("--patient", "--patient-id", dest="patient_id",
                        type=int, required=required, help="patient id")


def _dentist_arg(parser, required=True):
    parser.add_argument("--dentist", "--dentist-id", dest="dentist_id",
                        type=int, required=required, help="dentist id")


def build_parser():
    parser = _Parser(
        prog="dentaldesk",
        description="DentalDesk Pro - practice management for dental "
                    "clinics.")
    parser.add_argument(
        "--db", default=None, metavar="PATH",
        help=f"database file path (default: ${ENV_DB} or {DEFAULT_DB})")
    parser.add_argument("--json", action="store_true", default=None,
                        help="machine-readable JSON output")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    _sub(sub, "init", "create/open the database and its schema")

    p = _sub(sub, "demo", "seed demonstration data")
    p.add_argument("--today", default=None, metavar="YYYY-MM-DD",
                   help="reference date for the demo data")

    p = _sub(sub, "patient-add", "add a patient")
    p.add_argument("--name", required=True, help="patient name")
    p.add_argument("--phone", default="", help="phone number")
    p.add_argument("--email", default="", help="email address")
    p.add_argument("--birth-date", default=None, metavar="YYYY-MM-DD",
                   help="date of birth")
    p.add_argument("--allergies", default="", help="known allergies")
    p.add_argument("--notes", default="", help="free-text notes")

    p = _sub(sub, "patient-list", "list patients")
    p.add_argument("--search", default=None,
                   help="search name/phone/email")

    p = _sub(sub, "dentist-add", "add a dentist")
    p.add_argument("--name", required=True, help="dentist name")
    p.add_argument("--specialty", default="", help="specialty")
    p.add_argument("--phone", default="", help="phone number")
    p.add_argument("--email", default="", help="email address")

    p = _sub(sub, "dentist-list", "list dentists")
    p.add_argument("--active-only", action="store_true",
                   help="only active dentists")

    p = _sub(sub, "appointment-book", "book an appointment")
    _patient_arg(p)
    _dentist_arg(p)
    p.add_argument("--start", "--start-at", "--starts-at", dest="start",
                   required=True, metavar="YYYY-MM-DDTHH:MM",
                   help="start datetime")
    p.add_argument("--end", "--end-at", "--ends-at", dest="end",
                   required=True, metavar="YYYY-MM-DDTHH:MM",
                   help="end datetime")
    p.add_argument("--reason", default="", help="reason for the visit")

    p = _sub(sub, "appointment-list", "list appointments")
    p.add_argument("--date", default=None, metavar="YYYY-MM-DD",
                   help="only appointments on this date")
    _dentist_arg(p, required=False)
    _patient_arg(p, required=False)
    p.add_argument("--status", default=None, help="only this status")

    p = _sub(sub, "appointment-status", "change an appointment status")
    _id_args(p, "appointment")
    _status_args(p, "confirmed, completed, cancelled, or no-show")

    p = _sub(sub, "plan-create", "create a treatment plan")
    _patient_arg(p)
    _dentist_arg(p)
    p.add_argument("--title", required=True, help="plan title")

    p = _sub(sub, "plan-item-add", "add an item to a treatment plan")
    p.add_argument("plan_id_pos", nargs="?", type=int, default=None,
                   help="treatment plan id")
    p.add_argument("--plan", "--plan-id", dest="plan_id", type=int,
                   default=None, help="treatment plan id")
    p.add_argument("--tooth", type=int, required=True,
                   help="FDI tooth number (11-48 permanent, "
                        "51-85 deciduous)")
    p.add_argument("--procedure", required=True, help="procedure name")
    _money_args(p, "price", "item price", required=True)
    p.add_argument("--surfaces", default="",
                   help="surface codes, e.g. MOD")

    p = _sub(sub, "plan-approve", "approve a treatment plan")
    _id_args(p, "plan")

    p = _sub(sub, "plan-item-complete",
             "complete a plan item (creates its charge)")
    _id_args(p, "plan item")
    p.add_argument("--date", "--completed-date", dest="completed_date",
                   default=None, metavar="YYYY-MM-DD",
                   help="completion date (default: today)")

    p = _sub(sub, "plan-item-cancel", "cancel a plan item")
    _id_args(p, "plan item")

    p = _sub(sub, "plan-show", "show a treatment plan with items/totals")
    _id_args(p, "plan")

    p = _sub(sub, "visit-add", "record a visit")
    _patient_arg(p)
    _dentist_arg(p)
    p.add_argument("--date", "--visit-date", dest="visit_date",
                   default=None, metavar="YYYY-MM-DD",
                   help="visit date (default: today)")
    p.add_argument("--summary", required=True, help="visit summary")
    p.add_argument("--diagnosis", default="", help="diagnosis")
    p.add_argument("--appointment", "--appointment-id",
                   dest="appointment_id", type=int, default=None,
                   help="linked appointment id")

    p = _sub(sub, "visit-list", "list a patient's visits")
    _patient_arg(p)

    p = _sub(sub, "lab-add", "create a lab order")
    _patient_arg(p)
    p.add_argument("--lab", "--lab-name", dest="lab_name", required=True,
                   help="lab name")
    p.add_argument("--work-type", required=True, help="type of lab work")
    p.add_argument("--due-date", required=True, metavar="YYYY-MM-DD",
                   help="due date")
    _money_args(p, "cost", "lab cost")
    p.add_argument("--tooth", type=int, default=None,
                   help="FDI tooth number (11-48 permanent, "
                        "51-85 deciduous)")

    p = _sub(sub, "lab-status", "change a lab order status")
    _id_args(p, "lab order")
    _status_args(p, "ordered, sent, received, fitted, or cancelled")

    p = _sub(sub, "lab-list", "list lab orders")
    p.add_argument("--status", default=None, help="only this status")
    p.add_argument("--due", action="store_true",
                   help="only open orders (not fitted/cancelled), "
                        "sorted by due date")

    p = _sub(sub, "supply-add", "add a supply item")
    p.add_argument("--name", required=True, help="supply name")
    p.add_argument("--unit", default="pcs", help="stock unit")
    p.add_argument("--quantity", "--stock", dest="quantity", type=int,
                   default=0, help="initial quantity")
    p.add_argument("--reorder-level", type=int, default=0,
                   help="low-stock threshold")
    _money_args(p, "unit-cost", "unit cost")

    p = _sub(sub, "supply-adjust", "adjust a supply quantity")
    _id_args(p, "supply")
    p.add_argument("delta_pos", nargs="?", type=int, default=None,
                   help="quantity change, e.g. -3 or 10")
    p.add_argument("--delta", type=int, default=None,
                   help="quantity change, e.g. -3 or 10")
    p.add_argument("--reason", required=True,
                   help="reason for the change (required, audited)")

    p = _sub(sub, "supply-list", "list supplies")
    p.add_argument("--low-only", action="store_true",
                   help="only supplies at/below reorder level")

    p = _sub(sub, "charge-add", "add a charge")
    _patient_arg(p)
    p.add_argument("--description", required=True,
                   help="charge description")
    _money_args(p, "amount", "charge amount", required=True)
    p.add_argument("--date", "--charge-date", dest="charge_date",
                   default=None, metavar="YYYY-MM-DD",
                   help="charge date (default: today)")
    p.add_argument("--visit", "--visit-id", dest="visit_id", type=int,
                   default=None, help="linked visit id")

    p = _sub(sub, "charge-void", "void a charge")
    _id_args(p, "charge")
    p.add_argument("--reason", required=True,
                   help="reason for voiding (required, audited)")

    p = _sub(sub, "payment-add", "record a payment")
    _patient_arg(p)
    _money_args(p, "amount", "payment amount", required=True)
    p.add_argument("--date", "--payment-date", dest="payment_date",
                   default=None, metavar="YYYY-MM-DD",
                   help="payment date (default: today)")
    p.add_argument("--method", default="card",
                   help="cash, card, transfer, or other")

    p = _sub(sub, "balance", "show a patient's balance")
    p.add_argument("id", nargs="?", type=int, default=None,
                   help="patient id")
    p.add_argument("--patient", "--patient-id", "--id",
                   dest="id_option", type=int, default=None,
                   help="patient id")

    p = _sub(sub, "recall-set", "set a recall for a patient")
    _patient_arg(p)
    p.add_argument("--type", "--recall-type", "--kind",
                   dest="recall_type", required=True,
                   help="recall type: checkup or hygiene")
    p.add_argument("--due-date", "--due", dest="due_date",
                   required=True, metavar="YYYY-MM-DD",
                   help="due date")

    p = _sub(sub, "recall-list", "list recalls")
    p.add_argument("--due-before", default=None, metavar="YYYY-MM-DD",
                   help="only recalls due on/before this date")
    p.add_argument("--include-done", action="store_true",
                   help="include completed recalls")

    p = _sub(sub, "recall-complete", "complete a recall")
    _id_args(p, "recall")
    p.add_argument("--date", "--completed-date", dest="completed_date",
                   default=None, metavar="YYYY-MM-DD",
                   help="completion date (default: today)")
    p.add_argument("--next-due", dest="next_due", default=None,
                   metavar="YYYY-MM-DD",
                   help="next recall due date (default: completion "
                        "date + 12 months checkup / 6 months hygiene)")

    p = _sub(sub, "dashboard", "headline practice numbers")
    p.add_argument("--today", default=None, metavar="YYYY-MM-DD",
                   help="reference date (default: today)")

    _sub(sub, "arrears", "patients owing money, largest first")

    p = _sub(sub, "recalls", "recalls due soon (overdue included)")
    p.add_argument("--today", default=None, metavar="YYYY-MM-DD",
                   help="reference date (default: today)")
    p.add_argument("--within-days", type=int, default=30,
                   help="look-ahead window in days (default: 30)")

    p = _sub(sub, "workload", "per-dentist appointment workload")
    p.add_argument("--from", "--start", dest="start_date", default=None,
                   metavar="YYYY-MM-DD",
                   help="range start (inclusive; default: first day "
                        "of the current month)")
    p.add_argument("--to", "--end", dest="end_date", default=None,
                   metavar="YYYY-MM-DD",
                   help="range end (inclusive; default: last day of "
                        "the current month)")

    _sub(sub, "revenue", "charged/paid totals by month")

    p = _sub(sub, "export", "export all tables to CSV files")
    p.add_argument("directory", help="output directory")

    p = _sub(sub, "import", "import CSV files (all-or-nothing)")
    p.add_argument("directory", help="input directory")
    p.add_argument("--replace", action="store_true",
                   help="clear existing data first (same transaction)")

    p = _sub(sub, "serve", "serve the local web interface")
    p.add_argument("--host", default="127.0.0.1", help="bind host")
    p.add_argument("--port", type=int, default=8765, help="bind port")

    return parser


# ---------------------------------------------------------------------------
# Command dispatch
# ---------------------------------------------------------------------------

def _workload_range(start_date, end_date):
    """Fill omitted workload bounds from the current month (or from
    the month of the bound that was given)."""
    def parse(value, label):
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValidationError(
                f"{label} must be a date (YYYY-MM-DD), "
                f"got {value!r}.") from None

    if start_date and end_date:
        return start_date, end_date
    anchor = parse(start_date or end_date, "workload date") \
        if (start_date or end_date) else date.today()
    first = anchor.replace(day=1)
    last = anchor.replace(
        day=calendar.monthrange(anchor.year, anchor.month)[1])
    return (start_date or first.isoformat(),
            end_date or last.isoformat())


def _run(args, db_path):
    command = args.command

    if command == "serve":
        if not isinstance(args.port, int) \
                or not 1 <= args.port <= 65535:
            raise ValidationError(
                f"invalid port: {args.port!r} (expected 1-65535)")
        if not str(args.host or "").strip():
            raise ValidationError("host must not be empty")
        # Imported lazily so the CLI works even if the web layer is absent.
        from dentaldesk.web import serve
        try:
            serve(db_path, args.host, args.port)
        except (ValueError, OSError) as exc:
            # Refusals (non-loopback without token, short token) and
            # bind failures are user errors: clean message, exit 2.
            raise ValidationError(str(exc)) from None
        return 0

    store = Store(db_path)
    try:
        service = DentalService(store)

        if command == "init":
            _emit(args, {"database": db_path, "status": "ready"})
        elif command == "demo":
            result = service.seed_demo(args.today or _today())
            _emit(args, result if isinstance(result, dict)
                  else {"seeded": result})
        elif command == "patient-add":
            patient_id = service.add_patient(
                args.name, args.phone, args.email, args.birth_date,
                args.allergies, args.notes)
            _emit_id(args, "patient_id", patient_id)
        elif command == "patient-list":
            _emit(args, service.list_patients(args.search))
        elif command == "dentist-add":
            dentist_id = service.add_dentist(
                args.name, args.specialty, args.phone, args.email)
            _emit_id(args, "dentist_id", dentist_id)
        elif command == "dentist-list":
            _emit(args, service.list_dentists(args.active_only))
        elif command == "appointment-book":
            appt_id = service.book_appointment(
                args.patient_id, args.dentist_id, args.start, args.end,
                args.reason)
            _emit_id(args, "appointment_id", appt_id)
        elif command == "appointment-list":
            _emit(args, service.list_appointments(
                args.date, args.dentist_id, args.patient_id, args.status))
        elif command == "appointment-status":
            appt_id = _resolve_id(args, "appointment id")
            updated = service.set_appointment_status(
                appt_id, _resolve_status(args))
            _emit(args, {"appointment_id": appt_id,
                         "status": updated["status"]})
        elif command == "plan-create":
            plan_id = service.create_treatment_plan(
                args.patient_id, args.dentist_id, args.title)
            _emit_id(args, "plan_id", plan_id)
        elif command == "plan-item-add":
            if args.plan_id_pos is not None and args.plan_id is not None \
                    and args.plan_id_pos != args.plan_id:
                raise ValidationError("conflicting plan id values.")
            plan_id = args.plan_id_pos if args.plan_id_pos is not None \
                else args.plan_id
            if plan_id is None:
                raise ValidationError("plan id is required.")
            item_id = service.add_plan_item(
                plan_id, args.tooth, args.procedure,
                _money(args, "price", "price_cents"), args.surfaces)
            _emit_id(args, "plan_item_id", item_id)
        elif command == "plan-approve":
            plan_id = _resolve_id(args, "plan id")
            service.approve_plan(plan_id)
            _emit(args, {"plan_id": plan_id, "status": "approved"})
        elif command == "plan-item-complete":
            item_id = _resolve_id(args, "plan item id")
            charge_id = service.complete_plan_item(
                item_id, args.completed_date or _today())
            _emit(args, {"plan_item_id": item_id, "charge_id": charge_id})
        elif command == "plan-item-cancel":
            item_id = _resolve_id(args, "plan item id")
            service.cancel_plan_item(item_id)
            _emit(args, {"plan_item_id": item_id, "status": "cancelled"})
        elif command == "plan-show":
            _emit(args, service.get_plan(_resolve_id(args, "plan id")))
        elif command == "visit-add":
            visit_id = service.record_visit(
                args.patient_id, args.dentist_id,
                args.visit_date or _today(), args.summary, args.diagnosis,
                args.appointment_id)
            _emit_id(args, "visit_id", visit_id)
        elif command == "visit-list":
            _emit(args, service.list_visits(args.patient_id))
        elif command == "lab-add":
            lab_id = service.create_lab_order(
                args.patient_id, args.lab_name, args.work_type,
                args.due_date,
                _money(args, "cost", "cost_cents", required=False,
                       default=0),
                args.tooth)
            _emit_id(args, "lab_order_id", lab_id)
        elif command == "lab-status":
            lab_id = _resolve_id(args, "lab order id")
            status = _resolve_status(args)
            service.set_lab_status(lab_id, status)
            _emit(args, {"lab_order_id": lab_id, "status": status})
        elif command == "lab-list":
            rows = service.list_lab_orders(args.status)
            if args.due:
                rows = [row for row in rows
                        if row["status"] not in ("fitted", "cancelled")]
                rows.sort(key=lambda row: (row["due_date"], row["id"]))
            _emit(args, rows)
        elif command == "supply-add":
            supply_id = service.add_supply(
                args.name, args.unit, args.quantity, args.reorder_level,
                _money(args, "unit_cost", "unit_cost_cents",
                       required=False, default=0))
            _emit_id(args, "supply_id", supply_id)
        elif command == "supply-adjust":
            supply_id = _resolve_id(args, "supply id")
            if args.delta_pos is not None and args.delta is not None \
                    and args.delta_pos != args.delta:
                raise ValidationError("conflicting delta values.")
            delta = args.delta_pos if args.delta_pos is not None \
                else args.delta
            if delta is None:
                raise ValidationError("delta is required.")
            result = service.adjust_supply(
                supply_id, delta, args.reason)
            _emit(args, result if isinstance(result, dict) else
                  {"supply_id": supply_id, "quantity": result})
        elif command == "supply-list":
            _emit(args, service.list_supplies(args.low_only))
        elif command == "charge-add":
            charge_id = service.add_charge(
                args.patient_id, args.description,
                _money(args, "amount", "amount_cents"),
                args.charge_date or _today(), args.visit_id)
            _emit_id(args, "charge_id", charge_id)
        elif command == "charge-void":
            charge_id = _resolve_id(args, "charge id")
            service.void_charge(charge_id, args.reason)
            _emit(args, {"charge_id": charge_id, "voided": True,
                         "void_reason": args.reason})
        elif command == "payment-add":
            payment_id = service.record_payment(
                args.patient_id, _money(args, "amount", "amount_cents"),
                args.payment_date or _today(), args.method)
            _emit_id(args, "payment_id", payment_id)
        elif command == "balance":
            patient_id = _resolve_id(args, "patient id")
            balance = dict(service.patient_balance(patient_id))
            balance.setdefault("patient_id", patient_id)
            _emit(args, balance)
        elif command == "recall-set":
            recall_id = service.set_recall(
                args.patient_id, args.recall_type, args.due_date)
            _emit_id(args, "recall_id", recall_id)
        elif command == "recall-list":
            _emit(args, service.list_recalls(
                args.due_before, args.include_done))
        elif command == "recall-complete":
            recall_id = _resolve_id(args, "recall id")
            completed = service.complete_recall(
                recall_id, args.completed_date or _today(),
                next_due=args.next_due)
            _emit(args, {"recall_id": recall_id, "status": "done",
                         "next_recall_id": completed["next_recall_id"],
                         "next_due_date": completed["next_due_date"]})
        elif command == "dashboard":
            _emit(args, reports.dashboard(store, args.today or _today()))
        elif command == "arrears":
            _emit(args, reports.arrears(store))
        elif command == "recalls":
            _emit(args, reports.recalls_due(
                store, args.today or _today(), args.within_days))
        elif command == "workload":
            start_date, end_date = _workload_range(
                args.start_date, args.end_date)
            _emit(args, reports.dentist_workload(
                store, start_date, end_date))
        elif command == "revenue":
            _emit(args, reports.revenue_by_month(store))
        elif command == "export":
            counts = io_csv.export_all(store, args.directory)
            _emit(args, {"directory": args.directory, "exported": counts})
        elif command == "import":
            counts = io_csv.import_all(
                store, args.directory, replace=args.replace)
            _emit(args, {"directory": args.directory, "imported": counts})
        else:  # pragma: no cover - argparse restricts the choices
            raise ValidationError(f"unknown command: {command}")
    finally:
        store.close()
    return 0


def main(argv=None):
    """Run the CLI; return the process exit code (0 ok, 2 on error)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        print("error: a command is required (see --help)", file=sys.stderr)
        return 2
    db_path = getattr(args, "db", None) or os.environ.get(ENV_DB) \
        or DEFAULT_DB
    try:
        return _run(args, db_path)
    except BrokenPipeError:  # pragma: no cover - piping into head, etc.
        return 0
    except KeyboardInterrupt:  # pragma: no cover - serve Ctrl+C
        return 0
    except DentalDeskError as exc:
        print(f"error: {_sanitize(exc)}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"error: {_sanitize(exc)}", file=sys.stderr)
        return 2


def main_entry():
    """Console-script entry point."""
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    main_entry()
