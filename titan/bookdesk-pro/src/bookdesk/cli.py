"""Command-line interface for BookDesk Pro.

The CLI is a thin adapter over the store, service, CSV, report, and web
layers.  It owns argument parsing, strict input validation for dates and
``HH:MM`` times, human-readable output, and clean error handling: user
errors are reported as ``Error: ...`` on stderr with exit code 2 and
never as a Python traceback.  Success exits 0.

Conventions shared with the rest of the package:

* Money is an integer number of cents; flags are named ``--*-cents``.
* Times of day are minutes since midnight; the CLI accepts strict
  ``HH:MM`` (24-hour, zero-padded).  ``24:00`` is accepted only as an
  end time so hours/blocks can end exactly at midnight.
* Dates are ISO ``YYYY-MM-DD`` and must be real calendar dates with a
  year in 2000..2100.  Weekdays are Monday=0 .. Sunday=6; the CLI also
  accepts weekday names such as ``mon`` or ``monday``.

The web UI token is read from the ``BOOKDESK_TOKEN`` environment
variable only.  It is deliberately never accepted as a command-line
argument, where it would leak into shell history and process listings.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from datetime import date
from typing import Optional, Sequence

from .errors import BookDeskError, ValidationError

__all__ = ["main", "build_parser"]

_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INT_RE = re.compile(r"^-?\d+$")
_WEEKDAY_NAMES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
_WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MIN_TOKEN_LENGTH = 16
#: CSV import reads at most this many characters (plus one to detect
#: overflow) from a file or stdin, however large the input really is.
_MAX_IMPORT_CHARS = 10_000_000
#: Longest digit string accepted for an integer argument; checked
#: before int() so absurd inputs cannot trip Python's int-parsing
#: digit limit and leak a traceback.
_MAX_INT_DIGITS = 18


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

    Newlines/tabs in stored text (e.g. a block reason) are shown as
    literal ``\\n``/``\\t`` escapes; other control or bidi/format
    characters become ``\\uXXXX``.  Ordinary text is unchanged.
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


def parse_time(value: str, *, allow_midnight_end: bool = False) -> int:
    """Parse a strict ``HH:MM`` time into minutes since midnight."""
    if allow_midnight_end and value == "24:00":
        return 24 * 60
    match = _TIME_RE.match(value or "")
    if not match:
        raise ValidationError(
            f"invalid time {_echo(value)}: expected HH:MM in 24-hour "
            "format, for example 09:30"
        )
    return int(match.group(1)) * 60 + int(match.group(2))


def parse_cli_date(value: str) -> str:
    """Validate a strict ISO ``YYYY-MM-DD`` date; return it unchanged."""
    if not _DATE_RE.match(value or ""):
        raise ValidationError(
            f"invalid date {_echo(value)}: expected YYYY-MM-DD"
        )
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValidationError(
            f"invalid date {_echo(value)}: not a real calendar date"
        ) from None
    if not 2000 <= parsed.year <= 2100:
        raise ValidationError(
            f"invalid date {_echo(value)}: year must be in 2000..2100"
        )
    return value


def parse_weekday(value: str) -> int:
    """Parse a weekday given as 0..6 (Monday=0) or a name like ``mon``."""
    text = (value or "").strip().lower()
    if text in _WEEKDAY_NAMES:
        return _WEEKDAY_NAMES[text]
    # Length-check before int(): a 5000-digit weekday must be a clean
    # validation error, not Python's int-conversion-limit traceback.
    if (
        _INT_RE.match(text)
        and len(text.lstrip("-")) <= 2
        and 0 <= int(text) <= 6
    ):
        return int(text)
    raise ValidationError(
        f"invalid weekday {_echo(value)}: expected 0..6 (Monday=0) or "
        "a name such as mon, tue, wed, thu, fri, sat, sun"
    )


def _int_arg(value: str) -> int:
    """argparse type: strict decimal integer (no underscores/floats).

    The digit count is length-checked before int() so a huge input
    (e.g. 5000 digits) is a clean argument error with a truncated
    echo, never an int-conversion-limit traceback.
    """
    if not _INT_RE.match(value or "") or len(
        (value or "").lstrip("-")
    ) > _MAX_INT_DIGITS:
        raise argparse.ArgumentTypeError(
            f"invalid integer {_echo(value)}: expected a whole number"
        )
    return int(value)


def format_minutes(minutes: int) -> str:
    """Format minutes since midnight as ``HH:MM`` (1440 -> ``24:00``)."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def format_cents(cents: int) -> str:
    """Format integer cents as a plain decimal, e.g. ``-123.45``."""
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def _today() -> str:
    return date.today().isoformat()


