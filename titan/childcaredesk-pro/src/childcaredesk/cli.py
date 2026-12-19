"""Command-line interface for ChildcareDesk Pro.

The global ``--db`` option comes before the subcommand; it falls back to
the ``CHILDCAREDESK_DB`` environment variable and then to
``childcaredesk.db`` in the current directory.  All money amounts on the
command line are decimal strings (for example ``"500.00"``) and money in
the output is rendered with :func:`childcaredesk.domain.format_cents`.
Errors are printed as ``Error: ...`` to stderr and return exit code 1.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys

from . import io_csv, reports, services
from .domain import format_cents
from .errors import ChildcareDeskError
from .store import Store

DEFAULT_DB = "childcaredesk.db"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8772


class _CliError(Exception):
    """Raised for command-line usage errors (reported like other errors)."""


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that raises instead of exiting with code 2."""

    def error(self, message):  # noqa: D102 - argparse hook
        raise _CliError(message)


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------

def _format_value(key, value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key.endswith("_cents") and isinstance(value, int):
        return format_cents(value)
    if isinstance(value, dict):
        inner = ", ".join(
            f"{k}={_format_value(k, v)}" for k, v in value.items()
        )
        return "{" + inner + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_format_value(key, v) for v in value) + "]"
    return str(value)


def _print_obj(obj, indent=0):
    """Print a dict/list/scalar returned by services or reports."""
    pad = "  " * indent
    if isinstance(obj, dict):
        if not obj:
            print(f"{pad}(none)")
            return
        for key, value in obj.items():
            if isinstance(value, dict):
                print(f"{pad}{key}:")
                _print_obj(value, indent + 1)
            elif isinstance(value, list) and value and isinstance(value[0], dict):
                print(f"{pad}{key}:")
                _print_obj(value, indent + 1)
            else:
                print(f"{pad}{key}: {_format_value(key, value)}")
    elif isinstance(obj, list):
        if not obj:
            print(f"{pad}(none)")
            return
        for item in obj:
            if isinstance(item, dict):
                row = " ".join(
                    f"{k}={_format_value(k, v)}" for k, v in item.items()
                )
                print(f"{pad}{row}")
            else:
                print(f"{pad}{_format_value('', item)}")
    else:
        print(f"{pad}{_format_value('', obj)}")


def _required(value, option):
    if value is None or value == "":
        raise _CliError(f"missing required option {option}")
    return value


# --------------------------------------------------------------------------
# Argument parser construction
# --------------------------------------------------------------------------

