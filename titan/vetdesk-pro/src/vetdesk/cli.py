"""Command-line interface for VetDesk Pro.

Usage sketch::

    vetdesk [--db PATH] [--json] <command> [options]

``--db`` defaults to the ``VETDESK_DB`` environment variable or
``vetdesk.db`` in the current directory.  ``--json`` switches read
commands (and mutation results) to machine-readable JSON; it may appear
before or after the subcommand.  Money is entered as a plain decimal
string such as ``49.90`` and stored as integer cents.  Dates are
``YYYY-MM-DD`` and datetimes ``YYYY-MM-DDTHH:MM``.

Exit codes: 0 on success, 2 on any expected error (validation,
not-found, conflict, bad arguments, unreadable files).  There are no
interactive prompts.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys

from vetdesk import io_csv, reports, services
from vetdesk.domain import format_cents, parse_money_to_cents
from vetdesk.errors import NotFoundError, ValidationError, VetDeskError
from vetdesk.store import Store

__all__ = ["main", "main_entry", "build_parser"]

DEFAULT_DB = "vetdesk.db"


class _ArgumentError(Exception):
    """Raised instead of SystemExit for bad command-line arguments."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise _ArgumentError(message)


def _today():
    return datetime.date.today().isoformat()


def _add_global_options(parser):
    """Allow --db/--json after the subcommand as well as before it."""
    parser.add_argument(
        "--db", default=argparse.SUPPRESS, metavar="PATH",
        help="database file (default: $VETDESK_DB or vetdesk.db)",
    )
    parser.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS,
        help="print machine-readable JSON",
    )


def _sub(subparsers, name, help_text):
    parser = subparsers.add_parser(name, help=help_text, description=help_text)
    _add_global_options(parser)
    return parser


def _id_arg(parser, label="record"):
    """Positional id, also accepted as --id."""
    parser.add_argument("id", nargs="?", type=int, help=f"{label} id")
    parser.add_argument(
        "--id", dest="id_option", type=int, default=None,
        help=f"{label} id (alternative to the positional argument)",
    )


def _resolve_id(args, label="record"):
    record_id = getattr(args, "id", None)
    if record_id is None:
        record_id = getattr(args, "id_option", None)
    if record_id is None:
        raise ValidationError(f"a {label} id is required.")
    return record_id