class _Parser(argparse.ArgumentParser):
    """ArgumentParser that raises instead of exiting on bad input.

    ``main()`` turns the raised :class:`ValidationError` into
    ``Error: ...`` on stderr with exit code 2, so callers (and tests)
    never see ``SystemExit`` or a traceback for user error.  ``--help``
    still prints help; ``main()`` maps that ``SystemExit(0)`` to 0.
    """

    def error(self, message: str) -> None:  # noqa: D102 - argparse hook
        # argparse messages can echo the offending value; bound them.
        if len(message) > 500:
            message = message[:500] + "...(truncated)"
        raise ValidationError(message)


# ---------------------------------------------------------------------------
# Context: one store + service per invocation
# ---------------------------------------------------------------------------

class _Context:
    def __init__(self, db_path: str) -> None:
        from .services import BookDeskService
        from .store import Store

        self.db_path = db_path
        self.store = Store(db_path)
        self.service = BookDeskService(self.store)

    def close(self) -> None:
        try:
            self.store.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _customer_name(ctx: _Context, customer_id: int) -> str:
    try:
        return _one_line(ctx.store.get_customer(customer_id).name)
    except BookDeskError:
        return f"customer {customer_id}"


def _service_name(ctx: _Context, service_id: int) -> str:
    try:
        return _one_line(ctx.store.get_service(service_id).name)
    except BookDeskError:
        return f"service {service_id}"


def _resource_name(ctx: _Context, resource_id: Optional[int]) -> str:
    if resource_id is None:
        return "any resource"
    try:
        return _one_line(ctx.store.get_resource(resource_id).name)
    except BookDeskError:
        return f"resource {resource_id}"


def _booking_line(ctx: _Context, booking) -> str:
    return (
        f"Booking {booking.id}: {booking.date} "
        f"{format_minutes(booking.start_minute)}-"
        f"{format_minutes(booking.end_minute)} "
        f"[{booking.status}] "
        f"{_customer_name(ctx, booking.customer_id)} / "
        f"{_service_name(ctx, booking.service_id)} / "
        f"{_resource_name(ctx, booking.resource_id)} "
        f"price {format_cents(booking.price_cents)} "
        f"({booking.price_cents} cents) "
        f"deposit {format_cents(booking.deposit_cents)} "
        f"({booking.deposit_cents} cents)"
    )