def _build_parser():
    parser = _Parser(
        prog="childcaredesk",
        description="ChildcareDesk Pro - local-first childcare management.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (default: $CHILDCAREDESK_DB or "
        "childcaredesk.db)",
    )
    sub = parser.add_subparsers(dest="command")

    def add(name, **kwargs):
        return sub.add_parser(name, **kwargs)

    add("init", help="Create/initialize the database")
    add("demo", help="Load fictional demo data into an empty database")

    p = add("dashboard", help="Show the dashboard summary")
    p.add_argument("--date", default=None, help="Date YYYY-MM-DD (default today)")

    add("settings", help="Show all settings")
    p = add("set", help="Update one setting")
    p.add_argument("key")
    p.add_argument("value")

    # Groups -------------------------------------------------------------
    p = add("group", help="Manage groups")
    gsub = p.add_subparsers(dest="group_command")
    q = gsub.add_parser("add", help="Add a group")
    q.add_argument("name")
    q.add_argument("--age-min-months", "--age-min", type=int, required=True,
                   dest="age_min_months")
    q.add_argument("--age-max-months", "--age-max", type=int, required=True,
                   dest="age_max_months")
    q.add_argument("--capacity", type=int, required=True)
    q.add_argument("--ratio-children-per-staff", "--ratio", type=int, default=8,
                   dest="ratio_children_per_staff")
    q.add_argument("--notes", default="")
    q = gsub.add_parser("list", help="List groups")
    q.add_argument("--active-only", action="store_true")

    # Staff --------------------------------------------------------------
    p = add("staff", help="Manage staff")
    gsub = p.add_subparsers(dest="staff_command")
    q = gsub.add_parser("add", help="Add a staff member")
    q.add_argument("full_name")
    q.add_argument("--role", default="assistant")
    q.add_argument("--email", default="")
    q.add_argument("--phone", default="")
    q.add_argument("--certification-expiry", default="",
                   dest="certification_expiry")
    q.add_argument("--notes", default="")
    gsub.add_parser("list", help="List staff")

    # Guardians ----------------------------------------------------------
    p = add("guardian", help="Manage guardians")
    gsub = p.add_subparsers(dest="guardian_command")
    q = gsub.add_parser("add", help="Add a guardian")
    q.add_argument("full_name")
    q.add_argument("--email", default="")
    q.add_argument("--phone", default="")
    q.add_argument("--notes", default="")
    gsub.add_parser("list", help="List guardians")

    # Tuition plans ------------------------------------------------------
    p = add("plan", help="Manage tuition plans")
    gsub = p.add_subparsers(dest="plan_command")
    q = gsub.add_parser("add", help="Add a tuition plan")
    q.add_argument("name")
    q.add_argument("--monthly", required=True,
                   help="Monthly tuition as a money string, e.g. 500.00")
    q.add_argument("--registration", default="0",
                   help="Registration fee as a money string")
    q.add_argument("--sibling-discount-bp", type=int, default=0,
                   dest="sibling_discount_bp",
                   help="Sibling discount in basis points (1000 = 10%%)")
    q.add_argument("--notes", default="")
    gsub.add_parser("list", help="List tuition plans")

    # Children -----------------------------------------------------------
    p = add("child", help="Manage children")
    gsub = p.add_subparsers(dest="child_command")
    q = gsub.add_parser("add", help="Add a child (starts on the waitlist)")
    q.add_argument("first_name")
    q.add_argument("last_name")
    q.add_argument("--date-of-birth", "--dob", required=True,
                   dest="date_of_birth", help="Date of birth YYYY-MM-DD")
    q.add_argument("--allergies", default="")
    q.add_argument("--medical-notes", default="", dest="medical_notes")
    q.add_argument("--notes", default="")
    q = gsub.add_parser("list", help="List children")
    q.add_argument("--status", default=None)
    q.add_argument("--group-id", type=int, default=None, dest="group_id")
    q = gsub.add_parser("show", help="Show one child")
    q.add_argument("child_id", type=int)

    p = add("link-guardian", help="Link a guardian to a child")
    p.add_argument("child_id", type=int)
    p.add_argument("guardian_id", type=int)
    p.add_argument("--relationship", default="")
    p.add_argument("--primary", "--is-primary", action="store_true",
                   dest="is_primary")
    p.add_argument("--can-pickup", action=argparse.BooleanOptionalAction,
                   default=True, dest="can_pickup")
    p.add_argument("--emergency-order", type=int, default=0,
                   dest="emergency_order")

    p = add("update-guardian-link",
            help="Update a child-guardian link (pickup, primary, ...)")
    p.add_argument("child_id", type=int)
    p.add_argument("guardian_id", type=int)
    p.add_argument("--relationship", default=None)
    p.add_argument("--primary", "--is-primary",
                   action=argparse.BooleanOptionalAction, default=None,
                   dest="is_primary")
    p.add_argument("--can-pickup", action=argparse.BooleanOptionalAction,
                   default=None, dest="can_pickup")
    p.add_argument("--emergency-order", type=int, default=None,
                   dest="emergency_order")

    p = add("enroll", help="Enroll a child into a group")
    p.add_argument("child_id", type=int)
    p.add_argument("group_id", type=int)
    p.add_argument("--date", "--enrollment-date", required=True,
                   dest="enrollment_date")
    p.add_argument("--plan-id", type=int, default=None, dest="plan_id")

    p = add("withdraw", help="Withdraw or graduate a child")
    p.add_argument("child_id", type=int)
    p.add_argument("--status", default="withdrawn",
                   choices=("withdrawn", "graduated"))

    p = add("assign-plan", help="Assign a tuition plan to a child")
    p.add_argument("child_id", type=int)
    p.add_argument("plan_id", type=int)
    p.add_argument("--start-date", required=True, dest="start_date")
    p.add_argument("--end-date", default="", dest="end_date")

    p = add("assign-staff", help="Assign a staff member to a group")
    p.add_argument("group_id", type=int)
    p.add_argument("staff_id", type=int)
    p.add_argument("--start-date", required=True, dest="start_date")
    p.add_argument("--end-date", default="", dest="end_date")

    # Attendance ---------------------------------------------------------
    p = add("attendance", help="Record attendance")
    gsub = p.add_subparsers(dest="attendance_command")
    q = gsub.add_parser("record", help="Record attendance for a child")
    q.add_argument("child_id", type=int)
    q.add_argument("--date", required=True, dest="attendance_date")
    q.add_argument("--check-in", default="", dest="check_in",
                   help="Check-in time HH:MM")
    q.add_argument("--status", default="present")
    q.add_argument("--notes", default="")
    q = gsub.add_parser("list", help="List attendance rows")
    q.add_argument("--date", default=None, dest="attendance_date")
    q.add_argument("--child-id", type=int, default=None, dest="child_id")
    q.add_argument("--group-id", type=int, default=None, dest="group_id")
    q = gsub.add_parser("check-out", help="Check a child out")
    q.add_argument("attendance_id", type=int)
    q.add_argument("--time", "--check-out", required=True,
                   dest="check_out_time", help="Check-out time HH:MM")
    q.add_argument("--guardian-id", type=int, required=True, dest="guardian_id")

    # Billing ------------------------------------------------------------
    p = add("charge", help="Manage charges")
    gsub = p.add_subparsers(dest="charge_command")
    q = gsub.add_parser("add", help="Add a charge")
    q.add_argument("child_id", type=int)
    q.add_argument("--kind", default="other")
    q.add_argument("--description", required=True)
    q.add_argument("--amount", required=True, help="Money string, e.g. 25.00")
    q.add_argument("--due", "--due-date", required=True, dest="due_date")
    q.add_argument("--period", default="", help="Billing period YYYY-MM")
    q.add_argument("--discount", default="0", help="Money string")
    q = gsub.add_parser("list", help="List charges")
    q.add_argument("--child-id", type=int, default=None, dest="child_id")
    q.add_argument("--status", default=None)
    q.add_argument("--period", default=None)

    p = add("bill-month", help="Generate monthly tuition charges")
    p.add_argument("period", help="Billing period YYYY-MM")
    p.add_argument("--due", "--due-date", required=True, dest="due_date")

    p = add("pay", help="Record a payment against a charge")
    p.add_argument("charge_id", type=int)
    p.add_argument("amount_pos", nargs="?", default=None,
                   help="Amount as a money string (or use --amount)")
    p.add_argument("--amount", default=None, help="Money string, e.g. 200.00")
    p.add_argument("--date", "--payment-date", required=True,
                   dest="payment_date")
    p.add_argument("--method", default="cash")
    p.add_argument("--reference", default="")
    p.add_argument("--notes", default="")

    # Waitlist -----------------------------------------------------------
    p = add("waitlist", help="Manage the waitlist")
    gsub = p.add_subparsers(dest="waitlist_command")
    q = gsub.add_parser("add", help="Add a child to the waitlist")
    q.add_argument("child_id", type=int)
    q.add_argument("--applied-date", "--date", required=True,
                   dest="applied_date")
    q.add_argument("--desired-group-id", "--group-id", type=int, default=None,
                   dest="desired_group_id")
    q.add_argument("--priority", type=int, default=0)
    q.add_argument("--notes", default="")
    q = gsub.add_parser("list", help="List waitlist rows")
    q.add_argument("--status", default=None)
    q = gsub.add_parser("promote", help="Promote a waitlist row to enrolled")
    q.add_argument("waitlist_id", type=int)
    q.add_argument("--date", "--enrollment-date", required=True,
                   dest="enrollment_date")
    q.add_argument("--plan-id", type=int, default=None, dest="plan_id")

    # Incidents ----------------------------------------------------------
    p = add("incident", help="Manage incidents")
    gsub = p.add_subparsers(dest="incident_command")
    q = gsub.add_parser("add", help="Record an incident")
    q.add_argument("child_id", type=int)
    q.add_argument("--date", required=True, dest="incident_date")
    q.add_argument("--description", required=True)
    q.add_argument("--type", "--incident-type", default="other",
                   dest="incident_type")
    q.add_argument("--severity", default="low")
    q.add_argument("--time", default="", dest="incident_time")
    q.add_argument("--action-taken", default="", dest="action_taken")
    q.add_argument("--guardian-notified", action="store_true",
                   dest="guardian_notified")
    q.add_argument("--reported-by-staff-id", "--staff-id", type=int,
                   default=None, dest="reported_by_staff_id")
    q = gsub.add_parser("list", help="List incidents")
    q.add_argument("--child-id", type=int, default=None, dest="child_id")
    q.add_argument("--severity", default=None)

    # Documents ----------------------------------------------------------
    p = add("document", help="Manage documents")
    gsub = p.add_subparsers(dest="document_command")
    q = gsub.add_parser("add", help="Add a document record")
    q.add_argument("child_id", type=int)
    q.add_argument("--title", required=True)
    q.add_argument("--type", "--document-type", default="other",
                   dest="document_type")
    q.add_argument("--issued-date", default="", dest="issued_date")
    q.add_argument("--expiry-date", default="", dest="expiry_date")
    q.add_argument("--notes", default="")
    q = gsub.add_parser("list", help="List documents")
    q.add_argument("--child-id", type=int, default=None, dest="child_id")

    # Daily notes --------------------------------------------------------
    p = add("note", help="Manage daily notes")
    gsub = p.add_subparsers(dest="note_command")
    q = gsub.add_parser("add", help="Add or update a daily note")
    q.add_argument("child_id", type=int)
    q.add_argument("--date", required=True, dest="note_date")
    q.add_argument("--nap-minutes", type=int, default=0, dest="nap_minutes")
    q.add_argument("--meal-quality", default="", dest="meal_quality")
    q.add_argument("--mood", default="")
    q.add_argument("--note", default="")
    q = gsub.add_parser("list", help="List daily notes")
    q.add_argument("--child-id", type=int, default=None, dest="child_id")
    q.add_argument("--date", default=None, dest="note_date")

    # Reports ------------------------------------------------------------
    p = add("report", help="Run a report")
    p.add_argument(
        "name",
        choices=("occupancy", "ratio", "arrears", "billing", "waitlist",
                 "expiry", "incidents", "children", "attendance"),
    )
    p.add_argument("--date", default=None, help="Reference date YYYY-MM-DD")
    p.add_argument("--period", default=None, help="Billing period YYYY-MM")
    p.add_argument("--start", "--start-date", default=None, dest="start_date")
    p.add_argument("--end", "--end-date", default=None, dest="end_date")

    # CSV import/export --------------------------------------------------
    p = add("export", help="Export one table as CSV to stdout")
    p.add_argument("table")
    p = add("import", help="Import one table from a CSV file ('-' = stdin)")
    p.add_argument("table")
    p.add_argument("file")

    # Web server ---------------------------------------------------------
    p = add("serve", help="Start the local web interface")
    p.add_argument("--host", default=DEFAULT_HOST)
    p.add_argument("--port", type=int, default=DEFAULT_PORT)

    return parser