def build_parser():
    """Build the full argument parser (every command has help text)."""
    parser = _Parser(
        prog="vetdesk",
        description="VetDesk Pro - local veterinary-clinic management.",
    )
    parser.add_argument(
        "--db", default=None, metavar="PATH",
        help="database file (default: $VETDESK_DB or vetdesk.db)",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="print machine-readable JSON",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    _sub(sub, "init", "create the database file and schema if needed")

    p = _sub(sub, "demo", "seed fictional demo data into an empty database")
    p.add_argument("--base-date", default=None, metavar="YYYY-MM-DD",
                   help="anchor date for demo records (default: today)")

    # -- owners ---------------------------------------------------------
    p = _sub(sub, "owner", "manage pet owners")
    owners = p.add_subparsers(dest="owner_command", metavar="COMMAND")
    p = _sub(owners, "add", "add an owner")
    p.add_argument("--name", required=True, help="owner name")
    p.add_argument("--phone", default="", help="phone number")
    p.add_argument("--email", default="", help="email address")
    p.add_argument("--address", default="", help="postal address")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(owners, "list", "list owners")
    p.add_argument("--include-archived", action="store_true",
                   help="also show archived owners")
    p = _sub(owners, "archive", "archive an owner")
    _id_arg(p, "owner")

    # -- pets -----------------------------------------------------------
    p = _sub(sub, "pet", "manage pets")
    pets = p.add_subparsers(dest="pet_command", metavar="COMMAND")
    p = _sub(pets, "add", "add a pet")
    p.add_argument("--owner", "--owner-id", dest="owner_id", type=int,
                   required=True, help="owner id")
    p.add_argument("--name", required=True, help="pet name")
    p.add_argument("--species", required=True,
                   help="dog, cat, bird, rabbit, reptile or other")
    p.add_argument("--breed", default="", help="breed")
    p.add_argument("--sex", default="unknown", help="male, female or unknown")
    p.add_argument("--birth-date", default=None, metavar="YYYY-MM-DD",
                   help="date of birth")
    p.add_argument("--weight-kg", type=float, default=None,
                   help="weight in kilograms")
    p.add_argument("--microchip", default="", help="microchip number")
    p.add_argument("--allergies", default="", help="known allergies")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(pets, "list", "list pets")
    p.add_argument("--owner", "--owner-id", dest="owner_id", type=int,
                   default=None, help="only pets of this owner id")
    p.add_argument("--status", default=None,
                   help="only pets with this status (active/deceased/archived)")
    p = _sub(pets, "show", "show one pet with history and balance")
    _id_arg(p, "pet")
    p = _sub(pets, "update", "update pet fields")
    _id_arg(p, "pet")
    p.add_argument("--owner", "--owner-id", dest="owner_id", type=int,
                   default=None, help="new owner id")
    p.add_argument("--name", default=None, help="new name")
    p.add_argument("--species", default=None, help="new species")
    p.add_argument("--breed", default=None, help="new breed")
    p.add_argument("--sex", default=None, help="new sex")
    p.add_argument("--birth-date", default=None, metavar="YYYY-MM-DD",
                   help="new date of birth")
    p.add_argument("--weight-kg", type=float, default=None,
                   help="new weight in kilograms")
    p.add_argument("--microchip", default=None, help="new microchip number")
    p.add_argument("--allergies", default=None, help="new allergies text")
    p.add_argument("--notes", default=None, help="new notes")
    p = _sub(pets, "status", "set a pet's status (active/deceased/archived)")
    _id_arg(p, "pet")
    p.add_argument("status", nargs="?", default=None, help="new status")
    p.add_argument("--status", dest="status_option", default=None,
                   help="new status (alternative to the positional argument)")

    # -- staff ----------------------------------------------------------
    p = _sub(sub, "staff", "manage clinic staff")
    staff = p.add_subparsers(dest="staff_command", metavar="COMMAND")
    p = _sub(staff, "add", "add a staff member")
    p.add_argument("--name", required=True, help="staff member name")
    p.add_argument("--role", required=True, help="vet, nurse or receptionist")
    p.add_argument("--phone", default="", help="phone number")
    p.add_argument("--email", default="", help="email address")
    p = _sub(staff, "list", "list staff members")
    p.add_argument("--active-only", action="store_true",
                   help="only show active staff")
    p = _sub(staff, "activate", "mark a staff member active")
    _id_arg(p, "staff")
    p = _sub(staff, "deactivate", "mark a staff member inactive")
    _id_arg(p, "staff")

    # -- appointments ---------------------------------------------------
    p = _sub(sub, "appointment", "manage appointments")
    appts = p.add_subparsers(dest="appointment_command", metavar="COMMAND")
    p = _sub(appts, "book", "book an appointment")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, required=True,
                   help="pet id")
    p.add_argument("--vet", "--vet-id", dest="vet_id", type=int, required=True,
                   help="veterinarian (staff) id")
    p.add_argument("--starts-at", "--start", dest="starts_at", required=True,
                   metavar="YYYY-MM-DDTHH:MM", help="start date and time")
    p.add_argument("--ends-at", "--end", dest="ends_at", default=None,
                   metavar="YYYY-MM-DDTHH:MM", help="end date and time")
    p.add_argument("--duration-minutes", type=int, default=None,
                   help="length in minutes (alternative to --ends-at)")
    p.add_argument("--reason", default="", help="reason for the visit")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(appts, "list", "list appointments")
    p.add_argument("--vet", "--vet-id", dest="vet_id", type=int, default=None,
                   help="only appointments for this staff id")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, default=None,
                   help="only appointments for this pet id")
    p.add_argument("--date", default=None, metavar="YYYY-MM-DD",
                   help="only appointments on this date")
    p = _sub(appts, "reschedule", "move an appointment to a new time slot")
    _id_arg(p, "appointment")
    p.add_argument("--starts-at", "--start", dest="starts_at", required=True,
                   metavar="YYYY-MM-DDTHH:MM", help="new start date and time")
    p.add_argument("--ends-at", "--end", dest="ends_at", default=None,
                   metavar="YYYY-MM-DDTHH:MM", help="new end date and time")
    p.add_argument("--duration-minutes", type=int, default=None,
                   help="length in minutes (alternative to --ends-at)")
    p = _sub(appts, "status", "set an appointment status")
    _id_arg(p, "appointment")
    p.add_argument("status", nargs="?", default=None,
                   help="scheduled, checked_in, in_progress, completed, "
                        "cancelled or no_show")
    p.add_argument("--status", dest="status_option", default=None,
                   help="new status (alternative to the positional argument)")
    p = _sub(appts, "cancel", "cancel an appointment")
    _id_arg(p, "appointment")

    # -- visits ---------------------------------------------------------
    p = _sub(sub, "visit", "manage clinical visits")
    visits = p.add_subparsers(dest="visit_command", metavar="COMMAND")
    p = _sub(visits, "add", "record a clinical visit")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, required=True,
                   help="pet id")
    p.add_argument("--date", "--visit-date", dest="visit_date", default=None,
                   metavar="YYYY-MM-DD", help="visit date (default: today)")
    p.add_argument("--diagnosis", default="", help="diagnosis")
    p.add_argument("--treatment", default="", help="treatment given")
    p.add_argument("--vet", "--vet-id", dest="vet_id", type=int, default=None,
                   help="veterinarian (staff) id")
    p.add_argument("--appointment", "--appointment-id", dest="appointment_id",
                   type=int, default=None, help="related appointment id")
    p.add_argument("--weight-kg", type=float, default=None,
                   help="weight in kilograms (also updates the pet)")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(visits, "list", "list visits")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, default=None,
                   help="only visits for this pet id")

    # -- vaccinations ---------------------------------------------------
    p = _sub(sub, "vaccination", "manage vaccinations")
    vaccs = p.add_subparsers(dest="vaccination_command", metavar="COMMAND")
    p = _sub(vaccs, "add", "record a vaccination")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, required=True,
                   help="pet id")
    p.add_argument("--type", "--vaccine-type", dest="vaccine_type",
                   required=True,
                   help="rabies, distemper, parvo, feline_leukemia, "
                        "bordetella or other")
    p.add_argument("--date", "--given-date", dest="given_date", default=None,
                   metavar="YYYY-MM-DD", help="date given (default: today)")
    p.add_argument("--validity-months", type=int, default=None,
                   help="months until the booster is due (default: per type)")
    p.add_argument("--batch", default="", help="vaccine batch/lot")
    p.add_argument("--vet", "--vet-id", dest="vet_id", type=int, default=None,
                   help="veterinarian (staff) id")
    p.add_argument("--notes", default="", help="free-text notes")
    p = _sub(vaccs, "due", "list vaccinations due soon or overdue")
    p.add_argument("--today", default=None, metavar="YYYY-MM-DD",
                   help="reference date (default: today)")
    p.add_argument("--within-days", type=int, default=30,
                   help="look-ahead window in days (default: 30)")

    # -- supplies -------------------------------------------------------
    p = _sub(sub, "supply", "manage supplies and stock")
    supplies = p.add_subparsers(dest="supply_command", metavar="COMMAND")
    p = _sub(supplies, "add", "add a supply item")
    p.add_argument("--name", required=True, help="supply name")
    p.add_argument("--unit", default="unit", help="stock unit (default: unit)")
    p.add_argument("--stock-qty", "--stock", dest="stock_qty", type=int,
                   default=0, help="initial stock quantity")
    p.add_argument("--reorder-level", type=int, default=0,
                   help="low-stock warning level")
    p.add_argument("--unit-price", default="0", metavar="AMOUNT",
                   help="unit price as a decimal, e.g. 4.50")
    p = _sub(supplies, "list", "list supplies")
    p = _sub(supplies, "adjust", "adjust stock by a signed amount")
    _id_arg(p, "supply")
    p.add_argument("--delta", type=int, required=True,
                   help="amount to add (negative to remove)")
    p = _sub(supplies, "use", "consume stock, optionally charging a pet")
    _id_arg(p, "supply")
    p.add_argument("--qty", type=int, required=True, help="quantity used")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, default=None,
                   help="pet id (required with --charge)")
    p.add_argument("--charge", action="store_true",
                   help="charge the pet at the unit price")
    p.add_argument("--charge-date", default=None, metavar="YYYY-MM-DD",
                   help="charge date (default: today)")

    # -- charges --------------------------------------------------------
    p = _sub(sub, "charge", "manage charges")
    charges = p.add_subparsers(dest="charge_command", metavar="COMMAND")
    p = _sub(charges, "add", "add a charge to a pet's account")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, required=True,
                   help="pet id")
    p.add_argument("--description", required=True, help="charge description")
    p.add_argument("--qty", type=int, default=1, help="quantity (default: 1)")
    p.add_argument("--unit-price", required=True, metavar="AMOUNT",
                   help="unit price as a decimal, e.g. 49.90")
    p.add_argument("--date", "--charge-date", dest="charge_date", default=None,
                   metavar="YYYY-MM-DD", help="charge date (default: today)")
    p.add_argument("--visit", "--visit-id", dest="visit_id", type=int,
                   default=None, help="related visit id")
    p = _sub(charges, "void", "void a charge")
    _id_arg(p, "charge")
    p = _sub(charges, "list", "list charges")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, default=None,
                   help="only charges for this pet id")
    p.add_argument("--include-voided", action="store_true",
                   help="also show voided charges")

    # -- payments -------------------------------------------------------
    p = _sub(sub, "payment", "manage payments")
    payments = p.add_subparsers(dest="payment_command", metavar="COMMAND")
    p = _sub(payments, "add", "record a payment")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, required=True,
                   help="pet id")
    p.add_argument("--amount", required=True, metavar="AMOUNT",
                   help="amount as a decimal, e.g. 49.90")
    p.add_argument("--method", default="cash",
                   help="cash, card, transfer or other (default: cash)")
    p.add_argument("--date", "--paid-date", dest="paid_date", default=None,
                   metavar="YYYY-MM-DD", help="payment date (default: today)")
    p.add_argument("--note", default="", help="free-text note")
    p = _sub(payments, "list", "list payments")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, default=None,
                   help="only payments for this pet id")

    # -- account / reports ----------------------------------------------
    p = _sub(sub, "balance", "show a pet's account balance")
    p.add_argument("--pet", "--pet-id", dest="pet_id", type=int, required=True,
                   help="pet id")

    p = _sub(sub, "dashboard", "show the clinic dashboard")
    p.add_argument("--today", default=None, metavar="YYYY-MM-DD",
                   help="reference date (default: today)")

    _sub(sub, "arrears", "list pets with an outstanding balance")

    p = _sub(sub, "schedule", "show one day's appointment schedule")
    p.add_argument("--date", default=None, metavar="YYYY-MM-DD",
                   help="schedule date (default: today)")

    p = _sub(sub, "revenue", "show revenue for a date range")
    p.add_argument("--from", "--start", dest="from_date", required=True,
                   metavar="YYYY-MM-DD", help="first date (inclusive)")
    p.add_argument("--to", "--end", dest="to_date", required=True,
                   metavar="YYYY-MM-DD", help="last date (inclusive)")

    _sub(sub, "low-stock", "list supplies at or below their reorder level")

    p = _sub(sub, "workload", "show veterinarian workload for a date range")
    p.add_argument("--from", "--start", dest="from_date", required=True,
                   metavar="YYYY-MM-DD", help="first date (inclusive)")
    p.add_argument("--to", "--end", dest="to_date", required=True,
                   metavar="YYYY-MM-DD", help="last date (inclusive)")

    p = _sub(sub, "no-show-rate", "show the no-show rate for a date range")
    p.add_argument("--from", "--start", dest="from_date", required=True,
                   metavar="YYYY-MM-DD", help="first date (inclusive)")
    p.add_argument("--to", "--end", dest="to_date", required=True,
                   metavar="YYYY-MM-DD", help="last date (inclusive)")

    # -- CSV ------------------------------------------------------------
    p = _sub(sub, "export", "export one entity to a CSV file (or - for stdout)")
    p.add_argument("entity",
                   help="owners, pets, staff, appointments, visits, "
                        "vaccinations, supplies, charges or payments")
    p.add_argument("path", help="output file path, or - for stdout")

    p = _sub(sub, "import", "import one entity from a CSV file")
    p.add_argument("entity",
                   help="owners, pets, vaccinations, payments or supplies")
    p.add_argument("path", help="input CSV file path")

    p = _sub(sub, "export-all", "export every entity into a directory")
    p.add_argument("directory", help="output directory")

    # -- web ------------------------------------------------------------
    p = _sub(sub, "serve", "serve the local web interface")
    p.add_argument("--host", default="127.0.0.1", help="bind host")
    p.add_argument("--port", type=int, default=8765, help="bind port")
    p.add_argument("--token", default=None,
                   help="access token (default: $VETDESK_TOKEN, else "
                        "generate one and print it)")

    return parser


