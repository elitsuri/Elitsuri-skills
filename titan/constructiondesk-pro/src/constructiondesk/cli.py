"""Command-line interface for ConstructionDesk Pro.

Usage: ``constructiondesk [--db PATH] [--json] <command> [options]``

Commands are grouped: ``client add|list``, ``project
add|list|show|status``, ``budget add|list``, ``task add|list|progress``,
``subcontractor add|list``, ``subcontract add|list|status``,
``material add|list|receive|use``, ``expense add|list|void``,
``change-order add|list|status``, ``invoice add|list|void``,
``payment add|list``, ``safety add|list|resolve``, ``log add|list``
and ``report dashboard|budget|arrears|schedule|shortages|cashflow``,
plus ``init``, ``demo``, ``balance``, ``export``, ``import`` and
``serve``.

The database defaults to ``$CONSTRUCTIONDESK_DB`` or
``constructiondesk.db`` in the current directory.  ``--db`` and
``--json`` are accepted before the command, after the group and after
the subcommand.  Money options (``--contract``, ``--planned``,
``--agreed``, ``--unit-cost``, ``--amount``) take decimal strings like
``1250.50`` and are parsed to integer cents; each also has a
``-cents`` integer twin.  Change-order amounts may be negative.
Material quantities are decimal strings like ``12.5``.

Exit codes: 0 on success, 2 on any expected failure, reported as
``error: ...`` on stderr with no traceback.  With ``--json``, commands
print one JSON document instead of human-readable lines.
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import date

from constructiondesk import io_csv, reports
from constructiondesk.domain import parse_money_to_cents
from constructiondesk.errors import ConstructionDeskError, ValidationError
from constructiondesk.services import ConstructionService
from constructiondesk.store import Store

__all__ = ["build_parser", "main", "main_entry"]

DEFAULT_DB = "constructiondesk.db"
ENV_DB = "CONSTRUCTIONDESK_DB"
ENV_TOKEN = "CONSTRUCTIONDESK_TOKEN"


def _bounded_int(text):
    """argparse type for ids/counts/cents: reject absurd digit counts
    before int() ever sees them (a 5000-digit id is a clean usage
    error, exit 2, never a traceback)."""
    if len(str(text).strip().lstrip("+-")) > 18:
        raise argparse.ArgumentTypeError(
            f"number has too many digits: {str(text)[:20]}...")
    try:
        return int(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            f"invalid whole number: {text!r}") from None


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


def _format_value(value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return _sanitize(value)


def _emit(args, data):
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
                    f"{k}={_format_value(v)}" for k, v in row.items()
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
                            f"{k}={_format_value(v)}"
                            for k, v in row.items()
                            if not isinstance(v, (dict, list))))
                    else:
                        print(f"  {_sanitize(row)}")
            elif isinstance(value, dict):
                print(f"{key}: " + " ".join(
                    f"{k}={_format_value(v)}" for k, v in value.items()
                    if not isinstance(v, (dict, list))))
            else:
                print(f"{key}={_format_value(value)}")
        return
    print(_sanitize(data))


def _today():
    return date.today().isoformat()


def _money(args, decimal_attr, cents_attr, required=True, default=None,
           signed=False):
    """Resolve a money option given as decimal string or integer cents."""
    cents = getattr(args, cents_attr, None)
    decimal = getattr(args, decimal_attr, None)
    if cents is not None and decimal is not None:
        raise ValidationError(
            f"give only one of --{decimal_attr.replace('_', '-')} and "
            f"--{cents_attr.replace('_', '-')}.")
    if cents is not None:
        if cents < 0 and not signed:
            raise ValidationError("amount must not be negative.")
        return cents
    if decimal is not None:
        value = parse_money_to_cents(decimal)
        if value < 0 and not signed:
            raise ValidationError("amount must not be negative.")
        return value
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

def _globals(parser):
    # Accept the globals after the (sub)command too.  SUPPRESS keeps the
    # subparser from overwriting a value given earlier on the line.
    parser.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH",
                        help="database file path")
    parser.add_argument("--json", action="store_true",
                        default=argparse.SUPPRESS,
                        help="machine-readable JSON output")
    return parser


def _group(subparsers, name, help_text):
    parser = subparsers.add_parser(
        name, help=help_text, description=help_text)
    _globals(parser)
    parser.set_defaults(group=name)
    nested = parser.add_subparsers(dest="action", metavar="ACTION")
    return nested


def _sub(subparsers, name, help_text):
    parser = subparsers.add_parser(
        name, help=help_text, description=help_text)
    _globals(parser)
    return parser


def _id_args(parser, label="record"):
    parser.add_argument("id", nargs="?", type=_bounded_int, default=None,
                        help=f"{label} id")
    parser.add_argument("--id", dest="id_option", type=_bounded_int, default=None,
                        help=f"{label} id")


def _status_args(parser, help_text="new status"):
    parser.add_argument("status", nargs="?", default=None, help=help_text)
    parser.add_argument("--status", dest="status_option", default=None,
                        help=help_text)


def _money_args(parser, name, help_text, required=False):
    parser.add_argument(f"--{name}", default=None, metavar="AMOUNT",
                        required=False,
                        help=help_text + (" (required)" if required else ""))
    parser.add_argument(f"--{name}-cents", type=_bounded_int, default=None,
                        metavar="CENTS",
                        help=f"{help_text}, as integer cents")


def _project_arg(parser, required=True):
    parser.add_argument("--project", "--project-id", dest="project_id",
                        type=_bounded_int, required=required, help="project id")


def _date_arg(parser, *names, dest, help_text, required=False):
    parser.add_argument(*names, dest=dest, default=None,
                        metavar="YYYY-MM-DD", required=required,
                        help=help_text)


def build_parser():
    parser = _Parser(
        prog="constructiondesk",
        description="ConstructionDesk Pro - project management for "
                    "small contractors.")
    parser.add_argument(
        "--db", default=None, metavar="PATH",
        help=f"database file path (default: ${ENV_DB} or {DEFAULT_DB})")
    parser.add_argument("--json", action="store_true", default=None,
                        help="machine-readable JSON output")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    _sub(sub, "init", "create/open the database and its schema")

    p = _sub(sub, "demo", "seed demonstration data")
    _date_arg(p, "--today", dest="today",
              help_text="reference date for the demo data")

    # -- clients ------------------------------------------------------
    g = _group(sub, "client", "manage clients")
    p = _sub(g, "add", "add a client")
    p.add_argument("--name", required=True, help="client name")
    p.add_argument("--contact", default="", help="contact person")
    p.add_argument("--email", default="", help="email address")
    p.add_argument("--phone", default="", help="phone number")
    p.add_argument("--address", default="", help="postal address")
    p = _sub(g, "list", "list clients")
    p.add_argument("--search", default=None,
                   help="search name/contact/email/phone/address")
    p = _sub(g, "show", "show one client")
    _id_args(p, "client")

    # -- projects -----------------------------------------------------
    g = _group(sub, "project", "manage projects")
    p = _sub(g, "add", "add a project")
    p.add_argument("--client", "--client-id", dest="client_id",
                   type=_bounded_int, required=True, help="client id")
    p.add_argument("--name", required=True, help="project name")
    p.add_argument("--site-address", "--address", dest="site_address",
                   default="", help="site address")
    _money_args(p, "contract", "contract value")
    _date_arg(p, "--start-date", dest="start_date", help_text="start date")
    _date_arg(p, "--end-date", dest="end_date", help_text="end date")
    p.add_argument("--manager", default="", help="project manager")
    p = _sub(g, "list", "list projects")
    p.add_argument("--status", default=None,
                   help="planned, active, on_hold, completed, cancelled")
    p.add_argument("--client", "--client-id", dest="client_id",
                   type=_bounded_int, default=None, help="only this client")
    p = _sub(g, "show", "show one project with its balance summary")
    _id_args(p, "project")
    p = _sub(g, "status", "change a project status")
    _id_args(p, "project")
    _status_args(p, "planned, active, on_hold, completed, or cancelled")

    # -- budget -------------------------------------------------------
    g = _group(sub, "budget", "manage project budget lines")
    p = _sub(g, "add", "add a budget line")
    _project_arg(p)
    p.add_argument("--category", required=True, help="budget category")
    _money_args(p, "planned", "planned amount", required=True)
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(g, "list", "list a project's budget lines")
    _project_arg(p)

    # -- tasks --------------------------------------------------------
    g = _group(sub, "task", "manage project tasks")
    p = _sub(g, "add", "add a task")
    _project_arg(p)
    p.add_argument("--title", required=True, help="task title")
    _date_arg(p, "--due-date", "--due", dest="due_date",
              help_text="due date")
    p.add_argument("--assignee", default="", help="assignee name")
    p.add_argument("--milestone", action="store_true",
                   help="mark as a milestone")
    p.add_argument("--depends-on", "--depends-on-id", dest="depends_on_id",
                   type=_bounded_int, default=None, help="dependency task id")
    p = _sub(g, "list", "list tasks")
    _project_arg(p, required=False)
    p.add_argument("--status", default=None,
                   help="pending, in_progress, done, blocked, cancelled")
    p = _sub(g, "progress", "update a task's progress/status")
    _id_args(p, "task")
    p.add_argument("--percent", "--progress", "--progress-percent",
                   dest="progress_percent", type=_bounded_int, required=True,
                   help="progress percent 0-100")
    p.add_argument("--status", dest="status_option", default=None,
                   help="pending, in_progress, done, blocked, cancelled")
    p = _sub(g, "show", "show one task")
    _id_args(p, "task")

    # -- subcontractors / subcontracts ---------------------------------
    g = _group(sub, "subcontractor", "manage subcontractors")
    p = _sub(g, "add", "add a subcontractor")
    p.add_argument("--name", required=True, help="subcontractor name")
    p.add_argument("--trade", default="", help="trade, e.g. plumbing")
    p.add_argument("--contact", default="", help="contact person")
    p.add_argument("--email", default="", help="email address")
    p.add_argument("--phone", default="", help="phone number")
    _sub(g, "list", "list subcontractors")
    p = _sub(g, "show", "show one subcontractor")
    _id_args(p, "subcontractor")

    g = _group(sub, "subcontract", "manage subcontracts")
    p = _sub(g, "add", "add a subcontract")
    _project_arg(p)
    p.add_argument("--subcontractor", "--subcontractor-id",
                   dest="subcontractor_id", type=_bounded_int, required=True,
                   help="subcontractor id")
    p.add_argument("--trade", required=True, help="trade, e.g. plumbing")
    _money_args(p, "agreed", "agreed amount", required=True)
    _date_arg(p, "--start-date", dest="start_date", help_text="start date")
    _date_arg(p, "--end-date", dest="end_date", help_text="end date")
    p = _sub(g, "list", "list subcontracts")
    _project_arg(p, required=False)
    p = _sub(g, "status", "change a subcontract status")
    _id_args(p, "subcontract")
    _status_args(p, "draft, active, completed, or cancelled")

    # -- materials ------------------------------------------------------
    g = _group(sub, "material", "manage project materials")
    p = _sub(g, "add", "add a planned material")
    _project_arg(p)
    p.add_argument("--name", required=True, help="material name")
    p.add_argument("--unit", required=True, help="unit, e.g. bags, m3, pcs")
    p.add_argument("--planned-qty", "--qty", dest="planned_qty",
                   required=True, metavar="QTY",
                   help="planned quantity, e.g. 12.5")
    _money_args(p, "unit-cost", "unit cost")
    p.add_argument("--supplier", default="", help="supplier name")
    p = _sub(g, "list", "list materials")
    _project_arg(p, required=False)
    p.add_argument("--low-only", action="store_true",
                   help="only materials received below plan")
    for action, help_text in (("receive", "record a material delivery"),
                              ("use", "record material consumption")):
        p = _sub(g, action, help_text)
        _id_args(p, "material")
        p.add_argument("--qty", "--quantity", dest="qty", required=True,
                       metavar="QTY", help="quantity, e.g. 12.5")

    # -- expenses -------------------------------------------------------
    g = _group(sub, "expense", "manage project expenses")
    p = _sub(g, "add", "add an expense")
    _project_arg(p)
    p.add_argument("--category", required=True, help="expense category")
    _money_args(p, "amount", "expense amount", required=True)
    _date_arg(p, "--date", "--expense-date", dest="expense_date",
              help_text="expense date (default: today)")
    p.add_argument("--vendor", default="", help="vendor name")
    p.add_argument("--budget-line", "--budget-line-id",
                   dest="budget_line_id", type=_bounded_int, default=None,
                   help="budget line id")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(g, "list", "list expenses")
    _project_arg(p, required=False)
    p = _sub(g, "void", "void an expense")
    _id_args(p, "expense")
    p.add_argument("--reason", required=True,
                   help="reason for voiding (required, audited)")

    # -- change orders --------------------------------------------------
    g = _group(sub, "change-order", "manage change orders")
    p = _sub(g, "add", "add a change order (amount may be negative)")
    _project_arg(p)
    p.add_argument("--title", required=True, help="change order title")
    _money_args(p, "amount", "signed amount", required=True)
    p.add_argument("--description", default="", help="description")
    p = _sub(g, "list", "list change orders")
    _project_arg(p, required=False)
    p.add_argument("--status", default=None,
                   help="draft, submitted, approved, rejected")
    p = _sub(g, "status", "change a change order status")
    _id_args(p, "change order")
    _status_args(p, "draft, submitted, approved, or rejected")

    # -- invoices / payments --------------------------------------------
    g = _group(sub, "invoice", "manage project invoices")
    p = _sub(g, "add", "add an invoice (number assigned automatically)")
    _project_arg(p)
    _money_args(p, "amount", "invoice amount", required=True)
    _date_arg(p, "--issue-date", "--date", dest="issue_date",
              help_text="issue date (default: today)")
    _date_arg(p, "--due-date", "--due", dest="due_date",
              help_text="due date (required)")
    p.add_argument("--description", default="", help="description")
    p = _sub(g, "list", "list invoices")
    _project_arg(p, required=False)
    p.add_argument("--status", default=None,
                   help="unpaid, partially_paid, paid, void, open")
    p = _sub(g, "show", "show one invoice with its balance")
    _id_args(p, "invoice")
    p = _sub(g, "void", "void an invoice")
    _id_args(p, "invoice")
    p.add_argument("--reason", required=True,
                   help="reason for voiding (required, audited)")

    g = _group(sub, "payment", "manage invoice payments")
    p = _sub(g, "add", "record a payment against an invoice")
    p.add_argument("--invoice", "--invoice-id", dest="invoice_id",
                   type=_bounded_int, required=True, help="invoice id")
    _money_args(p, "amount", "payment amount", required=True)
    _date_arg(p, "--date", "--payment-date", dest="payment_date",
              help_text="payment date (default: today)")
    p.add_argument("--method", default="",
                   help="cash, card, transfer, or other")
    p = _sub(g, "list", "list payments")
    p.add_argument("--invoice", "--invoice-id", dest="invoice_id",
                   type=_bounded_int, default=None, help="only this invoice")
    _project_arg(p, required=False)

    p = _sub(sub, "balance", "show a project's money balance")
    p.add_argument("id", nargs="?", type=_bounded_int, default=None,
                   help="project id")
    p.add_argument("--project", "--project-id", "--id",
                   dest="id_option", type=_bounded_int, default=None,
                   help="project id")

    # -- safety / daily logs ----------------------------------------------
    g = _group(sub, "safety", "manage safety checks")
    p = _sub(g, "add", "record a safety check")
    _project_arg(p)
    _date_arg(p, "--date", "--check-date", dest="check_date",
              help_text="check date (default: today)")
    p.add_argument("--inspector", required=True, help="inspector name")
    p.add_argument("--item", required=True, help="checked item")
    p.add_argument("--result", required=True,
                   help="pass, fail, or na")
    _date_arg(p, "--corrective-due", dest="corrective_due",
              help_text="corrective action due date")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(g, "list", "list safety checks")
    _project_arg(p, required=False)
    p.add_argument("--open-only", action="store_true",
                   help="only unresolved failed checks")
    p = _sub(g, "resolve", "resolve a safety check")
    _id_args(p, "safety check")
    _date_arg(p, "--date", "--resolved-date", dest="resolved_date",
              help_text="resolved date (default: today)")

    g = _group(sub, "log", "manage daily site logs")
    p = _sub(g, "add", "add a daily log entry")
    _project_arg(p)
    _date_arg(p, "--date", "--log-date", dest="log_date",
              help_text="log date (default: today)")
    p.add_argument("--crew-count", "--crew", dest="crew_count", type=_bounded_int,
                   default=0, help="crew size on site")
    p.add_argument("--weather", default="", help="weather summary")
    p.add_argument("--work-done", dest="work_done", default="",
                   help="work completed")
    p.add_argument("--delays", default="", help="delays encountered")
    p = _sub(g, "list", "list daily logs")
    _project_arg(p, required=False)

    # -- reports ----------------------------------------------------------
    g = _group(sub, "report", "read-only reports")
    p = _sub(g, "dashboard", "headline numbers")
    _date_arg(p, "--today", dest="today",
              help_text="reference date (default: today)")
    p = _sub(g, "budget", "budget vs actual for one project")
    _project_arg(p)
    p = _sub(g, "arrears", "overdue invoices, worst first")
    _date_arg(p, "--today", dest="today",
              help_text="reference date (default: today)")
    p = _sub(g, "schedule", "task schedule with overdue/blocked flags")
    _project_arg(p, required=False)
    _date_arg(p, "--today", dest="today",
              help_text="reference date (default: today)")
    _sub(g, "shortages", "materials short of plan")
    _sub(g, "workload", "subcontractor workload")
    _sub(g, "cashflow", "invoiced vs paid vs expenses by month")

    # -- data / server ------------------------------------------------------
    p = _sub(sub, "export", "export all tables to CSV files")
    p.add_argument("directory", help="output directory")

    p = _sub(sub, "import",
             "import CSV data (all-or-nothing): a directory of "
             "<table>.csv files, or one file with --table")
    p.add_argument("path", help="input directory or CSV file")
    p.add_argument("--table", default=None,
                   help="table name when importing a single CSV file")
    p.add_argument("--replace", action="store_true",
                   help="clear existing data first (same transaction; "
                        "directory import only)")

    p = _sub(sub, "serve", "serve the local web interface")
    p.add_argument("--host", default="127.0.0.1", help="bind host")
    p.add_argument("--port", type=_bounded_int, default=8765, help="bind port")
    p.add_argument("--token", default=None,
                   help="access token (prefer the "
                        f"${ENV_TOKEN} environment variable: "
                        "--token is visible in the process list "
                        "and shell history)")

    return parser


# ---------------------------------------------------------------------------
# Command dispatch
# ---------------------------------------------------------------------------

def _run_group(args, store, service):
    group = args.command
    action = getattr(args, "action", None)
    if not action:
        raise ValidationError(
            f"a subcommand is required: constructiondesk {group} "
            f"<action> (see --help)")

    if group == "client":
        if action == "add":
            _emit(args, service.add_client(
                args.name, args.contact, args.email, args.phone,
                args.address))
        elif action == "list":
            _emit(args, service.list_clients(args.search or ""))
        elif action == "show":
            _emit(args, service.get_client(_resolve_id(args, "client id")))
    elif group == "project":
        if action == "add":
            _emit(args, service.add_project(
                args.client_id, args.name, args.site_address,
                _money(args, "contract", "contract_cents",
                       required=False, default=0),
                args.start_date or "", args.end_date or "", args.manager))
        elif action == "list":
            _emit(args, service.list_projects(args.status,
                                              args.client_id))
        elif action == "show":
            project_id = _resolve_id(args, "project id")
            _emit(args, reports.project_summary(store, project_id))
        elif action == "status":
            _emit(args, service.set_project_status(
                _resolve_id(args, "project id"), _resolve_status(args)))
    elif group == "budget":
        if action == "add":
            _emit(args, service.add_budget_line(
                args.project_id, args.category,
                _money(args, "planned", "planned_cents"), args.notes))
        elif action == "list":
            _emit(args, service.list_budget_lines(args.project_id))
    elif group == "task":
        if action == "add":
            _emit(args, service.add_task(
                args.project_id, args.title, args.due_date or "",
                args.assignee, args.milestone, args.depends_on_id))
        elif action == "list":
            _emit(args, service.list_tasks(args.project_id, args.status))
        elif action == "progress":
            _emit(args, service.set_task_progress(
                _resolve_id(args, "task id"), args.progress_percent,
                args.status_option))
        elif action == "show":
            _emit(args, service.get_task(_resolve_id(args, "task id")))
    elif group == "subcontractor":
        if action == "add":
            _emit(args, service.add_subcontractor(
                args.name, args.trade, args.contact, args.email,
                args.phone))
        elif action == "list":
            _emit(args, service.list_subcontractors())
        elif action == "show":
            _emit(args, service.get_subcontractor(
                _resolve_id(args, "subcontractor id")))
    elif group == "subcontract":
        if action == "add":
            _emit(args, service.add_subcontract(
                args.project_id, args.subcontractor_id, args.trade,
                _money(args, "agreed", "agreed_cents"),
                args.start_date or "", args.end_date or ""))
        elif action == "list":
            _emit(args, service.list_subcontracts(args.project_id))
        elif action == "status":
            _emit(args, service.set_subcontract_status(
                _resolve_id(args, "subcontract id"),
                _resolve_status(args)))
    elif group == "material":
        if action == "add":
            _emit(args, service.add_material(
                args.project_id, args.name, args.unit, args.planned_qty,
                _money(args, "unit_cost", "unit_cost_cents",
                       required=False, default=0),
                args.supplier))
        elif action == "list":
            _emit(args, service.list_materials(args.project_id,
                                               args.low_only))
        elif action == "receive":
            _emit(args, service.receive_material(
                _resolve_id(args, "material id"), args.qty))
        elif action == "use":
            _emit(args, service.use_material(
                _resolve_id(args, "material id"), args.qty))
    elif group == "expense":
        if action == "add":
            _emit(args, service.add_expense(
                args.project_id, args.category,
                _money(args, "amount", "amount_cents"),
                args.expense_date or _today(), args.vendor,
                args.budget_line_id, args.notes))
        elif action == "list":
            _emit(args, service.list_expenses(args.project_id))
        elif action == "void":
            _emit(args, service.void_expense(
                _resolve_id(args, "expense id"), args.reason))
    elif group == "change-order":
        if action == "add":
            _emit(args, service.add_change_order(
                args.project_id, args.title,
                _money(args, "amount", "amount_cents", signed=True),
                args.description))
        elif action == "list":
            _emit(args, service.list_change_orders(args.project_id,
                                                   args.status))
        elif action == "status":
            _emit(args, service.set_change_order_status(
                _resolve_id(args, "change order id"),
                _resolve_status(args)))
    elif group == "invoice":
        if action == "add":
            if not args.due_date:
                raise ValidationError("--due-date is required.")
            _emit(args, service.add_invoice(
                args.project_id, _money(args, "amount", "amount_cents"),
                args.issue_date or _today(), args.due_date,
                args.description))
        elif action == "list":
            _emit(args, service.list_invoices(args.project_id,
                                              args.status))
        elif action == "show":
            invoice_id = _resolve_id(args, "invoice id")
            invoice = dict(service.get_invoice(invoice_id))
            balance = service.invoice_balance(invoice_id)
            if isinstance(balance, dict):
                for key, value in balance.items():
                    invoice.setdefault(key, value)
            else:
                invoice.setdefault("balance_cents", balance)
            _emit(args, invoice)
        elif action == "void":
            _emit(args, service.void_invoice(
                _resolve_id(args, "invoice id"), args.reason))
    elif group == "payment":
        if action == "add":
            _emit(args, service.record_payment(
                args.invoice_id, _money(args, "amount", "amount_cents"),
                args.payment_date or _today(), args.method))
        elif action == "list":
            if args.invoice_id is not None and args.project_id is not None:
                raise ValidationError(
                    "give only one of --invoice and --project.")
            if args.project_id is not None:
                _emit(args, service.list_payments(
                    project_id=args.project_id))
            else:
                _emit(args, service.list_payments(args.invoice_id))
    elif group == "safety":
        if action == "add":
            _emit(args, service.add_safety_check(
                args.project_id, args.check_date or _today(),
                args.inspector, args.item, args.result,
                args.corrective_due or "", args.notes))
        elif action == "list":
            _emit(args, service.list_safety_checks(args.project_id,
                                                   args.open_only))
        elif action == "resolve":
            _emit(args, service.resolve_safety_check(
                _resolve_id(args, "safety check id"),
                args.resolved_date or _today()))
    elif group == "log":
        if action == "add":
            _emit(args, service.add_daily_log(
                args.project_id, args.log_date or _today(),
                args.crew_count, args.weather, args.work_done,
                args.delays))
        elif action == "list":
            _emit(args, service.list_daily_logs(args.project_id))
    elif group == "report":
        if action == "dashboard":
            _emit(args, reports.dashboard(store, args.today or _today()))
        elif action == "budget":
            _emit(args, reports.budget_vs_actual(store, args.project_id))
        elif action == "arrears":
            _emit(args, reports.arrears(store, args.today or _today()))
        elif action == "schedule":
            _emit(args, reports.task_schedule(
                store, args.project_id, args.today or _today()))
        elif action == "shortages":
            _emit(args, reports.material_shortages(store))
        elif action == "workload":
            _emit(args, reports.subcontractor_workload(store))
        elif action == "cashflow":
            _emit(args, reports.monthly_cashflow(store))
    else:  # pragma: no cover - argparse restricts the choices
        raise ValidationError(f"unknown command: {group} {action}")
    return 0


def _run(args, db_path):
    command = args.command

    if command == "serve":
        if not isinstance(args.port, int) \
                or not 1 <= args.port <= 65535:
            raise ValidationError(
                f"invalid port: {args.port!r} (expected 1-65535)")
        if not str(args.host or "").strip():
            raise ValidationError("host must not be empty")
        token = args.token or os.environ.get(ENV_TOKEN) or None
        # Imported lazily so the CLI works even if the web layer is absent.
        try:
            from constructiondesk.web import serve
        except ImportError:
            raise ValidationError(
                "the web interface is not available in this build"
            ) from None
        try:
            serve(db_path, args.host, args.port, token)
        except (ValueError, OSError) as exc:
            # Refusals (non-loopback without token, short token) and
            # bind failures are user errors: clean message, exit 2.
            raise ValidationError(str(exc)) from None
        return 0

    store = Store(db_path)
    try:
        service = ConstructionService(store)
        if command == "init":
            _emit(args, {"database": db_path, "status": "ready"})
        elif command == "demo":
            result = service.seed_demo(args.today or None)
            _emit(args, result if isinstance(result, dict)
                  else {"seeded": result})
        elif command == "balance":
            project_id = _resolve_id(args, "project id")
            balance = dict(service.project_balance(project_id))
            balance.setdefault("project_id", project_id)
            _emit(args, balance)
        elif command == "export":
            paths = io_csv.export_all(store, args.directory)
            _emit(args, {"directory": args.directory,
                         "files": paths,
                         "exported": [os.path.basename(p) for p in paths]})
        elif command == "import":
            if args.table:
                if args.replace:
                    raise ValidationError(
                        "--replace applies to directory imports only.")
                count = io_csv.import_csv(store, args.table, args.path)
                _emit(args, {"table": args.table, "path": args.path,
                             "imported": count})
            elif os.path.isdir(args.path):
                counts = io_csv.import_all(
                    store, args.path, replace=args.replace)
                _emit(args, {"directory": args.path, "imported": counts})
            else:
                raise ValidationError(
                    "import needs a directory of <table>.csv files, "
                    "or a single CSV file with --table TABLE.")
        else:
            return _run_group(args, store, service)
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
    except ConstructionDeskError as exc:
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