# --------------------------------------------------------------------------
# Command dispatch
# --------------------------------------------------------------------------

def _run_report(store, args):
    name = args.name
    if name == "occupancy":
        return reports.occupancy_report(store)
    if name == "ratio":
        return reports.ratio_report(store, on_date=args.date)
    if name == "arrears":
        return reports.arrears_report(store, on_date=args.date)
    if name == "billing":
        period = _required(args.period, "--period")
        return reports.billing_report(store, period)
    if name == "waitlist":
        return reports.waitlist_report(store, on_date=args.date)
    if name == "expiry":
        return reports.expiry_report(store, on_date=args.date)
    if name == "incidents":
        return reports.incident_report(
            store, args.start_date or "2000-01-01",
            args.end_date or "2100-12-31")
    if name == "children":
        return reports.children_report(store)
    if name == "attendance":
        return reports.attendance_report(
            store, args.start_date or "2000-01-01",
            args.end_date or "2100-12-31")
    raise _CliError(f"unknown report: {name}")


def _dispatch(store, args, db_path):
    """Execute one parsed command; returns an exit code."""
    cmd = args.command

    if cmd == "init":
        print(f"Initialized database: {db_path}")
        return 0
    if cmd == "demo":
        counts = services.load_demo(store)
        print("Demo data loaded:")
        _print_obj(counts)
        return 0
    if cmd == "dashboard":
        _print_obj(reports.dashboard(store, on_date=args.date))
        return 0
    if cmd == "settings":
        for key, value in services.get_settings(store).items():
            print(f"{key}={value}")
        return 0
    if cmd == "set":
        result = services.update_setting(store, args.key, args.value)
        if isinstance(result, dict):
            _print_obj(result)
        else:
            print(f"{args.key}={args.value}")
        return 0

    if cmd == "group":
        if args.group_command == "add":
            _print_obj(services.create_group(
                store, args.name, args.age_min_months, args.age_max_months,
                args.capacity,
                ratio_children_per_staff=args.ratio_children_per_staff,
                notes=args.notes))
        elif args.group_command == "list":
            _print_obj(services.list_groups(store,
                                            active_only=args.active_only))
        else:
            raise _CliError("group requires a subcommand: add or list")
        return 0

    if cmd == "staff":
        if args.staff_command == "add":
            _print_obj(services.create_staff(
                store, args.full_name, role=args.role, email=args.email,
                phone=args.phone,
                certification_expiry=args.certification_expiry,
                notes=args.notes))
        elif args.staff_command == "list":
            _print_obj(services.list_staff(store))
        else:
            raise _CliError("staff requires a subcommand: add or list")
        return 0

    if cmd == "guardian":
        if args.guardian_command == "add":
            _print_obj(services.create_guardian(
                store, args.full_name, email=args.email, phone=args.phone,
                notes=args.notes))
        elif args.guardian_command == "list":
            _print_obj(services.list_guardians(store))
        else:
            raise _CliError("guardian requires a subcommand: add or list")
        return 0

    if cmd == "plan":
        if args.plan_command == "add":
            _print_obj(services.create_tuition_plan(
                store, args.name, args.monthly,
                registration=args.registration,
                sibling_discount_bp=args.sibling_discount_bp,
                notes=args.notes))
        elif args.plan_command == "list":
            _print_obj(services.list_tuition_plans(store))
        else:
            raise _CliError("plan requires a subcommand: add or list")
        return 0

    if cmd == "child":
        if args.child_command == "add":
            _print_obj(services.create_child(
                store, args.first_name, args.last_name, args.date_of_birth,
                allergies=args.allergies, medical_notes=args.medical_notes,
                notes=args.notes))
        elif args.child_command == "list":
            _print_obj(services.list_children(
                store, status=args.status, group_id=args.group_id))
        elif args.child_command == "show":
            _print_obj(services.get_child(store, args.child_id))
        else:
            raise _CliError("child requires a subcommand: add, list or show")
        return 0

    if cmd == "link-guardian":
        _print_obj(services.link_guardian(
            store, args.child_id, args.guardian_id,
            relationship=args.relationship, is_primary=args.is_primary,
            can_pickup=args.can_pickup, emergency_order=args.emergency_order))
        return 0

    if cmd == "update-guardian-link":
        _print_obj(services.update_guardian_link(
            store, args.child_id, args.guardian_id,
            relationship=args.relationship, is_primary=args.is_primary,
            can_pickup=args.can_pickup,
            emergency_order=args.emergency_order))
        return 0

    if cmd == "enroll":
        _print_obj(services.enroll_child(
            store, args.child_id, args.group_id, args.enrollment_date,
            plan_id=args.plan_id))
        return 0

    if cmd == "withdraw":
        _print_obj(services.withdraw_child(store, args.child_id,
                                           status=args.status))
        return 0

    if cmd == "assign-plan":
        _print_obj(services.assign_plan(
            store, args.child_id, args.plan_id, args.start_date,
            end_date=args.end_date))
        return 0

    if cmd == "assign-staff":
        _print_obj(services.assign_staff(
            store, args.group_id, args.staff_id, args.start_date,
            end_date=args.end_date))
        return 0

    if cmd == "attendance":
        if args.attendance_command == "record":
            _print_obj(services.record_attendance(
                store, args.child_id, args.attendance_date,
                check_in=args.check_in, status=args.status,
                notes=args.notes))
        elif args.attendance_command == "list":
            _print_obj(services.list_attendance(
                store, attendance_date=args.attendance_date,
                child_id=args.child_id, group_id=args.group_id))
        elif args.attendance_command == "check-out":
            _print_obj(services.check_out(
                store, args.attendance_id, args.check_out_time,
                args.guardian_id))
        else:
            raise _CliError(
                "attendance requires a subcommand: record, list or check-out")
        return 0

    if cmd == "charge":
        if args.charge_command == "add":
            _print_obj(services.create_charge(
                store, args.child_id, args.kind, args.description,
                args.amount, args.due_date, period=args.period,
                discount=args.discount))
        elif args.charge_command == "list":
            _print_obj(services.list_charges(
                store, child_id=args.child_id, status=args.status,
                period=args.period))
        else:
            raise _CliError("charge requires a subcommand: add or list")
        return 0

    if cmd == "bill-month":
        result = services.generate_monthly_tuition(
            store, args.period, args.due_date)
        created = result.get("created", []) if isinstance(result, dict) else []
        skipped = (result.get("skipped_child_ids", [])
                   if isinstance(result, dict) else [])
        print(f"Created {len(created)} tuition charge(s) for {args.period}.")
        _print_obj(created)
        print("skipped_child_ids: "
              + (", ".join(str(i) for i in skipped) if skipped else "-"))
        return 0

    if cmd == "pay":
        amount = args.amount if args.amount is not None else args.amount_pos
        _required(amount, "--amount")
        _print_obj(services.record_payment(
            store, args.charge_id, args.payment_date, amount,
            method=args.method, reference=args.reference, notes=args.notes))
        return 0

    if cmd == "waitlist":
        if args.waitlist_command == "add":
            _print_obj(services.add_to_waitlist(
                store, args.child_id, args.applied_date,
                desired_group_id=args.desired_group_id,
                priority=args.priority, notes=args.notes))
        elif args.waitlist_command == "list":
            _print_obj(services.list_waitlist(store, status=args.status))
        elif args.waitlist_command == "promote":
            _print_obj(services.promote_from_waitlist(
                store, args.waitlist_id, args.enrollment_date,
                plan_id=args.plan_id))
        else:
            raise _CliError(
                "waitlist requires a subcommand: add, list or promote")
        return 0

    if cmd == "incident":
        if args.incident_command == "add":
            _print_obj(services.record_incident(
                store, args.child_id, args.incident_date, args.description,
                incident_type=args.incident_type, severity=args.severity,
                incident_time=args.incident_time,
                action_taken=args.action_taken,
                guardian_notified=args.guardian_notified,
                reported_by_staff_id=args.reported_by_staff_id))
        elif args.incident_command == "list":
            _print_obj(services.list_incidents(
                store, child_id=args.child_id, severity=args.severity))
        else:
            raise _CliError("incident requires a subcommand: add or list")
        return 0

    if cmd == "document":
        if args.document_command == "add":
            _print_obj(services.add_document(
                store, args.child_id, args.title,
                document_type=args.document_type,
                issued_date=args.issued_date, expiry_date=args.expiry_date,
                notes=args.notes))
        elif args.document_command == "list":
            _print_obj(services.list_documents(store,
                                               child_id=args.child_id))
        else:
            raise _CliError("document requires a subcommand: add or list")
        return 0

    if cmd == "note":
        if args.note_command == "add":
            _print_obj(services.record_daily_note(
                store, args.child_id, args.note_date,
                nap_minutes=args.nap_minutes, meal_quality=args.meal_quality,
                mood=args.mood, note=args.note))
        elif args.note_command == "list":
            _print_obj(services.list_daily_notes(
                store, child_id=args.child_id, note_date=args.note_date))
        else:
            raise _CliError("note requires a subcommand: add or list")
        return 0

    if cmd == "report":
        _print_obj(_run_report(store, args))
        return 0

    if cmd == "export":
        text = io_csv.export_csv(store, args.table)
        sys.stdout.write(text)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
        return 0

    if cmd == "import":
        if args.file == "-":
            text = sys.stdin.read()
        else:
            with open(args.file, "r", encoding="utf-8", newline="") as handle:
                text = handle.read()
        count = io_csv.import_csv(store, args.table, text)
        print(f"Imported {count} row(s) into {args.table}.")
        return 0

    if cmd == "serve":
        from . import web  # local import: only needed for serving

        token = os.environ.get("CHILDCAREDESK_TOKEN") or ""
        if not token:
            token = secrets.token_urlsafe(24)
            print(
                f"Open http://{args.host}:{args.port}/?token={token}",
                flush=True,
            )
        else:
            print(f"Serving on http://{args.host}:{args.port}/", flush=True)
        web.serve(store, args.host, args.port, token)
        return 0

    raise _CliError(f"unknown command: {cmd}")


def main(argv=None) -> int:
    """Run the CLI. Returns 0 on success and 1 on any handled error."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except SystemExit as exc:  # --help and friends
        return int(exc.code or 0)

    if not getattr(args, "command", None):
        parser.print_help(sys.stderr)
        print("Error: a subcommand is required", file=sys.stderr)
        return 1

    db_path = args.db or os.environ.get("CHILDCAREDESK_DB") or DEFAULT_DB
    store = None
    try:
        store = Store(db_path)
        return _dispatch(store, args, db_path)
    except (ChildcareDeskError, _CliError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