# --------------------------------------------------------------------------
# Output rendering
# --------------------------------------------------------------------------

def _jsonable(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    keys = getattr(value, "keys", None)
    if callable(keys):
        return {key: _jsonable(value[key]) for key in keys()}
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if hasattr(value, "__dict__"):
        return _jsonable(vars(value))
    return str(value)


def _display_value(key, value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(key, str) and key.endswith("_cents") and isinstance(value, int):
        return format_cents(value)
    return str(value)


def _display_key(key):
    text = str(key)
    if text.endswith("_cents"):
        text = text[: -len("_cents")]
    return text


def _print_table(rows, indent=""):
    rows = [_jsonable(row) for row in rows]
    if not rows:
        print(f"{indent}(none)")
        return
    if not all(isinstance(row, dict) for row in rows):
        for row in rows:
            print(f"{indent}{row}")
        return
    columns = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    cells = [
        [_display_value(column, row.get(column)) for column in columns]
        for row in rows
    ]
    headers = [_display_key(column) for column in columns]
    widths = []
    for index, header in enumerate(headers):
        width = max([len(header)] + [len(row[index]) for row in cells])
        widths.append(min(width, 40))

    def render(values):
        parts = []
        for index, value in enumerate(values):
            text = value
            if len(text) > widths[index]:
                text = text[: widths[index] - 1] + "…"
            parts.append(text.ljust(widths[index]))
        return indent + "  ".join(parts).rstrip()

    print(render(headers))
    print(render(["-" * width for width in widths]))
    for row in cells:
        print(render(row))


def _print_human(value, indent=""):
    value = _jsonable(value)
    if isinstance(value, list):
        _print_table(value, indent=indent)
    elif isinstance(value, dict):
        if not value:
            print(f"{indent}(none)")
            return
        for key, item in value.items():
            label = _display_key(key)
            if isinstance(item, dict):
                print(f"{indent}{label}:")
                _print_human(item, indent=indent + "  ")
            elif isinstance(item, list):
                print(f"{indent}{label}:")
                _print_table(item, indent=indent + "  ")
            else:
                print(f"{indent}{label}: {_display_value(key, item)}")
    elif value is None:
        print(f"{indent}OK")
    else:
        print(f"{indent}{value}")


def _emit(args, data):
    """Print a command result as JSON or human-readable text."""
    if isinstance(data, int) and not isinstance(data, bool):
        data = {"id": data}
    elif data is None:
        data = {"ok": True}
    if getattr(args, "json", False):
        print(json.dumps(_jsonable(data), indent=2, ensure_ascii=False))
    else:
        _print_human(data)


# --------------------------------------------------------------------------
# Command dispatch
# --------------------------------------------------------------------------

def _ends_at(starts_at, ends_at, duration_minutes):
    if duration_minutes is not None and not (0 < duration_minutes <= 480):
        raise ValidationError(
            "--duration-minutes must be between 1 and 480.")
    if ends_at:
        return ends_at
    if duration_minutes is None:
        raise ValidationError("either --ends-at or --duration-minutes is required.")
    text = starts_at.strip().replace(" ", "T")
    try:
        start = datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M")
    except ValueError:
        # Let the service layer produce the precise validation error.
        return starts_at
    try:
        end = start + datetime.timedelta(minutes=duration_minutes)
    except OverflowError:
        raise ValidationError(
            "the appointment end is out of the allowed range.") from None
    return (f"{end.year:04d}-{end.month:02d}-{end.day:02d}"
            f"T{end.hour:02d}:{end.minute:02d}")


def _status_value(args):
    status = getattr(args, "status", None) or getattr(args, "status_option", None)
    if not status:
        raise ValidationError("a status is required.")
    return status


def _run(store, args):
    """Execute one parsed command; returns an exit code."""
    command = args.command

    if command == "init":
        _emit(args, {"db": args.db, "status": "initialized"})
        return 0
    if command == "demo":
        _emit(args, services.seed_demo(store, base_date=args.base_date))
        return 0

    if command == "owner":
        if args.owner_command == "add":
            _emit(args, services.add_owner(
                store, name=args.name, phone=args.phone, email=args.email,
                address=args.address, notes=args.notes))
        elif args.owner_command == "list":
            _emit(args, store.list_owners(include_archived=args.include_archived))
        elif args.owner_command == "archive":
            _emit(args, services.archive_owner(store, _resolve_id(args, "owner")))
        else:
            raise ValidationError("an owner subcommand is required (add/list/archive).")
        return 0

    if command == "pet":
        if args.pet_command == "add":
            _emit(args, services.add_pet(
                store, owner_id=args.owner_id, name=args.name,
                species=args.species, breed=args.breed, sex=args.sex,
                birth_date=args.birth_date, weight_kg=args.weight_kg,
                microchip=args.microchip, allergies=args.allergies,
                notes=args.notes))
        elif args.pet_command == "list":
            _emit(args, store.list_pets(owner_id=args.owner_id, status=args.status))
        elif args.pet_command == "show":
            _emit(args, services.pet_detail(store, _resolve_id(args, "pet")))
        elif args.pet_command == "update":
            fields = {
                key: getattr(args, key)
                for key in ("owner_id", "name", "species", "breed", "sex",
                            "birth_date", "weight_kg", "microchip",
                            "allergies", "notes")
                if getattr(args, key) is not None
            }
            if not fields:
                raise ValidationError("nothing to update: pass at least one field.")
            _emit(args, services.update_pet(
                store, _resolve_id(args, "pet"), **fields))
        elif args.pet_command == "status":
            _emit(args, services.set_pet_status(
                store, _resolve_id(args, "pet"), _status_value(args)))
        else:
            raise ValidationError(
                "a pet subcommand is required (add/list/show/update/status).")
        return 0

    if command == "staff":
        if args.staff_command == "add":
            _emit(args, services.add_staff(
                store, name=args.name, role=args.role, phone=args.phone,
                email=args.email))
        elif args.staff_command == "list":
            _emit(args, store.list_staff(active_only=args.active_only))
        elif args.staff_command == "activate":
            _emit(args, services.set_staff_active(
                store, _resolve_id(args, "staff"), True))
        elif args.staff_command == "deactivate":
            _emit(args, services.set_staff_active(
                store, _resolve_id(args, "staff"), False))
        else:
            raise ValidationError(
                "a staff subcommand is required (add/list/activate/deactivate).")
        return 0

    if command == "appointment":
        if args.appointment_command == "book":
            _emit(args, services.book_appointment(
                store, pet_id=args.pet_id, vet_id=args.vet_id,
                starts_at=args.starts_at,
                ends_at=_ends_at(args.starts_at, args.ends_at,
                                 args.duration_minutes),
                reason=args.reason, notes=args.notes))
        elif args.appointment_command == "list":
            _emit(args, store.list_appointments(
                vet_id=args.vet_id, pet_id=args.pet_id, date=args.date))
        elif args.appointment_command == "reschedule":
            _emit(args, services.reschedule_appointment(
                store, _resolve_id(args, "appointment"), args.starts_at,
                _ends_at(args.starts_at, args.ends_at, args.duration_minutes)))
        elif args.appointment_command == "status":
            _emit(args, services.set_appointment_status(
                store, _resolve_id(args, "appointment"), _status_value(args)))
        elif args.appointment_command == "cancel":
            _emit(args, services.set_appointment_status(
                store, _resolve_id(args, "appointment"), "cancelled"))
        else:
            raise ValidationError(
                "an appointment subcommand is required "
                "(book/list/reschedule/status/cancel).")
        return 0

    if command == "visit":
        if args.visit_command == "add":
            _emit(args, services.record_visit(
                store, pet_id=args.pet_id,
                visit_date=args.visit_date or _today(),
                diagnosis=args.diagnosis, treatment=args.treatment,
                vet_id=args.vet_id, appointment_id=args.appointment_id,
                weight_kg=args.weight_kg, notes=args.notes))
        elif args.visit_command == "list":
            _emit(args, store.list_visits(pet_id=args.pet_id))
        else:
            raise ValidationError("a visit subcommand is required (add/list).")
        return 0

    if command == "vaccination":
        if args.vaccination_command == "add":
            _emit(args, services.record_vaccination(
                store, pet_id=args.pet_id, vaccine_type=args.vaccine_type,
                given_date=args.given_date or _today(),
                validity_months=args.validity_months, batch=args.batch,
                vet_id=args.vet_id, notes=args.notes))
        elif args.vaccination_command == "due":
            _emit(args, reports.vaccination_due(
                store, args.today or _today(), within_days=args.within_days))
        else:
            raise ValidationError(
                "a vaccination subcommand is required (add/due).")
        return 0

    if command == "supply":
        if args.supply_command == "add":
            _emit(args, services.add_supply(
                store, name=args.name, unit=args.unit,
                stock_qty=args.stock_qty, reorder_level=args.reorder_level,
                unit_price_cents=parse_money_to_cents(args.unit_price)))
        elif args.supply_command == "list":
            _emit(args, store.list_supplies())
        elif args.supply_command == "adjust":
            _emit(args, services.adjust_stock(
                store, _resolve_id(args, "supply"), args.delta))
        elif args.supply_command == "use":
            _emit(args, services.use_supply(
                store, _resolve_id(args, "supply"), args.qty,
                pet_id=args.pet_id, charge=args.charge,
                charge_date=args.charge_date or _today()))
        else:
            raise ValidationError(
                "a supply subcommand is required (add/list/adjust/use).")
        return 0

    if command == "charge":
        if args.charge_command == "add":
            _emit(args, services.add_charge(
                store, pet_id=args.pet_id, description=args.description,
                qty=args.qty,
                unit_price_cents=parse_money_to_cents(args.unit_price),
                charge_date=args.charge_date or _today(),
                visit_id=args.visit_id))
        elif args.charge_command == "void":
            _emit(args, services.void_charge(
                store, _resolve_id(args, "charge")))
        elif args.charge_command == "list":
            _emit(args, store.list_charges(
                pet_id=args.pet_id, include_voided=args.include_voided))
        else:
            raise ValidationError(
                "a charge subcommand is required (add/void/list).")
        return 0

    if command == "payment":
        if args.payment_command == "add":
            _emit(args, services.record_payment(
                store, pet_id=args.pet_id,
                amount_cents=parse_money_to_cents(args.amount),
                method=args.method, paid_date=args.paid_date or _today(),
                note=args.note))
        elif args.payment_command == "list":
            _emit(args, store.list_payments(pet_id=args.pet_id))
        else:
            raise ValidationError("a payment subcommand is required (add/list).")
        return 0

    if command == "balance":
        if store.get("pets", args.pet_id) is None:
            raise NotFoundError(f"Pet {args.pet_id} was not found.")
        balance = store.pet_balance_cents(args.pet_id)
        _emit(args, {
            "pet_id": args.pet_id,
            "balance_cents": balance,
            "balance": format_cents(balance),
        })
        return 0
    if command == "dashboard":
        _emit(args, reports.dashboard(store, args.today or _today()))
        return 0
    if command == "arrears":
        _emit(args, reports.arrears(store))
        return 0
    if command == "schedule":
        _emit(args, reports.schedule(store, args.date or _today()))
        return 0
    if command == "revenue":
        _emit(args, reports.revenue(store, args.from_date, args.to_date))
        return 0
    if command == "low-stock":
        _emit(args, reports.low_stock(store))
        return 0
    if command == "workload":
        _emit(args, reports.vet_workload(store, args.from_date, args.to_date))
        return 0
    if command == "no-show-rate":
        _emit(args, reports.no_show_rate(store, args.from_date, args.to_date))
        return 0

    if command == "export":
        if args.path == "-":
            io_csv.export_csv(store, args.entity, sys.stdout)
        else:
            with open(args.path, "w", encoding="utf-8", newline="") as handle:
                count = io_csv.export_csv(store, args.entity, handle)
            _emit(args, {"entity": args.entity, "path": args.path,
                         "rows": count})
        return 0
    if command == "import":
        with open(args.path, "r", encoding="utf-8-sig", newline="") as handle:
            result = io_csv.import_csv(store, args.entity, handle)
        _emit(args, result)
        # Row errors are reported in the result AND via the exit code,
        # so scripts cannot mistake a partial import for success.
        return 2 if result.get("errors") else 0
    if command == "export-all":
        paths = io_csv.export_all(store, args.directory)
        _emit(args, {"directory": args.directory, "files": paths})
        return 0

    raise ValidationError(
        "a command is required; run with --help to see the command list.")


def _serve(args):
    """Run the local web interface (web module imported lazily).

    ``args.token`` is passed through as-is (``None`` allowed):
    ``web.serve`` resolves argument > $VETDESK_TOKEN > generated and
    prints the access URL only when it generated the token, so a
    configured token is never echoed and the environment variable is
    never bypassed.
    """
    from vetdesk import web

    web.serve(args.db, args.host, args.port, args.token)
    return 0


def main(argv=None):
    """Run the CLI and return an exit code (0 success, 2 expected error)."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except _ArgumentError:
        return 2
    except SystemExit as exc:  # --help / --version
        return int(exc.code or 0)
    if not getattr(args, "db", None):
        args.db = os.environ.get("VETDESK_DB") or DEFAULT_DB
    if not hasattr(args, "json"):
        args.json = False
    try:
        if args.command == "serve":
            return _serve(args)
        store = Store(args.db)
        try:
            return _run(store, args)
        finally:
            store.close()
    except VetDeskError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print("Error: input is not valid UTF-8.", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        return 0
    except KeyboardInterrupt:
        return 0


def main_entry():
    """Console entry point: exit with :func:`main`'s return code."""
    sys.exit(main())


if __name__ == "__main__":
    main_entry()