def _print_counts(counts: dict) -> None:
    for key in sorted(counts):
        print(f"{key}: {counts[key]}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_init(ctx: _Context, args: argparse.Namespace) -> int:
    print(f"Initialized BookDesk Pro database at {ctx.db_path}")
    _print_counts(ctx.store.counts())
    return 0


def cmd_seed_demo(ctx: _Context, args: argparse.Namespace) -> int:
    today = parse_cli_date(args.today) if args.today else _today()
    result = ctx.service.seed_demo(today)
    if isinstance(result, dict) and result.get("seeded"):
        print("Seeded fictional demo data (labelled demo records only).")
    elif isinstance(result, dict):
        print("Demo data already present; nothing new created.")
    else:
        print("Seeded fictional demo data (labelled demo records only).")
    if isinstance(result, dict):
        for key in sorted(result):
            if key != "seeded":
                print(f"{key}: {result[key]}")
    _print_counts(ctx.store.counts())
    return 0


def cmd_dashboard(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    today = parse_cli_date(args.today) if args.today else _today()
    print(reports.dashboard_md(ctx.service, today))
    return 0


def cmd_customer_add(ctx: _Context, args: argparse.Namespace) -> int:
    customer = ctx.store.add_customer(
        args.name, args.email or "", args.phone or "", args.notes or ""
    )
    print(f"Customer {customer.id}: {_one_line(customer.name)}")
    return 0


def cmd_customer_list(ctx: _Context, args: argparse.Namespace) -> int:
    customers = ctx.store.list_customers()
    if not customers:
        print("No customers.")
        return 0
    for customer in customers:
        line = f"Customer {customer.id}: {_one_line(customer.name)}"
        if customer.email:
            line += f" <{_one_line(customer.email)}>"
        if customer.phone:
            line += f" {_one_line(customer.phone)}"
        print(line)
    return 0


def cmd_service_add(ctx: _Context, args: argparse.Namespace) -> int:
    service = ctx.store.add_service(
        args.name,
        args.duration_minutes,
        args.price_cents,
        args.buffer_minutes,
        args.deposit_cents,
    )
    print(
        f"Service {service.id}: {_one_line(service.name)} "
        f"{service.duration_minutes} min, "
        f"price {format_cents(service.price_cents)} "
        f"({service.price_cents} cents), "
        f"buffer {service.buffer_minutes} min, "
        f"deposit {format_cents(service.deposit_cents)} "
        f"({service.deposit_cents} cents)"
    )
    return 0


def cmd_service_list(ctx: _Context, args: argparse.Namespace) -> int:
    services = ctx.store.list_services()
    if not services:
        print("No services.")
        return 0
    for service in services:
        state = "active" if service.active else "inactive"
        print(
            f"Service {service.id}: {_one_line(service.name)} [{state}] "
            f"{service.duration_minutes} min, "
            f"price {format_cents(service.price_cents)} "
            f"({service.price_cents} cents), "
            f"buffer {service.buffer_minutes} min, "
            f"deposit {format_cents(service.deposit_cents)} "
            f"({service.deposit_cents} cents)"
        )
    return 0


def cmd_resource_add(ctx: _Context, args: argparse.Namespace) -> int:
    resource = ctx.store.add_resource(args.name, args.kind)
    print(f"Resource {resource.id}: {_one_line(resource.name)} ({resource.kind})")
    return 0


def cmd_resource_list(ctx: _Context, args: argparse.Namespace) -> int:
    resources = ctx.store.list_resources()
    if not resources:
        print("No resources.")
        return 0
    for resource in resources:
        state = "active" if resource.active else "inactive"
        print(
            f"Resource {resource.id}: {_one_line(resource.name)} "
            f"({resource.kind}) [{state}]"
        )
    return 0


def cmd_hours_set(ctx: _Context, args: argparse.Namespace) -> int:
    weekday = parse_weekday(args.weekday)
    start = parse_time(args.start)
    end = parse_time(args.end, allow_midnight_end=True)
    hours = ctx.service.set_hours(args.resource, weekday, start, end)
    print(
        f"Working hours for resource {hours.resource_id} "
        f"({_resource_name(ctx, hours.resource_id)}) on "
        f"{_WEEKDAY_LABELS[hours.weekday]}: "
        f"{format_minutes(hours.start_minute)}-"
        f"{format_minutes(hours.end_minute)}"
    )
    return 0


def cmd_hours_list(ctx: _Context, args: argparse.Namespace) -> int:
    rows = ctx.store.list_working_hours(args.resource)
    if not rows:
        print("No working hours set.")
        return 0
    for hours in rows:
        print(
            f"Resource {hours.resource_id} "
            f"({_resource_name(ctx, hours.resource_id)}) "
            f"{_WEEKDAY_LABELS[hours.weekday]}: "
            f"{format_minutes(hours.start_minute)}-"
            f"{format_minutes(hours.end_minute)}"
        )
    return 0


def cmd_block_add(ctx: _Context, args: argparse.Namespace) -> int:
    block = ctx.store.add_block(
        args.resource,
        parse_cli_date(args.date),
        parse_time(args.start),
        parse_time(args.end, allow_midnight_end=True),
        args.reason or "",
    )
    line = (
        f"Block {block.id}: resource {block.resource_id} "
        f"({_resource_name(ctx, block.resource_id)}) {block.date} "
        f"{format_minutes(block.start_minute)}-"
        f"{format_minutes(block.end_minute)}"
    )
    if block.reason:
        line += f" - {_one_line(block.reason)}"
    print(line)
    return 0


def cmd_block_list(ctx: _Context, args: argparse.Namespace) -> int:
    rows = ctx.store.list_blocks(
        args.resource,
        parse_cli_date(args.date) if args.date else None,
    )
    if not rows:
        print("No blocks.")
        return 0
    for block in rows:
        line = (
            f"Block {block.id}: resource {block.resource_id} "
            f"({_resource_name(ctx, block.resource_id)}) {block.date} "
            f"{format_minutes(block.start_minute)}-"
            f"{format_minutes(block.end_minute)}"
        )
        if block.reason:
            line += f" - {_one_line(block.reason)}"
        print(line)
    return 0


def cmd_block_delete(ctx: _Context, args: argparse.Namespace) -> int:
    ctx.store.delete_block(args.block_id)
    print(f"Deleted block {args.block_id}.")
    return 0


def cmd_slots(ctx: _Context, args: argparse.Namespace) -> int:
    day = parse_cli_date(args.date)
    slots = ctx.service.find_slots(
        args.service, day, args.resource, args.step_minutes
    )
    if not slots:
        print(f"No available slots on {day}.")
        return 0
    for slot in slots:
        print(
            f"{slot.date} {format_minutes(slot.start_minute)}-"
            f"{format_minutes(slot.end_minute)} "
            f"resource {slot.resource_id} "
            f"({_resource_name(ctx, slot.resource_id)})"
        )
    return 0


def cmd_book(ctx: _Context, args: argparse.Namespace) -> int:
    booking = ctx.service.book(
        args.customer,
        args.service,
        args.resource,
        parse_cli_date(args.date),
        parse_time(args.start),
        args.notes or "",
    )
    print(_booking_line(ctx, booking))
    return 0


def cmd_bookings(ctx: _Context, args: argparse.Namespace) -> int:
    bookings = ctx.store.list_bookings(
        parse_cli_date(args.date) if args.date else None,
        parse_cli_date(args.from_date) if args.from_date else None,
        parse_cli_date(args.to_date) if args.to_date else None,
        args.resource,
        args.customer,
        args.status,
    )
    if not bookings:
        print("No bookings.")
        return 0
    for booking in bookings:
        print(_booking_line(ctx, booking))
    return 0


def cmd_cancel(ctx: _Context, args: argparse.Namespace) -> int:
    cancelled, promoted = ctx.service.cancel(args.booking_id)
    print(f"Cancelled booking {cancelled.id}.")
    if promoted is not None:
        print(
            "Waitlist promotion: "
            + _booking_line(ctx, promoted)
        )
    return 0


def cmd_complete(ctx: _Context, args: argparse.Namespace) -> int:
    booking = ctx.service.complete(args.booking_id)
    print(f"Completed booking {booking.id}.")
    print(_booking_line(ctx, booking))
    return 0


def cmd_no_show(ctx: _Context, args: argparse.Namespace) -> int:
    booking = ctx.service.no_show(args.booking_id, args.fee_cents)
    fee = args.fee_cents if args.fee_cents is not None else booking.deposit_cents
    print(f"Marked booking {booking.id} as no-show.")
    if fee and fee > 0:
        print(
            f"No-show fee charged: {format_cents(fee)} ({fee} cents) "
            f"to customer {booking.customer_id}."
        )
    else:
        print("No no-show fee charged.")
    return 0


def cmd_reschedule(ctx: _Context, args: argparse.Namespace) -> int:
    booking = ctx.service.reschedule(
        args.booking_id,
        parse_cli_date(args.date),
        parse_time(args.start),
        args.resource,
    )
    print(f"Rescheduled booking {booking.id}.")
    print(_booking_line(ctx, booking))
    return 0


def cmd_waitlist_add(ctx: _Context, args: argparse.Namespace) -> int:
    entry = ctx.service.join_waitlist(
        args.customer,
        args.service,
        parse_cli_date(args.date),
        parse_time(args.earliest),
        parse_time(args.latest, allow_midnight_end=True),
        args.resource,
    )
    print(
        f"Waitlist entry {entry.id}: "
        f"{_customer_name(ctx, entry.customer_id)} / "
        f"{_service_name(ctx, entry.service_id)} / "
        f"{_resource_name(ctx, entry.resource_id)} on {entry.date} "
        f"between {format_minutes(entry.earliest_minute)} and "
        f"{format_minutes(entry.latest_minute)} [{entry.status}]"
    )
    return 0


def cmd_waitlist_list(ctx: _Context, args: argparse.Namespace) -> int:
    entries = ctx.store.list_waitlist(
        parse_cli_date(args.date) if args.date else None,
        args.status,
    )
    if not entries:
        print("Waitlist is empty.")
        return 0
    for entry in entries:
        print(
            f"Waitlist entry {entry.id}: "
            f"{_customer_name(ctx, entry.customer_id)} / "
            f"{_service_name(ctx, entry.service_id)} / "
            f"{_resource_name(ctx, entry.resource_id)} on {entry.date} "
            f"between {format_minutes(entry.earliest_minute)} and "
            f"{format_minutes(entry.latest_minute)} [{entry.status}]"
        )
    return 0


def cmd_waitlist_cancel(ctx: _Context, args: argparse.Namespace) -> int:
    ctx.service.cancel_waitlist(args.entry_id)
    print(f"Cancelled waitlist entry {args.entry_id}.")
    return 0


def cmd_deposit(ctx: _Context, args: argparse.Namespace) -> int:
    entry = ctx.service.record_deposit(args.booking_id, args.amount_cents)
    print(
        f"Recorded deposit {format_cents(entry.amount_cents)} "
        f"({entry.amount_cents} cents) for booking {args.booking_id} "
        f"(ledger entry {entry.id})."
    )
    return 0


def cmd_deposit_refund(ctx: _Context, args: argparse.Namespace) -> int:
    entry = ctx.service.record_deposit_refund(
        args.booking_id, args.amount_cents
    )
    print(
        f"Recorded deposit refund {format_cents(entry.amount_cents)} "
        f"({entry.amount_cents} cents) for booking {args.booking_id} "
        f"(ledger entry {entry.id})."
    )
    return 0


def cmd_pay(ctx: _Context, args: argparse.Namespace) -> int:
    entry = ctx.service.record_payment(
        args.customer, args.amount_cents, args.booking, args.note or ""
    )
    print(
        f"Recorded payment {format_cents(entry.amount_cents)} "
        f"({entry.amount_cents} cents) from customer {args.customer} "
        f"(ledger entry {entry.id})."
    )
    return 0


def cmd_refund(ctx: _Context, args: argparse.Namespace) -> int:
    entry = ctx.service.record_refund(
        args.customer, args.amount_cents, args.booking, args.note or ""
    )
    print(
        f"Recorded refund {format_cents(entry.amount_cents)} "
        f"({entry.amount_cents} cents) to customer {args.customer} "
        f"(ledger entry {entry.id})."
    )
    return 0


def cmd_balance(ctx: _Context, args: argparse.Namespace) -> int:
    customer = ctx.store.get_customer(args.customer_id)
    balance = ctx.service.customer_balance(args.customer_id)
    if balance > 0:
        wording = "owed by the customer"
    elif balance < 0:
        wording = "credit in the customer's favour"
    else:
        wording = "settled"
    print(
        f"Balance for customer {customer.id} ({_one_line(customer.name)}): "
        f"{format_cents(balance)} ({balance} cents, {wording})"
    )
    return 0


def cmd_reminders(ctx: _Context, args: argparse.Namespace) -> int:
    day = parse_cli_date(args.date) if args.date else _today()
    bookings = ctx.service.reminders(day)
    if not bookings:
        print(f"No confirmed bookings on {day}.")
        return 0
    print(f"Reminders for {day}:")
    for booking in bookings:
        print(_booking_line(ctx, booking))
    return 0


def cmd_report_day(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    day = parse_cli_date(args.date) if args.date else _today()
    print(reports.day_schedule_md(ctx.service, day))
    return 0


def cmd_report_utilization(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    print(reports.utilization_md(
        ctx.service,
        parse_cli_date(args.from_date),
        parse_cli_date(args.to_date),
    ))
    return 0


def cmd_report_statement(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    print(reports.customer_statement_md(ctx.service, args.customer))
    return 0


def cmd_report_waitlist(ctx: _Context, args: argparse.Namespace) -> int:
    from . import reports

    print(reports.waitlist_md(ctx.service))
    return 0


def cmd_export(ctx: _Context, args: argparse.Namespace) -> int:
    from . import io_csv

    if args.kind == "customers":
        text = io_csv.export_customers(ctx.store)
    else:
        text = io_csv.export_services(ctx.store)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        print(f"Exported {args.kind} to {args.out}.")
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def cmd_import(ctx: _Context, args: argparse.Namespace) -> int:
    from . import io_csv

    # Read at most the import cap plus one character, however large
    # the file/stdin really is, and fail cleanly past the cap instead
    # of materialising an unbounded input.
    if args.file == "-":
        text = sys.stdin.read(_MAX_IMPORT_CHARS + 1)
    else:
        with open(args.file, "r", encoding="utf-8", newline="") as handle:
            text = handle.read(_MAX_IMPORT_CHARS + 1)
    if len(text) > _MAX_IMPORT_CHARS:
        raise ValidationError(
            f"CSV input is too large (over {_MAX_IMPORT_CHARS} "
            "characters); split it into smaller files"
        )
    if args.kind == "customers":
        imported, errors = io_csv.import_customers(ctx.store, text)
    else:
        imported, errors = io_csv.import_services(ctx.store, text)
    print(f"Imported {imported} {args.kind}.")
    for error in errors:
        print(f"Row error: {_one_line(error)}", file=sys.stderr)
    if errors:
        print(
            f"Error: {len(errors)} row(s) could not be imported; "
            "the valid rows above were imported.",
            file=sys.stderr,
        )
        return 2
    return 0


def cmd_serve(ctx: _Context, args: argparse.Namespace) -> int:
    token = os.environ.get("BOOKDESK_TOKEN", "")
    if not token:
        raise ValidationError(
            "BOOKDESK_TOKEN environment variable is not set; refusing to "
            "start the web UI without a token. Set it first, for example: "
            "BOOKDESK_TOKEN=$(python3 -c \"import secrets; "
            "print(secrets.token_urlsafe(32))\") bookdesk serve"
        )
    if len(token) < _MIN_TOKEN_LENGTH:
        raise ValidationError(
            f"BOOKDESK_TOKEN must be at least {_MIN_TOKEN_LENGTH} "
            "characters long; generate one with: python3 -c \"import "
            "secrets; print(secrets.token_urlsafe(32))\""
        )
    if not 1 <= args.port <= 65535:
        raise ValidationError(f"--port must be in 1..65535, got {args.port}")

    from . import web

    # Explicit hosts extend, never replace, the loopback defaults
    # (localhost, 127.0.0.1 and ::1 all stay allowed).  A wildcard
    # bind host (0.0.0.0 / ::) is never added to the allowlist, so
    # binding widely does not widen who may connect by name; a
    # concrete non-loopback bind host is added so the UI stays
    # reachable at the address it was bound to.
    merged = ["localhost", "127.0.0.1", "::1"]
    bind_host = args.host.strip().strip("[]").lower()
    if bind_host not in ("0.0.0.0", "::", "*") and bind_host:
        merged.append(args.host)
    merged.extend(args.allowed_host or [])
    allowed_hosts = list(dict.fromkeys(merged))
    print(
        f"Starting BookDesk Pro web UI on http://{args.host}:{args.port} "
        "(token required; Ctrl+C to stop)",
        flush=True,
    )
    try:
        server = web.make_server(
            ctx.service, args.host, args.port, token,
            allowed_hosts=allowed_hosts,
            secure_cookies=args.secure_cookies,
        )
        try:
            server.serve_forever()
        finally:
            server.server_close()
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def _add_db_flag(parser: argparse.ArgumentParser) -> None:
    """Allow ``--db`` after the subcommand as well as before it."""
    parser.add_argument(
        "--db", default=argparse.SUPPRESS, metavar="PATH",
        help="SQLite database path (default: bookdesk.db)",
    )


def _walk_parsers(parser: argparse.ArgumentParser):
    yield parser
    for action in parser._actions:  # argparse internals, read-only walk
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                yield from _walk_parsers(sub)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="bookdesk",
        description=(
            "BookDesk Pro: appointment booking for service businesses "
            "(SQLite, standard library only)."
        ),
    )
    parser.add_argument(
        "--db", default="bookdesk.db", metavar="PATH",
        help="SQLite database path (default: bookdesk.db)",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("init", help="create the database and schema")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser(
        "seed-demo", help="seed fictional, labelled demo data (idempotent)"
    )
    p.add_argument("--today", metavar="YYYY-MM-DD",
                   help="anchor date for demo bookings (default: today)")
    p.set_defaults(func=cmd_seed_demo)

    p = sub.add_parser("dashboard", help="print a Markdown dashboard summary")
    p.add_argument("--today", metavar="YYYY-MM-DD",
                   help="reference date (default: today)")
    p.set_defaults(func=cmd_dashboard)

    group = sub.add_parser("customer", help="manage customers")
    group_sub = group.add_subparsers(dest="customer_command",
                                     metavar="COMMAND")
    q = group_sub.add_parser("add", help="add a customer")
    q.add_argument("--name", required=True, help="customer name")
    q.add_argument("--email", help="optional email address")
    q.add_argument("--phone", help="optional phone number")
    q.add_argument("--notes", help="optional notes")
    q.set_defaults(func=cmd_customer_add)
    q = group_sub.add_parser("list", help="list customers")
    q.set_defaults(func=cmd_customer_list)

    group = sub.add_parser("service", help="manage services")
    group_sub = group.add_subparsers(dest="service_command",
                                     metavar="COMMAND")
    q = group_sub.add_parser("add", help="add a service")
    q.add_argument("--name", required=True, help="service name")
    q.add_argument("--duration-minutes", type=_int_arg, required=True,
                   metavar="N", help="appointment length in minutes (5..480)")
    q.add_argument("--price-cents", type=_int_arg, required=True,
                   metavar="CENTS", help="price in integer cents")
    q.add_argument("--buffer-minutes", type=_int_arg, default=0,
                   metavar="N", help="cleanup buffer after each booking")
    q.add_argument("--deposit-cents", type=_int_arg, default=0,
                   metavar="CENTS", help="required deposit in integer cents")
    q.set_defaults(func=cmd_service_add)
    q = group_sub.add_parser("list", help="list services")
    q.set_defaults(func=cmd_service_list)

    group = sub.add_parser("resource", help="manage bookable resources")
    group_sub = group.add_subparsers(dest="resource_command",
                                     metavar="COMMAND")
    q = group_sub.add_parser("add", help="add a resource")
    q.add_argument("--name", required=True, help="resource name")
    q.add_argument("--kind", default="staff",
                   choices=["staff", "room", "equipment"],
                   help="resource kind (default: staff)")
    q.set_defaults(func=cmd_resource_add)
    q = group_sub.add_parser("list", help="list resources")
    q.set_defaults(func=cmd_resource_list)

    group = sub.add_parser("hours", help="manage weekly working hours")
    group_sub = group.add_subparsers(dest="hours_command", metavar="COMMAND")
    q = group_sub.add_parser(
        "set", help="set (replace) hours for a resource on a weekday"
    )
    q.add_argument("--resource", type=_int_arg, required=True, metavar="ID")
    q.add_argument("--weekday", required=True, metavar="DAY",
                   help="0..6 (Monday=0) or mon/tue/wed/thu/fri/sat/sun")
    q.add_argument("--start", required=True, metavar="HH:MM")
    q.add_argument("--end", required=True, metavar="HH:MM",
                   help="closing time; 24:00 means midnight")
    q.set_defaults(func=cmd_hours_set)
    q = group_sub.add_parser("list", help="list working hours")
    q.add_argument("--resource", type=_int_arg, metavar="ID")
    q.set_defaults(func=cmd_hours_list)

    group = sub.add_parser("block", help="manage date blocks (time off)")
    group_sub = group.add_subparsers(dest="block_command", metavar="COMMAND")
    q = group_sub.add_parser("add", help="block a resource for a period")
    q.add_argument("--resource", type=_int_arg, required=True, metavar="ID")
    q.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    q.add_argument("--start", required=True, metavar="HH:MM")
    q.add_argument("--end", required=True, metavar="HH:MM",
                   help="end time; 24:00 means midnight")
    q.add_argument("--reason", help="optional reason")
    q.set_defaults(func=cmd_block_add)
    q = group_sub.add_parser("list", help="list blocks")
    q.add_argument("--resource", type=_int_arg, metavar="ID")
    q.add_argument("--date", metavar="YYYY-MM-DD")
    q.set_defaults(func=cmd_block_list)
    q = group_sub.add_parser("delete", help="delete a block by id")
    q.add_argument("block_id", type=_int_arg, metavar="BLOCK_ID")
    q.set_defaults(func=cmd_block_delete)

    p = sub.add_parser("slots", help="list available appointment slots")
    p.add_argument("--service", type=_int_arg, required=True, metavar="ID")
    p.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--resource", type=_int_arg, metavar="ID",
                   help="limit to one resource (default: all active)")
    p.add_argument("--step-minutes", type=_int_arg, default=15, metavar="N",
                   help="slot grid step in minutes (5..120, default 15)")
    p.set_defaults(func=cmd_slots)

    p = sub.add_parser("book", help="book an appointment")
    p.add_argument("--customer", type=_int_arg, required=True, metavar="ID")
    p.add_argument("--service", type=_int_arg, required=True, metavar="ID")
    p.add_argument("--resource", type=_int_arg, required=True, metavar="ID")
    p.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--start", required=True, metavar="HH:MM")
    p.add_argument("--notes", help="optional booking notes")
    p.set_defaults(func=cmd_book)

    p = sub.add_parser("bookings", help="list bookings")
    p.add_argument("--date", metavar="YYYY-MM-DD", help="single date")
    p.add_argument("--from", dest="from_date", metavar="YYYY-MM-DD",
                   help="range start (inclusive)")
    p.add_argument("--to", dest="to_date", metavar="YYYY-MM-DD",
                   help="range end (inclusive)")
    p.add_argument("--resource", type=_int_arg, metavar="ID")
    p.add_argument("--customer", type=_int_arg, metavar="ID")
    p.add_argument("--status",
                   choices=["confirmed", "completed", "cancelled", "no_show"],
                   help="filter by status")
    p.set_defaults(func=cmd_bookings)

    p = sub.add_parser(
        "cancel", help="cancel a booking (promotes the waitlist)"
    )
    p.add_argument("booking_id", type=_int_arg, metavar="BOOKING_ID")
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("complete", help="mark a booking completed")
    p.add_argument("booking_id", type=_int_arg, metavar="BOOKING_ID")
    p.set_defaults(func=cmd_complete)

    p = sub.add_parser("no-show", help="mark a booking as a no-show")
    p.add_argument("booking_id", type=_int_arg, metavar="BOOKING_ID")
    p.add_argument("--fee-cents", type=_int_arg, metavar="CENTS",
                   help="no-show fee in cents (default: booking deposit)")
    p.set_defaults(func=cmd_no_show)

    p = sub.add_parser("reschedule", help="move a confirmed booking")
    p.add_argument("booking_id", type=_int_arg, metavar="BOOKING_ID")
    p.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--start", required=True, metavar="HH:MM")
    p.add_argument("--resource", type=_int_arg, metavar="ID",
                   help="move to another resource too")
    p.set_defaults(func=cmd_reschedule)

    group = sub.add_parser("waitlist", help="manage the waitlist")
    group_sub = group.add_subparsers(dest="waitlist_command",
                                     metavar="COMMAND")
    q = group_sub.add_parser("add", help="join the waitlist")
    q.add_argument("--customer", type=_int_arg, required=True, metavar="ID")
    q.add_argument("--service", type=_int_arg, required=True, metavar="ID")
    q.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    q.add_argument("--earliest", required=True, metavar="HH:MM",
                   help="earliest acceptable start")
    q.add_argument("--latest", required=True, metavar="HH:MM",
                   help="latest acceptable start")
    q.add_argument("--resource", type=_int_arg, metavar="ID",
                   help="specific resource (default: any)")
    q.set_defaults(func=cmd_waitlist_add)
    q = group_sub.add_parser("list", help="list waitlist entries")
    q.add_argument("--date", metavar="YYYY-MM-DD")
    q.add_argument("--status",
                   choices=["waiting", "offered", "booked", "expired",
                            "cancelled"],
                   help="filter by status")
    q.set_defaults(func=cmd_waitlist_list)
    q = group_sub.add_parser("cancel", help="cancel a waitlist entry")
    q.add_argument("entry_id", type=_int_arg, metavar="ENTRY_ID")
    q.set_defaults(func=cmd_waitlist_cancel)

    p = sub.add_parser("deposit", help="record a deposit for a booking")
    p.add_argument("booking_id", type=_int_arg, metavar="BOOKING_ID")
    p.add_argument("--amount-cents", type=_int_arg, metavar="CENTS",
                   help="amount in cents (default: booking deposit)")
    p.set_defaults(func=cmd_deposit)

    p = sub.add_parser(
        "deposit-refund",
        help="refund a cancelled/completed booking's paid deposit",
    )
    p.add_argument("booking_id", type=_int_arg, metavar="BOOKING_ID")
    p.add_argument(
        "--amount-cents", type=_int_arg, metavar="CENTS",
        help="amount in cents (default: deposit paid minus refunds)",
    )
    p.set_defaults(func=cmd_deposit_refund)

    for name, func, help_text in (
        ("pay", cmd_pay, "record a customer payment"),
        ("refund", cmd_refund, "record a refund to a customer"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--customer", type=_int_arg, required=True,
                       metavar="ID")
        p.add_argument("--amount-cents", type=_int_arg, required=True,
                       metavar="CENTS", help="amount in integer cents")
        p.add_argument("--booking", type=_int_arg, metavar="ID",
                       help="related booking, if any")
        p.add_argument("--note", help="optional note")
        p.set_defaults(func=func)

    p = sub.add_parser("balance", help="show a customer's balance")
    p.add_argument("customer_id", type=_int_arg, metavar="CUSTOMER_ID")
    p.set_defaults(func=cmd_balance)

    p = sub.add_parser(
        "reminders", help="list confirmed bookings for a date"
    )
    p.add_argument("--date", metavar="YYYY-MM-DD",
                   help="date (default: today)")
    p.set_defaults(func=cmd_reminders)

    group = sub.add_parser("report", help="print Markdown reports")
    group_sub = group.add_subparsers(dest="report_command", metavar="COMMAND")
    q = group_sub.add_parser("day", help="day schedule report")
    q.add_argument("--date", metavar="YYYY-MM-DD",
                   help="date (default: today)")
    q.set_defaults(func=cmd_report_day)
    q = group_sub.add_parser("utilization", help="utilization report")
    q.add_argument("--from", dest="from_date", required=True,
                   metavar="YYYY-MM-DD")
    q.add_argument("--to", dest="to_date", required=True,
                   metavar="YYYY-MM-DD")
    q.set_defaults(func=cmd_report_utilization)
    q = group_sub.add_parser("statement", help="customer statement")
    q.add_argument("--customer", type=_int_arg, required=True, metavar="ID")
    q.set_defaults(func=cmd_report_statement)
    q = group_sub.add_parser("waitlist", help="waitlist report")
    q.set_defaults(func=cmd_report_waitlist)

    p = sub.add_parser("export", help="export customers/services as CSV")
    p.add_argument("kind", choices=["customers", "services"])
    p.add_argument("--out", metavar="PATH",
                   help="write to this file (default: stdout)")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("import", help="import customers/services from CSV")
    p.add_argument("kind", choices=["customers", "services"])
    p.add_argument("file", metavar="FILE",
                   help="CSV file to read, or - for stdin")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser(
        "serve",
        help="serve the local web UI (token from BOOKDESK_TOKEN env)",
    )
    p.add_argument("--host", default="127.0.0.1", metavar="HOST",
                   help="bind host (default: 127.0.0.1)")
    p.add_argument("--port", type=_int_arg, default=8000, metavar="PORT",
                   help="bind port (default: 8000)")
    p.add_argument(
        "--secure-cookies", action="store_true",
        help="mark the session cookie Secure (use behind a TLS "
             "reverse proxy; off by default for local plain HTTP)",
    )
    p.add_argument(
        "--allowed-host", action="append", metavar="HOST",
        help="extra Host header value to allow (repeatable); needed when "
             "the UI is reached under another hostname, e.g. behind a "
             "reverse proxy",
    )
    p.set_defaults(func=cmd_serve)

    # ``--db`` is global; also accept it after any subcommand.
    for sub_parser in list(_walk_parsers(parser))[1:]:
        _add_db_flag(sub_parser)

    return parser


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI.  Returns 0 on success, 2 on user error."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except ValidationError as exc:
        print(f"Error: {_one_line(exc)}", file=sys.stderr)
        return 2
    except SystemExit as exc:  # --help / --version style exits
        return 0 if not exc.code else 2

    func = getattr(args, "func", None)
    if func is None:
        parser.print_help(sys.stderr)
        return 2

    ctx: Optional[_Context] = None
    try:
        ctx = _Context(args.db)
        return int(func(ctx, args))
    except BookDeskError as exc:
        print(f"Error: {_one_line(exc)}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(f"Error: database error: {exc}", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print("Error: input is not valid UTF-8 text", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2
    except OSError as exc:
        print(f"Error: {_one_line(exc)}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 2
    finally:
        if ctx is not None:
            ctx.close()


if __name__ == "__main__":
    sys.exit(main())
